"""个人与团队：改自己的密码、新手引导进度、同事名字、邀请链接。"""

from __future__ import annotations

from typing import Any

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field

from back.core.auth import AuthError, HubAuth
from back.core.invites import InviteError, Invites


class ChangePasswordBody(BaseModel):
    old_password: str = Field(min_length=1, max_length=200)
    new_password: str = Field(min_length=8, max_length=200)


class GuideBody(BaseModel):
    done: list[str] = Field(default_factory=list, max_length=30)
    off: bool | None = None


class InviteBody(BaseModel):
    role: str = Field(default="tester", pattern="^(lead|tester)$")
    days: int = Field(default=7, ge=1, le=90)
    max_uses: int = Field(default=0, ge=0, le=500, description="0 表示不限人数")


class InviteTokenBody(BaseModel):
    token: str = Field(min_length=10, max_length=100)


class InviteRegisterBody(InviteTokenBody):
    username: str = Field(min_length=2, max_length=64)
    display_name: str = Field(min_length=1, max_length=60)
    password: str = Field(min_length=8, max_length=200)


# 没登录的人也要能打开邀请
PUBLIC_PATHS = {"/api/invites/look", "/api/invites/register"}


def register(
    app: Any, *, auth: HubAuth, me: Any, require_lead: Any, event: Any, token_of: Any, set_session: Any, password_login: bool,
) -> None:
    invites = Invites(auth)

    def http(exc: InviteError | AuthError) -> HTTPException:
        return HTTPException(status_code=exc.status, detail=str(exc))

    @app.post("/api/me/password")
    def change_password(body: ChangePasswordBody, request: Request) -> dict[str, Any]:
        uid = me(request)["user_id"]
        try:
            auth.change_password(uid, body.old_password, body.new_password, keep_token=token_of(request)[0])
        except AuthError as exc:
            event(request, "password_change", outcome="failed", user_id=uid)
            raise http(exc) from exc
        event(request, "password_change", user_id=uid)
        return {"ok": True}

    @app.put("/api/me/guide")
    def put_guide(body: GuideBody, request: Request) -> dict[str, Any]:
        return auth.save_guide(me(request)["user_id"], body.done, body.off)

    @app.get("/api/people")
    def people() -> dict[str, str]:
        """账号到名字：页面上显示同事的名字，不显示账号。"""
        return {u["user_id"]: u["display_name"] for u in auth.list_users()}

    # ===== 邀请链接 =====

    @app.get("/api/admin/invites")
    def list_invites(request: Request) -> dict[str, Any]:
        require_lead(request, "邀请同事")
        return {"items": invites.active()}

    @app.post("/api/admin/invites")
    def create_invite(body: InviteBody, request: Request) -> dict[str, Any]:
        lead = require_lead(request, "邀请同事")
        if not password_login:
            raise HTTPException(status_code=400, detail="现在只能用公司账号登录，直接把网址发给同事就行")
        made = invites.create(role=body.role, days=body.days, max_uses=body.max_uses, actor_id=lead["user_id"])
        event(request, "admin.invite_create", user_id=lead["user_id"], target=made["invite_id"], detail={"role": body.role, "days": body.days})
        return {**made, "items": invites.active()}

    @app.delete("/api/admin/invites/{invite_id}")
    def revoke_invite(invite_id: str, request: Request) -> dict[str, Any]:
        lead = require_lead(request, "作废邀请链接")
        try:
            invites.revoke(invite_id)
        except InviteError as exc:
            raise http(exc) from exc
        event(request, "admin.invite_revoke", user_id=lead["user_id"], target=invite_id)
        return {"items": invites.active()}

    # 令牌放在请求体里，不进网址：访问日志里不会留下能用的链接

    @app.post("/api/invites/look")
    def look_invite(body: InviteTokenBody) -> dict[str, Any]:
        try:
            return invites.look(body.token)
        except InviteError as exc:
            raise http(exc) from exc

    @app.post("/api/invites/register")
    def register_by_invite(body: InviteRegisterBody, request: Request, response: Response) -> dict[str, Any]:
        if not password_login:
            raise HTTPException(status_code=403, detail="请使用公司账号登录")
        try:
            out = invites.register(body.token, username=body.username, display_name=body.display_name, password=body.password)
        except InviteError as exc:
            raise http(exc) from exc
        uid = out["user_id"]
        set_session(response, auth.issue_session(uid))
        event(request, "register_by_invite", user_id=uid, detail={"role": out["role"], "invited_by": out["invited_by"]})
        auth.notify([out["invited_by"]], kind="account", title=f"{body.display_name.strip()} 通过邀请链接加入了")
        user = auth.get_user(uid) or {}
        return {"user": {**{k: user[k] for k in ("user_id", "display_name", "role")}, "guide": auth.guide(uid)}}
