"""压测专用环境：全新的空库 + 单独一份被测演示应用 + 单独的 Redis 库，和日常开发数据完全隔开。

用法（在仓库根目录）：
    .venv/Scripts/python.exe -m loadtest.server

启动两个服务：被测演示应用（18110）和 TestPilot 后端（18010）。演示团队（周、林、陈、Alice、Bob）的密码随机生成，
只写进 loadtest/.run/team.json（已被 git 忽略），不打印。每次启动都会清空压测库。
"""

from __future__ import annotations

import argparse
import json
import os
from pathlib import Path
import secrets
import shutil
import stat
import subprocess
import sys
import time

RUN_DIR = Path(__file__).resolve().parent / ".run"
ROOT = Path(__file__).resolve().parent.parent


def _wipe() -> None:
    def _force(func, path, _exc):  # noqa: ANN001
        os.chmod(path, stat.S_IWRITE)
        func(path)

    for _ in range(10):  # 上一次的进程可能还没完全放开文件
        try:
            shutil.rmtree(RUN_DIR, onexc=_force)
        except OSError:
            pass
        if not RUN_DIR.exists():
            break
        time.sleep(1)
    RUN_DIR.mkdir(parents=True, exist_ok=True)


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--port", type=int, default=18010)
    ap.add_argument("--target-port", type=int, default=18110)
    ap.add_argument("--redis", default="redis://127.0.0.1:16379/5", help="压测用单独的 Redis 库号")
    args = ap.parse_args()

    _wipe()
    for key in list(os.environ):
        if key.startswith("TESTPILOT_SSO_"):
            del os.environ[key]
    os.environ["TESTPILOT_SSO_ISSUER"] = ""  # .env 不覆盖已有的键
    os.environ["TESTPILOT_COOKIE_SECURE"] = "false"
    for key in ("API_KEY", "BASE_URL", "MODEL"):  # 压测不调用真模型（不花钱），走离线生成 / 分诊
        os.environ[key] = ""

    # 单独一份被测演示应用，库也放在压测目录里
    env = {**os.environ, "TARGET_DB_PATH": str(RUN_DIR / "target.db")}
    target = subprocess.Popen(
        [sys.executable, "-m", "uvicorn", "target_demo_app.app:app", "--host", "127.0.0.1",
         "--port", str(args.target_port), "--log-level", "warning"],
        cwd=ROOT, env=env,
    )
    try:
        import redis

        r = redis.Redis.from_url(args.redis)
        r.flushdb()  # 只清压测用的这个库号
        r.close()

        from back.interfaces.http.app import create_hub_app

        password = secrets.token_urlsafe(18)
        app = create_hub_app(
            db_path=RUN_DIR / "hub.db",
            redis_url=args.redis,
            target_base_url=f"http://127.0.0.1:{args.target_port}",
            demo_password=password,
        )
        (RUN_DIR / "team.json").write_text(
            json.dumps({"base": f"http://127.0.0.1:{args.port}", "password": password}), encoding="utf-8"
        )
        import uvicorn

        print(f"压测环境已就绪：TestPilot http://127.0.0.1:{args.port}，被测应用 http://127.0.0.1:{args.target_port}", flush=True)
        # 空闲连接保持 75 秒（和常见的反向代理一致），避免“刚关的连接被复用”造成的偶发断开
        uvicorn.run(app, host="127.0.0.1", port=args.port, log_level="warning", timeout_keep_alive=75)
    finally:
        target.terminate()


if __name__ == "__main__":
    main()
