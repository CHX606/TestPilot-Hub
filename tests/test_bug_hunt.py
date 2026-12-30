"""探索找 bug：用假的模型走完整流程，验证平台自己的把关（重放、5xx 自动记录、评审、判分）。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from back.interfaces.http.hunts import DOC_LIMIT, cut_docs
from back.workflows.api_spec import compact_spec
from back.workflows.bug_hunt import LENSES, BugHunter
from back.workflows.hunt_judge import Finding, _named, dropped, quoted, review, source_of
from back.workflows.hunt_rules import RuleBook
from benchmarks.hunt_eval.booking_app import ROLES, app
from tests.test_probe import BOOK, url  # noqa: F401 - url 是夹具


CAPACITY = {"title": "人数能超过容量", "rule": "参会人数不能超过房间容量（等于容量可以）。", "severity": "major", "steps": BOOK,
            "checks": [{"step": "b", "path": "status", "op": "eq", "value": 422}]}


class Fake:
    """按任务名给固定回答；记下模型看到了什么。"""

    def __init__(self, scripts: dict[str, list[Any]]) -> None:
        self.scripts, self.seen = scripts, []

    def __call__(self, task: str, messages: list[Any]) -> tuple[str, int]:
        self.seen.append((task, str(messages[-1].content)))
        todo = self.scripts.get(task) or [{"plan": [], "steps": [], "bugs": [], "done": True}]
        out = todo.pop(0) if len(todo) > 1 else todo[0]
        if isinstance(out, Exception):
            raise out
        return (out if isinstance(out, str) else json.dumps(out, ensure_ascii=False)), 100


def _hunt(url: str, scripts: dict[str, list[Any]], bugs: list[str], **kw: Any) -> tuple[dict[str, Any], Fake]:  # noqa: F811
    httpx.put(f"{url}/__bugs", json=bugs)
    fake = Fake(scripts)
    h = BugHunter(base_url=url, roles=[(k, d, t) for k, (d, t) in ROLES.items()], ask=fake, **{"docs": "文档", "spec": "接口", **kw})
    out = h.run()
    httpx.put(f"{url}/__bugs", json=[])
    return out, fake


@pytest.fixture(autouse=True)
def _no_wait(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr("back.workflows.hunt_model.RETRY_WAITS", (0, 0, 0, 0))


DONE = {"plan": [], "steps": [], "bugs": [], "done": True}


def test_a_report_must_reproduce_on_fresh_data(url: str) -> None:  # noqa: F811
    wrong = {**CAPACITY, "title": "想当然的问题", "checks": [{"step": "room", "path": "status", "op": "eq", "value": 201}]}
    broken = {**CAPACITY, "title": "用了别的变量", "steps": [BOOK[1]]}
    scripts = {"hunt-input": [{"plan": ["容量边界"], "steps": [], "bugs": [CAPACITY, wrong, broken]}, DONE],
               "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug", "severity": "critical", "reason": "违反容量规则", "suggestion": "看容量比较"}]}]}
    out, fake = _hunt(url, scripts, ["capacity_plus_one"])
    assert [b["title"] for b in out["bugs"]] == ["人数能超过容量"] and out["bugs"][0]["severity"] == "critical"
    assert out["bugs"][0]["failed"][0]["actual"] == "201" and out["bugs"][0]["reproduced"] == "每次都复现"
    told = next(t for k, t in fake.seen if k == "hunt-input" and "已复现" in t)
    assert "「想当然的问题」没有复现" in told and "「用了别的变量」重放不下去" in told
    # 健康的系统上，同样的报告一条都收不下
    assert _hunt(url, {"hunt-input": [{"plan": [], "steps": [], "bugs": [CAPACITY]}, DONE]}, [])[0]["bugs"] == []


def test_server_errors_are_recorded_without_asking_the_model(url: str) -> None:  # noqa: F811
    steps = [{"id": "x", "as": "admin", "path": "/api/rooms"}, {"id": "z", "as": "staff_rd", "path": "/api/bookings", "query": {"size": 0}}]
    out, _ = _hunt(url, {"hunt-query": [{"plan": [], "steps": steps, "bugs": []}, DONE], "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug"}]}]}, ["size_zero_500"])
    assert len(out["bugs"]) == 1 and "5xx" in out["bugs"][0]["title"] and [s["id"] for s in out["bugs"][0]["steps"]] == ["z"]


@pytest.mark.parametrize("verdict,kept", [
    ({"verdict": "not_bug", "evidence": "步骤有误：房间没建好"}, 0),
    ({"verdict": "not_bug", "evidence": "参会人数可以超过容量。"}, 0),  # 文档里真有这句
    ({"verdict": "not_bug", "evidence": "文档第三章允许这样做。"}, 1),  # 编的原文，不能凭它删
    ({"verdict": "not_bug", "reason": "文档没要求"}, 1),
    ({"verdict": "unsure", "reason": "能不能超过容量？"}, 1),
    (None, 1),
])
def test_judge_filters_but_never_silently_loses(url: str, verdict: Any, kept: int) -> None:  # noqa: F811
    verdicts = [{"id": "B1", **verdict}] if verdict else []
    out, _ = _hunt(url, {"hunt-input": [{"plan": [], "steps": [], "bugs": [CAPACITY]}, DONE], "hunt-judge": [{"verdicts": verdicts}]}, ["capacity_plus_one"], docs="- 参会人数可以超过容量。")
    assert len(out["bugs"]) == kept and len(out["bugs"]) + len(out["dropped"]) == 1
    if kept:
        assert "人工确认" in out["bugs"][0]["reason"] and out["bugs"][0]["unsure"]


def test_judge_cannot_drop_platform_recorded_errors(url: str) -> None:  # noqa: F811
    steps = [{"id": "z", "as": "staff_rd", "path": "/api/bookings", "query": {"size": 0}}]
    out, _ = _hunt(url, {"hunt-query": [{"plan": [], "steps": steps, "bugs": []}, DONE],
                         "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "not_bug", "evidence": "步骤有误：0 不合理"}]}]}, ["size_zero_500"])
    assert len(out["bugs"]) == 1 and not out["bugs"][0]["unsure"]


def test_ai_made_rules_are_not_evidence(url: str) -> None:  # noqa: F811
    """规则清单是 AI 拆的，评审引用它不算文档原文。"""
    made_up = "参会人数可以超过容量两倍"
    out, fake = _hunt(url, {"hunt-rules": [{"rules": [made_up]}], "hunt-input": [{"plan": [], "steps": [], "bugs": [CAPACITY]}, DONE],
                         "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "not_bug", "evidence": made_up}]}]}, ["capacity_plus_one"])
    assert len(out["bugs"]) == 1 and out["bugs"][0]["unsure"]
    assert made_up not in next(t for k, t in fake.seen if k == "hunt-judge")


def test_longer_docs_get_more_rules() -> None:
    asked: list[str] = []

    def ask(_task: str, messages: list[Any]) -> dict[str, Any]:
        asked.append(str(messages[0].content))
        return {"rules": ["一条规则"]}

    for size, limit in ((1_000, 60), (9_000, 90), (80_000, 150)):
        RuleBook.read("字" * size, ask)
        assert f"最多 {limit} 条" in asked[-1]


def test_quoted_ignores_punctuation_but_not_invention() -> None:
    doc = "- 参会人数不能超过房间容量（等于容量可以）。\n- 冲突返回 409 ROOM_OCCUPIED。"
    assert quoted("参会人数不能超过房间容量(等于容量可以)", doc) and quoted("通用；冲突返回409 ROOM_OCCUPIED", doc)
    assert not quoted("参会人数不能少于两人。", doc) and not quoted("容量", doc)


def test_long_docs_are_cut_out_loud() -> None:
    docs, spec, note = cut_docs("规" * (DOC_LIMIT + 1), "短")
    assert len(docs) == DOC_LIMIT and spec == "短" and "需求文档" in note and "接口文档" not in note
    assert cut_docs("短", "短") == ("短", "短", "")


def test_model_hiccups_and_budget_do_not_break_the_run(url: str) -> None:  # noqa: F811
    out, fake = _hunt(url, {"hunt-money": [RuntimeError("524"), "不是 JSON"], "hunt-state": [{"plan": [], "steps": [{"id": "a", "as": "nobody", "path": "/api/me"}, {"path": "http://evil"}], "bugs": []}, DONE]}, [])
    assert out["bugs"] == [] and {k for k, _ in fake.seen} >= {f"hunt-{k}" for k, *_ in LENSES}
    calls = {"n": 0}

    def expensive(_t: str, _m: Any) -> tuple[str, int]:
        calls["n"] += 1
        return json.dumps({"plan": [], "steps": [], "bugs": [], "done": False}), 1000

    h = BugHunter(base_url=url, roles=[("admin", "", "tok_admin")], docs="", spec="", ask=expensive, token_budget=3000, workers=1)
    assert h.run()["tokens"] <= 4000


def test_explorers_hear_about_each_other(url: str) -> None:  # noqa: F811
    """同事报过的不用再报：否则七位探索者会把同一个问题报七遍，挤掉别的。"""
    idle = {"plan": [], "steps": [], "bugs": [], "done": False}
    _, fake = _hunt(url, {"hunt-access": [{"plan": [], "steps": [], "bugs": [CAPACITY]}, DONE], "hunt-state": [idle, idle, DONE],
                          "hunt-judge": [{"verdicts": []}]}, ["capacity_plus_one"], workers=1)
    assert any(k == "hunt-state" and "不用再报：人数能超过容量" in t for k, t in fake.seen)


def test_spec_is_compact_but_keeps_limits() -> None:
    text = compact_spec(app.openapi())
    assert len(text) < 4000 and "POST /api/bookings" in text and "长度≤80" in text and "query:date=" in text


def test_follow_up_gets_rules_that_were_planned_but_never_sent(url: str) -> None:  # noqa: F811
    """只写进计划、没发请求的规则要交给补漏；真的试过两次的不用。"""
    looked = [{"id": f"s{i}", "as": "admin", "path": "/api/rooms", "rule": "R1"} for i in range(2)]
    broken = {"id": "x", "as": "nobody", "path": "/api/rooms", "rule": "R2"}  # 没发出去的不算
    out, fake = _hunt(url, {"hunt-rules": [{"rules": ["能看房间列表", "只有管理员能停用房间"]}],
                            "hunt-access": [{"plan": ["停用房间的权限"], "steps": [*looked, broken], "bugs": []}, DONE]}, [])
    first = next(t for k, t in fake.seen if k == "hunt-follow_up")
    assert "R2 只有管理员能停用房间" in first and "R1 能看房间列表" not in first.split("【还没有真正验证过的规则】")[1]
    assert out["rules_tested"] == ["能看房间列表"] and out["rules_untested"] == ["R2 只有管理员能停用房间"]
    assert sum(k == "hunt-follow_up" and "开始吧" in t for k, t in fake.seen) == 2  # 还有没测的，补第二遍


def test_rules_only_met_with_bad_requests_are_not_tested() -> None:
    """传不了文件，上传的规则却记成“测过”：请求一直是写错了，就没碰到要测的功能。"""
    book = RuleBook(["上传成功返回 200", "别人看不到我的文档", "满了就拒绝", "网页能保存", "网页能删除"])
    for rule, got in [("R1", {"status": 400}), ("R1", {"status": 415}), ("R2", {"status": 403}), ("R2", {"status": 404}), ("R3", {"status": 201}), ("R3", {"status": 422}),
                      ("R4", {"stopped": ""}), ("R4", {"stopped": ""}), ("R5", {"stopped": "找不到按钮"}), ("R5", {"stopped": "找不到按钮"})]:
        book.note({"rule": rule}, got)
    assert book.tested() == ["别人看不到我的文档", "满了就拒绝", "网页能保存"]


def _crash(title: str, query: dict[str, Any], *, auto: bool = False) -> Finding:
    step = {"id": "s", "as": "staff", "method": "GET", "path": "/api/x/{{a}}" if auto else "/api/x/{{ b }}", "query": query}
    return Finding(title=title, rule="通用", severity="minor", steps=[step], checks=[], lens="input", auto=auto, failed=[{"step": "s"}],
                   trace=[{**step, "path": "/api/x/1", "status": 500, "response": "Server Error"}])


def test_same_crash_is_reported_once_and_never_lost() -> None:
    """平台自动记了一次、测试又报了一次：只留测试写的那条；参数不同的不能并。"""
    auto, written, other = _crash("GET /api/x 会让服务端报 5xx", {"year": 99999}, auto=True), _crash("年份太大会报错", {"year": 99999}), _crash("页码太大会报错", {"page": 99999})
    seen: list[str] = []

    def ask(_task: str, messages: list[Any]) -> dict[str, Any]:
        seen.append(str(messages[-1].content))
        return {"verdicts": [{"id": f"B{i}", "verdict": "not_bug", "evidence": "个人偏好：无所谓"} for i in (1, 2)]}

    found = [auto, written, other]
    kept = review(found, "", "", "", ask)
    assert [f.title for f in kept] == ["年份太大会报错"] and not kept[0].unsure  # 服务端报错是平台亲眼看到的，评审说不算也要留
    assert {d["title"]: d["same_as"] for d in dropped(found, kept)} == {"GET /api/x 会让服务端报 5xx": 0, "页码太大会报错": None}
    assert "会让服务端报 5xx" not in seen[0]


def test_same_endpoint_breaking_on_bad_input_is_one_bug() -> None:
    """项目填数组、时间填空，都让同一个接口报 500：只留最严重的那条。规则不同、同时发才报错的不能并。"""
    one, two, coupon, race = (_crash(t, {k: "坏的"}) for t, k in (("项目填数组", "project"), ("时间填空", "begin"), ("满减券用不了", "coupon"), ("同时建会报错", "name")))
    one.rule = two.rule = race.rule = "校验不通过返回 400。"
    two.severity, coupon.rule, race.trace[0]["parallel"] = "major", "满 100 减 20。", 6
    one.code = {"cause": "没有检查类型"}
    found = [one, two, coupon, race, _crash("自动记的", {"project": "坏的"}, auto=True)]
    kept = review(found, "", "", "", lambda *_: {"verdicts": [{"id": f"B{i}", "verdict": "bug"} for i in (1, 2, 3)]})
    assert {f.title for f in kept} == {"时间填空", "满减券用不了", "同时建会报错"}
    assert {d["title"]: kept[d["same_as"]].title for d in dropped(found, kept)} == {"项目填数组": "时间填空", "自动记的": "时间填空"}
    assert two.code == one.code  # 已经查到是哪段代码的，不能跟着并没了


def test_merged_crash_follows_when_its_twin_is_merged_again() -> None:
    auto, written, first = _crash("自动记的", {"year": 1}, auto=True), _crash("年份报错", {"year": 1}), _crash("日期报错", {"day": 1})
    found = [first, auto, written]
    kept = review(found, "", "", "", lambda *_: {"verdicts": [{"id": "B1", "verdict": "bug"}, {"id": "B2", "verdict": "bug", "duplicate_of": "B1"}]})
    assert kept == [first] and [d["same_as"] for d in dropped(found, kept)] == [0, 0]


def test_rule_list_failure_does_not_stop_the_hunt(url: str) -> None:  # noqa: F811
    out, fake = _hunt(url, {"hunt-rules": ["不是 JSON"], "hunt-input": [{"plan": [], "steps": [], "bugs": [CAPACITY]}, DONE],
                            "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug"}]}]}, ["capacity_plus_one"])
    assert len(out["bugs"]) == 1 and out["rules_tested"] == []


def test_reason_names_the_other_bug_instead_of_model_ids() -> None:
    """评审说“与 B2 相同”，B2 只有模型自己看得懂。"""
    one, two = (Finding(title=t, rule="", severity="minor", steps=[], checks=[], lens="") for t in ("甲问题", "乙问题"))
    known = {"B1": one, "B2": two, "K1": two}
    assert _named("与 B2 相同，金额不对", one, known) == "与「乙问题」相同，金额不对"
    assert _named("和K1重复", one, known) == "和「乙问题」重复"
    assert _named("B2 会议室订不了，与 B9 无关", one, known) == "B2 会议室订不了，与 B9 无关"


def test_rule_points_back_to_the_document() -> None:
    chunks = [{"metadata": {"filename": "a.md", "section_title": "退款"}, "content": "第三节。退款总额不能超过实付金额。超过时拒绝。"},
              {"metadata": {"filename": "b.md", "section_title": "登录"}, "content": "密码错误五次锁定账号。"}]
    got = source_of("退款总额，不能超过实付金额；页面要说明原因", chunks)
    assert got and (got["filename"], got["section"], got["hits"]) == ("a.md", "退款", ["退款总额，不能超过实付金额"])
    assert source_of("通用：服务端不该报错", chunks) is None
