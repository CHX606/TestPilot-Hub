"""日常 CI 零模型成本确定性回归执行器（Mode B — 含宿主机敏感环境清洗与进程树硬超时强杀）。

核心特性：
1. 全程零大模型调用（llm_tokens_used = 0），毫秒/秒级确定性执行已入库 pytest / Playwright 脚本；
2. 环境变量白名单隔离：剥离宿主机 API_KEY / SECRET / DATABASE_URL 等敏感凭据，仅透传最小系统运行环境与显式 TP_* 测试夹具变量；
3. 进程树硬超时强杀保护：超时触发 taskkill /F /T（Windows）或进程组 SIGKILL（POSIX），防止死循环或残留浏览器子进程泄漏；
4. 自动从 Redis Lua AccountPoolService 借出多角色测试账号，并在退出时按 tp_run_<id> 前缀强制清理靶机脏数据。
"""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
import signal
import subprocess
import sys
import tempfile
from time import perf_counter
from typing import Any

from back.core.paths import load_project_env
from back.execution.account_pool import AccountLease, AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.infrastructure.persistence.hub_store import TestPilotStore

load_project_env()

SAFE_OS_ENV_KEYS_UPPER: frozenset[str] = frozenset(
    {
        "PATH",
        "PATHEXT",
        "SYSTEMROOT",
        "SYSTEMDRIVE",
        "WINDIR",
        "COMSPEC",
        "TEMP",
        "TMP",
        "TMPDIR",
        "USERPROFILE",
        "HOME",
        "HOMEDRIVE",
        "HOMEPATH",
        "LOCALAPPDATA",
        "APPDATA",
        "PROGRAMDATA",
        "PROGRAMFILES",
        "PROGRAMFILES(X86)",
        "COMMONPROGRAMFILES",
        "COMMONPROGRAMFILES(X86)",
        "NUMBER_OF_PROCESSORS",
        "PROCESSOR_ARCHITECTURE",
        "OS",
        "LANG",
        "LC_ALL",
        "DISPLAY",
        "PLAYWRIGHT_BROWSERS_PATH",
        "VIRTUAL_ENV",
        "PYTHONPATH",
    }
)

SENSITIVE_KEY_MARKERS = (
    "API_KEY",
    "SECRET",
    "PASSWORD",
    "PASSWD",
    "PRIVATE_KEY",
    "ACCESS_KEY",
    "DATABASE_URL",
    "OPENSEARCH_PASSWORD",
    "REDIS_PASSWORD",
    "AUTH_TOKEN",
    "OPENAI_",
    "ANTHROPIC_",
)


def build_sanitized_subprocess_env(
    extra_tp_vars: dict[str, str],
    *,
    source_env: dict[str, str] | None = None,
) -> dict[str, str]:
    """构建清洗后的最小权限子进程环境变量字典，严禁泄露宿主机密钥。"""
    host_env = source_env if source_env is not None else dict(os.environ)
    clean_env: dict[str, str] = {}
    for key, val in host_env.items():
        upper = key.upper()
        if any(marker in upper for marker in SENSITIVE_KEY_MARKERS):
            continue
        if upper in SAFE_OS_ENV_KEYS_UPPER:
            clean_env[key] = val

    clean_env.update(extra_tp_vars)
    return clean_env


def _kill_process_tree(proc: subprocess.Popen[str]) -> None:
    """跨平台强制终止超时子进程及其派生的全部孙进程（如无头浏览器）。"""
    if proc.poll() is not None:
        return
    if os.name == "nt":
        subprocess.run(
            ["taskkill", "/F", "/T", "/PID", str(proc.pid)],
            capture_output=True,
            check=False,
        )
    else:
        try:
            os.killpg(os.getpgid(proc.pid), signal.SIGKILL)
        except Exception:
            pass
    try:
        proc.kill()
    except Exception:
        pass


def _run_pytest_subprocess_isolated(
    *,
    cmd: list[str],
    cwd: str,
    env: dict[str, str],
    timeout_s: float,
) -> tuple[int, str, str, bool]:
    popen_kwargs: dict[str, Any] = {
        "cwd": cwd,
        "env": env,
        "stdout": subprocess.PIPE,
        "stderr": subprocess.PIPE,
        "text": True,
        "encoding": "utf-8",
        "errors": "replace",
    }
    if os.name == "nt":
        popen_kwargs["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP
    else:
        popen_kwargs["start_new_session"] = True

    proc = subprocess.Popen(cmd, **popen_kwargs)
    try:
        stdout, stderr = proc.communicate(timeout=timeout_s)
        return int(proc.returncode or 0), stdout or "", stderr or "", False
    except subprocess.TimeoutExpired:
        _kill_process_tree(proc)
        try:
            stdout, stderr = proc.communicate(timeout=3.0)
        except Exception:
            stdout, stderr = "", ""
        timeout_msg = f"\n[HARD_TIMEOUT_KILLED] 子进程执行超过 {timeout_s}s 硬限制，已强制终止整棵进程树。"
        return 124, stdout or "", (stderr or "") + timeout_msg, True


CONFTEST_TEMPLATE = '''import json
import os
from pathlib import Path
import httpx
import pytest

ARTIFACTS_DIR = Path(os.environ["TP_ARTIFACTS_DIR"])
BASE_URL = os.environ["TP_BASE_URL"]
RUN_PREFIX = os.environ["TP_RUN_PREFIX"]

_http_logs = []


@pytest.fixture()
def tp_base_url() -> str:
    return BASE_URL


@pytest.fixture()
def tp_run_prefix() -> str:
    return RUN_PREFIX


@pytest.fixture()
def tp_tokens() -> dict[str, str]:
    return {
        "primary": os.environ["TP_PRIMARY_TOKEN"],
        "admin": os.environ["TP_ADMIN_TOKEN"],
        "member_a": os.environ["TP_MEMBER_A_TOKEN"],
        "member_b": os.environ["TP_MEMBER_B_TOKEN"],
        "readonly_guest": os.environ["TP_GUEST_TOKEN"],
    }


@pytest.fixture()
def tp_http():
    def _on_response(response: httpx.Response) -> None:
        response.read()
        try:
            body_preview = response.json()
        except Exception:
            body_preview = response.text[:600]
        _http_logs.append({
            "method": response.request.method,
            "url": str(response.request.url),
            "status_code": response.status_code,
            "response_body": body_preview,
        })
        (ARTIFACTS_DIR / "http_snapshots.json").write_text(
            json.dumps(_http_logs, ensure_ascii=False, indent=2),
            encoding="utf-8",
        )

    with httpx.Client(
        base_url=BASE_URL,
        timeout=10.0,
        event_hooks={"response": [_on_response]},
    ) as client:
        yield client


@pytest.fixture()
def tp_page():
    from playwright.sync_api import sync_playwright

    with sync_playwright() as p:
        browser = None
        for ch in ("msedge", "chrome", None):
            try:
                browser = (
                    p.chromium.launch(headless=True, channel=ch)
                    if ch
                    else p.chromium.launch(headless=True)
                )
                break
            except Exception:
                continue
        if browser is None:
            raise RuntimeError("无法启动无头浏览器执行 UI 回归")
        context = browser.new_context()
        page = context.new_page()
        page.set_default_timeout(2800)
        try:
            yield page
        finally:
            try:
                page.evaluate("document.querySelectorAll('[hidden]').forEach(el => { el.hidden = false; })")
                snap = page.locator("body").aria_snapshot()
                (ARTIFACTS_DIR / "aria_snapshot.txt").write_text(
                    snap, encoding="utf-8"
                )
            except Exception:
                pass
            context.close()
            browser.close()
'''


class DeterministicRegressionRunner:
    """零 Token 确定性脚本执行器（含敏感环境变量清洗与进程树超时强杀）。"""

    __test__ = False

    def __init__(
        self,
        *,
        store: TestPilotStore,
        account_pool: AccountPoolService,
        isolation: TestIsolationCoordinator,
        python_executable: str | None = None,
        default_timeout_s: float = 45.0,
    ) -> None:
        self.store = store
        self.account_pool = account_pool
        self.isolation = isolation
        self.python_exe = python_executable or sys.executable
        self.default_timeout_s = default_timeout_s

    async def execute_script_raw(
        self,
        *,
        script_code: str,
        role_required: str = "member_a",
        exclusive_env: bool = False,
        holder_id: str = "ci-runner",
        timeout_s: float | None = None,
    ) -> dict[str, Any]:
        """在隔离临时目录执行 pytest 脚本，清洗敏感环境变量、强制超时保护并执行数据清理。"""
        await self.account_pool.seed_accounts()
        cleanup_logs: list[dict[str, Any]] = []
        effective_timeout = float(timeout_s if timeout_s is not None else self.default_timeout_s)

        roles_to_lease = sorted({role_required, "admin", "member_a", "member_b", "readonly_guest"})
        leases: dict[str, AccountLease] = {}

        started = perf_counter()
        try:
            for r_name in roles_to_lease:
                leases[r_name] = await self.account_pool.acquire(
                    r_name, holder_id=f"{holder_id}:{r_name}", ttl_ms=25_000, wait_timeout_s=15.0
                )

            async with self.isolation.isolated_run(
                exclusive_env=exclusive_env, cleanup_logs=cleanup_logs
            ) as iso_ctx:
                with tempfile.TemporaryDirectory(prefix="tp_exec_") as tmp_dir_str:
                    tmp_dir = Path(tmp_dir_str)
                    (tmp_dir / "conftest.py").write_text(CONFTEST_TEMPLATE, encoding="utf-8")
                    (tmp_dir / "test_deterministic_case.py").write_text(
                        script_code, encoding="utf-8"
                    )

                    primary_lease = leases[role_required]
                    env = build_sanitized_subprocess_env(
                        {
                            "PYTHONIOENCODING": "utf-8",
                            "PYTEST_DISABLE_PLUGIN_AUTOLOAD": "1",
                            "TP_ARTIFACTS_DIR": str(tmp_dir),
                            "TP_BASE_URL": iso_ctx.target_base_url,
                            "TP_RUN_PREFIX": iso_ctx.run_prefix,
                            "TP_PRIMARY_TOKEN": primary_lease.static_token,
                            "TP_ADMIN_TOKEN": leases["admin"].static_token,
                            "TP_MEMBER_A_TOKEN": leases["member_a"].static_token,
                            "TP_MEMBER_B_TOKEN": leases["member_b"].static_token,
                            "TP_GUEST_TOKEN": leases["readonly_guest"].static_token,
                        }
                    )

                    returncode, stdout, stderr, timed_out = await asyncio.to_thread(
                        _run_pytest_subprocess_isolated,
                        cmd=[
                            self.python_exe,
                            "-m",
                            "pytest",
                            "test_deterministic_case.py",
                            "-q",
                            "--tb=short",
                            "--no-header",
                        ],
                        cwd=str(tmp_dir),
                        env=env,
                        timeout_s=effective_timeout,
                    )

                    http_snapshots = []
                    snap_file = tmp_dir / "http_snapshots.json"
                    if snap_file.exists():
                        try:
                            http_snapshots = json.loads(
                                snap_file.read_text(encoding="utf-8")
                            )
                        except Exception:
                            http_snapshots = []

                    aria_snapshot = ""
                    aria_file = tmp_dir / "aria_snapshot.txt"
                    if aria_file.exists():
                        aria_snapshot = aria_file.read_text(encoding="utf-8")

                    duration_ms = round((perf_counter() - started) * 1000.0, 2)
                    return {
                        "passed": returncode == 0 and not timed_out,
                        "exit_code": int(returncode),
                        "timed_out": timed_out,
                        "duration_ms": duration_ms,
                        "llm_tokens_used": 0,
                        "run_prefix": iso_ctx.run_prefix,
                        "account_leased": primary_lease.username,
                        "stdout": stdout[-6000:],
                        "stderr": stderr[-4000:],
                        "http_snapshots": http_snapshots,
                        "aria_snapshot": aria_snapshot,
                        "cleanup_summary": cleanup_logs[0] if cleanup_logs else {},
                    }
        finally:
            for lease in leases.values():
                await self.account_pool.release(lease.username, lease.lease_token)

    async def run_suite(
        self,
        suite_id: str,
        *,
        trigger_mode: str = "ci_deterministic",
    ) -> dict[str, Any]:
        suite = self.store.get_suite(suite_id)
        if not suite:
            raise ValueError(f"测试套件不存在：{suite_id}")

        raw_exec = await self.execute_script_raw(
            script_code=suite["script_code"],
            role_required=suite["role_required"],
            exclusive_env=bool(suite["exclusive_env"]),
            holder_id=f"suite:{suite_id}",
        )
        return self.store.record_regression_run(
            {
                "suite_id": suite_id,
                "suite_title": suite["title"],
                "suite_version": suite["version"],
                "target_type": suite["target_type"],
                "trigger_mode": trigger_mode,
                **raw_exec,
            }
        )
