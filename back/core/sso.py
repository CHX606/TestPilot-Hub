"""公司统一登录（OIDC 授权码 + PKCE），与 BitAgent 同一套做法。

流程：
1. 浏览器访问 /api/v1/auth/sso/start → 生成 state / nonce / PKCE，跳到公司登录页；
   state 同时写进一个仅本站可读的 Cookie，防止别人把自己的登录结果塞给你（登录 CSRF）。
2. 公司登录系统回调 /api/v1/auth/sso/callback → 用授权码换令牌，校验 id_token 的
   签名（只接受非对称算法）、签发方、受众、有效期和 nonce。
3. 按“签发方 + 用户编号”找到或开通本地账号，签发本系统自己的会话，直接写进 HttpOnly Cookie，
   令牌不经过网址，页面脚本也读不到。
发起中的登录状态存在数据库里，回调落到哪台后端都能接上。

账号对应规则：
- 已绑定过的公司账号直接登录；
- 测试负责人事先在账号管理里开通的“公司账号”（不设密码）在第一次统一登录时自动绑定；
- 同名的本地密码账号不会被自动接管，避免冒用；
- 是否允许首次登录自动开通账号、限定哪些邮箱域名，都由配置决定。
"""

from __future__ import annotations

import base64
from dataclasses import dataclass, field
from datetime import UTC, datetime, timedelta
import hashlib
import os
import re
import secrets
import time
from typing import Any
from urllib.parse import urlencode

import httpx
from back.core.http_client import shared_ssl_context
import jwt

# TestPilot 里公司账号就是没有本地密码（password_hash 为空）的账号：不能用密码登录，
# 演示环境的“补初始密码”只针对演示团队，不会给它们设密码。

ALLOWED_ALGS = ("RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512")
STATE_TTL = 600
USERNAME_RE = re.compile(r"^[a-z0-9_.-]{2,64}$")


class SSOError(Exception):
    def __init__(self, message: str, *, status: int = 400) -> None:
        super().__init__(message)
        self.status = status


def _flag(name: str, default: bool) -> bool:
    raw = os.getenv(name, "").strip().lower()
    if not raw:
        return default
    return raw in {"1", "true", "yes", "on"}


@dataclass
class SSOConfig:
    issuer: str = ""
    client_id: str = ""
    client_secret: str = ""
    redirect_uri: str = ""
    name: str = "公司账号"
    scopes: str = "openid profile email"
    username_claim: str = "preferred_username"
    allowed_domains: list[str] = field(default_factory=list)
    auto_create: bool = True
    password_login: bool = True
    web_base: str = ""

    @property
    def enabled(self) -> bool:
        return bool(self.issuer and self.client_id and self.redirect_uri)

    @classmethod
    def from_env(cls) -> "SSOConfig":
        domains = os.getenv("TESTPILOT_SSO_ALLOWED_DOMAINS", "")
        return cls(
            issuer=os.getenv("TESTPILOT_SSO_ISSUER", "").strip().rstrip("/"),
            client_id=os.getenv("TESTPILOT_SSO_CLIENT_ID", "").strip(),
            client_secret=os.getenv("TESTPILOT_SSO_CLIENT_SECRET", "").strip(),
            redirect_uri=os.getenv("TESTPILOT_SSO_REDIRECT_URI", "").strip(),
            name=os.getenv("TESTPILOT_SSO_NAME", "").strip() or "公司账号",
            scopes=os.getenv("TESTPILOT_SSO_SCOPES", "").strip() or "openid profile email",
            username_claim=os.getenv("TESTPILOT_SSO_USERNAME_CLAIM", "").strip() or "preferred_username",
            allowed_domains=[d.strip().lower().lstrip("@") for d in domains.split(",") if d.strip()],
            auto_create=_flag("TESTPILOT_SSO_AUTO_CREATE", True),
            password_login=_flag("TESTPILOT_PASSWORD_LOGIN", True),
            web_base=os.getenv("TESTPILOT_WEB_BASE_URL", "").strip().rstrip("/"),
        )


def _b64url(raw: bytes) -> str:
    return base64.urlsafe_b64encode(raw).rstrip(b"=").decode("ascii")


def safe_next(path: str | None) -> str:
    """登录后回到本站的哪个页面：只接受站内路径，防止被拿来跳到外站。"""
    if not path or not path.startswith("/") or path.startswith("//") or "\\" in path:
        return "/"
    return path


class OIDCClient:
    def __init__(self, config: SSOConfig, *, http: httpx.Client | None = None, states: Any = None) -> None:
        self.config = config
        self.http = http or httpx.Client(timeout=10.0, verify=shared_ssl_context())
        # states 需要 put_sso_state / pop_sso_state（CloudStore 提供）
        self.states = states
        self._discovery: tuple[float, dict[str, Any]] | None = None
        self._jwks: tuple[float, list[dict[str, Any]]] | None = None

    # ----- 公司登录系统的公开信息 -----

    def discovery(self) -> dict[str, Any]:
        if self._discovery and time.monotonic() - self._discovery[0] < 3600:
            return self._discovery[1]
        url = f"{self.config.issuer}/.well-known/openid-configuration"
        try:
            resp = self.http.get(url)
            resp.raise_for_status()
            doc = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SSOError("连不上公司登录服务，请稍后再试", status=502) from exc
        if str(doc.get("issuer", "")).rstrip("/") != self.config.issuer:
            raise SSOError("公司登录服务的配置和签发方不一致", status=502)
        self._discovery = (time.monotonic(), doc)
        return doc

    def _keys(self, *, refresh: bool = False) -> list[dict[str, Any]]:
        if not refresh and self._jwks and time.monotonic() - self._jwks[0] < 3600:
            return self._jwks[1]
        try:
            resp = self.http.get(self.discovery()["jwks_uri"])
            resp.raise_for_status()
            keys = list(resp.json().get("keys", []))
        except (httpx.HTTPError, ValueError, KeyError) as exc:
            raise SSOError("取不到公司登录服务的签名公钥", status=502) from exc
        self._jwks = (time.monotonic(), keys)
        return keys

    def _signing_key(self, kid: str | None, alg: str) -> Any:
        for refresh in (False, True):  # 找不到时刷新一次，兼容对方轮换密钥
            for jwk in self._keys(refresh=refresh):
                if jwk.get("use", "sig") != "sig":
                    continue
                if kid is not None and jwk.get("kid") != kid:
                    continue
                try:
                    return jwt.PyJWK(jwk, algorithm=alg).key
                except jwt.PyJWTError:
                    continue
        raise SSOError("登录凭证的签名公钥不认识", status=401)

    # ----- 发起登录 -----

    def start(self, next_path: str | None = None) -> tuple[str, str]:
        """返回 (公司登录页地址, state)。"""
        doc = self.discovery()
        state = secrets.token_urlsafe(24)
        nonce = secrets.token_urlsafe(24)
        verifier = secrets.token_urlsafe(48)
        challenge = _b64url(hashlib.sha256(verifier.encode("ascii")).digest())
        self.states.put_sso_state(
            state,
            nonce=nonce,
            verifier=verifier,
            next_path=safe_next(next_path),
            expires_at=(datetime.now(UTC) + timedelta(seconds=STATE_TTL)).isoformat(),
        )
        query = urlencode(
            {
                "response_type": "code",
                "client_id": self.config.client_id,
                "redirect_uri": self.config.redirect_uri,
                "scope": self.config.scopes,
                "state": state,
                "nonce": nonce,
                "code_challenge": challenge,
                "code_challenge_method": "S256",
            }
        )
        return f"{doc['authorization_endpoint']}?{query}", state

    # ----- 回调 -----

    def finish(self, *, code: str, state: str, cookie_state: str) -> tuple[dict[str, Any], str]:
        """校验回调并返回 (身份声明, 登录后回到的站内路径)。"""
        if not state or not cookie_state or not secrets.compare_digest(state, cookie_state):
            raise SSOError("登录请求已失效，请重新登录", status=400)
        pending = self.states.pop_sso_state(state)
        if not pending or datetime.fromisoformat(str(pending["expires_at"])) <= datetime.now(UTC):
            raise SSOError("登录请求已过期，请重新登录", status=400)
        if not code:
            raise SSOError("公司登录服务没有返回授权码", status=400)

        doc = self.discovery()
        try:
            resp = self.http.post(
                doc["token_endpoint"],
                data={
                    "grant_type": "authorization_code",
                    "code": code,
                    "redirect_uri": self.config.redirect_uri,
                    "code_verifier": pending["verifier"],
                    "client_id": self.config.client_id,
                },
                auth=(self.config.client_id, self.config.client_secret) if self.config.client_secret else None,
                headers={"Accept": "application/json"},
            )
            tokens = resp.json()
        except (httpx.HTTPError, ValueError) as exc:
            raise SSOError("向公司登录服务换取凭证失败", status=502) from exc
        if resp.status_code != 200 or "id_token" not in tokens:
            raise SSOError("公司登录服务拒绝了这次登录，请重新登录", status=401)

        claims = self.verify_id_token(str(tokens["id_token"]), nonce=pending["nonce"])
        # id_token 里没有邮箱或姓名时，用访问令牌去补一次用户信息
        if tokens.get("access_token") and doc.get("userinfo_endpoint") and not claims.get("email"):
            try:
                info = self.http.get(
                    doc["userinfo_endpoint"], headers={"Authorization": f"Bearer {tokens['access_token']}"}
                ).json()
                if info.get("sub") == claims["sub"]:
                    claims = {**info, **claims}
            except (httpx.HTTPError, ValueError):
                pass
        return claims, str(pending["next_path"])

    def verify_id_token(self, id_token: str, *, nonce: str) -> dict[str, Any]:
        try:
            header = jwt.get_unverified_header(id_token)
        except jwt.PyJWTError as exc:
            raise SSOError("登录凭证格式不对", status=401) from exc
        alg = str(header.get("alg", ""))
        if alg not in ALLOWED_ALGS:
            raise SSOError("登录凭证的签名方式不被接受", status=401)
        key = self._signing_key(header.get("kid"), alg)
        try:
            claims = jwt.decode(
                id_token,
                key,
                algorithms=[alg],
                audience=self.config.client_id,
                issuer=self.config.issuer,
                leeway=60,
                options={"require": ["exp", "iat", "iss", "aud", "sub"]},
            )
        except jwt.PyJWTError as exc:
            raise SSOError("登录凭证校验失败，请重新登录", status=401) from exc
        if not nonce or claims.get("nonce") != nonce:
            raise SSOError("登录凭证和这次登录请求对不上", status=401)
        aud = claims.get("aud")
        if isinstance(aud, list) and len(aud) > 1 and claims.get("azp") != self.config.client_id:
            raise SSOError("登录凭证不是发给本系统的", status=401)
        return claims


# ----- 公司账号 → 本地账号 -----


def username_from_claims(claims: dict[str, Any], claim: str) -> str:
    raw = str(claims.get(claim) or claims.get("preferred_username") or claims.get("email") or "").strip().lower()
    if "@" in raw:
        raw = raw.split("@", 1)[0]
    raw = re.sub(r"[^a-z0-9_.-]", "_", raw)
    if not USERNAME_RE.match(raw):
        raise SSOError("公司账号里没有可用的用户名，请联系管理员", status=403)
    return raw


def check_domain(claims: dict[str, Any], allowed: list[str]) -> None:
    if not allowed:
        return
    email = str(claims.get("email") or "").lower()
    verified = claims.get("email_verified")
    if verified is False or str(verified).lower() == "false":
        raise SSOError("公司账号的邮箱还没有验证", status=403)
    if "@" not in email or email.rsplit("@", 1)[1] not in allowed:
        raise SSOError("只允许公司邮箱的账号登录", status=403)


def resolve_account(auth: Any, config: SSOConfig, claims: dict[str, Any]) -> dict[str, Any]:
    """按公司身份找到或开通本地账号；返回本地用户（新开通的默认是测试工程师）。"""
    check_domain(claims, config.allowed_domains)
    issuer, subject = config.issuer, str(claims["sub"])
    email = str(claims.get("email") or "")

    linked = auth.get_identity(issuer, subject)
    if linked:
        user = auth.get_user(str(linked["user_id"]))
        if user:
            return user

    username = username_from_claims(claims, config.username_claim)
    display = str(claims.get("name") or claims.get("nickname") or username)[:60]
    existing = auth.get_user(username)
    if existing:
        # 只有事先开通、还没绑定的“公司账号”（没有密码）才能自动绑定；本地密码账号不接管
        if auth.has_password(username) or auth.identity_of_user(username, issuer):
            raise SSOError(f"账号名 {username} 已被本系统的其他账号占用，请联系测试负责人处理", status=409)
        auth.link_identity(issuer, subject, username, email)
        return existing

    if not config.auto_create:
        raise SSOError("你还没有开通这个系统的账号，请联系测试负责人", status=403)
    auth.upsert_user(username, display, "tester")
    auth.link_identity(issuer, subject, username, email)
    return auth.get_user(username)  # type: ignore[return-value]
