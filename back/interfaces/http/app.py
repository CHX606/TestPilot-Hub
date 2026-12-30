"""TestPilot Hub 多人研发测试协同工作台 HTTP API 服务。"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
import json
import logging
import os
from pathlib import Path
from time import perf_counter
from typing import Any

import secrets
from urllib.parse import quote

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import JSONResponse, RedirectResponse
from fastapi.middleware.cors import CORSMiddleware
import httpx
from opensearchpy.exceptions import OpenSearchException
from pydantic import BaseModel, Field
from redis.exceptions import RedisError

from back.core.auth import ROLE_LEAD, SESSION_TTL, AuthError, HubAuth, csrf_for
from back.core.http_client import shared_ssl_context
from back.core.paths import PROJECT_ROOT, load_project_env
from back.core.sso import OIDCClient, SSOConfig, SSOError, resolve_account
from back.interfaces.http import hunts as hunts_routes
from back.interfaces.http.target_login import settle_login
from back.interfaces.http import people as people_routes, systems as system_routes
from back.interfaces.http.systems import DEFAULT, SystemId
from back.core.target_profile import load_profile
from back.execution.account_pool import AccountPoolBusyError, AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import EVERY_SYSTEM, OptimisticLockError, TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.generation_graph import TestGenerationWorkflow
from back.workflows.triage_healing_graph import FailureTriageWorkflow

load_project_env()

ROOT_DIR = PROJECT_ROOT


class AddUserBody(BaseModel):
    user_id: str = Field(min_length=2, max_length=64, pattern=r"^[A-Za-z0-9_.-]+$")
    display_name: str = Field(default="", max_length=60)
    role: str = Field(pattern=r"^(lead|tester)$")
    # 开了公司统一登录时可以不设密码：开通的是公司账号，本人第一次统一登录时自动绑定
    initial_password: str | None = Field(default=None, min_length=8, max_length=200)


class RoleBody(BaseModel):
    role: str = Field(pattern=r"^(lead|tester)$")


class PasswordBody(BaseModel):
    new_password: str = Field(min_length=8, max_length=200)


class MarkReadBody(BaseModel):
    ids: list[str] = Field(default_factory=list, max_length=200)


class LoginBody(BaseModel):
    username: str = Field(min_length=1, max_length=120)
    password: str = Field(min_length=1, max_length=200)
    # 浏览器只用 HttpOnly Cookie；脚本需要令牌时显式要求在响应里返回
    token_in_body: bool = False


class TargetFaultUpdateBody(BaseModel):
    bug_idor_enabled: bool = False
    bug_concurrent_import: bool = False
    ui_refactor_v2: bool = False


class KnowledgeUploadBody(BaseModel):
    kind: str = Field(pattern="^(openapi|prd|defects)$")
    filename: str = Field(min_length=1, max_length=200)
    content: str = Field(min_length=1, max_length=2_000_000)
    # 第一次接入自己的系统时清掉内置演示资料，免得生成测试时混进演示应用的接口
    replace_existing: bool = False


class KnowledgeSearchBody(BaseModel):
    query: str = Field(min_length=1, max_length=500)
    top_k: int = Field(default=5, ge=1, le=12)
    enable_rewrite: bool = True
    max_per_section: int | None = Field(default=2, ge=1, le=10)
    enable_rerank: bool = True


class GenerateSuiteBody(BaseModel):
    title: str = Field(min_length=2, max_length=140)
    requirement_input: str = Field(min_length=4, max_length=4000)
    target_type: str = Field(default="api", pattern="^(api|ui)$")
    role_required: str = Field(default="member_a")
    exclusive_env: bool = False
    visibility_tier: str = Field(default="pending_review")
    target_version: str = "v1.0"
    creator_id: str = "qa_alice"
    run_smoke_check: bool = True
    use_live_llm: bool = True


class ReviewSuiteBody(BaseModel):
    action: str = Field(pattern="^(approve|reject|freeze)$")
    reviewer_id: str = Field(default="qa_lead_zhou", min_length=2)
    expected_version: int = Field(ge=1)
    target_version: str = "v1.0"


class RollbackSuiteBody(BaseModel):
    to_version: int = Field(ge=1)
    operator_id: str = Field(default="qa_lead_zhou", min_length=2)


class TriageRunBody(BaseModel):
    use_live_llm: bool = True


class ReviewHealingBody(BaseModel):
    action: str = Field(pattern="^(approve|reject)$")
    reviewer_id: str = Field(default="qa_lead_zhou", min_length=2)
    expected_version: int = Field(ge=1)
    target_version: str = "v2.0"


class CreateExperienceBody(BaseModel):
    owner_id: str = "qa_alice"
    tier: str = Field(default="pending_review", pattern="^(personal|pending_review)$")
    module: str = Field(default="接口契约", min_length=1, max_length=60)
    title: str = Field(min_length=2, max_length=140)
    content: str = Field(min_length=4, max_length=3000)
    applicable_version: str = "v1.0"
    everywhere: bool = Field(default=False, description="所有系统都适用；不勾只给当前系统用")


class ReviewExperienceBody(BaseModel):
    action: str = Field(pattern="^(approve|freeze)$")
    reviewer_id: str = "qa_lead_zhou"


def _load_benchmark_file(filename: str) -> dict[str, Any] | None:
    p = ROOT_DIR / "benchmarks" / "results" / filename
    if not p.exists():
        return None
    try:
        return json.loads(p.read_text(encoding="utf-8"))
    except Exception:
        return None


log = logging.getLogger(__name__)


def create_hub_app(
    *,
    db_path: str | Path | None = None,
    redis_url: str | None = None,
    target_base_url: str | None = None,
    demo_password: str | None = None,
    sso_config: SSOConfig | None = None,
    sso_http: httpx.Client | None = None,
) -> FastAPI:
    resolved_redis_url = redis_url or os.getenv("REDIS_URL", "redis://127.0.0.1:16379/0")
    resolved_target_url = (
        target_base_url or os.getenv("TARGET_APP_URL", "http://127.0.0.1:18100")
    ).rstrip("/")

    resolved_db = db_path or (ROOT_DIR / "data" / "testpilot.db")
    store = TestPilotStore(db_path=resolved_db)
    auth = HubAuth(resolved_db)
    seed_pw = demo_password if demo_password is not None else os.getenv("TESTPILOT_DEMO_PASSWORD", "").strip()
    # 正式部署设 TESTPILOT_DEMO_TEAM=0：不建演示账号，否则没人能登录的演示负责人会挡住“只有一位负责人时可以自审”
    if os.getenv("TESTPILOT_DEMO_TEAM", "1").strip() != "0":
        auth.seed_demo_team(seed_pw or None)
    sso_cfg = sso_config if sso_config is not None else SSOConfig.from_env()
    sso = OIDCClient(sso_cfg, http=sso_http, states=auth) if sso_cfg.enabled else None
    password_login = sso is None or sso_cfg.password_login
    STATE_COOKIE = "tp_sso_state"
    knowledge = TestKnowledgeService()
    account_pool = AccountPoolService(resolved_redis_url, namespace="tp_hub_main")
    isolation = TestIsolationCoordinator(
        account_pool,
        target_base_url=resolved_target_url,
    )
    runner = DeterministicRegressionRunner(
        store=store,
        account_pool=account_pool,
        isolation=isolation,
    )
    gen_workflow = TestGenerationWorkflow(
        knowledge_service=knowledge,
        store=store,
        runner=runner,
    )
    triage_workflow = FailureTriageWorkflow(
        knowledge_service=knowledge,
        store=store,
        runner=runner,
    )

    @asynccontextmanager
    async def lifespan(_: FastAPI):
        try:
            await account_pool.seed_accounts()
        except Exception:
            pass

        async def purge_loop() -> None:
            # 启动一分钟后清理一次，之后每小时一次；放到线程里跑，不占接口
            await asyncio.sleep(60)
            while True:
                try:
                    await asyncio.to_thread(auth.purge_expired)
                except Exception:  # noqa: BLE001
                    log.exception("清理过期数据出错")
                await asyncio.sleep(3600)

        purger = asyncio.create_task(purge_loop())
        try:
            yield
        finally:
            purger.cancel()
            await account_pool.close()

    app = FastAPI(
        title="TestPilot Hub — Enterprise QA Efficiency & Self-Healing Platform",
        version="1.0.0",
        lifespan=lifespan,
    )
    app.state.auth = auth
    app.state.store = store

    @app.exception_handler(AccountPoolBusyError)
    async def _pool_busy(_request: Request, exc: AccountPoolBusyError) -> JSONResponse:
        # 测试账号都在用：不是服务器坏了，告诉用户稍后再试
        return JSONResponse(
            status_code=503,
            content={"detail": f"测试账号都在用，请稍后再试（{exc}）"},
            headers={"Retry-After": "10"},
        )

    @app.exception_handler(RedisError)
    async def _no_redis(_request: Request, exc: RedisError) -> JSONResponse:
        log.warning("Redis 连不上：%s", exc)
        return JSONResponse(status_code=503, content={"detail": "测试账号服务（Redis）连不上，先确认它已经启动"})

    @app.exception_handler(OpenSearchException)
    async def _no_search(_request: Request, exc: OpenSearchException) -> JSONResponse:
        log.warning("OpenSearch 出错：%s", exc)
        return JSONResponse(status_code=503, content={"detail": "资料库（OpenSearch）连不上，先确认它已经启动"})

    app.add_middleware(
        CORSMiddleware,
        allow_origins=["*"],
        allow_credentials=False,
        allow_methods=["*"],
        allow_headers=["*"],
    )

    SESSION_TTL_SECONDS = SESSION_TTL.total_seconds()
    public_paths = {
        "/api/health", "/api/auth/login", "/api/auth/logout",
        "/api/auth/methods", "/api/auth/sso/start", "/api/auth/sso/callback",
        *people_routes.PUBLIC_PATHS,
    }
    SESSION_COOKIE, CSRF_COOKIE = "tp_session", "tp_csrf"
    cookie_secure = os.getenv("TESTPILOT_COOKIE_SECURE", "").strip().lower() in {"1", "true", "yes", "on"}

    def _token_of(request: Request) -> tuple[str, bool]:
        authz = request.headers.get("authorization", "")
        if authz.lower().startswith("bearer "):
            return authz[7:].strip(), False
        return request.cookies.get(SESSION_COOKIE, ""), True

    def _ip(request: Request) -> str:
        return request.client.host if request.client else ""

    def _event(request: Request | None, kind: str, **kw: Any) -> None:
        try:
            auth.record_event(kind, ip=_ip(request) if request else "", **kw)
        except Exception:  # noqa: BLE001
            pass

    def _set_session(resp: Response, token: str) -> None:
        age = int(SESSION_TTL_SECONDS)
        resp.set_cookie(SESSION_COOKIE, token, max_age=age, httponly=True, samesite="lax", secure=cookie_secure, path="/")
        resp.set_cookie(CSRF_COOKIE, csrf_for(token), max_age=age, httponly=False, samesite="lax", secure=cookie_secure, path="/")

    @app.middleware("http")
    async def require_login(request: Request, call_next):  # type: ignore[no-untyped-def]
        """除健康检查和登录外，所有 /api 接口都要求登录；身份只从会话解析。

        浏览器的会话在 HttpOnly Cookie 里；修改类请求还要在 X-CSRF-Token 头里带上 tp_csrf 的值。
        """
        path = request.url.path
        if request.method == "OPTIONS" or not path.startswith("/api/") or path in public_paths:
            return await call_next(request)
        token, from_cookie = _token_of(request)
        if token and from_cookie and request.method not in ("GET", "HEAD"):
            sent = request.headers.get("x-csrf-token", "")
            if not sent or not secrets.compare_digest(sent, csrf_for(token)):
                _event(request, "csrf_rejected", outcome="denied", target=path)
                return JSONResponse({"detail": "请求校验失败，请刷新页面后重试"}, status_code=403)
        try:
            request.state.user = await asyncio.to_thread(auth.resolve, token)
        except AuthError as exc:
            return JSONResponse({"detail": str(exc)}, status_code=exc.status)
        return await call_next(request)

    def _me(request: Request) -> dict[str, Any]:
        return request.state.user

    def _require_lead(request: Request, what: str) -> dict[str, Any]:
        user = _me(request)
        if user["role"] != ROLE_LEAD:
            raise HTTPException(status_code=403, detail=f"只有测试负责人可以{what}")
        return user

    def _sole_lead(user: dict[str, Any]) -> bool:
        """团队里没有别的在用测试负责人时，允许自己评审自己的东西（记在安全日志里），否则小团队会永远卡住。"""
        return not [u for u in auth.active_leads() if u != user["user_id"]]

    FAIL_REASON = {401: "bad_credentials", 403: "disabled", 429: "locked"}

    @app.get("/api/auth/methods")
    def auth_methods() -> dict[str, Any]:
        return {"password": password_login, "sso": {"name": sso_cfg.name} if sso else None}

    @app.get("/api/auth/sso/start")
    def sso_start(next: str = Query(default="/")) -> RedirectResponse:  # noqa: A002
        if not sso:
            raise HTTPException(status_code=404, detail="没有开启公司统一登录")
        try:
            url, state = sso.start(next)
        except SSOError as exc:
            return RedirectResponse(f"{sso_cfg.web_base}/#sso_error={quote(str(exc))}", status_code=302)
        resp = RedirectResponse(url, status_code=302)
        resp.set_cookie(STATE_COOKIE, state, max_age=600, httponly=True, samesite="lax",
                        secure=sso_cfg.redirect_uri.startswith("https://"), path="/api/auth/sso")
        return resp

    @app.get("/api/auth/sso/callback")
    def sso_callback(
        request: Request, code: str = Query(default=""), state: str = Query(default=""), error: str = Query(default=""),
    ) -> RedirectResponse:
        if not sso:
            raise HTTPException(status_code=404, detail="没有开启公司统一登录")
        web = sso_cfg.web_base
        try:
            if error:
                raise SSOError("公司登录没有完成" if error == "access_denied" else f"公司登录失败（{error[:40]}）")
            claims, next_path = sso.finish(code=code, state=state, cookie_state=request.cookies.get(STATE_COOKIE, ""))
            user = resolve_account(auth, sso_cfg, claims)
            full = auth.get_user(user["user_id"]) or {}
            if full.get("disabled_at"):
                raise SSOError("账号已停用，请联系测试负责人", status=403)
        except SSOError as exc:
            _event(request, "sso_login", outcome="failed", detail={"reason": str(exc)})
            resp = RedirectResponse(f"{web}/#sso_error={quote(str(exc))}", status_code=302)
            resp.delete_cookie(STATE_COOKIE, path="/api/auth/sso")
            return resp
        resp = RedirectResponse(f"{web}{next_path}", status_code=302)
        resp.delete_cookie(STATE_COOKIE, path="/api/auth/sso")
        _set_session(resp, auth.issue_session(user["user_id"]))
        _event(request, "sso_login", user_id=user["user_id"])
        return resp

    @app.post("/api/auth/login")
    def login(body: LoginBody, request: Request, response: Response) -> dict[str, Any]:
        if not password_login:
            raise HTTPException(status_code=403, detail=f"请使用{sso_cfg.name}登录")
        try:
            token, user = auth.login(body.username, body.password)
        except AuthError as exc:
            _event(request, "login", outcome="failed", user_id=body.username.strip(),
                   detail={"reason": FAIL_REASON.get(exc.status, "error")})
            raise HTTPException(status_code=exc.status, detail=str(exc)) from exc
        _set_session(response, token)
        _event(request, "login", user_id=user["user_id"])
        out: dict[str, Any] = {"user": {**user, "sole_lead": user["role"] == ROLE_LEAD and _sole_lead(user), "guide": auth.guide(user["user_id"])}}
        if body.token_in_body:
            out["token"] = token
        return out

    @app.post("/api/auth/logout")
    def logout(request: Request, response: Response) -> dict[str, Any]:
        token, _ = _token_of(request)
        if token:
            try:
                _event(request, "logout", user_id=auth.resolve(token)["user_id"])
            except AuthError:
                pass
            auth.logout(token)
        response.delete_cookie(SESSION_COOKIE, path="/")
        response.delete_cookie(CSRF_COOKIE, path="/")
        return {"ok": True}

    # ===== 账号管理（测试负责人） =====

    def _admin_users() -> dict[str, Any]:
        return {"items": auth.list_users()}

    def _target(user_id: str) -> dict[str, Any]:
        u = auth.get_user(user_id)
        if not u:
            raise HTTPException(status_code=404, detail="账号不存在")
        return u

    @app.get("/api/admin/users")
    def admin_users(request: Request) -> dict[str, Any]:
        _require_lead(request, "管理账号")
        return _admin_users()

    @app.post("/api/admin/users")
    def admin_add_user(body: AddUserBody, request: Request) -> dict[str, Any]:
        lead = _require_lead(request, "管理账号")
        if auth.get_user(body.user_id):
            raise HTTPException(status_code=409, detail="账号已存在")
        if not body.initial_password and not sso:
            raise HTTPException(status_code=400, detail="新账号需要设置初始密码")
        auth.upsert_user(body.user_id, body.display_name or body.user_id, body.role)
        if body.initial_password:
            auth.set_password(body.user_id, body.initial_password)
        _event(request, "admin.user_add", user_id=lead["user_id"], target=body.user_id, detail={"role": body.role})
        auth.notify([body.user_id], kind="account", title=f"{lead['display_name']} 为你开通了账号")
        return _admin_users()

    @app.post("/api/admin/users/{user_id}/role")
    def admin_set_role(user_id: str, body: RoleBody, request: Request) -> dict[str, Any]:
        lead = _require_lead(request, "管理账号")
        if user_id == lead["user_id"]:
            raise HTTPException(status_code=400, detail="不能修改自己的角色，请让另一位测试负责人操作")
        u = _target(user_id)
        if u["role"] != body.role:
            auth.set_role(user_id, body.role)
            _event(request, "admin.role_change", user_id=lead["user_id"], target=user_id,
                   detail={"from": u["role"], "to": body.role})
        return _admin_users()

    @app.post("/api/admin/users/{user_id}/disable")
    def admin_disable(user_id: str, request: Request) -> dict[str, Any]:
        lead = _require_lead(request, "管理账号")
        if user_id == lead["user_id"]:
            raise HTTPException(status_code=400, detail="不能停用自己的账号")
        u = _target(user_id)
        if not u.get("disabled_at"):
            auth.set_disabled(user_id, True)  # 同时让所有登录失效
            _event(request, "admin.user_disable", user_id=lead["user_id"], target=user_id)
        return _admin_users()

    @app.post("/api/admin/users/{user_id}/enable")
    def admin_enable(user_id: str, request: Request) -> dict[str, Any]:
        lead = _require_lead(request, "管理账号")
        if _target(user_id).get("disabled_at"):
            auth.set_disabled(user_id, False)
            _event(request, "admin.user_enable", user_id=lead["user_id"], target=user_id)
        return _admin_users()

    @app.post("/api/admin/users/{user_id}/password")
    def admin_reset_password(user_id: str, body: PasswordBody, request: Request) -> dict[str, Any]:
        lead = _require_lead(request, "管理账号")
        _target(user_id)
        if sso and not auth.has_password(user_id):
            raise HTTPException(status_code=400, detail=f"{sso_cfg.name}的密码请在公司统一登录处重置")
        auth.set_password(user_id, body.new_password)
        auth.revoke_user_sessions(user_id)
        _event(request, "admin.password_reset", user_id=lead["user_id"], target=user_id)
        return _admin_users()

    SECURITY_GROUPS = {
        "login": ["login", "sso_login", "logout", "register_by_invite"],
        "admin": ["admin.invite_create", "admin.invite_revoke", "password_change", "admin.user_add", "admin.role_change", "admin.user_disable", "admin.user_enable", "admin.password_reset"],
        "review": ["suite_review", "healing_review"],
        "denied": ["csrf_rejected"],
    }

    @app.get("/api/admin/security-events")
    def admin_security_events(
        request: Request, group: str = Query(default=""), outcome: str = Query(default=""),
        limit: int = Query(default=100, ge=1, le=500),
    ) -> dict[str, Any]:
        _require_lead(request, "查看安全日志")
        kinds = SECURITY_GROUPS.get(group) if group else None
        if group and kinds is None:
            raise HTTPException(status_code=400, detail="不认识的分类")
        return {"items": auth.list_events(kinds=kinds, outcome=outcome, limit=limit)}

    # ===== 站内提醒 =====

    @app.get("/api/notifications")
    def my_notifications(request: Request) -> dict[str, Any]:
        return auth.list_notifications(_me(request)["user_id"])

    @app.post("/api/notifications/read")
    def read_notifications(body: MarkReadBody, request: Request) -> dict[str, Any]:
        uid = _me(request)["user_id"]
        auth.mark_read(uid, body.ids or None)
        return auth.list_notifications(uid)

    @app.get("/api/auth/me")
    def me(request: Request) -> dict[str, Any]:
        user = _me(request)
        return {"user": {**user, "sole_lead": user.get("role") == ROLE_LEAD and _sole_lead(user), "guide": auth.guide(user["user_id"])}}

    async def _fetch_target_config(system: str) -> dict[str, Any]:
        profile = load_profile(store, system)
        if profile.custom:
            # 用户自己的系统：只看能不能连上，没有演示开关
            try:
                async with httpx.AsyncClient(timeout=3.0, verify=shared_ssl_context()) as client:
                    await client.get(profile.base_url)
                reachable, error = True, ""
            except Exception as exc:  # noqa: BLE001
                reachable, error = False, str(exc)[:200]
            return {
                "reachable": reachable, "url": profile.base_url, "error": error, "custom": True, "has_code": bool(profile.code_dir),
                "fault_flags": {"bug_idor_enabled": False, "bug_concurrent_import": False, "ui_refactor_v2": False},
                "system_flags": {},
            }
        try:
            async with httpx.AsyncClient(timeout=3.0, verify=shared_ssl_context()) as client:
                r = await client.get(f"{resolved_target_url}/api/v1/target-config")
                r.raise_for_status()
                return {"reachable": True, "url": resolved_target_url, "has_code": bool(profile.code_dir), **r.json()}
        except Exception as exc:
            return {
                "reachable": False,
                "url": resolved_target_url,
                "has_code": bool(profile.code_dir),
                "error": str(exc),
                "fault_flags": {
                    "bug_idor_enabled": False,
                    "bug_concurrent_import": False,
                    "ui_refactor_v2": False,
                },
                "system_flags": {"maintenance_readonly": False, "max_import_rows": 500},
            }

    @app.get("/api/health")
    async def health() -> dict[str, Any]:
        target_cfg = await _fetch_target_config(DEFAULT)
        return {
            "status": "ok",
            "service": "testpilot-hub",
            "target_reachable": target_cfg["reachable"],
            "target_url": resolved_target_url,
        }

    async def _pool_status() -> list[dict[str, Any]]:
        """只有演示应用的回归要用账号池：Redis 挂了不能拖着整个网站打不开。"""
        try:
            await account_pool.seed_accounts()
            return await account_pool.list_pool_status()
        except RedisError as exc:
            log.warning("Redis 连不上，账号池先当空的：%s", exc)
            return []

    @app.get("/api/dashboard/overview")
    async def dashboard_overview(system: SystemId) -> dict[str, Any]:
        pool_items = await _pool_status()
        busy_count = sum(1 for item in pool_items if item["locked"])
        target_cfg = await _fetch_target_config(system)
        efficiency = store.compute_efficiency_metrics(system)
        efficiency["token_cost_metrics"]["ai_hunt_tokens"] = hunts.tokens(system)
        return {
            "efficiency": efficiency,
            "target": target_cfg,
            "account_pool_summary": {
                "total_accounts": len(pool_items),
                "busy_accounts": busy_count,
                "available_accounts": len(pool_items) - busy_count,
                "accounts": pool_items,
            },
            "benchmarks": {
                "phase1_retrieval": _load_benchmark_file("phase1_retrieval_ab_eval.json"),
                "phase2_account_pool": _load_benchmark_file("phase2_account_pool_stress.json"),
                "phase3_e2e": _load_benchmark_file("phase3_e2e_closed_loop.json"),
            },
        }

    @app.get("/api/target/config")
    async def get_target_config(system: SystemId) -> dict[str, Any]:
        return await _fetch_target_config(system)

    # ===== 被测系统配置：地址、测试角色和令牌、清理接口 =====

    system_routes.register(app, store=store, knowledge=knowledge, require_lead=_require_lead, event=_event)

    @app.put("/api/target/config")
    async def put_target_config(body: TargetFaultUpdateBody, request: Request) -> dict[str, Any]:
        _require_lead(request, "切换被测应用的演示开关")
        try:
            async with httpx.AsyncClient(timeout=5.0, verify=shared_ssl_context()) as client:
                r = await client.put(
                    f"{resolved_target_url}/api/v1/target-config",
                    json=body.model_dump(),
                )
                r.raise_for_status()
                return {"reachable": True, "url": resolved_target_url, **r.json()}
        except Exception as exc:
            raise HTTPException(status_code=502, detail=f"连接被测靶机失败：{exc}") from exc

    # ===== 知识底座与混合检索探针 =====

    @app.get("/api/knowledge/chunks")
    def list_knowledge_chunks(
        system: SystemId,
        doc_type: str | None = Query(default=None),
    ) -> dict[str, Any]:
        chunks = knowledge.list_chunks(tenant_id=system, doc_type=doc_type)
        return {"total": len(chunks), "chunks": chunks}

    @app.post("/api/knowledge/ingest-default")
    def ingest_default_knowledge(request: Request, system: SystemId) -> dict[str, Any]:
        _require_lead(request, "重建知识库")
        stats = knowledge.ingest_default_bundle(
            ROOT_DIR / "resources" / "knowledge",
            tenant_id=system,
            reset_first=True,
        )
        return {"status": "ingested", "stats": stats}

    @app.post("/api/knowledge/upload")
    def upload_knowledge(body: KnowledgeUploadBody, request: Request, system: SystemId) -> dict[str, Any]:
        """上传自己系统的接口文档（OpenAPI）、需求文档（Markdown）或历史缺陷（JSON），生成测试时据此取证。"""
        user = _require_lead(request, "上传资料")
        try:
            stats = knowledge.ingest_upload(
                body.kind, body.content, filename=body.filename, tenant_id=system,
                replace_existing=body.replace_existing,
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _event(request, "knowledge_upload", user_id=user["user_id"], target=body.filename,
               detail={"kind": body.kind, "chunks": stats["chunks"], "replace": body.replace_existing})
        return stats

    @app.get("/api/knowledge/sources")
    def knowledge_sources(system: SystemId) -> dict[str, Any]:
        """知识库里现在有哪些资料（按文件汇总），页面上用来确认资料传对了。"""
        counts: dict[tuple[str, str], int] = {}
        for c in knowledge.list_chunks(tenant_id=system):
            meta = c.get("metadata") or c
            key = (str(meta.get("filename") or meta.get("source_id") or "?"), str(meta.get("doc_type") or ""))
            counts[key] = counts.get(key, 0) + 1
        items = [{"filename": f, "doc_type": t, "chunks": n} for (f, t), n in sorted(counts.items())]
        return {"items": items}

    @app.post("/api/knowledge/search")
    def search_knowledge(body: KnowledgeSearchBody, system: SystemId) -> dict[str, Any]:
        trace = knowledge.retrieve(
            body.query,
            tenant_id=system,
            top_k=body.top_k,
            enable_rewrite=body.enable_rewrite,
            max_per_section=body.max_per_section,
            enable_rerank=body.enable_rerank,
        )
        return {
            "query": trace.query,
            "queries_used": trace.queries_used,
            "matched_glossary_terms": trace.matched_glossary_terms,
            "coarse_pool_size": trace.coarse_Pool_size,
            "dedup_stats": {
                "input_count": trace.dedup_stats.before_count,
                "kept_count": trace.dedup_stats.after_count,
                "dropped_duplicate_section_count": trace.dedup_stats.dropped_count,
                "distinct_sections": trace.dedup_stats.unique_sections,
                "max_per_section": trace.dedup_stats.max_per_section,
            },
            "rerank_enabled": trace.rerank_enabled,
            "latency_ms": trace.latency_ms,
            "hits": [
                {
                    "chunk_id": d.metadata.get("chunk_id", ""),
                    "doc_type": d.metadata.get("doc_type", ""),
                    "module": d.metadata.get("module", ""),
                    "section_id": d.metadata.get("section_id", ""),
                    "section_title": d.metadata.get("section_title", ""),
                    "http_method": d.metadata.get("http_method", ""),
                    "endpoint_path": d.metadata.get("endpoint_path", ""),
                    "rrf_score": d.metadata.get("rrf_score"),
                    "rerank_score": d.metadata.get("rerank_score"),
                    "matched_queries": d.metadata.get("matched_queries", []),
                    "content": d.page_content,
                }
                for d in trace.documents
            ],
        }

    # ===== 测试套件生成与三层治理 =====

    @app.get("/api/suites")
    def list_suites(
        request: Request,
        system: SystemId,
        status: str | None = Query(default=None),
    ) -> dict[str, Any]:
        items = store.list_suites(tenant_id=system, viewer_id=_me(request)["user_id"], status=status)
        return {"total": len(items), "suites": items}

    def _suite_for(suite_id: str, request: Request) -> dict[str, Any]:
        """列表里不显示别人的个人草稿，知道编号也一样看不到。"""
        suite = store.get_suite(suite_id)
        if not suite or (suite.get("visibility_tier") == "personal_draft" and suite.get("creator_id") != _me(request)["user_id"]):
            raise HTTPException(status_code=404, detail="测试套件不存在")
        return suite

    @app.get("/api/suites/{suite_id}")
    def get_suite_detail(suite_id: str, request: Request) -> dict[str, Any]:
        return _suite_for(suite_id, request)

    @app.post("/api/suites/generate")
    async def generate_suite(body: GenerateSuiteBody, request: Request, system: SystemId) -> dict[str, Any]:
        me = _me(request)
        await asyncio.to_thread(settle_login, store, knowledge, load_profile(store, system), tenant_id=system)
        res = await gen_workflow.generate(**{**body.model_dump(), "creator_id": me["user_id"], "tenant_id": system})
        suite = res.get("suite") or {}
        if suite.get("status") == "PENDING_REVIEW":
            auth.notify(
                [u for u in auth.active_leads() if u != me["user_id"]],
                kind="suite_review", ref_id=str(suite.get("suite_id", "")),
                title=f"待评审：{suite.get('title') or suite.get('suite_id')}",
                body=f"{me['display_name']} 生成，{res.get('valid_cases_count', 0)} 个用例",
            )
        return res

    @app.post("/api/suites/{suite_id}/review")
    def review_suite(suite_id: str, body: ReviewSuiteBody, request: Request) -> dict[str, Any]:
        user = _require_lead(request, "评审测试套件")
        suite = store.get_suite(suite_id)
        if not suite:
            raise HTTPException(status_code=404, detail="测试套件不存在")
        self_review = body.action == "approve" and suite.get("creator_id") == user["user_id"]
        if self_review and not _sole_lead(user):
            raise HTTPException(status_code=403, detail="不能评审自己生成的套件，请让另一位测试负责人评审")
        if body.action == "approve" and not suite.get("smoke_passed"):
            raise HTTPException(
                status_code=400,
                detail="冒烟检查没通过：这个套件在正常系统上就跑不通，启用后只会误报。请先重新生成或补充需求。",
            )
        try:
            out = store.review_suite(
                suite_id,
                action=body.action,
                reviewer_id=user["user_id"],
                expected_version=body.expected_version,
                target_version=body.target_version,
            )
        except OptimisticLockError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _event(request, "suite_review", user_id=user["user_id"], target=suite_id,
               detail={"action": body.action, **({"self_review": True} if self_review else {})})
        auth.resolve_notifications(kind="suite_review", ref_id=suite_id)
        verb = {"approve": "通过", "reject": "退回", "freeze": "停用"}[body.action]
        auth.notify(
            [str(suite.get("creator_id") or "")] if suite.get("creator_id") != user["user_id"] else [],
            kind="suite_result", ref_id=suite_id,
            title=f"{user['display_name']} {verb}了你的套件：{suite.get('title') or suite_id}",
        )
        return out

    @app.post("/api/suites/{suite_id}/rollback")
    def rollback_suite(suite_id: str, body: RollbackSuiteBody, request: Request) -> dict[str, Any]:
        user = _require_lead(request, "恢复套件版本")
        try:
            return store.rollback_suite(
                suite_id,
                to_version=body.to_version,
                operator_id=user["user_id"],
            )
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    # ===== Mode B 零模型确定性回归执行 & Mode C 根因分流自愈 =====

    @app.get("/api/runs")
    def list_runs(system: SystemId, suite_id: str | None = Query(default=None)) -> dict[str, Any]:
        runs = store.list_regression_runs(suite_id=suite_id, tenant_id=system, limit=60)
        return {"total": len(runs), "runs": runs}

    async def _run_suite(suite: dict[str, Any], user_id: str) -> dict[str, Any]:
        if suite["target_type"] == "bugs":  # 重放找到的 bug，没有脚本
            return await asyncio.to_thread(bugs.run, suite, by=user_id)
        return await runner.run_suite(suite["suite_id"], trigger_mode="ci_deterministic")

    @app.post("/api/runs/batch-approved")
    async def run_all_approved_suites(request: Request, system: SystemId) -> dict[str, Any]:
        me = _me(request)["user_id"]
        approved = [s for s in store.list_suites(tenant_id=system, status="APPROVED") if s["target_type"] != "bugs" or s["cases_count"]]
        results, skipped = [], []
        for s in approved:
            try:
                results.append(await _run_suite(s, me))
            except AccountPoolBusyError:  # 这一个借不到账号，别的照跑；最后告诉用户哪些没跑
                skipped.append(s["title"])
        return {
            "skipped": skipped,
            "executed_count": len(results),
            "passed_count": sum(1 for r in results if r["passed"]),
            "failed_count": sum(1 for r in results if not r["passed"]),
            "runs": results,
        }

    @app.post("/api/runs/{suite_id}")
    async def run_single_suite(suite_id: str, request: Request) -> dict[str, Any]:
        suite = _suite_for(suite_id, request)
        try:
            return await _run_suite(suite, _me(request)["user_id"])
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc

    @app.post("/api/runs/{run_id}/triage")
    async def triage_failed_run(run_id: str, body: TriageRunBody, request: Request, system: SystemId) -> dict[str, Any]:
        if (store.get_regression_run(run_id) or {}).get("target_type") == "bugs":
            raise HTTPException(status_code=400, detail="Bug 复查的结果就是结论，不用再分析")
        try:
            res = await triage_workflow.triage(run_id, tenant_id=system, use_live_llm=body.use_live_llm)
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        prop = res.get("healing_proposal") or {}
        if prop.get("proposal_id"):
            me = _me(request)
            auth.notify(
                [u for u in auth.active_leads() if u != me["user_id"]],
                kind="healing_review", ref_id=str(prop["proposal_id"]),
                title="有脚本修复建议待采纳", body=str(prop.get("failure_summary") or "")[:200],
            )
        return res

    # ===== 缺陷报告与自愈 Diff 审批 =====

    people_routes.register(app, auth=auth, me=_me, require_lead=_require_lead, event=_event, token_of=_token_of,
                           set_session=_set_session, password_login=password_login)
    hunts, bugs = hunts_routes.register(app, store=store, knowledge=knowledge, auth=auth, me=_me, require_lead=_require_lead, event=_event)

    @app.get("/api/defects")
    def list_defects(system: SystemId) -> dict[str, Any]:
        items = store.list_defect_reports(tenant_id=system, limit=50)
        return {"total": len(items), "defects": items}

    @app.get("/api/healings")
    def list_healings(system: SystemId) -> dict[str, Any]:
        items = store.list_healing_proposals(tenant_id=system, limit=50)
        return {"total": len(items), "proposals": items}

    @app.post("/api/healings/{proposal_id}/review")
    def review_healing(proposal_id: str, body: ReviewHealingBody, request: Request) -> dict[str, Any]:
        user = _require_lead(request, "采纳脚本修复")
        try:
            out = store.review_healing_proposal(
                proposal_id,
                action=body.action,
                reviewer_id=user["user_id"],
                expected_version=body.expected_version,
                target_version=body.target_version,
            )
        except OptimisticLockError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        _event(request, "healing_review", user_id=user["user_id"], target=proposal_id, detail={"action": body.action})
        auth.resolve_notifications(kind="healing_review", ref_id=proposal_id)
        return out

    # ===== Redis Lua 账号池实时监控与在线并发演练 =====

    @app.get("/api/accounts/pool")
    async def get_account_pool_status() -> dict[str, Any]:
        items = await _pool_status()
        busy = sum(1 for x in items if x["locked"])
        return {
            "total": len(items),
            "busy": busy,
            "available": len(items) - busy,
            "accounts": items,
        }

    @app.post("/api/accounts/stress")
    async def trigger_quick_pool_stress(request: Request) -> dict[str, Any]:
        _require_lead(request, "运行账号池压力测试")
        stress_pool = AccountPoolService(resolved_redis_url, namespace="tp_ui_live_burst")
        await stress_pool.reset_namespace()
        await stress_pool.seed_accounts(
            [
                {"username": f"burst_qa_0{i}", "password": "pw", "role": "burst_role", "department": "qa"}
                for i in range(1, 5)
            ],
            clear_leases=True,
        )
        active_holders: dict[str, str] = {}
        overlaps = 0
        started = perf_counter()

        async def _worker(wid: int) -> None:
            nonlocal overlaps
            for step in range(4):
                holder = f"worker-{wid}-{step}"
                async with stress_pool.lease_context(
                    "burst_role", holder_id=holder, ttl_ms=600
                ) as lease:
                    if lease.username in active_holders:
                        overlaps += 1
                    active_holders[lease.username] = holder
                    await asyncio.sleep(0.012)
                    active_holders.pop(lease.username, None)

        try:
            await asyncio.gather(*(_worker(i) for i in range(16)))
            elapsed_ms = round((perf_counter() - started) * 1000.0, 2)
        finally:
            await stress_pool.reset_namespace()
            await stress_pool.close()
        return {
            "concurrent_workers": 16,
            "pool_size": 4,
            "total_leases": 64,
            "overlap_violations": overlaps,
            "elapsed_ms": elapsed_ms,
            "throughput_leases_per_sec": round(64 / (elapsed_ms / 1000.0), 2) if elapsed_ms > 0 else 0.0,
        }

    # ===== 测试经验三层治理 =====

    @app.get("/api/experiences")
    def list_experiences(request: Request, system: SystemId) -> dict[str, Any]:
        items = store.list_experience_notes(viewer_id=_me(request)["user_id"], tenant_id=system)
        return {"total": len(items), "experiences": items}

    @app.post("/api/experiences")
    def create_experience(body: CreateExperienceBody, request: Request, system: SystemId) -> dict[str, Any]:
        return store.create_experience_note({**body.model_dump(), "owner_id": _me(request)["user_id"], "tenant_id": EVERY_SYSTEM if body.everywhere else system})

    @app.post("/api/experiences/{note_id}/review")
    def review_experience(note_id: str, body: ReviewExperienceBody, request: Request) -> dict[str, Any]:
        user = _require_lead(request, "审核团队经验")
        note = next((n for n in store.list_experience_notes(viewer_id=None) if n["note_id"] == note_id), None)
        if note and body.action == "approve" and note.get("owner_id") == user["user_id"] and not _sole_lead(user):
            raise HTTPException(status_code=403, detail="不能发布自己提交的经验，请让另一位测试负责人审核")
        try:
            return store.review_experience_note(
                note_id, action=body.action, reviewer_id=user["user_id"]
            )
        except OptimisticLockError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
        except ValueError as exc:
            raise HTTPException(status_code=404, detail=str(exc)) from exc

    return app
