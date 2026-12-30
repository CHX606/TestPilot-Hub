"""公司统一登录（OIDC）：用本机模拟的登录服务走完整流程。"""

from __future__ import annotations

from pathlib import Path
from urllib.parse import parse_qs, unquote, urlparse

from fastapi.testclient import TestClient

from back.core.dev_oidc import create_dev_idp
from back.core.sso import SSOConfig
from back.interfaces.http.app import create_hub_app
from tests.test_phase4_http_api import PW, _login

ISSUER = "http://idp.test"
CALLBACK = "http://testserver/api/auth/sso/callback"


def _app(tmp_path: Path, **cfg) -> tuple[TestClient, TestClient]:
    idp = TestClient(create_dev_idp(issuer=ISSUER, clients={"tp": {"secret": "s3cret", "redirect_uri": CALLBACK}}))
    app = create_hub_app(
        db_path=tmp_path / "hub_sso.db",
        redis_url="redis://127.0.0.1:16379/0",
        target_base_url="http://127.0.0.1:9",
        demo_password=PW,
        sso_config=SSOConfig(issuer=ISSUER, client_id="tp", client_secret="s3cret", redirect_uri=CALLBACK,
                             name="飞书账号", **cfg),
        sso_http=idp,
    )
    return TestClient(app), idp


def _sso(client: TestClient, idp: TestClient, username: str, *, sub: str, next_path: str = "/"):
    r = client.get("/api/auth/sso/start", params={"next": next_path}, follow_redirects=False)
    assert r.status_code == 302, r.text
    q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
    assert q["code_challenge_method"] == "S256"
    r = idp.post(
        "/authorize",
        data={"client_id": q["client_id"], "redirect_uri": q["redirect_uri"], "state": q["state"], "nonce": q["nonce"],
              "code_challenge": q["code_challenge"], "username": username, "name": username.title(),
              "email": f"{username}@corp.example", "sub": sub},
        follow_redirects=False,
    )
    cb = urlparse(r.headers["location"])
    r = client.get(f"{cb.path}?{cb.query}", follow_redirects=False)
    assert r.status_code == 302
    return r


def test_sso_login_creates_tester_with_cookie(tmp_path: Path) -> None:
    client, idp = _app(tmp_path)
    with client:
        assert client.get("/api/auth/methods").json() == {"password": True, "sso": {"name": "飞书账号"}}
        r = _sso(client, idp, "qa_erin", sub="emp-1", next_path="/runs")
        assert r.headers["location"] == "/runs"
        assert any(c.startswith("tp_session=") and "HttpOnly" in c for c in r.headers.get_list("set-cookie"))
        me = client.get("/api/auth/me").json()["user"]
        assert me["user_id"] == "qa_erin" and me["role"] == "tester"
        # 公司账号没有本地密码，不能用密码登录
        assert client.post("/api/auth/login", json={"username": "qa_erin", "password": "whatever-123"}).status_code == 401
        # 同一身份再登录还是同一个账号
        client.cookies.clear()
        _sso(client, idp, "renamed", sub="emp-1")
        assert client.get("/api/auth/me").json()["user"]["user_id"] == "qa_erin"


def test_sso_never_takes_over_password_accounts_and_respects_disable(tmp_path: Path) -> None:
    client, idp = _app(tmp_path, auto_create=False)
    with client:
        r = _sso(client, idp, "qa_alice", sub="emp-x")  # qa_alice 是有密码的本地账号
        assert "#sso_error=" in r.headers["location"] and "占用" in unquote(r.headers["location"])
        r = _sso(client, idp, "qa_frank", sub="emp-f")  # 没开通
        assert "开通" in unquote(r.headers["location"])

        lead = _login(client, "qa_lead_zhou")
        # 开了统一登录后，测试负责人可以不设密码直接开通公司账号
        r = client.post("/api/admin/users", headers=lead, json={"user_id": "qa_frank", "display_name": "Frank", "role": "tester"})
        assert r.status_code == 200, r.text
        assert {u["user_id"]: u["auth_source"] for u in r.json()["items"]}["qa_frank"] == "sso"
        assert client.post("/api/admin/users/qa_frank/password", headers=lead, json={"new_password": "x" * 10}).status_code == 400
        _sso(client, idp, "qa_frank", sub="emp-f")
        assert client.get("/api/auth/me").json()["user"]["user_id"] == "qa_frank"

        # 停用后公司账号也进不来
        client.post("/api/admin/users/qa_frank/disable", headers=lead)
        client.cookies.clear()
        r = _sso(client, idp, "qa_frank", sub="emp-f")
        assert "停用" in unquote(r.headers["location"])
        kinds = {(e["kind"], e["outcome"]) for e in client.get("/api/admin/security-events?group=login", headers=lead).json()["items"]}
        assert ("sso_login", "ok") in kinds and ("sso_login", "failed") in kinds


def test_password_login_can_be_turned_off_and_state_is_bound(tmp_path: Path) -> None:
    client, idp = _app(tmp_path, password_login=False)
    with client:
        assert client.post("/api/auth/login", json={"username": "qa_alice", "password": PW}).status_code == 403
        # 回调换了浏览器（没有 state Cookie）：拒绝
        r = client.get("/api/auth/sso/start", follow_redirects=False)
        q = {k: v[0] for k, v in parse_qs(urlparse(r.headers["location"]).query).items()}
        r = idp.post("/authorize", data={"client_id": "tp", "redirect_uri": CALLBACK, "state": q["state"],
                                         "nonce": q["nonce"], "code_challenge": q["code_challenge"], "username": "mallory"},
                     follow_redirects=False)
        cb = urlparse(r.headers["location"])
        other = TestClient(client.app)
        assert "#sso_error=" in other.get(f"{cb.path}?{cb.query}", follow_redirects=False).headers["location"]
