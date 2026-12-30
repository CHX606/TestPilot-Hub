"""在后台把一次“找 bug”跑完、存好、告诉发起的人。跑成什么样都要有个交代。"""

from __future__ import annotations

import logging
from typing import Any

import httpx

from back.core.http_client import shared_ssl_context
from back.core.target_profile import TargetProfile
from back.execution.login import BEARER
from back.execution.probe import replay
from back.execution.web_probe import replay_web
from back.infrastructure.persistence.hunt_store import HuntStore
from back.workflows.bug_hunt import BugHunter

log = logging.getLogger(__name__)


def answers(url: str) -> bool:
    """被测系统现在有没有人应。返回什么都行，只要有回应。"""
    try:
        httpx.get(url.split("?")[0], timeout=5.0, verify=shared_ssl_context(), trust_env=False)
        return True
    except httpx.HTTPError:
        return False


def _replay(f: dict[str, Any], kind: str, profile: TargetProfile, tokens: dict[str, str], web: Any) -> dict[str, Any]:
    racy, got = any(int(s.get("parallel") or 1) > 1 for s in f["steps"]), {}
    for _ in range(5 if racy else 1):
        got = replay_web(web, f["steps"], f["checks"], shot=True) if kind == "web" else replay(profile.base_url, tokens, f["steps"], f["checks"], style=profile.auth or BEARER)
        if got["error"] or got["failed"]:
            break
    return got


def check_again(f: dict[str, Any], profile: TargetProfile, tokens: dict[str, str]) -> dict[str, Any]:
    """重放一遍。这条好了，再看并进来的那几条：它们只是像，不一定是同一处代码，有一条还在就不能算修好。"""
    web = profile.web_target(tokens) if f["kind"] == "web" else None
    if f["kind"] == "web" and not web:
        return {"error": "还没有配置网页地址和网页账号", "failed": []}
    got, unsure = _replay(f, f["kind"], profile, tokens, web), []
    if got["error"] or got["failed"]:
        return got
    for twin in f["twins"]:
        again = _replay(twin, f["kind"], profile, tokens, web) if twin.get("checks") else {"error": "没有存检查条件", "failed": []}
        if again["error"]:
            unsure.append(twin["title"])
        elif again["failed"]:
            return {"error": "", "failed": again["failed"], "twin": twin["title"]}
    return {**got, "unsure": unsure}


def _save(hunts: HuntStore, tenant: str, hunt_id: str, kind: str, out: dict[str, Any]) -> int:
    for i, (b, shot) in enumerate(zip(out["bugs"], out["shots"])):
        twins = [{k: d[k] for k in ("title", "steps", "checks", "trace", "failed", "reason")} for d in out["dropped"] if d["same_as"] == i]
        hunts.add(tenant_id=tenant, hunt_id=hunt_id, bug={**b, "twins": twins}, kind=kind, shot=shot)
    rejected = [d for d in out["dropped"] if d["same_as"] is None]
    for d in rejected:  # 评审也会判错：完整留着，页面上能看到理由、能捡回来
        hunts.add(tenant_id=tenant, hunt_id=hunt_id, bug=d, kind=kind, status="REJECTED")
    return len(rejected)


def run_hunt(hunts: HuntStore, auth: Any, *, tenant: str, hunt_id: str, kind: str, hunter: BugHunter, creator: str) -> None:
    try:
        out = hunter.run()
        rejected = _save(hunts, tenant, hunt_id, kind, out)
        found = len(out["bugs"])
        hunts.finish(hunt_id, status="STOPPED" if hunter.stopped else "DONE", summary={
            "found": found, "critical": sum(b["severity"] == "critical" and not b["unsure"] for b in out["bugs"]), "rejected": rejected,
            **{k: out[k] for k in ("requests", "tokens", "cached_tokens", "seconds", "rules_tested", "rules_untested", "clues", "troubles")}})
        title = f"找 bug 跑完了，但没测全：发现 {found} 个问题" if out["troubles"] else f"找 bug 完成：发现 {found} 个问题"
        body = "；".join(out["troubles"]) or "、".join(b["title"] for b in out["bugs"][:3]) or "这次没有发现和文档对不上的地方"
    except Exception as exc:  # noqa: BLE001
        log.exception("找 bug 中断：%s", hunt_id)
        error = str(exc) or type(exc).__name__
        hunts.finish(hunt_id, status="FAILED", error=error)
        title, body = "找 bug 没跑完", _rescued(hunts, tenant, hunt_id, error)
    auth.notify([creator], kind="hunt_done", ref_id=hunt_id, title=title, body=body[:300])


def _rescued(hunts: HuntStore, tenant: str, hunt_id: str, error: str) -> str:
    saved = hunts.rescue(tenant, hunt_id)
    return error + (f"。已经复现的 {saved} 个问题先放进了看板，还没评审，请人工确认" if saved else "")


def tell_interrupted(hunts: HuntStore, auth: Any) -> None:
    """后端重启后：上次没跑完的标成中断，已经复现的捞回来，并告诉发起的人。"""
    for h in hunts.close_interrupted():
        auth.notify([h["creator_id"]], kind="hunt_done", ref_id=h["hunt_id"], title="找 bug 没跑完", body=_rescued(hunts, h["tenant_id"], h["hunt_id"], h["error"])[:300])
