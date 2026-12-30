"""变异评测：TestPilot 生成的测试到底能抓住多少种真实 bug。

旧的端到端评测把要抓的 bug 直接写进了需求（等于告诉了答案），这里改成：
1. 只给模块级需求（像产品经理平时那样描述，不写具体错误码），让 TestPilot 结合知识库生成 5 个 API 套件 + 1 个 UI 套件；
2. 健康版本上每个套件连跑 3 次：失败就是误报（或不稳定）；
3. 依次打开被测应用里的 20 个单点缺陷（tests/test_target_mutants.py 已证明每个都能被抓到），
   每个缺陷下跑全部套件（零 Token）：任一套件变红即“抓到”；
4. 每个抓到的缺陷取一次失败运行做 AI 分诊，看是否判为 REAL_BUG；健康版误报的运行也做分诊；
5. UI 改版：打开 ui_refactor_v2，看分诊是否判为 SCRIPT_STALE、自愈后是否转绿。

用法：
    .venv/Scripts/python.exe -m benchmarks.run_mutation_eval            # 真模型
    .venv/Scripts/python.exe -m benchmarks.run_mutation_eval --offline  # 不调模型，只验证流程
输出：benchmarks/results/phase4_mutation_eval.json
"""

from __future__ import annotations

import argparse
import asyncio
from datetime import UTC, datetime
import json
from pathlib import Path
import re
import time
from typing import Any

import httpx

from back.core.llm import get_llm_config
from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.generation_graph import TestGenerationWorkflow
from back.workflows.triage_healing_graph import FailureTriageWorkflow
from benchmarks.run_e2e_workflows import _start_target_app
from target_demo_app.app import KNOWN_MUTANTS

ROOT_DIR = Path(__file__).resolve().parents[1]
RESULT_PATH = ROOT_DIR / "benchmarks" / "results" / "phase4_mutation_eval.json"
HEALTHY_REPEATS = 3

# 模块级需求：只说要测什么范围，不说具体错误码和 bug；细节由 TestPilot 自己去知识库（PRD / OpenAPI / 历史缺陷）里找。
SUITES = [
    {
        "key": "doc_access",
        "title": "文档访问权限回归",
        "requirement": "文档访问权限：机密、团队、公开三种可见性下，不同角色和部门的成员分别能不能读取文档详情，"
                       "文档列表里应该看到哪些文档，只读访客能做什么、不能做什么。",
        "expect": ["read_confidential_leak", "read_team_cross_dept", "guest_create_doc", "list_leaks_confidential"],
    },
    {
        "key": "doc_lifecycle",
        "title": "文档编辑与生命周期回归",
        "requirement": "文档编辑与生命周期：多人同时编辑同一文档时的冲突处理，草稿、发布、归档之间允许和禁止的状态流转，"
                       "谁可以修改别人的文档，单个删除和批量删除（含混有他人文档的情况）以及删除后的访问。",
        "expect": ["patch_ignores_version", "archived_editable", "draft_to_archived", "non_owner_edit",
                   "deleted_doc_readable", "batch_delete_no_owner_check"],
    },
    {
        "key": "comment_share",
        "title": "评论与外部分享回归",
        "requirement": "评论和外部分享：评论内容的安全校验、哪些角色可以发表评论；哪些文档允许创建对外分享链接、哪些不允许。",
        "expect": ["comment_xss_allowed", "comment_guest_allowed", "share_confidential_allowed", "share_draft_allowed"],
    },
    {
        "key": "sheet_io",
        "title": "数据表导入导出回归",
        "requirement": "数据表导入导出：重复提交同一批导入时的处理，导入数据的合法性校验（金额范围、单元格内容安全），"
                       "以及别人导出我的数据表时敏感信息的保护。",
        "expect": ["import_negative_amount", "import_formula_allowed", "import_idempotency_broken", "export_unmasked_phone"],
    },
    {
        "key": "admin_ops",
        "title": "管理后台与维护模式回归",
        "requirement": "管理后台：审计日志只有谁能查看；管理员开启只读维护模式后，普通成员和管理员分别还能做哪些写操作。",
        "expect": ["audit_logs_open", "maintenance_ignored"],
    },
]
UI_SUITE = {
    "key": "ui_create_doc",
    "title": "工作台新建文档 UI 回归",
    "requirement": "Web 工作台 /app 页面：新建一篇团队文档（标题带 tp_run_prefix）并确认保存，页面提示创建成功。",
}

_FAILED = re.compile(r"^FAILED (\S+)", re.M)


def _failed_cases(run: dict[str, Any]) -> list[str]:
    text = f"{run.get('stdout') or ''}\n{run.get('stderr') or ''}"
    return sorted({m.split("::")[-1] for m in _FAILED.findall(text)})


def _set_target(url: str, *, mutants: list[str] | None = None, ui_v2: bool = False) -> None:
    r = httpx.put(f"{url}/api/v1/target-config", timeout=5.0, json={
        "bug_idor_enabled": False, "bug_concurrent_import": False, "ui_refactor_v2": ui_v2, "mutants": mutants or []})
    r.raise_for_status()


async def run_eval(*, live: bool, ui: bool) -> dict[str, Any]:
    started = time.perf_counter()
    db_file = ROOT_DIR / "data" / "eval_mutation_hub.db"
    target_db = ROOT_DIR / "data" / "eval_mutation_target.db"
    for f in (db_file, target_db):
        f.unlink(missing_ok=True)

    knowledge = TestKnowledgeService()
    corpus = knowledge.ingest_default_bundle(ROOT_DIR / "resources" / "knowledge", tenant_id="default", reset_first=True)
    store = TestPilotStore(db_path=db_file)
    out: dict[str, Any] = {
        "benchmark": "phase4_mutation_eval",
        "measured_at": datetime.now(UTC).isoformat(),
        "llm_model": get_llm_config()["model"] if live else "offline-templates",
        "live_llm": live,
        "knowledge_corpus": corpus,
        "mutant_count": len(KNOWN_MUTANTS),
        "suites": [],
    }

    with _start_target_app(target_db) as target_url:
        pool = AccountPoolService("redis://127.0.0.1:16379/0", namespace="tp_eval_mut")
        await pool.reset_namespace()
        await pool.seed_accounts(clear_leases=True)
        runner = DeterministicRegressionRunner(
            store=store, account_pool=pool, isolation=TestIsolationCoordinator(pool, target_base_url=target_url))
        gen_wf = TestGenerationWorkflow(knowledge_service=knowledge, store=store, runner=runner)
        triage_wf = FailureTriageWorkflow(knowledge_service=knowledge, store=store, runner=runner)

        # 1. 生成并审批入库
        suites: list[dict[str, Any]] = []
        for spec in SUITES:
            g = await gen_wf.generate(title=spec["title"], requirement_input=spec["requirement"], target_type="api",
                                      role_required="member_a", creator_id="qa_eval", run_smoke_check=True,
                                      use_live_llm=live)
            sid = g["suite"]["suite_id"]
            store.review_suite(sid, action="approve", reviewer_id="qa_lead_eval", expected_version=1)
            rec = {"key": spec["key"], "suite_id": sid, "expect": spec["expect"],
                   "generation_ms": g["generation_ms"], "generation_tokens": g["tokens_used"],
                   "smoke_passed": g["smoke_passed"], "cases": g["valid_cases_count"]}
            suites.append(rec)
            print(f"[生成] {spec['key']:14s} 用例 {rec['cases']:2d}  冒烟 {'通过' if rec['smoke_passed'] else '失败'}  "
                  f"{rec['generation_tokens']} tokens  {rec['generation_ms'] / 1000:.1f}s", flush=True)

        # 2. 健康版本连跑：看误报
        _set_target(target_url)
        false_alarm_runs: list[tuple[dict[str, Any], dict[str, Any]]] = []
        for rec in suites:
            runs = [await runner.run_suite(rec["suite_id"]) for _ in range(HEALTHY_REPEATS)]
            rec["healthy_runs"] = HEALTHY_REPEATS
            rec["healthy_failures"] = sum(1 for r in runs if not r["passed"])
            rec["healthy_failed_cases"] = sorted({c for r in runs for c in _failed_cases(r)})
            rec["healthy_run_ms_mean"] = round(sum(r["duration_ms"] for r in runs) / len(runs), 1)
            false_alarm_runs += [(rec, r) for r in runs if not r["passed"]]
        print(f"[健康] 误报运行 {len(false_alarm_runs)}/{len(suites) * HEALTHY_REPEATS}", flush=True)

        # 3. 逐个打开缺陷
        mutants: list[dict[str, Any]] = []
        for name, desc in KNOWN_MUTANTS.items():
            _set_target(target_url, mutants=[name])
            caught_by: dict[str, list[str]] = {}
            first_fail: dict[str, Any] | None = None
            owner = next((s["key"] for s in suites if name in s["expect"]), None)
            for rec in suites:
                r = await runner.run_suite(rec["suite_id"])
                # 健康时就红的套件不算“抓到”，只认新出现的失败用例
                new_fails = sorted(set(_failed_cases(r)) - set(rec["healthy_failed_cases"]))
                if not r["passed"] and new_fails:
                    caught_by[rec["key"]] = new_fails
                    if first_fail is None or rec["key"] == owner:
                        first_fail = r
            m = {"mutant": name, "description": desc, "owner_suite": owner,
                 "caught": bool(caught_by), "caught_by": caught_by}
            if first_fail is not None:
                tri = await triage_wf.triage(first_fail["run_id"], use_live_llm=live)
                m["triage"] = tri["classification"]
                m["triage_tokens"] = int(tri.get("tokens_used") or 0)
            mutants.append(m)
            print(f"[缺陷] {name:28s} {'抓到' if m['caught'] else '漏掉'}  {sorted(caught_by)}  分诊={m.get('triage', '-')}", flush=True)
        _set_target(target_url)

        # 4. 健康版误报的分诊：理想是不判成 REAL_BUG（或者至少能看出是测试本身的问题）
        false_alarm_triage = []
        for rec, r in false_alarm_runs[:5]:
            tri = await triage_wf.triage(r["run_id"], use_live_llm=live)
            false_alarm_triage.append({"suite": rec["key"], "classification": tri["classification"],
                                       "failed_cases": _failed_cases(r)})

        # 5. UI 改版自愈
        ui_result: dict[str, Any] | None = None
        if ui:
            g = await gen_wf.generate(title=UI_SUITE["title"], requirement_input=UI_SUITE["requirement"], target_type="ui",
                                      role_required="member_a", creator_id="qa_eval", run_smoke_check=True, use_live_llm=live)
            sid = g["suite"]["suite_id"]
            store.review_suite(sid, action="approve", reviewer_id="qa_lead_eval", expected_version=1)
            v1 = await runner.run_suite(sid)
            _set_target(target_url, ui_v2=True)
            v2 = await runner.run_suite(sid)
            ui_result = {"generation_tokens": g["tokens_used"], "smoke_passed": g["smoke_passed"],
                         "v1_passed": v1["passed"], "v2_before_heal_passed": v2["passed"]}
            if not v2["passed"]:
                tri = await triage_wf.triage(v2["run_id"], use_live_llm=live)
                prop = tri.get("healing_proposal")
                ui_result.update(triage=tri["classification"], heal_sandbox_verified=bool(prop and prop["sandbox_verified"]),
                                 heal_tokens=int(prop["tokens_used"]) if prop else 0)
                if prop and prop["sandbox_verified"]:
                    store.review_healing_proposal(prop["proposal_id"], action="approve", reviewer_id="qa_lead_eval",
                                                  expected_version=1, target_version="v2.0")
                ui_result["v2_after_heal_passed"] = (await runner.run_suite(sid))["passed"]
            _set_target(target_url)
            print(f"[UI] {ui_result}", flush=True)
        await pool.close()

    caught = [m for m in mutants if m["caught"]]
    healthy_total = sum(s["healthy_runs"] for s in suites)
    out["suites"] = suites
    out["mutants"] = mutants
    out["false_alarm_triage"] = false_alarm_triage
    out["ui_self_healing"] = ui_result
    tokens = (sum(s["generation_tokens"] for s in suites) + sum(m.get("triage_tokens", 0) for m in mutants)
              + (ui_result or {}).get("generation_tokens", 0) + (ui_result or {}).get("heal_tokens", 0))
    out["summary"] = {
        "mutation_score": f"{len(caught)}/{len(mutants)}",
        "mutation_score_rate": round(len(caught) / len(mutants), 4),
        "caught_by_intended_suite": sum(1 for m in caught if m["owner_suite"] in m["caught_by"]),
        "missed": [m["mutant"] for m in mutants if not m["caught"]],
        "healthy_false_alarm_runs": f"{sum(s['healthy_failures'] for s in suites)}/{healthy_total}",
        "suites_green_on_healthy": sum(1 for s in suites if s["healthy_failures"] == 0),
        "triage_real_bug_on_caught": f"{sum(1 for m in caught if m.get('triage') == 'REAL_BUG')}/{len(caught)}",
        "generated_cases_total": sum(s["cases"] for s in suites),
        "tokens_total": tokens,
        "wall_seconds": round(time.perf_counter() - started, 1),
    }
    return out


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--offline", action="store_true", help="不调用模型，用离线模板生成，只验证评测流程")
    ap.add_argument("--no-ui", action="store_true", help="跳过 UI 改版自愈")
    ap.add_argument("--output", default="")
    args = ap.parse_args()
    result = asyncio.run(run_eval(live=not args.offline, ui=not args.no_ui))
    path = Path(args.output) if args.output else (
        RESULT_PATH if not args.offline else RESULT_PATH.with_name("phase4_mutation_eval_offline.json"))
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False, indent=1))
    print(f"[done] 结果写入 {path}")


if __name__ == "__main__":
    main()
