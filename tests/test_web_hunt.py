"""网页找 bug 的流程：模型用脚本代替，浏览器和被测网页是真的。"""

from __future__ import annotations

import json
from pathlib import Path
from typing import Any

from back.workflows.web_hunt import PICTURES, WebHunter
from benchmarks.hunt_eval import board_app
from benchmarks.hunt_eval.web_app import PASSWORD, USERS
from benchmarks.hunt_eval.web_target import switch, web_target
from benchmarks.run_on_system import build, report
from tests.web_cases import CASES, click, go, new


def test_finds_replays_and_reports_with_screenshot() -> None:
    steps, checks = CASES["title_as_html"]
    bug = {"title": "标题里的尖括号被当成网页代码", "rule": "标题和说明里不管写了什么字符，都原样显示。", "severity": "major", "steps": steps, "checks": checks}
    wrong = {"title": "其实没问题", "steps": [go("wang", sid="end")], "checks": [{"step": "end", "path": "text", "op": "contains", "value": "报销单"}]}
    seen: list[str] = []

    def ask(task: str, messages: list[Any]) -> tuple[str, int]:
        seen.append(str(messages[-1].content))
        if task == "hunt-judge":
            return json.dumps({"verdicts": [{"id": f"B{i}", "verdict": "bug", "severity": "major", "reason": "违反规则"} for i in range(1, 9)]}), 10
        if task != "hunt-form":
            return json.dumps({"plan": [], "done": True}), 10
        if sum("sum" in s for s in seen) or len(messages) > 2:
            return json.dumps({"bugs": [bug, wrong], "done": True}, ensure_ascii=False), 10
        return json.dumps({"plan": ["原样显示"], "steps": [go("wang"), *new(note=""), click("提交")]}, ensure_ascii=False), 10

    switch(["title_as_html", "no_note_crash"])
    with web_target() as target:
        hunter = WebHunter(target=target, roles=[(u, d["desc"], "") for u, d in USERS.items()], docs="", spec="", max_turns=3, workers=2, ask=ask)
        out = hunter.run()

    titles = [b["title"] for b in out["bugs"]]
    assert "标题里的尖括号被当成网页代码" in titles and "其实没问题" not in titles
    assert any("页面脚本报错" in t for t in titles)  # 模型没报，平台自己记下来的
    assert all(s and s[:2] == b"\xff\xd8" for s in out["shots"])  # 每条都有截图
    talk = "\n".join(seen)
    assert "「其实没问题」没有复现" in talk and "当前页面】" in talk and "POST /api/expenses → 201" in talk
    assert PASSWORD not in talk


def test_explorer_sees_pictures_and_hints_and_gesture_lens_is_optional() -> None:
    seen: list[tuple[str, Any]] = []

    def ask(task: str, messages: list[Any]) -> tuple[str, int]:
        seen.append((task, messages[-1].content))
        if task == "hunt-look" and len(messages) == 2:
            return json.dumps({"steps": [{**go("lin", sid=f"s{i}"), "look": True} for i in range(PICTURES + 2)]}), 10
        return json.dumps({"done": True}), 10

    def hunt(docs: str) -> set[str]:
        seen.clear()
        with web_target(board_app) as target:
            WebHunter(target=target, roles=[(u, d["desc"], "") for u, d in board_app.USERS.items()], docs=docs, spec="", max_turns=2, workers=4, ask=ask).run()
        return {t for t, _ in seen}

    switch(["overdue_invisible"], board_app)
    assert "hunt-gesture" in hunt("卡片可以拖动到另一列")
    reply = next(c for t, c in seen if t == "hunt-look" and isinstance(c, list))
    assert sum(x["type"] == "image_url" for x in reply) == PICTURES
    assert reply[0]["text"].count("画面线索：「已逾期」文字颜色和背景太接近") == 1  # 同一条线索只说一次
    assert "hunt-gesture" not in hunt("只有列表")


def test_command_line_config_builds_both_kinds(tmp_path: Path) -> None:
    (tmp_path / "docs.md").write_text("- 标题必填", encoding="utf-8")
    cfg = {"base_url": "http://x", "web_url": "http://x/", "docs": ["docs.md"], "accounts": [{"role": "a", "description": "甲", "username": "a", "password": "secret1", "token": "t"}]}
    api, web = (build(cfg, tmp_path, kind) for kind in ("api", "web"))
    assert api.roles == [("a", "甲", "t")] and "标题必填" in api.brief and "secret1" not in web.brief
    assert isinstance(web, WebHunter) and web.target.roles() == ["a"]
    assert report({"bugs": []}) == "没有发现问题"
