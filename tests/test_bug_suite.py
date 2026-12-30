"""把 bug 加入回归：自动建“Bug 复查”套件，每次回归重放，复发了回到待确认。"""

from __future__ import annotations

import json
from typing import Any

import httpx
import pytest

from tests.test_hunts_api import SCRIPTS, _finished, _setup, hub  # noqa: F401
from tests.test_probe import url  # noqa: F401


def _confirmed(c: Any, target: str, monkeypatch: pytest.MonkeyPatch) -> tuple[dict[str, str], dict[str, str], str]:
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    lead, qa, _ = _setup(c, target, monkeypatch, json.loads(json.dumps(SCRIPTS)))
    _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    return lead, qa, c.get("/api/findings", headers=qa).json()["items"][0]["finding_id"]


def test_fixed_bug_is_watched_and_reopened_when_it_comes_back(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, target = hub
    lead, qa, fid = _confirmed(c, target, monkeypatch)
    at = f"/api/findings/{fid}"
    assert c.post(f"{at}/regression", headers=qa, json={"on": True}).status_code == 400  # 还没人确认
    c.post(at, headers=qa, json={"status": "CONFIRMED"})
    added = c.post(f"{at}/regression", headers=qa, json={"on": True}).json()
    assert added["in_regression"] and added["suite_on"] and added["log"][-1]["what"] == "regression"
    suite = next(s for s in c.get("/api/suites", headers=qa).json()["suites"] if s["target_type"] == "bugs")
    case = c.get(f"/api/suites/{suite['suite_id']}", headers=qa).json()["cases"]
    assert suite["title"] == "Bug 复查" and suite["status"] == "APPROVED" and [x["case_id"] for x in case] == [fid]
    assert case[0]["steps"] and case[0]["expected_result"] and "<" not in json.dumps(case)
    run = lambda: c.post(f"/api/runs/{suite['suite_id']}", headers=qa).json()  # noqa: E731

    first = run()
    assert not first["passed"] and first["triage_status"] == "REAL_BUG" and first["stdout"].startswith(f"没修好 {fid} ")
    httpx.put(f"{target}/__bugs", json=[])
    good = run()
    assert good["passed"] and good["triage_status"] == "PASSED" and good["llm_tokens_used"] == 0 and good["stdout"].startswith(f"通过 {fid} ")
    assert c.get("/api/findings", headers=qa).json()["items"][0]["status"] == "FIXED"

    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    batch = c.post("/api/runs/batch-approved", headers=qa).json()
    again = next(r for r in batch["runs"] if r["suite_id"] == suite["suite_id"])
    assert batch["failed_count"] >= 1 and again["stdout"].startswith(f"复发 {fid} ") and "返回了 201" in again["stdout"]
    assert c.get("/api/findings", headers=qa).json()["items"][0]["status"] == "OPEN"  # 回到看板
    assert c.post(f"/api/runs/{again['run_id']}/triage", headers=qa, json={}).status_code == 400  # 不用再花钱分析
    httpx.put(f"{target}/__bugs", json=[])


def test_taking_out_ignoring_and_pausing(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, target = hub
    lead, qa, fid = _confirmed(c, target, monkeypatch)
    at = f"/api/findings/{fid}"
    c.post(at, headers=qa, json={"status": "CONFIRMED"})
    c.post(f"{at}/regression", headers=qa, json={"on": True})
    cases = lambda: c.get("/api/suites/bugs_default", headers=qa).json()["cases"]  # noqa: E731
    c.post(at, headers=qa, json={"status": "IGNORED", "note": "故意的"})
    assert cases() == [] and c.post("/api/runs/bugs_default", headers=qa).status_code == 400
    assert all(r["suite_id"] != "bugs_default" for r in c.post("/api/runs/batch-approved", headers=qa).json()["runs"])
    c.post(at, headers=qa, json={"status": "CONFIRMED"})  # 又算问题了，自动回来
    assert len(cases()) == 1
    # 步骤跑不下去：不能算通过，也不能说复发
    c.put("/api/target/profile", headers=lead, json={"base_url": target, "roles": [{"role": "someone", "description": "换了角色", "token": "t"}]})
    stuck = c.post("/api/runs/bugs_default", headers=qa).json()
    assert not stuck["passed"] and stuck["triage_status"] == "BLOCKED" and stuck["stdout"].startswith("没测成 ")
    # 负责人停用后，测试人员加 bug 不会把它重新打开
    version = c.get("/api/suites/bugs_default", headers=lead).json()["version"]
    assert c.post("/api/suites/bugs_default/review", headers=lead, json={"action": "freeze", "expected_version": version, "reviewer_id": "qa_lead_zhou"}).status_code == 200
    c.post(f"{at}/regression", headers=qa, json={"on": False})
    assert cases() == []
    assert c.post(f"{at}/regression", headers=qa, json={"on": True}).json()["suite_on"] is False
    httpx.put(f"{target}/__bugs", json=[])


def test_web_bug_is_replayed_in_a_browser(hub: Any) -> None:  # noqa: F811
    from back.infrastructure.persistence.hub_store import TestPilotStore
    from back.infrastructure.persistence.hunt_store import HuntStore
    from benchmarks.hunt_eval.web_app import PASSWORD
    from benchmarks.hunt_eval.web_target import switch, web_target
    from tests.test_phase4_http_api import _login
    from tests.web_cases import CASES

    c, _ = hub
    lead, hunts = _login(c, "qa_lead_zhou"), HuntStore(TestPilotStore(db_path=c.app.state.store.db_path))
    steps, checks = CASES["amount_drops_cents"]
    with web_target() as target:
        c.put("/api/target/profile", headers=lead, json={"base_url": target.base_url, "web_url": target.web_url, "roles": [{"role": "wang", "description": "员工", "token": "t", "username": "wang", "password": PASSWORD}]})
        fid = hunts.add(tenant_id="default", hunt_id="h", kind="web", status="CONFIRMED", bug={"title": "金额丢了角分", "severity": "major", "steps": steps, "checks": checks, "failed": [], "trace": []})
        c.post(f"/api/findings/{fid}/regression", headers=lead, json={"on": True})
        run = lambda: c.post("/api/runs/bugs_default", headers=lead).json()["stdout"]  # noqa: E731
        switch([])
        assert run().startswith("通过 ")
        switch(["amount_drops_cents"])
        assert run().startswith("复发 ") and hunts.shot(fid)
        switch([])
