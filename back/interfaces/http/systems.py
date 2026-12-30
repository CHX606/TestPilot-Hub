"""被测系统：存多个，每人切自己在看的那个。

每个系统有自己的编号，问题、资料、套件都按编号分开存（各表里的 tenant_id）。页面每次请求都带上编号，
所以同事切到别的系统不会影响你，也不会出现“看着甲系统、测的是乙系统”。
"""

from __future__ import annotations

import secrets
from typing import Annotated, Any

from fastapi import Depends, Header, HTTPException, Query, Request
from opensearchpy.exceptions import OpenSearchException
from pydantic import BaseModel, Field

from back.core.target_profile import TargetProfile, TargetRole, load_profile, profile_from_json, validate_profile
from back.infrastructure.persistence.hunt_store import HuntStore
from back.interfaces.http.target_login import settle_login

DEFAULT = "default"  # 一直都在；没配置时是内置演示应用


def _current(request: Request, x_system: Annotated[str, Header()] = "", system: Annotated[str, Query()] = "") -> str:
    """这次请求说的是哪个系统。下载链接带不了请求头，就写在网址参数里。"""
    sid = x_system or system or DEFAULT
    if sid != DEFAULT and request.app.state.store.get_target_profile_json(sid) is None:
        raise HTTPException(status_code=404, detail="这个系统已经被删掉了，请刷新页面")
    return sid


SystemId = Annotated[str, Depends(_current)]


class TargetRoleBody(BaseModel):
    role: str = Field(min_length=1, max_length=32)
    description: str = Field(default="", max_length=200)
    # 留空表示沿用已经保存的令牌（页面拿不到令牌原文，不改就不用重填）
    token: str = Field(default="", max_length=4000)
    username: str = Field(default="", max_length=200)
    password: str = Field(default="", max_length=200)


class TargetProfileBody(BaseModel):
    name: str = Field(default="", max_length=40)
    base_url: str = Field(min_length=8, max_length=300)
    cleanup_path: str = Field(default="", max_length=300)
    web_url: str = Field(default="", max_length=500)
    code_dir: str = Field(default="", max_length=500)
    roles: list[TargetRoleBody] = Field(default_factory=list)


def _checked(body: TargetProfileBody, old: TargetProfile) -> TargetProfile:
    """把填的内容变成配置；没重填的令牌和密码沿用 old 里的。"""
    saved = {r.role: r for r in old.roles} if old.custom else {}
    keep = lambda r, key: getattr(r, key).strip() or getattr(saved.get(r.role.strip()), key, "")  # noqa: E731
    profile = TargetProfile(
        name=body.name.strip(),
        base_url=body.base_url.strip().rstrip("/"),
        roles=[TargetRole(r.role.strip(), r.description.strip(), keep(r, "token"), r.username.strip(), keep(r, "password") if r.username.strip() else "")
               for r in body.roles],
        cleanup_path=body.cleanup_path.strip(),
        web_url=body.web_url.strip(),
        code_dir=body.code_dir.strip(),
        custom=True,
    )
    try:
        profile.take_styles(known=old.auth)
        validate_profile(profile)
    except ValueError as exc:
        raise HTTPException(status_code=400, detail=str(exc)) from exc
    if missing := [r.role for r in profile.roles if not r.token]:
        raise HTTPException(status_code=400, detail=f"这些角色还没填登录令牌：{'、'.join(missing)}")
    return profile


def register(app: Any, *, store: Any, knowledge: Any, require_lead: Any, event: Any) -> None:
    hunts = HuntStore(store)

    def save(sid: str, profile: TargetProfile, request: Request, user_id: str) -> dict[str, Any]:
        store.set_target_profile_json(profile.to_json(), tenant_id=sid, updated_by=user_id)
        event(request, "target_profile_update", user_id=user_id, target=profile.base_url, detail={"roles": profile.role_keys})
        try:
            login = settle_login(store, knowledge, profile, tenant_id=sid)
        except OpenSearchException:  # 配置已经存好了，试登录要用的接口文档读不到，下次找 bug 前还会再试
            return {**profile.public(), "id": sid, "login": {"ok": True, "text": "资料库连不上，还没试登录"}}
        return {**profile.public(), "id": sid, "login": {"ok": not login.lost, "text": login.trouble() or ("测试角色都能登录" if login.gates else "")}}

    @app.get("/api/systems")
    def list_systems() -> dict[str, Any]:
        saved = {x["id"]: profile_from_json(x["profile"]) for x in store.list_target_profiles()}
        ordered = {DEFAULT: saved.get(DEFAULT) or load_profile(store), **saved}
        return {"items": [{"id": k, "name": p.label, "url": p.base_url, "custom": p.custom} for k, p in ordered.items()]}

    @app.post("/api/systems")
    def add_system(body: TargetProfileBody, request: Request) -> dict[str, Any]:
        user = require_lead(request, "添加被测系统")
        return save(f"sys_{secrets.token_hex(4)}", _checked(body, TargetProfile(base_url="")), request, user["user_id"])

    @app.get("/api/systems/of/{ref}")
    def system_of(ref: str) -> dict[str, Any]:
        """一条问题、一次找 bug、一个套件或修复建议属于哪个系统：从链接和提醒点进来时，先切到对的系统。"""
        healing = store.get_healing_proposal(ref) or {}
        found = hunts.finding(ref) or hunts.get(ref) or store.get_suite(healing.get("suite_id") or ref)
        if not found:
            raise HTTPException(status_code=404, detail="没有找到")
        return {"id": found["tenant_id"]}

    @app.get("/api/target/profile")
    def get_target_profile(system: SystemId) -> dict[str, Any]:
        return {**load_profile(store, system).public(), "id": system}

    @app.put("/api/target/profile")
    def put_target_profile(body: TargetProfileBody, request: Request, system: SystemId) -> dict[str, Any]:
        user = require_lead(request, "配置被测系统")
        return save(system, _checked(body, load_profile(store, system)), request, user["user_id"])

    @app.delete("/api/target/profile")
    def remove_target_profile(request: Request, system: SystemId) -> dict[str, Any]:
        """default 回到内置演示应用；别的从列表里拿掉。问题和资料留在库里，只是看不到了。"""
        user, old = require_lead(request, "删除被测系统"), load_profile(store, system)
        if any(h["status"] == "RUNNING" for h in hunts.list(system)):
            raise HTTPException(status_code=409, detail="这个系统正在找 bug，等它结束或先停掉")
        store.set_target_profile_json(None, tenant_id=system)
        event(request, "target_profile_reset", user_id=user["user_id"], target=old.base_url)
        return {**load_profile(store).public(), "id": DEFAULT}
