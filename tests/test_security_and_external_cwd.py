"""安全隔离与跨工作目录路径锚定专项测试。

覆盖：
1. 从项目外任意临时工作目录执行时，reranker 模型目录、默认知识库与 SQLite 均精确锚定到 PROJECT_ROOT；
2. 子进程回归执行器严格剥离宿主机敏感环境变量（API_KEY / SECRET / DATABASE_URL 等零泄漏）；
3. 恶意死循环或派生睡眠孙进程的测试脚本在触发硬超时后被整棵进程树强杀回收。
"""

from __future__ import annotations

from contextlib import contextmanager
import os
from pathlib import Path
import socket
import threading
import time
from typing import Iterator

import httpx
import pytest
import uvicorn

from back.core.paths import PROJECT_ROOT
from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import (
    DeterministicRegressionRunner,
    build_sanitized_subprocess_env,
)
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.knowledge.retrieval.reranker import get_reranker_model_source
from target_demo_app.app import create_target_app


def _pick_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _live_target(db_path: Path) -> Iterator[str]:
    port = _pick_port()
    app = create_target_app(db_path=db_path)
    srv = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=srv.run, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if httpx.get(f"{url}/health", timeout=1.0).status_code == 200:
                break
        except Exception:
            time.sleep(0.08)
    try:
        yield url
    finally:
        srv.should_exit = True
        t.join(timeout=5.0)


def test_paths_anchored_to_project_root_from_external_cwd(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    external_dir = tmp_path / "outside_workdir"
    external_dir.mkdir(parents=True, exist_ok=True)
    monkeypatch.chdir(external_dir)

    source = get_reranker_model_source()
    source_path = Path(source)
    assert source_path.is_absolute()
    assert source_path.exists()
    assert str(PROJECT_ROOT) in str(source_path)

    default_store = TestPilotStore()
    assert default_store.db_path.is_absolute()
    assert default_store.db_path.parent == (PROJECT_ROOT / "data").resolve()


def test_sanitized_env_strips_host_secrets() -> None:
    fake_host_env = {
        "PATH": os.environ.get("PATH", ""),
        "SYSTEMROOT": os.environ.get("SYSTEMROOT", "C:\\Windows"),
        "API_KEY": "sk-super-secret-gateway-key",
        "OPENAI_API_KEY": "sk-openai-prod",
        "DATABASE_URL": "postgresql://admin:topsecret@db:5432/prod",
        "OPENSEARCH_PASSWORD": "os-secret-password",
        "AWS_SECRET_ACCESS_KEY": "aws-secret",
        "UNLISTED_INTERNAL_VAR": "should-not-pass",
    }
    cleaned = build_sanitized_subprocess_env(
        {"TP_BASE_URL": "http://127.0.0.1:18100"},
        source_env=fake_host_env,
    )
    assert "API_KEY" not in cleaned
    assert "OPENAI_API_KEY" not in cleaned
    assert "DATABASE_URL" not in cleaned
    assert "OPENSEARCH_PASSWORD" not in cleaned
    assert "AWS_SECRET_ACCESS_KEY" not in cleaned
    assert "UNLISTED_INTERNAL_VAR" not in cleaned
    assert cleaned["TP_BASE_URL"] == "http://127.0.0.1:18100"
    assert "PATH" in cleaned


@pytest.mark.asyncio
async def test_runner_scrubs_secrets_in_child_and_enforces_hard_timeout(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setenv("API_KEY", "sk-sensitive-host-token-999")
    monkeypatch.setenv("CUSTOM_DB_PASSWORD", "db-pass-999")

    store = TestPilotStore(db_path=tmp_path / "sec_hub.db")
    pool = AccountPoolService("redis://127.0.0.1:16379/0", namespace="tp_sec_runner")
    await pool.reset_namespace()
    await pool.seed_accounts(clear_leases=True)

    with _live_target(tmp_path / "sec_target.db") as target_url:
        isolation = TestIsolationCoordinator(pool, target_base_url=target_url)
        runner = DeterministicRegressionRunner(
            store=store,
            account_pool=pool,
            isolation=isolation,
        )

        # 1. 验证子进程内读不到宿主机敏感密钥，但正常享有 TP_* 测试夹具
        env_probe_script = """import os

def test_no_secret_leakage(tp_tokens, tp_run_prefix):
    assert os.environ.get("API_KEY") is None
    assert os.environ.get("CUSTOM_DB_PASSWORD") is None
    assert tp_run_prefix.startswith("tp_run_")
    assert tp_tokens["member_a"].startswith("tok_")
"""
        probe_res = await runner.execute_script_raw(script_code=env_probe_script)
        assert probe_res["passed"] is True, probe_res["stdout"] + probe_res["stderr"]

        # 2. 验证恶意挂起 + 派生孙进程在超出 timeout_s 后被强制整树强杀
        hang_script = """import subprocess, sys, time

def test_infinite_hang_with_child():
    subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
    time.sleep(60)
"""
        t0 = time.perf_counter()
        timeout_res = await runner.execute_script_raw(
            script_code=hang_script,
            timeout_s=1.8,
        )
        elapsed = time.perf_counter() - t0
        assert timeout_res["passed"] is False
        assert timeout_res["timed_out"] is True
        assert timeout_res["exit_code"] == 124
        assert "HARD_TIMEOUT_KILLED" in timeout_res["stderr"]
        assert elapsed < 12.0

    await pool.close()
