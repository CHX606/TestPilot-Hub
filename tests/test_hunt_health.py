"""没测成不能说成没问题；中途断了不能把已经找到的丢掉；人定过的结论机器不能改。"""

from __future__ import annotations

import json
from pathlib import Path
import threading
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest
from redis.exceptions import ConnectionError as RedisDown

from back.execution.account_pool import AccountPoolBusyError, AccountPoolService
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.infrastructure.persistence.hunt_store import HuntStore
from back.interfaces.http import hunt_work, hunts as hr
from back.interfaces.http.app import create_hub_app
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows import hunt_model
from back.workflows.hunt_health import Health
from tests.test_hunts_api import SCRIPTS, _finished, _setup, hub  # noqa: F401 - hub 是夹具
from tests.test_phase4_http_api import PW, _login
from tests.test_probe import url  # noqa: F401


class Refused(Exception):
    status_code = 401


def _notes(c: TestClient, h: dict[str, str]) -> list[str]:
    return [f"{n['title']}|{n['body']}" for n in c.get("/api/notifications", headers=h).json()["items"]]


@pytest.mark.parametrize(("error", "reason", "calls"), [(ConnectionError("断网"), "没有响应", 3), (Refused("sk-abc***"), "密钥不对", 1)])
def test_dead_model_is_a_failure_not_a_clean_bill(hub: Any, monkeypatch: pytest.MonkeyPatch, error: Exception, reason: str, calls: int) -> None:  # noqa: F811
    c, target = hub
    monkeypatch.setattr(hunt_model, "RETRY_WAITS", (0, 0, 0))
    _, qa, fake = _setup(c, target, monkeypatch, {"hunt-rules": [error]})
    h = _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    assert h["status"] == "FAILED" and reason in h["error"] and "sk-" not in h["error"]
    assert len(fake.seen) == calls  # 密钥不对就别重试了，重试几分钟也没用
    assert _notes(c, qa)[0].startswith("找 bug 没跑完|连不上大模型")


def test_dead_target_cannot_be_started(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, _ = hub
    _, qa, _ = _setup(c, "http://127.0.0.1:9", monkeypatch, {})
    r = c.post("/api/hunts", headers=qa, json={"depth": "quick"})
    assert r.status_code == 400 and "连不上被测系统" in r.json()["detail"] and c.get("/api/hunts", headers=qa).json()["items"] == []


def test_troubles_are_spelled_out() -> None:
    h = Health()
    for _ in range(6):
        h.note({"as": "buyer"}, {"status": 401})
        h.note({"as": "admin"}, {"status": 200})
        h.note({"as": "anonymous"}, {"status": 401})  # 没登录被拒绝是应该的
    assert h.troubles() == ["buyer 的请求几乎都被当成没登录，令牌可能过期或者填错了，请到“运行环境”检查"] and not h.dead()
    for _ in range(12):
        h.note({"as": "admin"}, {"status": 0})
    h.unfinished.append("money")
    assert len(h.troubles()) == 3 and "没有回应" in h.troubles()[1]
    h.note({}, {"window": object()})  # 网页上的操作没有状态码，不算


def test_found_bugs_survive_a_crash_and_a_restart(hub: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    import httpx

    c, target = hub
    httpx.put(f"{target}/__bugs", json=["capacity_plus_one"])
    _, qa, _ = _setup(c, target, monkeypatch, json.loads(json.dumps(SCRIPTS)))
    monkeypatch.setattr("back.workflows.bug_hunt.review", lambda *_a, **_k: (_ for _ in ()).throw(RuntimeError("评审时断了")))
    h = _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    httpx.put(f"{target}/__bugs", json=[])
    assert h["status"] == "FAILED"
    f = c.get("/api/findings", headers=qa).json()["items"]
    assert [x["title"] for x in f] == ["人数能超过容量"] and f[0]["unsure"] and "没跑完" in f[0]["reason"]
    assert "已经复现的 1 个问题" in _notes(c, qa)[0]
    # 后端重启：上次在跑的也一样捞回来，并且告诉发起的人
    store = HuntStore(TestPilotStore(db_path=tmp_path / "r.db"))
    hid = store.start(tenant_id="default", creator_id="qa_alice", focus="", depth="quick", target_url="http://x", kind="web")
    store.stash(hid, {"title": "点了没反应", "severity": "major"}, kind="web", shot=b"img")
    with TestClient(create_hub_app(db_path=tmp_path / "r.db", target_base_url=target, demo_password=PW)) as again:
        qa2 = _login(again, "qa_alice")
        got = again.get("/api/findings", headers=qa2).json()["items"][0]
        assert got["title"] == "点了没反应" and store.shot(got["finding_id"]) == b"img" and _notes(again, qa2)[0].startswith("找 bug 没跑完|服务重启")


def test_recheck_never_undoes_a_human_decision(hub: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, target = hub
    lead, qa, _ = _setup(c, target, monkeypatch, {})
    store = HuntStore(TestPilotStore(db_path=tmp_path / "hub.db"))
    hid = store.start(tenant_id="default", creator_id="a", focus="", depth="quick", target_url=target, kind="api")
    gap = {"step": "s", "path": "status", "op": "eq", "expected": 409, "actual": "200"}
    fid = store.add(tenant_id="default", hunt_id=hid, bug={"title": "t", "severity": "minor", "steps": [], "checks": [], "failed": [gap], "trace": []})
    store.finish(hid, status="DONE")

    def slow(*_a: Any, **_k: Any) -> dict[str, Any]:
        time.sleep(0.6)
        return {"error": "", "failed": [gap], "trace": []}

    monkeypatch.setattr(hunt_work, "replay", slow)
    t = threading.Thread(target=lambda: c.post("/api/findings/recheck", headers=qa))
    t.start()
    time.sleep(0.2)
    c.post(f"/api/findings/{fid}", headers=lead, json={"status": "IGNORED", "note": "产品定的"})
    c.post(f"/api/findings/{fid}/owner", headers=lead, json={"owner": "qa_lin"})
    t.join()
    f = store.finding(fid)
    assert (f["status"], f["owner"], f["note"]) == ("IGNORED", "qa_lin", "产品定的") and [x["what"] for x in f["log"]] == ["status", "owner", "check"]


def test_a_broken_file_does_not_wipe_the_library() -> None:
    k, tenant = TestKnowledgeService(), "t_replace"
    k.ingest_upload("prd", "# 退款\n\n退款不能超过实付。\n", filename="a.md", tenant_id=tenant, replace_existing=True)
    for bad in ("[1, 2]", "不是 JSON"):
        with pytest.raises(ValueError):
            k.ingest_upload("defects", bad, filename="b.json", tenant_id=tenant, replace_existing=True)
    assert {x["filename"] for x in k.list_chunks(tenant_id=tenant)} == {"a.md"}
    k.ingest_upload("prd", "# 登录\n\n输错五次锁定。\n", filename="c.md", tenant_id=tenant, replace_existing=True)
    assert {x["filename"] for x in k.list_chunks(tenant_id=tenant)} == {"c.md"}


def test_site_opens_without_redis_and_batch_run_reports_skipped(hub: Any, tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, _ = hub
    qa = _login(c, "qa_alice")
    store = TestPilotStore(db_path=tmp_path / "hub.db")
    for title in ("甲", "乙"):
        store.create_suite({"title": title, "requirement_input": "r", "target_type": "api", "status": "APPROVED", "visibility_tier": "team_mainline", "creator_id": "qa_lin", "cases": [], "script_code": ""})

    async def run(self: Any, suite_id: str, **_k: Any) -> dict[str, Any]:
        if store.get_suite(suite_id)["title"] == "甲":
            raise AccountPoolBusyError("都在用")
        return {"passed": True, "run_id": "r"}

    monkeypatch.setattr(DeterministicRegressionRunner, "run_suite", run)
    out = c.post("/api/runs/batch-approved", headers=qa).json()
    assert (out["executed_count"], out["skipped"]) == (1, ["甲"])

    async def down(*_a: Any, **_k: Any) -> None:
        raise RedisDown("refused")

    monkeypatch.setattr(AccountPoolService, "seed_accounts", down)
    r = c.get("/api/dashboard/overview", headers=qa)
    assert r.status_code == 200 and r.json()["account_pool_summary"]["accounts"] == [] and "ai_hunt_tokens" in r.json()["efficiency"]["token_cost_metrics"]


def test_personal_draft_and_freeze_message(hub: Any, tmp_path: Path) -> None:  # noqa: F811
    c, _ = hub
    lead, alice, lin = (_login(c, u) for u in ("qa_lead_zhou", "qa_alice", "qa_lin"))
    base = {"requirement_input": "r", "target_type": "api", "creator_id": "qa_alice", "cases": [], "script_code": "", "smoke_passed": True}
    store = TestPilotStore(db_path=tmp_path / "hub.db")
    draft = store.create_suite({**base, "title": "草稿", "visibility_tier": "personal_draft"})["suite_id"]
    assert c.get(f"/api/suites/{draft}", headers=alice).status_code == 200 and c.get(f"/api/suites/{draft}", headers=lin).status_code == 404
    live = store.create_suite({**base, "title": "在用的", "status": "APPROVED", "visibility_tier": "team_mainline"})
    r = c.post(f"/api/suites/{live['suite_id']}/review", headers=lead, json={"action": "freeze", "expected_version": live["version"]})
    assert r.status_code == 200 and "停用了你的套件" in _notes(c, alice)[0]
