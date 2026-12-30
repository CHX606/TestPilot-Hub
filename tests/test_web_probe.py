"""网页操作引擎：用带界面的考题验证每个 bug 都能重放出来，健康版本不误报；登录、出错和保密。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from back.execution.web_probe import replay_web
from back.execution.web_window import WebTarget, browser
from benchmarks.hunt_eval.web_app import BUGS, PASSWORD
from benchmarks.hunt_eval.web_target import switch, web_target
from tests.web_cases import CASES, MADE, btn, click, go, see


@pytest.fixture(scope="module")
def web() -> Iterator[WebTarget]:
    with web_target() as t, browser():
        yield t


def test_every_planted_bug_has_an_answer() -> None:
    assert set(CASES) == set(BUGS)


@pytest.mark.parametrize("bug", sorted(CASES))
def test_answer_separates_healthy_from_buggy(web: WebTarget, bug: str) -> None:
    steps, checks = CASES[bug]
    for bugs in ([], [bug]):
        switch(bugs)
        got = replay_web(web, steps, checks, shot=True)
        assert got["error"] == "", got["error"]
        assert bool(got["failed"]) == bool(bugs), got["failed"] or got["trace"][-1]
        assert (got["shot"] is not None) == bool(bugs)


def test_trace_reads_like_instructions_and_hides_password(web: WebTarget) -> None:
    switch([])
    got = replay_web(web, [*MADE, click("撤回")], [see("已撤回")])
    assert not got["error"] and not got["failed"]
    lines = [f"{t['as']} {t['method']} {t['path']}" for t in got["trace"]]
    assert lines[0] == "wang 打开 #/" and lines[-1] == "wang 点击 「撤回」" and lines[2].startswith("wang 填写 「标题」 = tp")
    assert "弹窗：确定撤回这张报销单吗？" in got["trace"][-1]["response"]
    assert "出现：已撤回、操作成功" in got["trace"][-1]["response"] and "消失：待审批、撤回" in got["trace"][-1]["response"]
    assert got["trace"][2]["response"] == ""  # 自己填的内容不用再说一遍
    assert PASSWORD not in str(got)


@pytest.mark.parametrize(("steps", "checks", "message"), [
    ([go("wang"), click("不存在的按钮")], [], "做不下去"),
    ([go("sun"), {"id": "x", "do": "click", "target": {"role": "link"}}], [], "匹配到"),
    ([go("boss")], [], "不能登录网页"),
    ([go("wang"), {"id": "x", "do": "goto", "path": "https://example.com"}], [], "只能打开被测网页"),
    ([go("wang")], [see("x", step="nope")], "nope 不存在"),
])
def test_broken_steps_are_reported_not_counted_as_bugs(web: WebTarget, steps: list, checks: list, message: str) -> None:
    switch([])
    got = replay_web(web, steps, checks)
    assert message in got["error"] and not got["failed"]


def test_form_step_saved_numbers_and_refusal_reason(web: WebTarget) -> None:
    switch([])
    fields = {"标题": "{{run}} 表单", "金额（元）": "50000", "消费日期": "{{date:-1d}}", "说明": "a"}
    one = [{"id": "p", "do": "goto", "path": "#/new"}, {"id": "s", "do": "form", "fields": fields, "submit": "提交"}]
    got = replay_web(web, [go("wang"), *one, *one], [])
    last = got["trace"][-1]
    assert not got["error"] and last["path"].endswith("点「提交」") and "超过每月 100,000 元的额度" in last["response"]
    pick = {"id": "end", "do": "select", "target": {"label": "状态"}, "value": "已通过"}
    option = lambda name: {"role": "option", "name": name}  # noqa: E731
    got = replay_web(web, [go("wang"), pick], [see(True, path="checked", op="eq", target=option("已通过")), see(False, path="checked", op="eq", target=option("待审批"))])
    assert not got["error"] and not got["failed"]
    count = {"id": "n", "as": "chen", "do": "goto", "path": "#/", "save": {"n": {"path": "text", "match": r"(?<=待我审批)\s*\d+"}}}
    got = replay_web(web, [count, {"id": "end", "do": "reload"}], [see("{{n}}", path="number", op="eq", target={"css": "#todo"}), see("{{n + 1}}", path="number", op="gt")])
    assert not got["error"] and [f["op"] for f in got["failed"]] == ["gt"]


def test_token_in_address_follows_every_page() -> None:
    t = WebTarget("http://x/app?token={token}", "http://x", {"a": "secret-token", "b": ""}, {})
    assert t.roles() == ["a"]
    assert t.address("a", "/app") == "http://x/app?token=secret-token" and t.address("a", "#/list") == "http://x/app?token=secret-token#/list"
    assert t.address("a", "/other?p=2") == "http://x/other?p=2" and t.address("anonymous", "/app") == "http://x/app?token="
    assert t.hide(t.home("a")) == "http://x/app?token=***"


def test_wrong_password_says_so(web: WebTarget) -> None:
    switch([])
    bad = WebTarget(web.web_url, web.base_url, {"zhao": ""}, {"zhao": ("zhao", "wrong-password")})
    # 换个地址写法，避开已经登录过的缓存
    bad.web_url = web.web_url.replace("127.0.0.1", "localhost")
    got = replay_web(bad, [go("zhao")], [])
    assert "登录网页没有成功" in got["error"] and "账号或密码不对" in got["error"]


def test_anonymous_sees_only_login(web: WebTarget) -> None:
    switch([])
    got = replay_web(web, [go("anonymous", "#/e/BX1001", "end")], [see("登录"), see(False, path="visible", op="eq", target=btn("退出"))])
    assert not got["error"] and not got["failed"]
