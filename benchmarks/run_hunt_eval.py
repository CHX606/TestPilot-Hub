"""找 bug 评测：被测系统一开始就带着 bug（真实用户的处境），看 TestPilot 能报出几个、误报几个。

和 run_mutation_eval 的区别：那边是先在健康版本上生成测试、再打开缺陷；这边打开缺陷之后才让它看到系统。
考题是另一个领域的系统（benchmarks/hunt_eval），文档只有需求和接口契约，不提任何 bug。

判分不靠模型：每条发现都附带能重放的检查，
- 在健康版本上也失败的 = 误报；
- 健康版本通过、单独打开某个 bug 时失败的 = 抓到了那个 bug。

用法：
    python -m benchmarks.run_hunt_eval --mode suite   # 现有“生成测试套件”流程（对照组）
    python -m benchmarks.run_hunt_eval --mode hunt    # 探索找 bug
输出：benchmarks/results/hunt_eval_<mode>.json
"""

from __future__ import annotations

import argparse
import asyncio
from collections.abc import Iterator
from contextlib import contextmanager
import json
from pathlib import Path
import re
import socket
import threading
import time
from typing import Any

import httpx
import uvicorn

from back.core.llm import get_llm_config
from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from benchmarks.hunt_eval import booking_app, stock_app
from benchmarks.hunt_eval.booking_app import BUGS, ROLES, W, app

ROOT = Path(__file__).resolve().parents[1]
RESULTS = ROOT / "benchmarks" / "results"
TENANT = "hunt_eval"

# 分成两轮，互相遮挡的（比如两种冲突判断写错）不放在同一轮
_NAMES = list(BUGS)
ROUND_A = [n for i, n in enumerate(_NAMES) if i % 2 == 0]
ROUND_B = [n for i, n in enumerate(_NAMES) if i % 2 == 1]

SUITE_REQUIREMENTS = [
    ("预订与审批", "会议室预订：时间与占用、房间限制、重复提交、审批和取消的状态流转、谁能改谁的预订。"),
    ("计费与对账", "部门计费：收费、优惠券、退款、余额与流水对账、用量报表。"),
    ("可见范围与列表", "私密预订和部门数据谁能看到，预订列表的筛选、分页和总数。"),
]


@contextmanager
def target(served: Any = app) -> Iterator[str]:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        port = s.getsockname()[1]
    server = uvicorn.Server(uvicorn.Config(served, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(100):
        try:
            httpx.get(f"{url}/openapi.json", timeout=1.0)
            break
        except httpx.HTTPError:
            time.sleep(0.05)
    try:
        yield url
    finally:
        server.should_exit = True
        t.join(timeout=5)


def switch(_url: str, names: list[str]) -> None:
    """被测系统就在本进程里：直接改开关并清空数据，不用绕一圈网络（判分要切换上千次）。"""
    with W.lock:
        W.bugs = set(names)
        W.reset()


def exam_parts(name: str) -> tuple[Any, list[tuple[str, str, str]], dict[str, Any]]:
    """（考题, 角色, 接口说明）。"""
    if name == "stock":
        return stock_app, [(u, d, t) for u, (d, t) in stock_app.USERS.items()], stock_app.swagger2()
    return booking_app, [(k, d, t) for k, (d, t) in ROLES.items()], app.openapi()


def profile(url: str) -> dict[str, Any]:
    return {"base_url": url, "custom": True, "cleanup_path": "",
            "roles": [{"role": k, "description": d, "token": t} for k, (d, t) in ROLES.items()]}


def knowledge_docs() -> tuple[str, dict[str, Any]]:
    return (ROOT / "benchmarks" / "hunt_eval" / "prd.md").read_text(encoding="utf-8"), app.openapi()


_FAILED = re.compile(r"^FAILED \S+::(test_\w+)", re.M)


async def score_script(runner: Any, url: str, script: str, reported: set[str]) -> dict[str, Any]:
    """reported：交付时就在报红的测试。返回每条抓到了哪些 bug、是不是误报。"""
    async def failing(bugs: list[str]) -> set[str]:
        switch(url, bugs)
        r = await runner.execute_script_raw(script_code=script, timeout_s=120)
        return set(_FAILED.findall(r["stdout"]))

    healthy = await failing([])
    hits: dict[str, list[str]] = {}
    for name in BUGS:
        for t in await failing([name]) - healthy:
            hits.setdefault(t, []).append(name)
    return {"false_alarms": sorted(reported & healthy), "found": {t: hits[t] for t in sorted(reported) if t in hits},
            "guards": {t: b for t, b in sorted(hits.items())}, "unexplained": sorted(reported - healthy - set(hits))}


async def run_suite_mode(url: str, bugs: list[str], runner: Any, store: Any, limit: int) -> dict[str, Any]:
    from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
    from back.workflows.generation_graph import TestGenerationWorkflow

    prd, spec = knowledge_docs()
    ks = TestKnowledgeService()
    ks.ingest_prd(prd, source_id="hunt-prd", tenant_id=TENANT, filename="prd.md")
    ks.ingest_openapi(spec, source_id="hunt-api", tenant_id=TENANT, filename="openapi.json")
    wf = TestGenerationWorkflow(knowledge_service=ks, store=store, runner=runner)
    out = {"suites": [], "tokens": 0}
    for title, req in SUITE_REQUIREMENTS[:limit]:
        switch(url, bugs)
        g = await wf.generate(title=title, requirement_input=req, tenant_id=TENANT, creator_id="qa_eval", role_required="staff_rd")
        script = g["suite"]["script_code"]
        switch(url, bugs)
        r = await runner.execute_script_raw(script_code=script, timeout_s=120)
        reported = set(_FAILED.findall(r["stdout"]))
        s = await score_script(runner, url, script, reported)
        thrown = [c.get("title") for c in g["quarantined_cases"] if str(c.get("quarantine_reason")).startswith("FAILS_ON")]
        flagged = [c.get("title") for c in g["quarantined_cases"] if c.get("quarantine_reason") == "SYSTEM_BUG"]
        out["suites"].append({"title": title, "tests": script.count("\ndef test_"), "reported": sorted(reported), **s,
                              "thrown_away_as_wrong": thrown, "flagged_as_bug": flagged, "tokens": g["tokens_used"], "seconds": round(g["generation_ms"] / 1000)})
        out["tokens"] += g["tokens_used"]
        print(f"[{title}] 报出 {len(s['found'])}，扔掉失败的测试 {len(thrown)} 条：{thrown}", flush=True)
    out["found"] = sorted({b for s in out["suites"] for bs in s["found"].values() for b in bs if b in bugs})
    out["guards"] = sorted({b for s in out["suites"] for bs in s["guards"].values() for b in bs})
    out["false_alarms"] = sum(len(s["false_alarms"]) for s in out["suites"])
    return out


async def main_async(args: argparse.Namespace) -> dict[str, Any]:
    db = ROOT / "data" / f"hunt_eval_{args.mode}.db"
    db.unlink(missing_ok=True)
    store = TestPilotStore(db_path=db)
    pool = AccountPoolService("redis://127.0.0.1:16379/0", namespace="tp_hunt_eval")
    rounds = {"A": ROUND_A, "B": ROUND_B}
    result: dict[str, Any] = {"mode": args.mode, "model": "grok-cli" if args.grok else get_llm_config()["model"], "rounds": {}}
    started = time.perf_counter()
    with target() as url:
        for t in ("default", TENANT):
            store.set_target_profile_json(profile(url), tenant_id=t)
        runner = DeterministicRegressionRunner(store=store, account_pool=pool, isolation=TestIsolationCoordinator(pool, target_base_url=url))
        for name in args.rounds.split(","):
            bugs = rounds[name]
            if args.mode == "suite":
                r = await run_suite_mode(url, bugs, runner, store, args.limit)
            else:
                from benchmarks.hunt_eval.hunt_mode import run_hunt_mode

                r = await run_hunt_mode(url, bugs, store, args)
            (RESULTS / f"hunt_eval_{args.mode}_{args.tag or 'last'}_{name}.partial.json").write_text(json.dumps(r, ensure_ascii=False, indent=1), encoding="utf-8")
            r["planted"] = len(bugs)
            r["missed"] = sorted(set(bugs) - set(r["found"]))
            result["rounds"][name] = r
            print(f"== 第 {name} 轮：找到 {len(r['found'])}/{len(bugs)}，误报 {r['false_alarms']}，{r['tokens']} tokens；漏：{r['missed']}", flush=True)
    await pool.close()
    rs = result["rounds"].values()
    result["summary"] = {"found": sum(len(r["found"]) for r in rs), "planted": sum(r["planted"] for r in rs),
                         "false_alarms": sum(r["false_alarms"] for r in rs), "tokens": sum(r["tokens"] for r in rs),
                         "seconds": round(time.perf_counter() - started)}
    return result


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["suite", "hunt"], default="hunt")
    ap.add_argument("--rounds", default="A,B")
    ap.add_argument("--limit", type=int, default=3, help="suite 模式跑几个模块")
    ap.add_argument("--tag", default="")
    ap.add_argument("--grok", action="store_true", help="hunt 模式改用本机的 grok 命令行，见 grok_cli.py")
    args = ap.parse_args()
    result = asyncio.run(main_async(args))
    path = RESULTS / f"hunt_eval_{args.mode}{'_' + args.tag if args.tag else ''}.json"
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False), f"\n[done] {path}")


if __name__ == "__main__":
    main()
