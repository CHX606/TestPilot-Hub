"""Phase 3 集成测试：测试生成、零模型确定性回归、真实缺陷拦截与 UI 无障碍树自愈闭环。"""

from __future__ import annotations

import asyncio
from contextlib import contextmanager
from pathlib import Path
import socket
import threading
import time
from typing import Iterator

import httpx
import pytest
import redis.asyncio as aioredis
import uvicorn

from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import OptimisticLockError, TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows.generation_graph import TestGenerationWorkflow
from back.workflows.triage_healing_graph import FailureTriageWorkflow
from target_demo_app.app import create_target_app


def _pick_free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _live_target_server(db_path: Path) -> Iterator[str]:
    port = _pick_free_port()
    app = create_target_app(db_path=db_path)
    config = uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error")
    server = uvicorn.Server(config)
    thread = threading.Thread(target=server.run, daemon=True)
    thread.start()

    base_url = f"http://127.0.0.1:{port}"
    deadline = time.time() + 10.0
    while time.time() < deadline:
        try:
            r = httpx.get(f"{base_url}/health", timeout=1.0)
            if r.status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    else:
        raise RuntimeError("测试靶机服务启动超时")

    try:
        yield base_url
    finally:
        server.should_exit = True
        thread.join(timeout=5.0)


@pytest.mark.asyncio
async def test_closed_loop_real_bug_guard_and_ui_self_healing(tmp_path: Path) -> None:
    tenant_id = "phase3_it_tenant"
    resources_dir = Path(__file__).resolve().parents[1] / "resources" / "knowledge"
    knowledge = TestKnowledgeService()
    knowledge.ingest_default_bundle(resources_dir, tenant_id=tenant_id, reset_first=True)

    store = TestPilotStore(db_path=tmp_path / "hub_test.db")
    redis_url = "redis://127.0.0.1:16379/0"

    with _live_target_server(tmp_path / "target_it.db") as target_url:
        pool = AccountPoolService(redis_url, namespace="tp_p3_it")
        await pool.reset_namespace()
        await pool.seed_accounts(clear_leases=True)
        isolation = TestIsolationCoordinator(
            pool,
            target_base_url=target_url,
        )
        runner = DeterministicRegressionRunner(
            store=store,
            account_pool=pool,
            isolation=isolation,
        )
        gen_wf = TestGenerationWorkflow(
            knowledge_service=knowledge,
            store=store,
            runner=runner,
        )
        triage_wf = FailureTriageWorkflow(
            knowledge_service=knowledge,
            store=store,
            runner=runner,
        )

        # 1. 生成 API 安全与幂等测试套件 + 三层可见性隔离与 CAS 锁校验
        draft_res = await gen_wf.generate(
            title="个人草稿私有套件",
            requirement_input="验证文档创建基本逻辑",
            target_type="api",
            visibility_tier="personal_draft",
            tenant_id=tenant_id,
            creator_id="qa_alice",
            run_smoke_check=False,
            use_live_llm=False,
        )
        assert draft_res["suite"]["status"] == "DRAFT"
        assert len(store.list_suites(tenant_id=tenant_id, viewer_id="qa_bob")) == 0
        assert len(store.list_suites(tenant_id=tenant_id, viewer_id="qa_alice")) == 1

        api_gen = await gen_wf.generate(
            title="文档越权与表格幂等核心契约回归",
            requirement_input="测试 confidential 机密文档跨部门 IDOR 越权拦截、乐观锁并发编辑与表格批量导入幂等防重及负数边界",
            target_type="api",
            role_required="member_a",
            visibility_tier="pending_review",
            tenant_id=tenant_id,
            creator_id="qa_alice",
            run_smoke_check=True,
            use_live_llm=False,
        )
        assert api_gen["grounding_passed"] is True, api_gen["suite"]["assumptions_and_questions"]
        assert api_gen["smoke_passed"] is True
        assert api_gen["valid_cases_count"] == 6
        api_suite_id = api_gen["suite"]["suite_id"]

        # Reviewer CAS 审批入库，并测试并发重复审批触发 OptimisticLockError
        approved_api = store.review_suite(
            api_suite_id,
            action="approve",
            reviewer_id="lead_chen",
            expected_version=1,
        )
        assert approved_api["status"] == "APPROVED"
        assert approved_api["version"] == 2
        with pytest.raises(OptimisticLockError):
            store.review_suite(
                api_suite_id,
                action="approve",
                reviewer_id="lead_other",
                expected_version=1,
            )

        # 2. 健康基线执行 Mode B 零模型确定性回归 -> 全绿且 Token 为 0
        healthy_run = await runner.run_suite(api_suite_id)
        assert healthy_run["passed"] is True
        assert healthy_run["llm_tokens_used"] == 0

        # 3. 注入真实服务端越权与导入 500 故障 -> 捕获失败 -> Mode C 判定 REAL_BUG 且绝不修改测试脚本
        httpx.put(
            f"{target_url}/api/v1/target-config",
            json={"bug_idor_enabled": True, "bug_concurrent_import": True, "ui_refactor_v2": False},
            timeout=5.0,
        )
        script_before_bug = store.get_suite(api_suite_id)["script_code"]
        bug_run = await runner.run_suite(api_suite_id)
        assert bug_run["passed"] is False
        assert bug_run["llm_tokens_used"] == 0

        triage_bug = await triage_wf.triage(
            bug_run["run_id"], tenant_id=tenant_id, use_live_llm=False
        )
        assert triage_bug["classification"] == "REAL_BUG"
        assert triage_bug["defect_report"] is not None
        assert triage_bug["healing_proposal"] is None
        assert store.get_suite(api_suite_id)["script_code"] == script_before_bug

        # 恢复后端健康，准备验证前端 UI V2 改版自愈闭环
        httpx.put(
            f"{target_url}/api/v1/target-config",
            json={"bug_idor_enabled": False, "bug_concurrent_import": False, "ui_refactor_v2": False},
            timeout=5.0,
        )

        # 4. 生成并审批 V1 Playwright 无障碍 UI 回归套件
        ui_gen = await gen_wf.generate(
            title="Web 协同空间新建文档 UI 无障碍回归",
            requirement_input="在 /app 页面点击新建团队文档按钮、填写文档标题并确认保存，验证提示横幅",
            target_type="ui",
            role_required="member_a",
            tenant_id=tenant_id,
            run_smoke_check=True,
            use_live_llm=False,
        )
        assert ui_gen["smoke_passed"] is True
        ui_suite_id = ui_gen["suite"]["suite_id"]
        store.review_suite(ui_suite_id, action="approve", reviewer_id="lead_chen", expected_version=1)

        ui_v1_run = await runner.run_suite(ui_suite_id)
        assert ui_v1_run["passed"] is True
        assert ui_v1_run["llm_tokens_used"] == 0

        # 5. 开启 UI_REFACTOR_V2 改版 -> V1 脚本失败并自动采集 aria_snapshot -> AI 自愈生成 Diff 且沙箱验证转绿
        httpx.put(
            f"{target_url}/api/v1/target-config",
            json={"bug_idor_enabled": False, "bug_concurrent_import": False, "ui_refactor_v2": True},
            timeout=5.0,
        )
        ui_v2_fail_run = await runner.run_suite(ui_suite_id)
        assert ui_v2_fail_run["passed"] is False
        assert "创建协作空间文档" in ui_v2_fail_run["aria_snapshot"]
        assert "空间文档名称" in ui_v2_fail_run["aria_snapshot"]

        heal_res = await triage_wf.triage(
            ui_v2_fail_run["run_id"], tenant_id=tenant_id, use_live_llm=False
        )
        assert heal_res["classification"] == "SCRIPT_STALE"
        proposal = heal_res["healing_proposal"]
        assert proposal is not None
        assert proposal["sandbox_verified"] is True
        assert "-    tp_page.get_by_role(\"button\", name=\"新建团队文档\")" in proposal["unified_diff"]
        assert "+    tp_page.get_by_role(\"button\", name=\"创建协作空间文档\")" in proposal["unified_diff"]

        # 6. Reviewer 批准自愈 Diff -> 再次执行确定性回归全绿通过 + 支持按历史版本回滚
        store.review_healing_proposal(
            proposal["proposal_id"],
            action="approve",
            reviewer_id="lead_chen",
            expected_version=1,
            target_version="v2.0",
        )
        ui_v2_healed_run = await runner.run_suite(ui_suite_id)
        assert ui_v2_healed_run["passed"] is True
        assert ui_v2_healed_run["llm_tokens_used"] == 0

        rolled = store.rollback_suite(ui_suite_id, to_version=1, operator_id="lead_chen")
        assert "新建团队文档" in rolled["script_code"]

        metrics = store.compute_efficiency_metrics(tenant_id)
        assert metrics["token_cost_metrics"]["ci_regression_tokens"] == 0
        assert metrics["false_positive_metrics"]["defect_reports_count"] == 1
        await pool.close()
