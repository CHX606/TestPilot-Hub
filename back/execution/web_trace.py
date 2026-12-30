"""把网页操作的过程写成人能看懂的复现步骤。"""

from __future__ import annotations

import difflib
import re
from typing import Any

from back.execution.probe import _short, fill

CHANGE_CHARS = 900
WRITES = {"POST", "PUT", "PATCH", "DELETE"}
VERBS = {"goto": "打开", "click": "点击", "double_click": "连点两下", "fill": "填写", "select": "选择", "check": "勾选", "uncheck": "取消勾选", "press": "按键",
         "reload": "刷新页面", "back": "点浏览器后退", "viewport": "窗口改为", "wait": "等待", "form": "填表", "api": "接口", "upload": "上传", "drag": "拖动"}
ROLE_NAMES = {"alert": "错误提示", "status": "提示", "row": "行", "dialog": "弹层", "table": "表格", "heading": "标题", "link": "链接", "button": "按钮", "textbox": "输入框"}
SEEN = re.compile(r'^[+-] - (?:[\w/]+)(?: "(?P<name>(?:[^"\\]|\\.)*)")?[^:]*(?::\s*"?(?P<text>.*?)"?)?$')


def describe(step: dict[str, Any], names: dict[str, Any]) -> str:
    """这一步的人话说明，给复现步骤用。"""
    do = str(step.get("do"))
    if do == "goto":
        return str(fill(step.get("path") or "/", names))
    if do == "viewport":
        return f"{step.get('width')}×{step.get('height')}"
    if do == "press":
        return str(step.get("key") or "")
    if do == "form":
        return "，".join(f"{k} = {_short(v, 60)}" for k, v in fill(step.get("fields") or {}, names).items()) + (f"，点「{step['submit']}」" if step.get("submit") else "")

    def name(t: dict[str, Any]) -> str:
        t = fill(t, names)
        text = t.get("name") or t.get("label") or t.get("text") or t.get("placeholder") or t.get("css") or ROLE_NAMES.get(str(t.get("role")), t.get("role")) or ""
        inside = f"（{name(t['in'])} 里）" if t.get("in") else ""
        return f"「{text}」{inside}"

    out = name(step["target"]) if step.get("target") else ""
    if do == "upload":
        out += " ← " + "、".join(f"{f.get('name')}（{f.get('kb', 1)} KB）" for f in fill(step.get("files") or [], names))
    if do == "drag":
        out += f" 到 {name(step.get('to') or {})}"
    if do in {"fill", "select"}:
        out += f" = {_short(fill(step.get('value'), names), 120)}"
    return out + ("，弹窗点取消" if step.get("dialog") == "dismiss" else "")


def changes(before: str, after: str) -> str:
    """只说这一步之后多了什么、少了什么：整页内容每步都给太长。"""
    lines = [d[0] + " " + d[2:].strip() for d in difflib.ndiff(before.splitlines(), after.splitlines()) if d[0] in "+-" and d[2:].strip()]
    text = "\n".join(lines)
    return text if len(text) <= CHANGE_CHARS else text[:CHANGE_CHARS] + "\n…"


def readable(change: str) -> str:
    """给人看的变化：出现了哪些字、哪些字不见了。整行已经包含的单元格不重复说。"""
    out = []
    for sign, label in (("+", "出现"), ("-", "消失")):
        words: list[str] = []
        for line in change.splitlines():
            m = SEEN.match(line) if line.startswith(sign) and "- /" not in line else None
            word = " ".join(x for x in (m["name"], m["text"]) if x) if m else ""
            if word and not any(word in w for w in words):
                words.append(word)
        if words:
            text = "、".join(words)
            out.append(f"{label}：{text if len(text) <= 220 else text[:220] + '…'}")
    return "\n".join(out)


def side_effects(out: dict[str, Any]) -> list[str]:
    """弹窗、报错、新标签页、下载：不在页面内容里，要单独说。"""
    return [*(f"弹窗：{d}" for d in out["dialogs"]), *(f"脚本报错：{e}" for e in out["errors"]), *(f"打开了新标签页：{u}" for u in out["opened"]),
            *(f"下载了文件：{_short(d, 300)}" for d in out["downloads"])]


def trace_item(step: dict[str, Any], out: dict[str, Any], names: dict[str, Any]) -> dict[str, Any]:
    if out.get("api"):
        return {"id": step.get("id"), **out["request"], "status": out.get("statuses", out["status"]), "response": _short(out["json"] if out["json"] is not None else out["text"], 700)}
    seen = [*side_effects(out),
            *(f"{s['method']} {s['path']} → {s['status']}{' ' + s['said'] if s.get('said') else ''}" for s in out["sent"] if s["method"] in WRITES or s["status"] >= 400),
            "" if step.get("do") in {"fill", "select", "viewport"} else readable(out["changes"])]
    return {"id": step.get("id"), "at": out["at"], "web": True, "as": out["as"], "method": VERBS.get(str(step.get("do")), str(step.get("do"))), "path": describe(step, names),
            "query": None, "json": None, "parallel": 1, "status": 0, "response": _short("\n".join(x for x in seen if x), 700)}
