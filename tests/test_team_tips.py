"""团队经验：按系统分开；审核通过的才给 AI；AI 找 bug 时逐条记账，但评审看不到。"""

from __future__ import annotations

from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from back.infrastructure.persistence.hub_store import EVERY_SYSTEM, TestPilotStore
from back.workflows import generation_graph
from back.workflows.team_tips import HINT, MAX_TIPS, team_tips
from tests.test_bug_hunt import CAPACITY, DONE, _hunt
from tests.test_probe import BOOK, url  # noqa: F401
from tests.test_systems import _body, hub  # noqa: F401
from tests.test_phase4_http_api import _login

TIP = "【经验】越权要查子接口：评论接口以前漏过"


def _note(store: TestPilotStore, title: str, tenant: str, *, tier: str = "pending_review", approve: bool = True) -> None:
    n = store.create_experience_note({"title": title, "content": "内容\n第二行", "tenant_id": tenant, "tier": tier, "owner_id": "qa_lin"})
    if approve:
        store.review_experience_note(n["note_id"], action="approve", reviewer_id="qa_lead_zhou")


def test_only_approved_ones_of_this_system_or_shared(tmp_path: Path) -> None:
    s = TestPilotStore(db_path=tmp_path / "t.db")
    _note(s, "商城的", "shop")
    _note(s, "都适用", EVERY_SYSTEM)
    _note(s, "别的系统", "crm")
    _note(s, "没审核", "shop", approve=False)
    _note(s, "私人", "shop", tier="personal", approve=False)
    assert sorted(team_tips(s, "shop")) == ["【经验】商城的：内容 第二行", "【经验】都适用：内容 第二行"]
    assert team_tips(s, "default") == ["【经验】都适用：内容 第二行"]
    for i in range(MAX_TIPS + 5):
        _note(s, f"第 {i} 条", "many")
    assert len(team_tips(s, "many")) == MAX_TIPS and "第 24 条" in team_tips(s, "many")[0]


def test_api_keeps_systems_apart(hub: Any) -> None:  # noqa: F811
    c, _ = hub
    lead, qa = _login(c, "qa_lead_zhou"), _login(c, "qa_alice")
    shop = c.post("/api/systems", headers=lead, json=_body("http://127.0.0.1:9/shop", "商城")).json()["id"]
    at = {**qa, "X-System": shop}
    new = lambda title, **kw: c.post("/api/experiences", headers=at, json={"title": title, "content": "说明说明", **kw}).json()  # noqa: E731
    assert new("只给商城")["tenant_id"] == shop and new("大家都用", everywhere=True)["tenant_id"] == EVERY_SYSTEM
    titles = lambda h: {n["title"] for n in c.get("/api/experiences", headers=h).json()["experiences"]}  # noqa: E731
    assert {"只给商城", "大家都用"} <= titles(at) and "大家都用" in titles(qa) and "只给商城" not in titles(qa)


def test_hunt_tracks_tips_like_rules_but_judge_never_sees_them(url: str) -> None:  # noqa: F811
    tried = [{**s, "rule": "R2"} for s in BOOK]
    out, fake = _hunt(url, {"hunt-rules": [{"rules": ["人数不能超过容量"]}], "hunt-input": [{"plan": [], "steps": tried, "bugs": [CAPACITY]}, DONE],
                            "hunt-judge": [{"verdicts": [{"id": "B1", "verdict": "bug", "severity": "major", "reason": "超了"}]}]}, ["capacity_plus_one"], tips=[TIP])
    seen = dict(fake.seen)
    first = next(text for task, text in fake.seen if task == "hunt-input")
    assert f"R2 {TIP}" in first and HINT in first
    assert "经验" not in seen["hunt-judge"] and "经验" not in seen["hunt-rules"]  # 不是需求，不能拿来判对错
    assert TIP in out["rules_tested"]
    out, fake = _hunt(url, {"hunt-rules": [{"rules": ["人数不能超过容量"]}]}, [], tips=[TIP])
    assert f"R2 {TIP}" in out["rules_untested"] and TIP in next(text for task, text in fake.seen if task == "hunt-follow_up")
    _, fake = _hunt(url, {"hunt-rules": [{"rules": ["人数不能超过容量"]}]}, [])
    assert not any("经验" in text for _, text in fake.seen)  # 没有经验时提示词和原来一样


def test_generation_reads_tips(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    s = TestPilotStore(db_path=tmp_path / "g.db")
    _note(s, "商城的", "shop")
    asked: list[str] = []
    monkeypatch.setattr(generation_graph, "is_llm_configured", lambda: True)
    monkeypatch.setattr(generation_graph, "build_chat_model", lambda **_k: None)
    monkeypatch.setattr(generation_graph.TestGenerationWorkflow, "_synthesize_api_staged", staticmethod(lambda _llm, prompt, **_k: asked.append(prompt) or (0, {})))
    flow = SimpleNamespace(store=s, _synthesize_api_staged=generation_graph.TestGenerationWorkflow._synthesize_api_staged)
    for tenant in ("shop", "default"):
        generation_graph.TestGenerationWorkflow._node_synthesize_suite(flow, {"requirement_input": "测退款", "tenant_id": tenant, "target_type": "api"})
    assert "【经验】商城的" in asked[0] and HINT in asked[0] and "经验" not in asked[1]
