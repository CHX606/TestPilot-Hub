"""把检查结果说成人话。页面、报告、缺陷单都用这一份，不会各说各的。"""

from __future__ import annotations

import json
from typing import Any

LONG = 120  # 内容比这长就不整段贴，只说有没有找到
YES_NO = {"visible": ("显示出来了", "没有显示"), "enabled": ("可以用", "是灰的，不能用"), "checked": ("勾上了", "没有勾上"), "clickable": ("点得到", "点不到，可能被挡住了"),
          "clipped": ("被截断，没显示完整", "显示完整"), "loaded": ("显示出来了", "图片没有显示出来")}
UNITS = {"count": "个", "overflow": "像素", "covered": "% 被盖住", "width_pct": "%", "width": "像素", "height": "像素"}


def _plain(v: Any) -> str:
    return v if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def compare(before: list[dict[str, Any]], after: list[dict[str, Any]]) -> tuple[str, str]:
    """复测前后各看到什么。同一条检查这次没再失败，就是符合预期了。"""
    key = lambda f: (f.get("step"), f.get("path"), f.get("op"))  # noqa: E731
    if not before:
        return "", said(after[0]) if after else "符合预期"
    now = next((f for f in after if key(f) == key(before[0])), None)
    return said(before[0]), said(now) if now else "符合预期"


def said(f: dict[str, Any]) -> str:
    """实际看到了什么。"""
    path, op, got, want = str(f.get("path") or ""), str(f.get("op") or ""), str(f.get("actual") or ""), _plain(f.get("expected") or "")
    if path in YES_NO and got in {"true", "false"}:
        return YES_NO[path][got == "false"]
    if op == "not_contains":
        return f"出现了“{want}”"
    if op == "contains" and (len(got) > LONG or not got):
        return f"没有出现“{want}”"
    if path in {"status", "statuses"}:
        return f"返回了 {got}" if got and got != "0" else "没有响应"
    if op == "exists":
        return "没有这一项"
    if not got:
        return "是空的"
    return f"{got}{'' if path in {'covered', 'width_pct'} else ' '}{UNITS[path]}" if path in UNITS else got
