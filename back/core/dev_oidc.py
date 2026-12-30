"""本机演示用的模拟“公司登录系统”（OIDC）。只用于开发和测试，不要部署到外网。

    python -m back.core.dev_oidc            # 默认 http://127.0.0.1:18301

登录页不校验密码：填一个账号名就能以这个身份登录，方便在本机走通统一登录流程。
"""

from __future__ import annotations

import base64
import hashlib
import html
import secrets
import time
from typing import Any
from urllib.parse import urlencode

from cryptography.hazmat.primitives.asymmetric import rsa
from fastapi import FastAPI, Form, Header, HTTPException
from fastapi.responses import HTMLResponse, RedirectResponse
import jwt


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def create_dev_idp(
    *,
    issuer: str = "http://127.0.0.1:18301",
    clients: dict[str, dict[str, str]] | None = None,
) -> FastAPI:
    """clients: {client_id: {"secret": ..., "redirect_uri": ...}}"""
    clients = clients or {}
    key = rsa.generate_private_key(public_exponent=65537, key_size=2048)
    kid = secrets.token_hex(4)
    public_jwk = jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key(), as_dict=True)
    public_jwk.update({"kid": kid, "use": "sig", "alg": "RS256"})
    codes: dict[str, dict[str, Any]] = {}
    access: dict[str, dict[str, Any]] = {}

    app = FastAPI(title="Dev OIDC Provider")
    app.state.codes = codes
    app.state.private_key = key
    app.state.kid = kid

    @app.get("/.well-known/openid-configuration")
    def discovery() -> dict[str, Any]:
        return {
            "issuer": issuer,
            "authorization_endpoint": f"{issuer}/authorize",
            "token_endpoint": f"{issuer}/token",
            "userinfo_endpoint": f"{issuer}/userinfo",
            "jwks_uri": f"{issuer}/jwks",
            "response_types_supported": ["code"],
            "id_token_signing_alg_values_supported": ["RS256"],
            "code_challenge_methods_supported": ["S256"],
        }

    @app.get("/jwks")
    def jwks() -> dict[str, Any]:
        return {"keys": [public_jwk]}

    def _check_client(client_id: str, redirect_uri: str) -> None:
        c = clients.get(client_id)
        if not c or c["redirect_uri"] != redirect_uri:
            raise HTTPException(status_code=400, detail="unknown client or redirect_uri")

    @app.get("/authorize", response_class=HTMLResponse)
    def authorize_page(
        client_id: str, redirect_uri: str, state: str, nonce: str = "",
        code_challenge: str = "", code_challenge_method: str = "", response_type: str = "code",
        scope: str = "",
    ) -> str:
        _check_client(client_id, redirect_uri)
        hidden = "".join(
            f'<input type="hidden" name="{k}" value="{html.escape(v)}">'
            for k, v in {
                "client_id": client_id, "redirect_uri": redirect_uri, "state": state,
                "nonce": nonce, "code_challenge": code_challenge,
            }.items()
        )
        return f"""<!doctype html><meta charset="utf-8"><title>模拟公司登录</title>
<style>body{{font:14px system-ui;max-width:360px;margin:12vh auto;padding:0 16px;color:#222}}
label{{display:block;margin:12px 0 4px}}input{{width:100%;padding:8px;box-sizing:border-box}}
button{{margin-top:16px;padding:8px 16px}}p{{color:#777}}</style>
<h2>模拟公司登录</h2><p>本机测试用，不校验密码。</p>
<form method="post" action="/authorize">{hidden}
<label>账号</label><input name="username" required value="dana">
<label>姓名</label><input name="name" value="Dana">
<label>邮箱</label><input name="email" value="dana@example.com">
<button type="submit">登录</button></form>"""

    @app.post("/authorize")
    def authorize_submit(
        client_id: str = Form(), redirect_uri: str = Form(), state: str = Form(),
        nonce: str = Form(default=""), code_challenge: str = Form(default=""),
        username: str = Form(), name: str = Form(default=""), email: str = Form(default=""),
        sub: str = Form(default=""),
    ) -> RedirectResponse:
        _check_client(client_id, redirect_uri)
        code = secrets.token_urlsafe(16)
        codes[code] = {
            "client_id": client_id, "redirect_uri": redirect_uri, "nonce": nonce,
            "challenge": code_challenge, "exp": time.time() + 60,
            "claims": {
                "sub": sub or f"emp-{hashlib.sha256(username.encode()).hexdigest()[:10]}",
                "preferred_username": username, "name": name or username,
                "email": email, "email_verified": True,
            },
        }
        return RedirectResponse(f"{redirect_uri}?{urlencode({'code': code, 'state': state})}", status_code=302)

    @app.post("/token")
    def token(
        grant_type: str = Form(), code: str = Form(), redirect_uri: str = Form(),
        code_verifier: str = Form(default=""), client_id: str = Form(default=""),
        authorization: str = Header(default=""),
    ) -> dict[str, Any]:
        if authorization.lower().startswith("basic "):
            cid, _, secret = base64.b64decode(authorization[6:]).decode().partition(":")
        else:
            cid, secret = client_id, ""
        c = clients.get(cid)
        if grant_type != "authorization_code" or not c or not secrets.compare_digest(c["secret"], secret):
            raise HTTPException(status_code=401, detail="invalid_client")
        item = codes.pop(code, None)
        if not item or item["exp"] < time.time() or item["client_id"] != cid or item["redirect_uri"] != redirect_uri:
            raise HTTPException(status_code=400, detail="invalid_grant")
        if item["challenge"] and _b64url(hashlib.sha256(code_verifier.encode()).digest()) != item["challenge"]:
            raise HTTPException(status_code=400, detail="invalid_grant")
        now = int(time.time())
        claims = {**item["claims"], "iss": issuer, "aud": cid, "iat": now, "exp": now + 300, "nonce": item["nonce"]}
        at = secrets.token_urlsafe(16)
        access[at] = item["claims"]
        return {
            "access_token": at,
            "token_type": "Bearer",
            "expires_in": 300,
            "id_token": jwt.encode(claims, key, algorithm="RS256", headers={"kid": kid}),
        }

    @app.get("/userinfo")
    def userinfo(authorization: str = Header(default="")) -> dict[str, Any]:
        info = access.get(authorization[7:]) if authorization.lower().startswith("bearer ") else None
        if not info:
            raise HTTPException(status_code=401, detail="invalid_token")
        return info

    @app.get("/")
    def index() -> dict[str, str]:
        return {"service": "dev-oidc", "issuer": issuer}

    return app


if __name__ == "__main__":
    import os

    import uvicorn

    from back.core.paths import load_project_env

    load_project_env()
    port = int(os.getenv("DEV_OIDC_PORT", "18301"))
    redirect = os.getenv("TESTPILOT_SSO_REDIRECT_URI", "http://127.0.0.1:5173/api/auth/sso/callback")
    client = os.getenv("TESTPILOT_SSO_CLIENT_ID", "testpilot-dev")
    secret = os.getenv("TESTPILOT_SSO_CLIENT_SECRET", "dev-secret")
    app = create_dev_idp(
        issuer=f"http://127.0.0.1:{port}",
        clients={client: {"secret": secret, "redirect_uri": redirect}},
    )
    uvicorn.run(app, host="127.0.0.1", port=port)
