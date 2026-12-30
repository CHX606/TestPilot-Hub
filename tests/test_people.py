"""邀请链接、改自己的密码、新手引导进度、同事名字。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from back.interfaces.http.app import create_hub_app
from tests.test_accounts_and_security import _app
from tests.test_phase4_http_api import PW, _login


def _invite(client: TestClient, lead: dict[str, str], **kw: object) -> dict[str, object]:
    r = client.post("/api/admin/invites", headers=lead, json=kw)
    assert r.status_code == 200, r.text
    return r.json()


def _join(client: TestClient, token: object, name: str) -> object:
    return client.post("/api/invites/register", json={"token": token, "username": name, "display_name": f"新同事{name}", "password": "join-pass-1"})


def test_invite_lets_a_colleague_register(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        lead, alice = _login(client, "qa_lead_zhou"), _login(client, "qa_alice")
        assert client.post("/api/admin/invites", headers=alice, json={}).status_code == 403
        made = _invite(client, lead, role="tester")
        assert "token" not in made["items"][0]  # 列表里拿不到完整链接
        client.cookies.clear()

        assert client.post("/api/invites/look", json={"token": made["token"]}).json()["inviter"] == "周"
        r = _join(client, made["token"], "lina")
        assert r.status_code == 200 and r.json()["user"]["role"] == "tester"
        assert client.get("/api/auth/me").json()["user"]["user_id"] == "lina"  # 直接就是登录状态
        assert _join(client, made["token"], "LINA").status_code == 409
        assert _join(client, made["token"], "a b").status_code == 400
        client.cookies.clear()

        assert client.get("/api/people", headers=alice).json()["lina"] == "新同事lina"
        assert any("新同事lina" in n["title"] for n in client.get("/api/notifications", headers=lead).json()["items"])
        assert client.get("/api/admin/invites", headers=lead).json()["items"][0]["uses"] == 1
        assert client.delete(f"/api/admin/invites/{made['invite_id']}", headers=lead).json()["items"] == []
        assert _join(client, made["token"], "late").status_code == 410


def test_single_use_invite_admits_exactly_one(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        token = _invite(client, _login(client, "qa_lead_zhou"), max_uses=1)["token"]
        with ThreadPoolExecutor(5) as pool:
            codes = list(pool.map(lambda i: _join(client, token, f"racer{i}").status_code, range(5)))
        assert sorted(codes) == [200, 410, 410, 410, 410]


def test_invite_dies_with_its_author(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        lead = _login(client, "qa_lead_zhou")
        client.post("/api/admin/users/qa_chen/role", headers=lead, json={"role": "lead"})
        token = _invite(client, _login(client, "qa_chen"))["token"]
        client.post("/api/admin/users/qa_chen/role", headers=lead, json={"role": "tester"})
        assert client.post("/api/invites/look", json={"token": token}).status_code == 410


def test_change_own_password(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        here, elsewhere = _login(client, "qa_alice"), _login(client, "qa_alice")
        body = {"old_password": "wrong-pass", "new_password": "brand-new-1"}
        assert client.post("/api/me/password", headers=here, json=body).status_code == 400
        assert client.post("/api/me/password", headers=here, json={**body, "old_password": PW}).status_code == 200
        assert client.get("/api/auth/me", headers=here).status_code == 200
        assert client.get("/api/auth/me", headers=elsewhere).status_code == 401
        assert client.post("/api/auth/login", json={"username": "qa_alice", "password": PW}).status_code == 401
        assert client.post("/api/auth/login", json={"username": "qa_alice", "password": "brand-new-1"}).status_code == 200
        # 拿到别人没锁的电脑也不能无限次猜原密码
        client.cookies.clear()
        codes = [client.post("/api/me/password", headers=here, json=body).status_code for _ in range(6)]
        assert codes[-1] == 429


def test_guide_progress_is_kept_on_the_account(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        alice = _login(client, "qa_alice")
        assert client.get("/api/auth/me", headers=alice).json()["user"]["guide"] == {"done": [], "off": False}
        client.put("/api/me/guide", headers=alice, json={"done": ["start"]})
        client.put("/api/me/guide", headers=alice, json={"done": ["bugs"], "off": True})
        assert client.get("/api/auth/me", headers=alice).json()["user"]["guide"] == {"done": ["bugs", "start"], "off": True}


def test_production_starts_without_demo_accounts(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setenv("TESTPILOT_DEMO_TEAM", "0")
    app = create_hub_app(db_path=tmp_path / "prod.db", redis_url="redis://127.0.0.1:16379/0", target_base_url="http://127.0.0.1:9", demo_password=PW)
    assert app.state.auth.list_users() == []
