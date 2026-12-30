"""找 bug 的接口：开始、保存结果、处理、复测；两个人同时开只有一个能跑。"""

from __future__ import annotations

import json
from pathlib import Path
import time
from typing import Any

from fastapi.testclient import TestClient
import httpx
import pytest

from back.infrastructure.persistence.hub_store import TestPilotStore
from back.infrastructure.persistence.hunt_store import HuntStore
from back.interfaces.http import hunts as hr
from back.interfaces.http.app import create_hub_app
from back.workflows import hunt_model as hr_model
from back.workflows.hunt_words import said
from tests.test_bug_hunt import CAPACITY, DONE, Fake
from tests.test_phase4_http_api import PW, _login
from tests.test_probe import BOOK, url  # noqa: F401
from benchmarks.hunt_eval.booking_app import ROLES


@pytest.fixture()
def hub(tmp_path: Path, url: str, monkeypatch: pytest.MonkeyPatch) -> Any:  # noqa: F811
    monkeypatch.setenv("TESTPILOT_DEMO_PASSWORD", PW)
    monkeypatch.setattr(hr, "is_llm_configured", lambda: True)
    monkeypatch.setattr(hr, "gather_docs", lambda *_a, **_k: ("文档", "接口"))
    with TestClient(create_hub_app(db_path=tmp_path / "hub.db", target_base_url=url, demo_password=PW)) as c:
        yield c, url


def _setup(c: TestClient, target: str, monkeypatch: pytest.MonkeyPatch, scripts: dict[str, list[Any]]) -> tuple[dict[str, str], dict[str, str], Fake]:
    lead, qa = _login(c, "qa_lead_zhou"), _login(c, "qa_alice")
    r = c.put("/api/target/profile", headers=lead, json={"base_url": target, "cleanup_path": "", "roles": [{"role": k, "description": d, "token": t} for k, (d, t) in ROLES.items()]})
    assert r.status_code == 200, r.text
    fake = Fake(scripts)
    monkeypatch.setattr(hr_model.Model, "_call", staticmethod(fake))
    return lead, qa, fake


def _finished(c: TestClient, h: dict[str, str], hid: str) -> dict[str, Any]:
    for _ in range(200):
        got = next(x for x in c.get("/api/hunts", headers=h).json()["items"] if x["hunt_id"] == hid)
        if got["status"] != "RUNNING":
            return got
        time.sleep(0.1)
    raise AssertionError("没跑完")


SCRIPTS = {"hunt-input": [{"plan": ["容量边界"], "steps": [], "bugs": [CAPACITY]}, DONE], "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug", "severity": "critical", "reason": "超容量"}]}]}


def test_find_confirm_fix_and_recheck(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    lead, qa, fake = _setup(c, target, monkeypatch, json.loads(json.dumps(SCRIPTS)))
    hid = c.post("/api/hunts", headers=qa, json={"focus": "容量", "depth": "quick"}).json()["hunt_id"]
    h = _finished(c, qa, hid)
    assert h["status"] == "DONE" and h["summary"]["found"] == 1 and h["summary"]["critical"] == 1 and h["events"]
    assert "这次重点测：容量" in fake.seen[0][1]
    f = c.get("/api/findings", headers=qa).json()["items"][0]
    assert (f["status"], f["severity"]) == ("OPEN", "critical") and f["trace"] and "tok_" not in json.dumps(f)
    url_f = f"/api/findings/{f['finding_id']}"
    assert c.post(url_f, headers=qa, json={"status": "CONFIRMED"}).json()["status"] == "CONFIRMED"
    assert c.post(url_f, headers=qa, json={"status": "IGNORED"}).status_code == 400  # 要写原因
    # 还没修：复测仍在；修好后复测变绿
    assert c.post("/api/findings/recheck", headers=qa).json()["fixed"] == 0
    check = c.get("/api/findings", headers=qa).json()["items"][0]["log"][-1]
    assert (check["what"], check["to"], check["by"]) == ("check", "CONFIRMED", "qa_alice") and check["was"] == check["now"] == "返回了 201"
    httpx.put(f"{target}/__bugs", json=[])
    assert c.post("/api/findings/recheck", headers=qa).json()["fixed"] == 1
    done = c.get("/api/findings", headers=qa).json()["items"][0]
    assert done["status"] == "FIXED" and done["log"][-1]["now"] == "符合预期"
    # 又坏了：再测一次会重新打开
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    assert c.post(f"{url_f}/recheck", headers=qa).json()["status"] == "OPEN"
    httpx.put(f"{target}/__bugs", json=[])
    # 系统没开：说明没测成，状态不能变，原来的证据也不能丢
    c.put("/api/target/profile", headers=lead, json={"base_url": target, "roles": [{"role": "someone", "description": "换了角色", "token": "t"}]})
    kept = c.post(f"{url_f}/recheck", headers=qa).json()
    assert kept["status"] == "OPEN" and kept["log"][-1]["to"] == "ERROR" and kept["log"][-1]["note"] and kept["failed"]
    assert c.get(f"{url_f}/source", headers=qa).status_code == 200 and c.get(f"{url_f}/source").status_code == 401
    assert any(n["kind"] == "hunt_done" for n in c.get("/api/notifications", headers=qa).json()["items"])


def test_known_issues_are_not_reported_again(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    _, qa, _ = _setup(c, target, monkeypatch, json.loads(json.dumps(SCRIPTS)))
    _finished(c, qa, c.post("/api/hunts", headers=qa, json={}).json()["hunt_id"])
    _, qa, fake = _setup(c, target, monkeypatch, {})
    _finished(c, qa, c.post("/api/hunts", headers=qa, json={}).json()["hunt_id"])
    assert "已经知道的问题，不用再报" in fake.seen[0][1] and "人数能超过容量" in fake.seen[0][1]
    httpx.put(f"{target}/__bugs", json=[])


def test_one_at_a_time_and_restart_releases(tmp_path: Path) -> None:
    from back.infrastructure.persistence.hub_store import TestPilotStore

    s = HuntStore(TestPilotStore(db_path=tmp_path / "h.db"))
    args = {"tenant_id": "default", "creator_id": "a", "focus": "", "depth": "quick", "target_url": "http://x"}
    first = s.start(**args)
    assert first and s.start(**args) is None
    assert [h["hunt_id"] for h in s.close_interrupted()] == [first] and s.get(first)["status"] == "FAILED" and s.start(**args)


def test_open_findings_never_drop_off_the_list(tmp_path: Path) -> None:
    """处理完的攒再多，也不能把还没修的挤出列表。"""
    store = HuntStore(TestPilotStore(db_path=tmp_path / "h.db"))
    hid = store.start(tenant_id="t", creator_id="a", focus="", depth="quick", target_url="http://x", kind="api")
    add = lambda title, severity, status: store.add(tenant_id="t", hunt_id=hid, bug={"title": title, "severity": severity}, status=status)
    for i in range(6):
        add(f"轻微没修 {i}", "minor", "OPEN")
        add(f"严重已修 {i}", "critical", "FIXED")
    got = [f["title"] for f in store.findings("t", limit=2)]
    assert sum("没修" in t for t in got) == 6 and sum("已修" in t for t in got) == 2


def test_web_hunt_keeps_screenshot_and_rechecks(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    from benchmarks.hunt_eval.web_app import PASSWORD, USERS
    from benchmarks.hunt_eval.web_target import switch, web_target
    from tests.web_cases import CASES

    c, _ = hub
    lead, qa = _login(c, "qa_lead_zhou"), _login(c, "qa_alice")
    with web_target() as target:
        role = {"role": "wang", "description": "员工", "token": "unused-token"}
        profile = {"base_url": target.base_url, "web_url": target.web_url, "roles": [{**role, "username": "wang"}]}
        assert c.put("/api/target/profile", headers=lead, json=profile).status_code == 400  # 有账号没密码
        c.put("/api/target/profile", headers=lead, json={**profile, "web_url": "", "roles": [role]})
        r = c.post("/api/hunts", headers=qa, json={"kind": "web"})
        assert r.status_code == 400 and "网页地址" in r.json()["detail"]
        profile["roles"] = [{**role, "username": "wang", "password": PASSWORD}, {"role": "sun", "description": USERS["sun"]["desc"], "token": "t"}]
        saved = c.put("/api/target/profile", headers=lead, json=profile).json()
        assert PASSWORD not in json.dumps(saved) and saved["roles"][0]["has_password"]
        # 不重填密码就沿用已经保存的
        c.put("/api/target/profile", headers=lead, json={**profile, "roles": [{**role, "username": "wang"}, profile["roles"][1]]})

        steps, checks = CASES["amount_drops_cents"]
        fake = Fake({"hunt-data": [{"plan": [], "bugs": [{"title": "金额丢了角分", "rule": "固定两位小数", "severity": "major", "steps": steps, "checks": checks}]}, DONE],
                     "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug", "severity": "major", "reason": "丢了角分"}]}]})
        monkeypatch.setattr(hr_model.Model, "_call", staticmethod(fake))
        switch(["amount_drops_cents"])
        h = _finished(c, qa, c.post("/api/hunts", headers=qa, json={"kind": "web", "depth": "quick"}).json()["hunt_id"])
        assert h["status"] == "DONE" and h["kind"] == "web" and h["summary"]["found"] == 1, h
        assert "- wang：" in fake.seen[0][1] and "- sun：" not in fake.seen[0][1]  # 没有网页账号的角色不参与
        f = next(x for x in c.get("/api/findings", headers=qa).json()["items"] if x["kind"] == "web")
        shot = c.get(f"/api/findings/{f['finding_id']}/shot", headers=qa)
        assert shot.headers["content-type"] == "image/jpeg" and shot.content[:2] == b"\xff\xd8"
        switch([])
        assert c.post("/api/findings/recheck", headers=qa).json()["fixed"] == 1


def test_rejected_and_duplicates_are_kept_and_can_be_brought_back(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """评审会判错：没采纳的、判成重复的都要看得见、找得回，步骤不能丢。"""
    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    again, wrong = {**CAPACITY, "title": "又报了一次超容量"}, {**CAPACITY, "title": "被评审误判的真问题"}
    lost = {**CAPACITY, "title": "和误判那条重复"}
    verdicts = [{"id": "B1", "verdict": "bug", "severity": "major", "impact": "同事会订到坐不下的房间"}, {"id": "B2", "verdict": "bug", "duplicate_of": "B1"},
                {"id": "B3", "verdict": "not_bug", "evidence": "步骤有误：看错了"}, {"id": "B4", "verdict": "bug", "duplicate_of": "B3"}]
    lead, qa, _ = _setup(c, target, monkeypatch, {"hunt-input": [{"steps": [], "bugs": [CAPACITY, again, wrong, lost]}, DONE], "hunt-judge": [{"verdicts": verdicts}]})
    h = _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    items = {f["title"]: f for f in c.get("/api/findings", headers=qa).json()["items"]}
    main, no = items["人数能超过容量"], items["被评审误判的真问题"]
    assert main["impact"] == "同事会订到坐不下的房间" and main["module"] == "bookings" and [t["title"] for t in main["twins"]] == ["又报了一次超容量"]
    assert no["status"] == "REJECTED" and no["trace"] and no["steps"] and "看错了" not in main["reason"] and h["summary"]["rejected"] == 1
    assert items["和误判那条重复"]["unsure"] and items["和误判那条重复"]["status"] == "OPEN"
    back = c.post(f"/api/findings/{no['finding_id']}", headers=qa, json={"status": "OPEN", "note": "这是真的"}).json()
    assert back["status"] == "OPEN" and back["log"][-1]["note"] == "这是真的"
    httpx.put(f"{target}/__bugs", json=[])


def test_fixing_the_main_bug_does_not_hide_the_merged_one(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """并进来的只是像，不一定是同一处代码：主问题修好了、它还在，就不能算修好。"""
    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one", "patch_mass_assign"])
    booked = {**BOOK[1], "json": {**BOOK[1]["json"], "attendees": 1}, "save": {"id": "$.booking_id", "v": "$.version"}}
    change = {"id": "fix", "as": BOOK[1]["as"], "method": "PATCH", "path": "/api/bookings/{{id}}", "json": {"title": "x", "expected_version": "{{v}}", "amount": 1}}
    other = {"title": "改预订能改金额", "rule": "只能改标题和人数。", "severity": "major", "steps": [BOOK[0], booked, change], "checks": [{"step": "fix", "path": "$.amount", "op": "ne", "value": 1}]}
    verdicts = [{"id": "B1", "verdict": "bug"}, {"id": "B2", "verdict": "bug", "duplicate_of": "B1"}]
    _, qa, _ = _setup(c, target, monkeypatch, {"hunt-input": [{"steps": [], "bugs": [CAPACITY, other]}, DONE], "hunt-judge": [{"verdicts": verdicts}]})
    _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    f = c.get("/api/findings", headers=qa).json()["items"][0]
    assert [t["title"] for t in f["twins"]] == ["改预订能改金额"]
    httpx.put(f"{target}/__bugs", json=["patch_mass_assign"])  # 只修了主问题
    still = c.post(f"/api/findings/{f['finding_id']}/recheck", headers=qa).json()
    assert still["status"] == "OPEN" and "并进来的「改预订能改金额」没修好" in still["log"][-1]["now"]
    assert still["trace"] == f["trace"] and still["failed"] == f["failed"]  # 主问题的证据不被它盖掉
    httpx.put(f"{target}/__bugs", json=[])
    done = c.post(f"/api/findings/{f['finding_id']}/recheck", headers=qa).json()
    assert done["status"] == "FIXED" and not done["log"][-1]["note"]


def test_assign_history_and_report(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    lead, qa, _ = _setup(c, target, monkeypatch, json.loads(json.dumps(SCRIPTS)))
    _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    f = c.get("/api/findings", headers=qa).json()["items"][0]
    url_f, who = f"/api/findings/{f['finding_id']}", next(iter(set(c.get("/api/people", headers=qa).json()) - {"qa_alice"}))
    assert c.post(f"{url_f}/owner", headers=qa, json={"owner": "nobody"}).status_code == 400
    got = c.post(f"{url_f}/owner", headers=qa, json={"owner": who}).json()
    assert got["owner"] == who and got["log"][-1]["to"] == who
    page = c.get("/api/findings/report", headers=qa)
    assert page.status_code == 200 and "attachment" in page.headers["content-disposition"]
    for text in ("人数能超过容量", "bookings", "测了哪些，没测哪些", "复现步骤", c.get("/api/people", headers=qa).json()[who]):
        assert text in page.text, text
    assert "tok_" not in page.text and c.get("/api/findings/report").status_code == 401
    httpx.put(f"{target}/__bugs", json=[])


@pytest.mark.parametrize("got,text", [
    ({"path": "text", "op": "contains", "expected": "已提交", "actual": "很长" * 100}, "没有出现“已提交”"),
    ({"path": "text", "op": "not_contains", "expected": "密码", "actual": "密码 123"}, "出现了“密码”"),
    ({"path": "count", "op": "eq", "expected": 1, "actual": "0"}, "0 个"),
    ({"path": "clickable", "op": "eq", "expected": True, "actual": "false"}, "点不到，可能被挡住了"),
    ({"path": "covered", "op": "lt", "expected": 5, "actual": "60"}, "60% 被盖住"),
    ({"path": "status", "op": "eq", "expected": 422, "actual": "201"}, "返回了 201"),
    ({"path": "$.total", "op": "ge", "expected": 1, "actual": "0"}, "0"),
])
def test_results_are_said_in_plain_words(got: dict[str, Any], text: str) -> None:
    assert said(got) == text
