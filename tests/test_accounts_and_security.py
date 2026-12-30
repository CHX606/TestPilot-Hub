"""登录 Cookie 与防伪造校验、账号管理、站内提醒、安全日志。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient

from back.interfaces.http.app import create_hub_app
from tests.test_phase4_http_api import PW, _login


def _app(tmp_path: Path):
    return create_hub_app(
        db_path=tmp_path / "hub_acc.db",
        redis_url="redis://127.0.0.1:16379/0",
        target_base_url="http://127.0.0.1:9",
        demo_password=PW,
    )


def test_cookie_session_and_csrf(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        r = client.post("/api/auth/login", json={"username": "qa_alice", "password": PW})
        assert r.status_code == 200 and "token" not in r.json()
        cookies = r.headers.get_list("set-cookie")
        assert any(c.startswith("tp_session=") and "HttpOnly" in c for c in cookies)
        csrf = client.cookies.get("tp_csrf")
        assert csrf and client.get("/api/auth/me").json()["user"]["user_id"] == "qa_alice"
        # 修改类请求不带校验值被拒
        assert client.post("/api/notifications/read", json={}).status_code == 403
        assert client.post("/api/notifications/read", json={}, headers={"X-CSRF-Token": csrf}).status_code == 200
        client.post("/api/auth/logout")
        assert client.get("/api/auth/me").status_code == 401


def test_lead_manages_accounts_and_sees_security_log(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        lead = _login(client, "qa_lead_zhou")
        alice = _login(client, "qa_alice")
        assert client.get("/api/admin/users", headers=alice).status_code == 403

        # 开账号、改角色、不能改自己
        r = client.post("/api/admin/users", headers=lead,
                        json={"user_id": "qa_dan", "display_name": "Dan", "role": "tester", "initial_password": "dan-pass-123"})
        assert r.status_code == 200, r.text
        assert client.post("/api/admin/users", headers=lead,
                           json={"user_id": "qa_dan", "role": "tester", "initial_password": "dan-pass-123"}).status_code == 409
        assert client.post("/api/admin/users/qa_lead_zhou/role", headers=lead, json={"role": "tester"}).status_code == 400
        assert client.post("/api/admin/users/qa_lead_zhou/disable", headers=lead).status_code == 400
        r = client.post("/api/admin/users/qa_chen/role", headers=lead, json={"role": "lead"})
        assert {u["user_id"]: u["role"] for u in r.json()["items"]}["qa_chen"] == "lead"

        # 停用：已登录的立即失效、再登录被拒；启用后恢复
        client.post("/api/admin/users/qa_alice/disable", headers=lead)
        assert client.get("/api/auth/me", headers=alice).status_code == 401
        r = client.post("/api/auth/login", json={"username": "qa_alice", "password": PW})
        assert r.status_code == 403 and "停用" in r.json()["detail"]
        client.post("/api/admin/users/qa_alice/enable", headers=lead)
        alice = _login(client, "qa_alice")

        # 重置密码：旧密码失效
        client.post("/api/admin/users/qa_dan/password", headers=lead, json={"new_password": "dan-new-pass-1"})
        assert client.post("/api/auth/login", json={"username": "qa_dan", "password": "dan-pass-123"}).status_code == 401
        client.cookies.clear()

        events = client.get("/api/admin/security-events", headers=lead).json()["items"]
        kinds = [e["kind"] for e in events]
        assert {"admin.user_add", "admin.role_change", "admin.user_disable", "admin.user_enable", "admin.password_reset"} <= set(kinds)
        failed = client.get("/api/admin/security-events?group=login&outcome=failed", headers=lead).json()["items"]
        assert {e["detail"]["reason"] for e in failed} >= {"disabled", "bad_credentials"}


def test_review_notifications(tmp_path: Path) -> None:
    with TestClient(_app(tmp_path)) as client:
        lead = _login(client, "qa_lead_zhou")
        alice = _login(client, "qa_alice")
        client.post("/api/notifications/read", headers=lead, json={})
        gen = client.post(
            "/api/suites/generate",
            headers=alice,
            json={"title": "提醒测试套件", "requirement_input": "验证文档越权 403", "run_smoke_check": False,
                  "use_live_llm": False, "visibility_tier": "pending_review"},
        )
        assert gen.status_code == 200, gen.text
        suite = gen.json()["suite"]
        assert suite["status"] == "PENDING_REVIEW", suite["status"]
        n = client.get("/api/notifications", headers=lead).json()
        assert n["unread"] == 1 and n["items"][0]["kind"] == "suite_review" and n["items"][0]["ref_id"] == suite["suite_id"]
        assert client.get("/api/notifications", headers=alice).json()["unread"] == 0  # 生成人自己不提醒

        r = client.post(
            f"/api/suites/{suite['suite_id']}/review",
            headers=lead,
            json={"action": "approve", "expected_version": suite["version"]},
        )
        assert r.status_code == 200, r.text
        assert client.get("/api/notifications", headers=lead).json()["unread"] == 0  # 有结论后待评审自动已读
        items = client.get("/api/notifications", headers=alice).json()["items"]
        assert items[0]["kind"] == "suite_result" and "通过" in items[0]["title"]


def test_purge_expired_removes_only_old_data(tmp_path: Path) -> None:
    """定期清理：过期登录、超过保留期的安全日志和已读提醒会删掉，新数据和未读提醒不动。"""
    from back.core.auth import HubAuth, HOT_INDEXES

    auth = HubAuth(tmp_path / "purge.db")
    auth.seed_demo_team("Purge-Pass-123")
    old = "2000-01-01T00:00:00+00:00"
    with auth._db() as db:  # noqa: SLF001
        db.execute("INSERT INTO hub_sessions(token_hash, user_id, expires_at, revoked, created_at) VALUES ('h1', 'qa_lin', ?, 0, ?)", (old, old))
        db.execute("INSERT INTO hub_security_events(event_id, created_at, kind, outcome) VALUES ('e_old', ?, 'login', 'ok')", (old,))
        db.execute("INSERT INTO hub_notifications(notification_id, user_id, kind, title, created_at, read_at) VALUES ('n_read', 'qa_lin', 'x', 't', ?, ?)", (old, old))
        db.execute("INSERT INTO hub_notifications(notification_id, user_id, kind, title, created_at) VALUES ('n_unread', 'qa_lin', 'x', 't', ?)", (old,))
        names = {r["name"] for r in db.execute("SELECT name FROM sqlite_master WHERE type = 'index'")}
    assert {n for n, _ in HOT_INDEXES} <= names
    auth.record_event("login", user_id="qa_lin")
    counts = auth.purge_expired()
    assert counts["hub_sessions"] == 1 and counts["hub_security_events"] == 1 and counts["hub_notifications"] == 1
    with auth._db() as db:  # noqa: SLF001
        left = {r["notification_id"] for r in db.execute("SELECT notification_id FROM hub_notifications")}
        kinds = [r["kind"] for r in db.execute("SELECT kind FROM hub_security_events")]
    assert left == {"n_unread"} and "login" in kinds and "maintenance.purge" in kinds
