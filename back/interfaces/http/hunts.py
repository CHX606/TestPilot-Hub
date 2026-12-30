"""探索找 bug：开始、停止、查看进度；对发现的问题确认、忽略、复测。"""

from __future__ import annotations

from contextlib import nullcontext
import threading
from typing import Any

from fastapi import HTTPException, Request, Response
from pydantic import BaseModel, Field

from back.core.llm import is_llm_configured
from back.core.target_profile import TargetProfile, load_profile
from back.execution.code_tree import CodeError, CodeTree
from back.execution.web_window import browser
from back.interfaces.http.bug_suite import BugSuite
from back.interfaces.http.hunt_report import render
from back.interfaces.http.hunt_work import answers, check_again, run_hunt, tell_interrupted
from back.interfaces.http.systems import SystemId
from back.interfaces.http.target_login import settle_login
from back.infrastructure.persistence.hunt_store import OPEN_STATES, HuntStore
from back.workflows.api_spec import shrink_chunks
from back.workflows.bug_hunt import BugHunter
from back.workflows.code_clues import locate
from back.workflows.hunt_judge import source_of
from back.workflows.hunt_model import Model
from back.workflows.team_tips import team_tips
from back.workflows.web_hunt import WebHunter

DOC_LIMIT = 40_000  # 资料超过这么长就按重点检索，不整份塞给模型
WEB_SPEC_LIMIT = 12_000  # 测网页时接口说明只用来造数据，每一轮都要带着，写短点省下用量去点页面
DEPTH = {"quick": (4, 400_000), "normal": (7, 1_500_000), "deep": (11, 4_000_000)}  # 每组轮数、Token 上限
RUNNING: dict[str, BugHunter] = {}


class HuntBody(BaseModel):
    focus: str = Field(default="", max_length=500, description="重点测什么；留空就全测")
    depth: str = Field(default="normal", pattern="^(quick|normal|deep)$")
    kind: str = Field(default="api", pattern="^(api|web)$", description="api 直接调接口，web 打开浏览器操作网页")
    use_code: bool = Field(default=True, description="填了代码目录时，要不要先看代码找疑点")


class OwnerBody(BaseModel):
    owner: str = Field(default="", max_length=80, description="负责人账号，留空是取消指派")


class RegressionBody(BaseModel):
    on: bool


class FindingBody(BaseModel):
    status: str = Field(pattern="^(OPEN|CONFIRMED|IGNORED|FIXED)$")
    note: str = Field(default="", max_length=500)


def role_tokens(profile: TargetProfile) -> list[tuple[str, str, str]]:
    if profile.custom:
        return [(r.role, r.description, r.token) for r in profile.roles]
    from target_demo_app.app import SEED_ACCOUNTS

    first: dict[str, str] = {}
    for a in SEED_ACCOUNTS:
        first.setdefault(a["role"], f"tok_{a['username']}_seed")
    return [(r.role, r.description, first.get(r.role, "")) for r in profile.roles]


def gather_docs(knowledge: Any, focus: str, tenant_id: str, *, spec_limit: int = DOC_LIMIT) -> tuple[str, str]:
    """（需求和历史缺陷, 接口）。"""
    chunks = knowledge.list_chunks(tenant_id=tenant_id)
    text = lambda c: str(c.get("content") or c.get("page_content") or c.get("text") or "")  # noqa: E731
    kind = lambda c: str((c.get("metadata") or c).get("doc_type") or "")  # noqa: E731
    apis = [text(c) for c in chunks if kind(c) == "openapi"]
    others = [text(c) for c in chunks if kind(c) != "openapi"]
    if sum(map(len, others)) + sum(map(len, apis)) > DOC_LIMIT and focus:
        docs = knowledge.retrieve(focus, tenant_id=tenant_id, top_k=30, max_per_section=4).documents
        apis = [d.page_content for d in docs if d.metadata.get("doc_type") == "openapi"]
        others = [d.page_content for d in docs if d.metadata.get("doc_type") != "openapi"]
    return "\n\n".join(others), "\n\n".join(shrink_chunks(apis, spec_limit))


def cut_docs(docs: str, spec: str) -> tuple[str, str, str]:
    """（需求, 接口, 要告诉用户的话）。放不下就截断，但必须说出来：AI 没看到的规则既测不到，也可能误报。"""
    long = [f"{name}有 {len(t):,} 字，只看了前 {DOC_LIMIT:,} 字" for name, t in (("需求文档", docs), ("接口文档", spec)) if len(t) > DOC_LIMIT]
    note = "资料太长：" + "；".join(long) + "。没看到的规则测不到，也可能误报，建议填“重点测什么”分几次测" if long else ""
    return docs[:DOC_LIMIT], spec[:DOC_LIMIT], note


def register(app: Any, *, store: Any, knowledge: Any, auth: Any, me: Any, require_lead: Any, event: Any) -> tuple[HuntStore, BugSuite]:
    hunts = HuntStore(store)
    tell_interrupted(hunts, auth)

    def recheck(f: dict[str, Any], profile: TargetProfile, by: str) -> str:
        """重放一遍：还在返回 OPEN / CONFIRMED，好了返回 FIXED。步骤跑不下去的（比如接口改了）保持原样并说明。"""
        got = check_again(f, profile, {r: t for r, _, t in role_tokens(profile)})
        status = hunts.save_check(f, got, by=by)
        if got.get("shot") and not got["error"]:
            hunts.save_shot(f["finding_id"], got["shot"])
        return status

    def recheck_many(todo: list[dict[str, Any]], system: str, by: str) -> list[str]:
        profile = load_profile(store, system)
        with browser() if any(f["kind"] == "web" for f in todo) else nullcontext():  # 共用一个浏览器，不用每个都重新启动
            return [recheck(f, profile, by) for f in todo]

    bugs = BugSuite(store, hunts, recheck_many)

    def work(system: str, hunt_id: str, hunter: BugHunter, creator: str, kind: str) -> None:
        try:
            run_hunt(hunts, auth, tenant=system, hunt_id=hunt_id, kind=kind, hunter=hunter, creator=creator)
        finally:
            RUNNING.pop(hunt_id, None)

    @app.post("/api/hunts")
    def start_hunt(body: HuntBody, request: Request, system: SystemId) -> dict[str, Any]:
        user = me(request)
        if not is_llm_configured():
            raise HTTPException(status_code=400, detail="还没有配置大模型，不能开始")
        profile = load_profile(store, system)
        docs, spec, cut_note = cut_docs(*gather_docs(knowledge, body.focus.strip(), system, spec_limit=WEB_SPEC_LIMIT if body.kind == "web" else DOC_LIMIT))
        roles = role_tokens(profile)
        web = profile.web_target({r: t for r, _, t in roles}) if body.kind == "web" else None
        if body.kind == "web" and not web:
            raise HTTPException(status_code=400, detail="还不能测网页：请先在“运行环境”填网页地址，并给至少一个角色填网页账号和密码")
        if body.kind == "web" and not docs:
            raise HTTPException(status_code=400, detail="还没有需求文档，AI 不知道页面怎样才算对，请先在“知识库”上传")
        if body.kind == "api" and not spec:
            raise HTTPException(status_code=400, detail="还没有接口文档，请先在“知识库”上传 OpenAPI")
        if not answers(web.web_url if web else profile.base_url):
            raise HTTPException(status_code=400, detail="现在连不上被测系统，先确认它已经启动、地址没填错")
        login = settle_login(store, knowledge, profile, tenant_id=system)
        if login and web:
            web.login = login
        elif login and len(login.lost) == len(roles):  # 一个都登录不上：现在就停，别花钱去测一堆 401
            raise HTTPException(status_code=400, detail=login.trouble())
        if body.focus.strip():
            docs = f"这次重点测：{body.focus.strip()}\n（和重点无关的规则可以不测）\n\n{docs}"
        try:
            code = CodeTree(profile.code_dir) if body.use_code and profile.code_dir else None
        except CodeError as exc:
            raise HTTPException(status_code=400, detail=f"{exc}。可以在“运行环境”改，或者这次先不看代码") from exc
        known = hunts.findings(system, statuses=("OPEN", "CONFIRMED", "IGNORED"), limit=1000)
        hid = hunts.start(tenant_id=system, creator_id=user["user_id"], focus=body.focus.strip(), depth=body.depth, kind=body.kind,
                          target_url=web.web_url if web else profile.base_url)
        if hid is None:
            raise HTTPException(status_code=409, detail="已经有一次在跑了，等它结束或先停掉")
        for note in filter(None, (cut_note, login.trouble() if login else "")):
            hunts.event(hid, note)
        turns, budget = DEPTH[body.depth]
        common = {"code": code, "roles": roles, "docs": docs, "spec": spec, "max_turns": turns, "token_budget": budget,
                  "known": [f["title"] for f in known], "tips": team_tips(store, system), "on_event": lambda m: hunts.event(hid, m),
                  "on_found": lambda f: hunts.stash(hid, f.public(), kind=body.kind, shot=f.shot)}
        hunter = WebHunter(target=web, **common) if web else BugHunter(base_url=profile.base_url, login=login, **common)
        RUNNING[hid] = hunter
        threading.Thread(target=work, args=(system, hid, hunter, user["user_id"], body.kind), daemon=True, name=hid).start()
        event(request, "hunt_start", user_id=user["user_id"], target=profile.base_url, detail={"depth": body.depth, "kind": body.kind})
        return hunts.get(hid) or {}

    @app.get("/api/hunts")
    def list_hunts(system: SystemId) -> dict[str, Any]:
        return {"items": hunts.list(system)}

    @app.post("/api/hunts/{hunt_id}/stop")
    def stop_hunt(hunt_id: str, request: Request) -> dict[str, Any]:
        user, h = me(request), hunts.get(hunt_id)
        if not h:
            raise HTTPException(status_code=404, detail="没有这次记录")
        if h["creator_id"] != user["user_id"]:
            require_lead(request, "停掉别人开始的任务")
        if hunter := RUNNING.get(hunt_id):
            hunter.stop()
            hunts.event(hunt_id, "正在停下，已经复现的问题会照常评审和保存")
        return hunts.get(hunt_id) or {}

    @app.get("/api/findings")
    def list_findings(system: SystemId) -> dict[str, Any]:
        return {"items": hunts.findings(system)}

    def must(finding_id: str) -> dict[str, Any]:
        f = hunts.finding(finding_id)
        if not f:
            raise HTTPException(status_code=404, detail="没有这个问题")
        return f

    @app.post("/api/findings/recheck")
    def recheck_all(request: Request, system: SystemId) -> dict[str, Any]:
        """把还没修好的全部重放一遍，不用模型、不花钱。开发说修好了，点一下就知道。"""
        user, todo = me(request), hunts.findings(system, statuses=OPEN_STATES)
        after = recheck_many(todo, system, user["user_id"])
        return {"checked": len(todo), "fixed": after.count("FIXED"), "items": hunts.findings(system)}

    @app.get("/api/findings/{finding_id}/source")
    def finding_source(finding_id: str) -> dict[str, Any]:
        """依据那句话在资料里的原文和上下文。"""
        f = must(finding_id)
        return {"source": source_of(f["rule"], knowledge.list_chunks(tenant_id=f["tenant_id"]))}

    @app.post("/api/findings/{finding_id}/locate")
    def locate_finding(finding_id: str, request: Request) -> dict[str, Any]:
        """在代码里找是哪几行造成的。要用一次模型，花费很小。"""
        user, f = me(request), must(finding_id)
        profile = load_profile(store, f["tenant_id"])
        if not profile.code_dir:
            raise HTTPException(status_code=400, detail="还没填代码目录，请测试负责人先在“运行环境”里填")
        if not is_llm_configured():
            raise HTTPException(status_code=400, detail="还没有配置大模型，不能看代码")
        model = Model()
        try:
            code = locate(CodeTree(profile.code_dir), f, model.json)
        except CodeError as exc:
            raise HTTPException(status_code=400, detail=str(exc)) from exc
        event(request, "finding_locate", user_id=user["user_id"], target=finding_id, detail={"tokens": model.tokens})
        if code is None:
            raise HTTPException(status_code=502, detail=model.why() if not model.answered else "看完代码没找到能对上的地方，可以再试一次，或者检查代码目录是不是这个系统的")
        hunts.save_code(finding_id, {**code, "by": user["user_id"], "tokens": model.tokens})
        return must(finding_id)

    @app.get("/api/findings/{finding_id}/shot")
    def finding_shot(finding_id: str) -> Response:
        image = hunts.shot(finding_id)
        if not image:
            raise HTTPException(status_code=404, detail="这个问题没有截图")
        return Response(image, media_type="image/jpeg", headers={"Cache-Control": "private, no-cache"})

    @app.post("/api/findings/{finding_id}/recheck")
    def recheck_one(finding_id: str, request: Request) -> dict[str, Any]:
        f = must(finding_id)
        recheck(f, load_profile(store, f["tenant_id"]), me(request)["user_id"])
        return must(finding_id)

    @app.post("/api/findings/{finding_id}")
    def handle_finding(finding_id: str, body: FindingBody, request: Request) -> dict[str, Any]:
        user, f = me(request), must(finding_id)
        if body.status == "IGNORED" and not body.note.strip():
            raise HTTPException(status_code=400, detail="写一句为什么不算问题，下次就不会再报")
        hunts.set_status(finding_id, body.status, by=user["user_id"], note=body.note.strip())
        if f["in_regression"]:
            bugs.sync(f["tenant_id"], user["user_id"])
        event(request, "finding_status", user_id=user["user_id"], target=finding_id, detail={"from": f["status"], "to": body.status})
        return must(finding_id)

    @app.post("/api/findings/{finding_id}/regression")
    def guard_finding(finding_id: str, body: RegressionBody, request: Request) -> dict[str, Any]:
        """加入回归，或者移出来。suite_on 是 False 表示套件被停用了，加了也不会跑。"""
        user, f = me(request), must(finding_id)
        if body.on and f["status"] not in {"CONFIRMED", "FIXED"}:
            raise HTTPException(status_code=400, detail="先确认是问题，再加入回归")
        hunts.set_regression(finding_id, body.on, by=user["user_id"])
        suite = bugs.sync(f["tenant_id"], user["user_id"])
        event(request, "finding_regression", user_id=user["user_id"], target=finding_id, detail={"on": body.on})
        return {**must(finding_id), "suite_on": suite["status"] == "APPROVED"}

    def people() -> dict[str, str]:
        return {u["user_id"]: u["display_name"] for u in auth.list_users()}

    @app.post("/api/findings/{finding_id}/owner")
    def assign_finding(finding_id: str, body: OwnerBody, request: Request) -> dict[str, Any]:
        user, f, owner = me(request), must(finding_id), body.owner.strip()
        if owner and owner not in people():
            raise HTTPException(status_code=400, detail="没有这个人")
        hunts.assign(finding_id, owner, by=user["user_id"])
        event(request, "finding_owner", user_id=user["user_id"], target=finding_id, detail={"to": owner})
        if owner and owner != user["user_id"]:
            auth.notify([owner], kind="finding_assigned", ref_id=finding_id, title="有个问题指派给你", body=f["title"])
        return must(finding_id)

    @app.get("/api/findings/report")
    def findings_report(system: SystemId) -> Response:
        """一份能直接发出去的报告。"""
        names = people()
        page = render(hunts.findings(system, limit=1000), hunts.list(system), hunts.shot, lambda u: names.get(u, u), load_profile(store, system).base_url)
        return Response(page, media_type="text/html; charset=utf-8", headers={"Content-Disposition": "attachment; filename=testpilot-report.html", "Cache-Control": "no-store"})

    return hunts, bugs
