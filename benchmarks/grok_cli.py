"""用本机的 grok 命令行当模型，只给评测用：GPT 额度不够时换个模型接着考。

grok -p 是官方给脚本用的无界面模式，用的是订阅的每周额度。它本来是能动手的编程助手，
这里只要它回答，所以能动手的工具全关、放在空文件夹里、只许一轮。先自己运行一次 grok login。
"""

from __future__ import annotations

import json
import os
from pathlib import Path
import subprocess
import tempfile
from typing import Any

from langchain_core.messages import AIMessage, SystemMessage

# 直接用程序本体：PATH 里的 grok 可能是会另开终端窗口的启动脚本，会一直卡住
EXE = Path.home() / ".grok" / "bin" / "grok.exe"
# 只留一个无害的待办工具：全留着的话，每次光工具说明就要一万多 token
FLAGS = ["-m", "grok-4.7", "--reasoning-effort", "medium", "--output-format", "json", "--max-turns", "1", "--permission-mode", "dontAsk",
         "--tools", "todo_write", "--no-subagents", "--disable-web-search", "--no-plan", "--no-auto-update"]
# 不读本机的个人规则、插件和记忆：既省 token，也免得影响考试结果
ENV = {f"GROK_{who}_{what}_ENABLED": "0" for who in ("CLAUDE", "CURSOR") for what in ("SKILLS", "RULES", "AGENTS", "MCPS", "HOOKS")} | {"GROK_MEMORY": "0"}
TIMEOUT = 400


class NotSignedIn(RuntimeError):
    status_code = 401  # 和密钥不对一样处理：再试多少次都没用


def _flat(messages: list[Any]) -> tuple[str, str]:
    """命令行一次只收一段话：把来回的对话按顺序拼起来。"""
    system = "\n\n".join(str(m.content) for m in messages if isinstance(m, SystemMessage))
    turns = []
    for m in messages:
        if isinstance(m, SystemMessage):
            continue
        if not isinstance(m.content, str):
            raise ValueError("grok 命令行这条路不能传截图，测不了网页")
        turns.append(f"{'【你上一次的回答】' if isinstance(m, AIMessage) else '【平台】'}\n{m.content}")
    return system, "\n\n".join(turns)


def grok_ask(_task: str, messages: list[Any]) -> tuple[str, int]:
    if not EXE.is_file():
        raise NotSignedIn("没装 grok 命令行")
    system, prompt = _flat(messages)
    with tempfile.TemporaryDirectory() as tmp:
        ask, empty = Path(tmp, "ask.txt"), Path(tmp, "empty")
        ask.write_text(prompt, encoding="utf-8")
        empty.mkdir()
        r = subprocess.run([str(EXE), "--prompt-file", str(ask), "--cwd", str(empty), "--system-prompt-override", system, *FLAGS], capture_output=True,
                           encoding="utf-8", errors="replace", timeout=TIMEOUT, stdin=subprocess.DEVNULL, check=False, env={**os.environ, **ENV})
    if "Not signed in" in r.stderr:
        raise NotSignedIn("grok 命令行还没登录，先运行 grok login")
    out = json.loads(r.stdout or "{}")
    if not out.get("text"):
        raise RuntimeError(f"grok 没有回答（退出码 {r.returncode}）：{r.stderr.strip()[-300:]}")
    return str(out["text"]), int((out.get("usage") or {}).get("total_tokens") or 0)
