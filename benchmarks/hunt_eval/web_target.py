"""在本机起网页考题（报销系统、活动看板），给测试和评测用。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
import socket
import threading
import time
from types import ModuleType

import uvicorn

from back.execution.web_window import WebTarget
from benchmarks.hunt_eval import board_app, web_app

# 名字: (考题, 需求文档, 分几轮)。互相遮挡的 bug 不放在同一轮
EXAMS: dict[str, tuple[ModuleType, str, dict[str, list[str]]]] = {
    "expense": (web_app, "web_prd.md", {"A": list(web_app.BUGS)[::2], "B": list(web_app.BUGS)[1::2]}),
    "board": (board_app, "board_prd.md", {"C": list(board_app.BUGS)[::2], "D": list(board_app.BUGS)[1::2]}),
}


@contextmanager
def web_target(exam: ModuleType = web_app) -> Iterator[WebTarget]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(exam.app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    while not server.started:
        time.sleep(0.02)
    url = f"http://127.0.0.1:{port}"
    try:
        yield WebTarget(f"{url}/", url, {u: "" for u in exam.USERS}, {u: (u, exam.PASSWORD) for u in exam.USERS})
    finally:
        server.should_exit = True
        t.join(timeout=5)


def switch(bugs: list[str], exam: ModuleType = web_app) -> None:
    with exam.W.lock:
        exam.W.bugs = set(bugs)
        exam.W.reset()
