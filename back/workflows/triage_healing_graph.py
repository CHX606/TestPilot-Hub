"""失败根因分流与无障碍树 AI 自愈工作流（Mode C — LangGraph StateGraph）。

严格执行测试工程红线（严禁篡改断言掩盖真实服务端缺陷）：
1. gather_context：聚合失败运行的退出日志、真实 HTTP 报文快照、Playwright 无障碍树快照，并从 OpenSearch 召回对应契约与历史缺陷块；
2. classify_failure：规则硬门禁 + 大模型联合诊断，严格区分：
   - REAL_BUG（服务端 5xx、越权放行 200、幂等防重失效、状态码违背契约） -> 绝对禁止修改测试脚本，自动生成结构化缺陷单；
   - SCRIPT_STALE（后端健康、仅前端 UI 改版引发的无障碍定位器文案变更） -> 进入无障碍树自愈分支；
3. propose_and_verify_healing：基于实时 aria_snapshot 生成最小定位器 Diff 补丁，校验未删减业务断言后，在隔离沙箱重跑验证转绿，最后提交人工 CAS 审批。
"""

from __future__ import annotations

import ast
import difflib
import json
import re
from time import perf_counter
from typing import Any, TypedDict

from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from back.core.llm import (
    build_chat_model,
    extract_json_object,
    extract_usage_metrics,
    is_llm_configured,
)
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.generation_graph import XPATH_BAN_RE
from back.workflows.script_quality import failed_tests


class TriageHealingState(TypedDict, total=False):
    run_id: str
    tenant_id: str
    use_live_llm: bool

    run: dict[str, Any]
    suite: dict[str, Any]
    retrieved_docs: list[Document]
    evidence_chunk_ids: list[str]
    hard_lock_real_bug: bool
    hard_lock_reason: str
    offending_http_snapshot: dict[str, Any]

    classification: str  # "REAL_BUG" | "SCRIPT_STALE" | "TEST_DEFECT"
    never_passed_tests: list[str]
    diagnosis: dict[str, Any]
    tokens_used: int
    started_at_perf: float

    defect_report: dict[str, Any] | None
    healing_proposal: dict[str, Any] | None


TRIAGE_SYSTEM_PROMPT = """你是研发质量故障根因分流专家 Agent。请根据测试运行报错、HTTP 响应快照、页面无障碍树快照与研发契约证据，判断失败属于：
- `REAL_BUG`：被测系统真实业务/安全/稳定性缺陷（例如越权请求未返回 403 却返回 200、接口抛出 500、重复提交未触发幂等防重、边界校验失效）；
- `SCRIPT_STALE`：后端服务完全正常，仅因前端页面非破坏性视觉/文案改版（如按钮或输入框无障碍名称更新）导致 Playwright 定位器超时。

请输出单个 JSON 对象：
{
  "classification": "REAL_BUG 或 SCRIPT_STALE",
  "severity": "P0 / P1 / P2",
  "root_cause_category": "idor | concurrency_idempotency | server_5xx | ui_locator_stale | contract_violation",
  "endpoint": "涉及的接口如 GET /api/v1/documents/{doc_id} 或 GET /app",
  "title": "简明准确的缺陷或定位器失效标题",
  "hypothesis": "根因分析（指出预期契约行为与实际观测行为的差异）",
  "reproduction_steps": ["复现步骤1", "复现步骤2", "复现步骤3"],
  "evidence_chunk_ids": ["引用的真实 chunk_id"]
}"""


HEAL_SYSTEM_PROMPT = """你是 Playwright 无障碍定位器自愈专家 Agent。当前前端页面进行了非破坏性文案改版（后端接口契约未变），导致旧版 UI 回归脚本中的 `get_by_role` / `get_by_label` 文案超时。

硬性红线：
1. 只能更新失效的 `get_by_role(...)` 或 `get_by_label(...)` 无障碍名称，使其精确匹配给定的【当前页面实时无障碍树快照 (aria_snapshot)】！
2. 严禁删除、注释或弱化任何 `expect(...)` 或 `assert` 业务断言！
3. 严禁引入任何 XPath（如 `xpath=`、`//`、`/html/body`）或脆弱样式类名选择器！
4. 保持测试函数签名与 Fixture 参数（`tp_page, tp_base_url, tp_tokens, tp_run_prefix`）不变。

请严格输出单个 JSON 对象：
{
  "diagnosis_rationale": "说明哪些旧定位器名称变更为哪些新无障碍名称",
  "healed_script": "完整可运行的修复后 Python 测试脚本源码"
}"""


def _count_assertions(code: str) -> int:
    return len(re.findall(r"\b(?:assert|expect)\b", code or ""))


def _detect_hard_real_bug(
    run: dict[str, Any], suite: dict[str, Any]
) -> tuple[bool, str, dict[str, Any]]:
    """防篡改硬门禁：一旦观测到 5xx、鉴权放行或纯 API 契约断言失败，强制锁定为 REAL_BUG。"""
    snapshots: list[dict[str, Any]] = list(run.get("http_snapshots") or [])
    combined_log = f"{run.get('stdout', '')}\n{run.get('stderr', '')}"

    for snap in snapshots:
        code = int(snap.get("status_code") or 0)
        url = str(snap.get("url") or "")
        if code >= 500:
            return True, f"观测到服务端 HTTP {code} 崩溃响应（{snap.get('method')} {url}）", snap

    # 检测越权放行（例如预期 403/401 实际拿到 200）
    if re.search(r"assert\s+200\s*==\s*40[13]|期望\s*40[13]\s*实际返回\s*200", combined_log):
        offending = next(
            (
                s
                for s in snapshots
                if int(s.get("status_code") or 0) == 200
                and "/documents/" in str(s.get("url") or "")
            ),
            snapshots[-1] if snapshots else {},
        )
        return True, "鉴权/越权安全断言触发：预期拦截 403/401，服务端实际放行返回 200", offending

    if suite.get("target_type") == "api":
        offending = snapshots[-1] if snapshots else {}
        return True, "后端 API 确定性契约断言未通过，禁止修改测试脚本掩盖接口行为偏差", offending

    return False, "", (snapshots[-1] if snapshots else {})


def _never_passed_tests(store: Any, run: dict[str, Any], suite: dict[str, Any]) -> list[str]:
    """这次失败的测试是否全部从来没通过过（生成时冒烟没过、之前的运行也没过）；是则返回它们，否则返回空。

    “以前通过、现在失败”才说明被测系统变坏了；从来没通过过的测试多半是测试本身写错了，
    按真缺陷开单只会制造误报（2026-12 变异评测：一个健康时就红的套件被连续误判 3 次）。"""
    failing = failed_tests(f"{run.get('stdout', '')}\n{run.get('stderr', '')}")
    if not failing or suite.get("smoke_passed"):
        return []
    prior = [r for r in store.list_regression_runs(suite_id=suite["suite_id"], limit=50) if r["run_id"] != run["run_id"]]
    if any(r.get("passed") for r in prior):
        return []
    passed_somewhere = {
        t for t in failing for r in prior
        if int(r.get("exit_code", 1)) == 1 and t not in failed_tests(f"{r.get('stdout', '')}\n{r.get('stderr', '')}")
    }
    # 只要有一个测试“以前通过、现在失败”，就是被测系统退化，照真缺陷处理；
    # 只有全部失败的测试都从没通过过，才判为测试待修（2026-12：套件里混着几个一直红的测试时，曾把真缺陷误判成测试待修）
    if passed_somewhere:
        return []
    return failing


def _rule_based_v2_locator_heal(original_script: str, aria_snapshot: str) -> tuple[str, str]:
    """当离线单测 use_live_llm=False 时，基于实时 aria_snapshot 与契约映射修复定位器。"""
    replacements = [
        ("新建团队文档", "创建协作空间文档"),
        ("导入数据表", "批量上传表格"),
        ("文档标题", "空间文档名称"),
        ("确认保存", "立即创建"),
    ]
    healed = original_script
    applied: list[str] = []
    for old_txt, new_txt in replacements:
        if old_txt in healed and (new_txt in aria_snapshot or not aria_snapshot):
            healed = healed.replace(old_txt, new_txt)
            applied.append(f"`{old_txt}` -> `{new_txt}`")
    rationale = (
        "依据失败现场实时无障碍树快照与 PRD 5.1 改版契约，定位器无障碍名称已对齐更新："
        + (", ".join(applied) if applied else "无变更")
    )
    return healed, rationale


class FailureTriageWorkflow:
    """回归失败根因分流与无障碍定位器自愈工作流。"""

    __test__ = False

    def __init__(
        self,
        *,
        knowledge_service: TestKnowledgeService,
        store: TestPilotStore,
        runner: DeterministicRegressionRunner,
    ) -> None:
        self.knowledge = knowledge_service
        self.store = store
        self.runner = runner
        self.graph = self._build_graph()

    def _build_graph(self):
        builder = StateGraph(TriageHealingState)
        builder.add_node("gather_context", self._node_gather_context)
        builder.add_node("classify_failure", self._node_classify_failure)
        builder.add_node("create_defect_ticket", self._node_create_defect_ticket)
        builder.add_node("propose_and_verify_healing", self._node_propose_and_verify_healing)
        builder.add_node("flag_test_defect", self._node_flag_test_defect)

        builder.add_edge(START, "gather_context")
        builder.add_edge("gather_context", "classify_failure")
        builder.add_conditional_edges(
            "classify_failure",
            self._route_after_classify,
            {
                "REAL_BUG": "create_defect_ticket",
                "SCRIPT_STALE": "propose_and_verify_healing",
                "TEST_DEFECT": "flag_test_defect",
            },
        )
        builder.add_edge("create_defect_ticket", END)
        builder.add_edge("flag_test_defect", END)
        builder.add_edge("propose_and_verify_healing", END)
        return builder.compile()

    def _node_gather_context(self, state: TriageHealingState) -> dict[str, Any]:
        started = perf_counter()
        run = self.store.get_regression_run(state["run_id"])
        if not run:
            raise ValueError(f"未找到回归运行记录：{state['run_id']}")
        if run["passed"]:
            raise ValueError(f"运行记录 {state['run_id']} 已通过，无需故障分流")

        suite = self.store.get_suite(run["suite_id"])
        if not suite:
            raise ValueError(f"未找到关联测试套件：{run['suite_id']}")

        hard_bug, reason, offending_snap = _detect_hard_real_bug(run, suite)

        # 构建针对性诊断检索词
        err_excerpt = (run.get("stdout", "") + " " + run.get("stderr", ""))[-450:]
        if suite["target_type"] == "ui" and not hard_bug:
            search_q = f"{suite['title']} Web 协作工作台 /app V2 改版 无障碍按钮定位器 文案变更"
        else:
            snap_hint = f"{offending_snap.get('method', '')} {offending_snap.get('url', '')} {offending_snap.get('status_code', '')}"
            search_q = f"{suite['title']} {snap_hint} {err_excerpt[:180]}"

        trace = self.knowledge.retrieve(
            search_q,
            tenant_id=state.get("tenant_id") or "default",
            top_k=4,
            enable_rewrite=True,
            max_per_section=2,
            enable_rerank=True,
        )
        chunk_ids = [
            str(d.metadata.get("chunk_id"))
            for d in trace.documents
            if d.metadata.get("chunk_id")
        ]
        return {
            "run": run,
            "suite": suite,
            "retrieved_docs": trace.documents,
            "evidence_chunk_ids": chunk_ids,
            "hard_lock_real_bug": hard_bug,
            "hard_lock_reason": reason,
            "never_passed_tests": _never_passed_tests(self.store, run, suite),
            "offending_http_snapshot": offending_snap,
            "tokens_used": 0,
            "started_at_perf": started,
        }

    def _node_classify_failure(self, state: TriageHealingState) -> dict[str, Any]:
        run = state["run"]
        suite = state["suite"]
        hard_bug = bool(state.get("hard_lock_real_bug"))
        offending = state.get("offending_http_snapshot") or {}
        retrieved_docs = state.get("retrieved_docs") or []
        valid_cids = set(state.get("evidence_chunk_ids") or [])
        use_live = state.get("use_live_llm", True) and is_llm_configured()

        tokens_used = int(state.get("tokens_used") or 0)
        diagnosis: dict[str, Any] = {}

        never_passed = list(state.get("never_passed_tests") or [])
        if never_passed:
            # 测试本身从没通过过：不调模型、不开缺陷单，交给测试负责人修测试
            return {
                "classification": "TEST_DEFECT",
                "tokens_used": tokens_used,
                "diagnosis": {
                    "classification": "TEST_DEFECT",
                    "severity": "P2",
                    "root_cause_category": "test_defect",
                    "endpoint": "",
                    "title": f"[测试待修] {suite['title']}：{', '.join(never_passed)} 从未通过",
                    "hypothesis": "这些测试在生成冒烟和之前的运行里都没有通过过，更可能是测试本身写错或规则理解有误，而不是被测系统退化。",
                    "reproduction_steps": [f"重新运行套件 {suite['title']}，查看 {', '.join(never_passed)} 的断言与报文"],
                    "evidence_chunk_ids": list(state.get("evidence_chunk_ids") or [])[:2],
                },
            }

        if use_live:
            llm = build_chat_model(task_id=f"triage-{run['run_id']}", temperature=0.0)
            evidence_txt = "\n\n".join(
                f"[{d.metadata.get('chunk_id')}] {d.page_content[:500]}" for d in retrieved_docs
            )
            prompt = (
                f"【套件标题】{suite['title']} (类型: {suite['target_type']})\n"
                f"【硬门禁预检】hard_lock_real_bug={hard_bug} ({state.get('hard_lock_reason', '')})\n"
                f"【Pytest 失败输出】\n{(run.get('stdout', '') + chr(10) + run.get('stderr', ''))[-2000:]}\n\n"
                f"【关键 HTTP 快照】\n{json.dumps((run.get('http_snapshots') or [])[-5:], ensure_ascii=False)}\n\n"
                f"【页面实时无障碍树快照 (aria_snapshot)】\n{(run.get('aria_snapshot') or '无')[:1500]}\n\n"
                f"【知识库契约与历史缺陷证据】\n{evidence_txt}"
            )
            ai_msg = llm.invoke(
                [SystemMessage(content=TRIAGE_SYSTEM_PROMPT), HumanMessage(content=prompt)]
            )
            tokens_used += extract_usage_metrics(ai_msg).total_tokens
            try:
                diagnosis = extract_json_object(str(ai_msg.content))
            except Exception:
                diagnosis = {}

        # 应用防掩盖硬门禁：任何服务端异常或 API 契约违背一律强制 REAL_BUG
        if hard_bug:
            classification = "REAL_BUG"
        else:
            raw_cls = str(diagnosis.get("classification") or "").upper()
            if raw_cls in {"REAL_BUG", "SCRIPT_STALE"}:
                classification = raw_cls
            elif suite["target_type"] == "ui" and run.get("aria_snapshot"):
                classification = "SCRIPT_STALE"
            else:
                classification = "REAL_BUG"

        cited = [
            c for c in (diagnosis.get("evidence_chunk_ids") or []) if c in valid_cids
        ] or list(valid_cids)[:2]

        combined_out = f"{run.get('stdout', '')}\n{run.get('stderr', '')}"
        default_cat = (
            "server_5xx"
            if int(offending.get("status_code") or 0) >= 500
            else (
                "idor"
                if "403" in combined_out or "IDOR" in combined_out.upper()
                else ("ui_locator_stale" if classification == "SCRIPT_STALE" else "concurrency_idempotency")
            )
        )
        normalized_diag = {
            "classification": classification,
            "severity": str(diagnosis.get("severity") or ("P0" if default_cat in {"idor", "server_5xx"} else "P1")),
            "root_cause_category": str(diagnosis.get("root_cause_category") or default_cat),
            "endpoint": str(
                diagnosis.get("endpoint")
                or (
                    f"{offending.get('method', 'GET')} {offending.get('url', '')}"
                    if offending
                    else ("GET /app" if suite["target_type"] == "ui" else "API")
                )
            ),
            "title": str(
                diagnosis.get("title")
                or (
                    f"[自动捕获缺陷] {suite['title']} — {state.get('hard_lock_reason') or '违反接口契约'}"
                    if classification == "REAL_BUG"
                    else f"[UI 定位器改版失效] {suite['title']}"
                )
            ),
            "hypothesis": str(
                diagnosis.get("hypothesis")
                or state.get("hard_lock_reason")
                or "前端页面无障碍控件名称发生非破坏性更新，后端契约正常。"
            ),
            "reproduction_steps": list(
                diagnosis.get("reproduction_steps")
                or [
                    f"1. 从 Redis 账号池借出角色账号 {run.get('account_leased')}",
                    f"2. 使用隔离前缀 {run.get('run_prefix')} 执行套件 {suite['title']}",
                    f"3. 观测实际响应或界面状态：{state.get('hard_lock_reason') or '定位器匹配超时'}",
                ]
            ),
            "evidence_chunk_ids": cited,
        }
        return {
            "classification": classification,
            "diagnosis": normalized_diag,
            "tokens_used": tokens_used,
        }

    def _route_after_classify(self, state: TriageHealingState) -> str:
        cls = state.get("classification")
        return cls if cls in {"REAL_BUG", "TEST_DEFECT"} else "SCRIPT_STALE"

    def _node_flag_test_defect(self, state: TriageHealingState) -> dict[str, Any]:
        self.store.update_run_triage_status(state["run"]["run_id"], "TEST_DEFECT")
        return {"defect_report": None, "healing_proposal": None}

    def _node_create_defect_ticket(self, state: TriageHealingState) -> dict[str, Any]:
        run = state["run"]
        suite = state["suite"]
        diag = state["diagnosis"]
        defect = self.store.create_defect_report(
            {
                "run_id": run["run_id"],
                "suite_id": suite["suite_id"],
                "title": diag["title"],
                "severity": diag["severity"],
                "root_cause_category": diag["root_cause_category"],
                "endpoint": diag["endpoint"],
                "hypothesis": diag["hypothesis"],
                "reproduction_steps": diag["reproduction_steps"],
                "http_snapshot": state.get("offending_http_snapshot") or {},
                "evidence_chunk_ids": diag["evidence_chunk_ids"],
                "tokens_used": int(state.get("tokens_used") or 0),
            }
        )
        self.store.update_run_triage_status(run["run_id"], "REAL_BUG")
        return {"defect_report": defect, "healing_proposal": None}

    async def _node_propose_and_verify_healing(self, state: TriageHealingState) -> dict[str, Any]:
        run = state["run"]
        suite = state["suite"]
        diag = state["diagnosis"]
        original_script = suite["script_code"]
        aria_snapshot = run.get("aria_snapshot") or ""
        tokens_used = int(state.get("tokens_used") or 0)
        use_live = state.get("use_live_llm", True) and is_llm_configured()

        healed_script = ""
        rationale = ""

        if use_live:
            llm = build_chat_model(task_id=f"heal-{run['run_id']}", temperature=0.0)
            evidence_txt = "\n\n".join(
                f"[{d.metadata.get('chunk_id')}] {d.page_content[:500]}"
                for d in (state.get("retrieved_docs") or [])
            )
            heal_prompt = (
                f"【原测试脚本 (v{suite['version']})】\n```python\n{original_script}\n```\n\n"
                f"【Pytest 报错日志】\n{(run.get('stdout', '') + chr(10) + run.get('stderr', ''))[-1800:]}\n\n"
                f"【当前页面实时无障碍树快照 (aria_snapshot)】\n```yaml\n{aria_snapshot[:2500]}\n```\n\n"
                f"【关联 PRD 契约证据】\n{evidence_txt}"
            )
            ai_msg = llm.invoke(
                [SystemMessage(content=HEAL_SYSTEM_PROMPT), HumanMessage(content=heal_prompt)]
            )
            tokens_used += extract_usage_metrics(ai_msg).total_tokens
            parsed = extract_json_object(str(ai_msg.content))
            healed_script = str(parsed.get("healed_script") or "").strip()
            rationale = str(parsed.get("diagnosis_rationale") or "").strip()

        if not healed_script:
            healed_script, rationale = _rule_based_v2_locator_heal(original_script, aria_snapshot)

        # 安全护栏校验：禁止语法错误、禁止 XPath、禁止删减业务断言
        ast.parse(healed_script)
        if XPATH_BAN_RE.search(healed_script):
            raise ValueError("自愈补丁违规引入 XPath，已被安全门禁拦截")
        if _count_assertions(healed_script) < _count_assertions(original_script):
            raise ValueError("自愈补丁删减了原有断言数量，违反防掩盖安全红线")

        diff_lines = list(
            difflib.unified_diff(
                original_script.splitlines(keepends=True),
                healed_script.splitlines(keepends=True),
                fromfile=f"a/suite_{suite['suite_id']}_v{suite['version']}.py",
                tofile=f"b/suite_{suite['suite_id']}_healed.py",
            )
        )
        unified_diff = "".join(diff_lines)

        # 在隔离沙箱针对当前真实靶机自动重跑验证补丁是否转绿
        verify_start = perf_counter()
        verify_exec = await self.runner.execute_script_raw(
            script_code=healed_script,
            role_required=suite["role_required"],
            exclusive_env=bool(suite["exclusive_env"]),
            holder_id=f"heal-sandbox:{run['run_id']}",
            tenant_id=suite["tenant_id"],
        )
        verify_ms = round((perf_counter() - verify_start) * 1000.0, 2)
        total_heal_ms = round(
            (perf_counter() - float(state.get("started_at_perf") or verify_start)) * 1000.0, 2
        )

        proposal = self.store.create_healing_proposal(
            {
                "run_id": run["run_id"],
                "suite_id": suite["suite_id"],
                "base_suite_version": suite["version"],
                "failure_summary": diag["title"],
                "diagnosis_rationale": rationale or diag["hypothesis"],
                "aria_snapshot": aria_snapshot,
                "evidence_chunk_ids": diag["evidence_chunk_ids"],
                "original_script": original_script,
                "healed_script": healed_script,
                "unified_diff": unified_diff,
                "sandbox_verified": bool(verify_exec["passed"]),
                "sandbox_verify_ms": verify_ms,
                "sandbox_output": (verify_exec["stdout"] + "\n" + verify_exec["stderr"]).strip(),
                "tokens_used": tokens_used,
                "healing_ms": total_heal_ms,
            }
        )
        self.store.update_run_triage_status(run["run_id"], "HEALING_PROPOSED")
        return {"defect_report": None, "healing_proposal": proposal}

    async def triage(
        self,
        run_id: str,
        *,
        tenant_id: str = "default",
        use_live_llm: bool = True,
    ) -> dict[str, Any]:
        final_state = await self.graph.ainvoke(
            {
                "run_id": run_id,
                "tenant_id": tenant_id,
                "use_live_llm": use_live_llm,
            }
        )
        return {
            "run_id": run_id,
            "classification": final_state["classification"],
            "diagnosis": final_state["diagnosis"],
            "tokens_used": final_state.get("tokens_used", 0),
            "defect_report": final_state.get("defect_report"),
            "healing_proposal": final_state.get("healing_proposal"),
        }
