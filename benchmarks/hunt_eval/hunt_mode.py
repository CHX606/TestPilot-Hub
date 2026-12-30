"""找 bug 评测里“探索”这一组：跑完后用步骤重放判分，不靠模型。"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

from back.execution.probe import replay
from back.workflows.api_spec import compact_spec
from back.workflows.bug_hunt import BugHunter
from back.workflows.hunt_model import Ask

RESULTS_DIR = Path(__file__).resolve().parents[1] / "results"


def score(url: str, exam: Any, tokens: dict[str, str], finding: dict[str, Any], planted: list[str]) -> dict[str, Any]:
    racy = any(int(s.get("parallel") or 1) > 1 for s in finding["steps"])

    def red(bugs: list[str]) -> bool:
        switch(exam, bugs)
        return any(replay(url, tokens, finding["steps"], finding["checks"])["failed"] for _ in range(4 if racy else 1))

    if red([]):
        return {"false_alarm": True, "hits": []}
    return {"false_alarm": False, "hits": [b for b in planted if red([b])]}


def switch(exam: Any, names: list[str]) -> None:
    with exam.W.lock:
        exam.W.bugs = set(names)
        exam.W.reset()


async def hunt_and_score(url: str, bugs: list[str], prd: str, raw: Path | None = None, exam_name: str = "booking", ask: Ask | None = None) -> dict[str, Any]:
    """跑一轮再判分。raw：判分前先存一份，判分出问题时不用重新花钱跑模型。"""
    from benchmarks.run_hunt_eval import exam_parts

    exam, roles, spec = exam_parts(exam_name)
    switch(exam, bugs)
    hunter = BugHunter(base_url=url, roles=roles, docs=prd, spec=compact_spec(spec), ask=ask, on_event=lambda m: print(m, flush=True))
    out = await asyncio.to_thread(hunter.run)
    if raw:
        raw.write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    for f in [*out["bugs"], *out["dropped"]]:
        f["score"] = await asyncio.to_thread(score, url, exam, {r: t for r, _, t in roles}, f, list(exam.BUGS))
    found = sorted({b for f in out["bugs"] for b in f["score"]["hits"] if b in bugs})
    lost = sorted({b for f in out["dropped"] for b in f["score"]["hits"] if b in bugs} - set(found))
    for f in out["bugs"]:
        tag = "误报" if f["score"]["false_alarm"] else ",".join(f["score"]["hits"]) or "？（单独打开任何一个都不红）"
        print(f"  [{f['severity']}] {f['title']}  → {tag}", flush=True)
    return {"found": found, "false_alarms": sum(f["score"]["false_alarm"] for f in out["bugs"]), "judge_lost": lost,
            "unexplained": [f["title"] for f in out["bugs"] if not f["score"]["false_alarm"] and not f["score"]["hits"]],
            "unsure": sum(bool(f.get("unsure")) for f in out["bugs"]), "false_unsure": sum(f["score"]["false_alarm"] and bool(f.get("unsure")) for f in out["bugs"]),
            "reported": len(out["bugs"]), "tokens": out["tokens"], "cached_tokens": out.get("cached_tokens", 0), "tokens_by_task": out.get("tokens_by_task", {}), "requests": out["requests"], "seconds": out["seconds"],
            "detail": out, "guards": found}


async def run_hunt_mode(url: str, bugs: list[str], _store: Any, args: Any) -> dict[str, Any]:
    from benchmarks.grok_cli import grok_ask
    from benchmarks.run_hunt_eval import knowledge_docs

    return await hunt_and_score(url, bugs, knowledge_docs()[0], RESULTS_DIR / f"hunt_raw_{args.tag or 'last'}_{len(bugs)}_{bugs[0]}.json", ask=grok_ask if args.grok else None)
