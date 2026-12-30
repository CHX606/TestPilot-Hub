"""存多个被测系统：各看各的问题、资料、套件，切换不串。"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from fastapi.testclient import TestClient
import pytest

from back.infrastructure.persistence.hub_store import TestPilotStore
from back.infrastructure.persistence.hunt_store import HuntStore
from back.interfaces.http import target_login
from back.interfaces.http.app import create_hub_app
from tests.test_phase4_http_api import PW, _login

BUG = {"title": "金额算错", "severity": "major", "steps": [], "checks": [], "failed": [], "trace": []}


def _body(url: str, name: str = "", token: str = "t") -> dict[str, Any]:
    return {"name": name, "base_url": url, "roles": [{"role": "buyer", "description": "买家", "token": token}]}


@pytest.fixture()
def hub(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setenv("TESTPILOT_DEMO_PASSWORD", PW)
    monkeypatch.setattr(target_login, "_text", lambda *_a: "")
    with TestClient(create_hub_app(db_path=tmp_path / "hub.db", target_base_url="http://127.0.0.1:9", demo_password=PW)) as c:
        yield c, HuntStore(TestPilotStore(db_path=tmp_path / "hub.db"))


def _found(hunts: HuntStore, system: str, title: str) -> str:
    hid = hunts.start(tenant_id=system, creator_id="qa_alice", focus="", depth="quick", target_url="http://x")
    fid = hunts.add(tenant_id=system, hunt_id=hid, bug={**BUG, "title": title})
    hunts.finish(hid, status="DONE", summary={"tokens": 100})
    return fid


def test_each_system_has_its_own_bugs_and_numbers(hub: Any) -> None:
    c, hunts = hub
    lead, qa = _login(c, "qa_lead_zhou"), _login(c, "qa_alice")
    assert [(x["id"], x["name"], x["custom"]) for x in c.get("/api/systems", headers=qa).json()["items"]] == [("default", "内置演示应用", False)]
    assert c.post("/api/systems", headers=qa, json=_body("http://127.0.0.1:9")).status_code == 403  # 只有负责人能加
    shop = c.post("/api/systems", headers=lead, json=_body("http://127.0.0.1:9/shop", "商城")).json()["id"]
    c.post("/api/systems", headers=lead, json=_body("http://127.0.0.1:9/crm"))
    assert [x["name"] for x in c.get("/api/systems", headers=qa).json()["items"]] == ["内置演示应用", "商城", "127.0.0.1:9/crm"]
    mine, demo = _found(hunts, shop, "商城的问题"), _found(hunts, "default", "演示应用的问题")
    at = lambda sid: {**qa, "X-System": sid}  # noqa: E731
    titles = lambda h: [f["title"] for f in c.get("/api/findings", headers=h).json()["items"]]  # noqa: E731
    assert titles(at(shop)) == ["商城的问题"] and titles(qa) == ["演示应用的问题"]
    assert c.get("/api/dashboard/overview", headers=at(shop)).json()["efficiency"]["token_cost_metrics"]["ai_hunt_tokens"] == 100
    report = c.get(f"/api/findings/report?system={shop}", headers=qa).text  # 下载链接带不了请求头
    assert "商城的问题" in report and "演示应用的问题" not in report
    assert c.get(f"/api/systems/of/{mine}", headers=qa).json()["id"] == shop and c.get(f"/api/systems/of/{demo}", headers=qa).json()["id"] == "default"


def test_recheck_goes_to_the_system_the_bug_came_from(hub: Any, monkeypatch: pytest.MonkeyPatch) -> None:
    """看着甲系统时点开乙系统的问题复测：发到乙系统去，不能拿甲的地址和令牌。"""
    from back.interfaces.http import hunt_work

    c, hunts = hub
    lead = _login(c, "qa_lead_zhou")
    shop = c.post("/api/systems", headers=lead, json=_body("http://127.0.0.1:9/shop", token="shop-token")).json()["id"]
    c.put("/api/target/profile", headers=lead, json=_body("http://127.0.0.1:9/other", token="other-token"))
    sent: list[Any] = []
    monkeypatch.setattr(hunt_work, "replay", lambda url, tokens, *_a, **_k: sent.append((url, tokens)) or {"error": "", "failed": [], "trace": []})
    c.post(f"/api/findings/{_found(hunts, shop, 'x')}/recheck", headers=lead)
    assert sent == [("http://127.0.0.1:9/shop", {"buyer": "shop-token"})]


def test_edit_and_remove_only_touch_one_system(hub: Any) -> None:
    c, hunts = hub
    lead = _login(c, "qa_lead_zhou")
    a, b = (c.post("/api/systems", headers=lead, json=_body(f"http://127.0.0.1:9/{n}", n)).json()["id"] for n in ("a", "b"))
    at = {**lead, "X-System": a}
    renamed = c.put("/api/target/profile", headers=at, json=_body("http://127.0.0.1:9/a", "甲", token="")).json()  # 令牌留空就沿用
    assert renamed["name"] == "甲" and renamed["roles"][0]["has_token"] and renamed["id"] == a
    assert c.get("/api/target/profile", headers={**lead, "X-System": b}).json()["name"] == "b"
    hid = hunts.start(tenant_id=a, creator_id="qa_alice", focus="", depth="quick", target_url="http://x")
    assert c.delete("/api/target/profile", headers=at).status_code == 409  # 正在跑，不能删
    hunts.finish(hid, status="DONE")
    assert c.delete("/api/target/profile", headers=at).json()["id"] == "default"
    assert [x["id"] for x in c.get("/api/systems", headers=lead).json()["items"]] == ["default", b]
    assert c.get("/api/findings", headers=at).status_code == 404  # 别的页面还停在被删的系统上


def test_interrupted_hunt_is_rescued_into_its_own_system(tmp_path: Path) -> None:
    hunts = HuntStore(TestPilotStore(db_path=tmp_path / "hub.db"))
    hid = hunts.start(tenant_id="sys_a", creator_id="qa_alice", focus="", depth="quick", target_url="http://x")
    hunts.stash(hid, BUG, kind="api")
    create_hub_app(db_path=tmp_path / "hub.db", demo_password=PW)
    assert [f["title"] for f in hunts.findings("sys_a")] == ["金额算错"] and hunts.findings("default") == []
