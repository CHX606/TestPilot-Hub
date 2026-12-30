"""生成质量把关（2026-12 变异评测发现的问题）：
- 全是 skip / 没有断言的空壳测试不能算通过；
- 健康系统上就失败的测试先逐个修，修不好单独隔离，不能让整个套件一直红；
- 从没通过过的测试失败时，分诊判为“测试待修”，不开缺陷单。
"""

from __future__ import annotations

import json
from pathlib import Path
import re

from langchain_core.messages import AIMessage
import pytest

from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.workflows import generation_graph
from back.workflows.generation_graph import TestGenerationWorkflow
from back.workflows.script_quality import (
    audit_script,
    collect_test_functions,
    failed_tests,
    merge_functions,
    remove_functions,
)
from back.workflows.triage_healing_graph import FailureTriageWorkflow
from tests.test_phase3_workflows import _live_target_server

GOOD = '''def test_tc_01_guest_cannot_create(tp_http, tp_tokens, tp_run_prefix):
    r = tp_http.post("/api/v1/documents", headers={"Authorization": f"Bearer {tp_tokens['readonly_guest']}"},
                     json={"title": f"{tp_run_prefix}_g", "content": "x"})
    assert r.status_code == 403
'''
SKIP = '''def test_tc_02_pending(tp_http, tp_tokens, tp_run_prefix):
    pytest.skip("证据不足，待研发确认")
'''
WRONG = '''def test_tc_03_wrong_expectation(tp_http, tp_tokens, tp_run_prefix):
    r = tp_http.get("/api/v1/documents/doc_seed_admin_secret", headers={"Authorization": f"Bearer {tp_tokens['member_b']}"})
    assert r.status_code == 200
'''


def test_audit_finds_empty_tests() -> None:
    code = "import pytest\n\n\n" + GOOD + "\n\n" + SKIP + "\n\ndef test_no_assert(tp_http):\n    tp_http.get('/x')\n"
    audit = audit_script(code)
    assert set(audit.empty_tests) == {"test_tc_02_pending", "test_no_assert"}
    cleaned = remove_functions(code, set(audit.empty_tests))
    assert set(collect_test_functions(cleaned)) == {"test_tc_01_guest_cannot_create"}


def test_merge_replaces_and_appends() -> None:
    merged, touched = merge_functions(GOOD + "\n\n" + WRONG, WRONG.replace("== 200", "== 403") + "\n\ndef test_new():\n    assert True\n")
    assert touched == ["test_tc_03_wrong_expectation", "test_new"]
    assert "== 403" in merged and "== 200" not in merged and "def test_tc_01_guest_cannot_create" in merged


def test_failed_tests_parsing() -> None:
    out = "FAILED test_deterministic_case.py::test_a - assert 1\nERROR test_deterministic_case.py::test_b\nPASSED x"
    assert failed_tests(out) == ["test_a", "test_b"]


class _FakeLLM:
    def __init__(self, replies: list) -> None:
        self.replies = replies

    def invoke(self, messages):  # noqa: ANN001, ANN201
        reply = self.replies.pop(0)
        if callable(reply):
            reply = reply(messages[-1].content)
        return AIMessage(content=json.dumps(reply, ensure_ascii=False),
                         usage_metadata={"input_tokens": 10, "output_tokens": 5, "total_tokens": 15})


@pytest.mark.asyncio
async def test_empty_and_unfixable_tests_are_isolated(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def first_draft(prompt: str) -> dict:
        cid = re.search(r"chunk_id=(\S+)", prompt).group(1)
        cases = [
            {"case_id": f"TC-0{i}", "title": t, "endpoint": "POST /api/v1/documents", "expected_result": "...",
             "evidence_chunk_ids": [cid], "test_function": fn}
            for i, (t, fn) in enumerate([("访客不能创建", "test_tc_01_guest_cannot_create"),
                                          ("待确认", "test_tc_02_pending"),
                                          ("写错的期望", "test_tc_03_wrong_expectation")], start=1)
        ]
        return {"cases": cases, "assumptions_and_questions": [], "script_code": "import pytest\n\n\n" + GOOD + "\n\n" + SKIP + "\n\n" + WRONG}

    full_script = "import pytest\n\n\n" + GOOD + "\n\n" + SKIP + "\n\n" + WRONG
    # 依次：列规则、覆盖评审（无遗漏）、写代码（3 条一批）、两轮修复
    replies = [first_draft, {"cases": []}, {"script_code": full_script}, {"script_code": WRONG}, {"script_code": WRONG}]
    fake = _FakeLLM(replies)
    monkeypatch.setattr(generation_graph, "build_chat_model", lambda **_kw: fake)
    monkeypatch.setattr(generation_graph, "is_llm_configured", lambda: True)

    tenant = "gen_quality_it"
    knowledge = TestKnowledgeService()
    knowledge.ingest_default_bundle(Path(__file__).resolve().parents[1] / "resources" / "knowledge", tenant_id=tenant, reset_first=True)
    store = TestPilotStore(db_path=tmp_path / "hub.db")
    with _live_target_server(tmp_path / "target.db") as target_url:
        pool = AccountPoolService("redis://127.0.0.1:16379/0", namespace="tp_genq_it")
        await pool.reset_namespace()
        await pool.seed_accounts(clear_leases=True)
        runner = DeterministicRegressionRunner(store=store, account_pool=pool,
                                               isolation=TestIsolationCoordinator(pool, target_base_url=target_url))
        res = await TestGenerationWorkflow(knowledge_service=knowledge, store=store, runner=runner).generate(
            title="质量门禁", requirement_input="文档权限：只读访客不能创建文档", tenant_id=tenant, use_live_llm=True)

        suite = res["suite"]
        assert not replies, "应依次用掉：列规则、覆盖评审、写代码、两轮修复"
        assert set(collect_test_functions(suite["script_code"])) == {"test_tc_01_guest_cannot_create"}
        assert res["smoke_passed"] is True and res["valid_cases_count"] == 1
        questions = "\n".join(suite["assumptions_and_questions"])
        assert "空壳门禁" in questions and "test_tc_02_pending" in questions
        assert "试跑没过" in questions and "写错的期望" in questions

        # 从没通过过的测试失败：判为测试待修，不开缺陷单
        broken = store.create_suite({
            "tenant_id": tenant, "creator_id": "qa_alice", "title": "写错的套件", "requirement_input": "x",
            "target_type": "api", "role_required": "member_a", "cases": [], "assumptions_and_questions": [],
            "evidence_chunks": [], "script_code": WRONG, "smoke_passed": False, "smoke_output": "", "tokens_used": 0,
            "generation_ms": 0.0,
        })
        run = await runner.run_suite(broken["suite_id"])
        assert run["passed"] is False
        tri = await FailureTriageWorkflow(knowledge_service=knowledge, store=store, runner=runner).triage(
            run["run_id"], tenant_id=tenant, use_live_llm=False)
        assert tri["classification"] == "TEST_DEFECT" and tri["defect_report"] is None
        assert store.get_regression_run(run["run_id"])["triage_status"] == "TEST_DEFECT"
        await pool.close()


def test_assertions_inside_helpers_count() -> None:
    code = (
        "def assert_error(r, status):\n    assert r.status_code == status\n\n\n"
        "def expect_forbidden(r):\n    assert_error(r, 403)\n\n\n"
        "def test_uses_helper(tp_http):\n    expect_forbidden(tp_http.get('/x'))\n\n\n"
        "def test_really_empty(tp_http):\n    tp_http.get('/x')\n"
    )
    assert set(audit_script(code).empty_tests) == {"test_really_empty"}


def test_fstring_expression_in_path_is_a_parameter() -> None:
    from langchain_core.documents import Document

    from back.knowledge.retrieval.grounding import validate_generation_grounding

    contract = [Document(page_content="GET /api/v1/documents/{doc_id}", metadata={"chunk_id": "api-1"})]
    script = 'def test_missing(tp_http):\n    r = tp_http.get(f"/api/v1/documents/{uuid.uuid4()}")\n    assert r.status_code == 404\n'
    audit = validate_generation_grounding(test_cases=[], script_code=script, retrieved_docs=contract, known_openapi_docs=contract)
    assert audit.ungrounded_endpoints == []
    bad = script.replace("/api/v1/documents/", "/api/v1/made-up/")
    assert validate_generation_grounding(test_cases=[], script_code=bad, retrieved_docs=contract,
                                         known_openapi_docs=contract).ungrounded_endpoints
    # 花括号里是带引号的下标表达式，后面还有一段路径：整段要读完，不能截在 { 后面把 /export 丢掉
    sheet = [Document(page_content="GET /api/v1/sheets/{sheet_id}/export", metadata={"chunk_id": "api-2"})]
    call = "def test_export(tp_http, data):\n    r = tp_http.get(f\"/api/v1/sheets/{data['sheet_id']}/export\")\n    assert r.status_code == 200\n"
    assert validate_generation_grounding(test_cases=[], script_code=call, retrieved_docs=sheet,
                                         known_openapi_docs=sheet).ungrounded_endpoints == []


def test_batch_merge_keeps_shared_helpers() -> None:
    first = "def auth(t, r):\n    return {'Authorization': t[r]}\n\n\ndef test_a(tp_tokens):\n    assert auth(tp_tokens, 'admin')\n"
    second = ("LIMIT = 3\n\n\ndef auth(t, r):\n    return {}\n\n\n"
              "def test_b(tp_tokens):\n    assert auth(tp_tokens, 'admin') and LIMIT == 3\n")
    merged, touched = merge_functions(first, second, keep_existing_helpers=True)
    assert touched == ["test_b"]
    assert "return {'Authorization': t[r]}" in merged and "return {}" not in merged
    assert "LIMIT = 3" in merged and set(collect_test_functions(merged)) == {"test_a", "test_b"}


def test_whole_script_repair_never_drops_tests(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    """收集阶段就报错（看不出哪个函数）时整份交给模型改；模型只回了片段，也不能把原有测试弄丢。"""
    script = "BASE = undefined_name\n\n\n" + GOOD
    fragment = "BASE = '/api/v1'\n"
    monkeypatch.setattr(generation_graph, "build_chat_model", lambda **_kw: _FakeLLM([{"script_code": fragment}]))
    wf = TestGenerationWorkflow.__new__(TestGenerationWorkflow)
    tokens, candidate, bugs = wf._repair_failing_tests(
        script, "ERROR test_deterministic_case.py - NameError: name 'undefined_name' is not defined",
        {"http_snapshots": []}, {"retrieved_docs": [], "known_openapi_docs": [], "valid_cases": [], "target_type": "api"})
    assert candidate is not None and bugs == {}
    assert set(collect_test_functions(candidate)) == {"test_tc_01_guest_cannot_create"}
    assert "BASE = '/api/v1'" in candidate or "undefined_name" in candidate


def test_real_bugs_are_reported_not_rewritten_away(monkeypatch: pytest.MonkeyPatch) -> None:
    """被测系统本来就有毛病时，抓到它的测试不能被改到通过；但说系统有 bug 要抄得出文档原文。"""
    from langchain_core.documents import Document

    softened = GOOD.replace("== 403", "in (201, 403)")
    out = "FAILED test_x.py::test_tc_01_guest_cannot_create - assert 201 == 403"
    state = {"retrieved_docs": [Document(page_content="### 权限\n只读访客 不能创建文档，返回 403。", metadata={"chunk_id": "c1"})],
             "known_openapi_docs": [], "valid_cases": [], "target_type": "api"}
    wf = TestGenerationWorkflow.__new__(TestGenerationWorkflow)

    def judge(rule: str) -> tuple:
        reply = {"system_bugs": [{"test": "test_tc_01_guest_cannot_create", "rule": rule, "reason": "访客创建成功了"}], "script_code": softened}
        monkeypatch.setattr(generation_graph, "build_chat_model", lambda **_kw: _FakeLLM([reply]))
        return wf._repair_failing_tests("import pytest\n\n\n" + GOOD, out, {"http_snapshots": []}, state)

    _, candidate, bugs = judge("只读访客不能创建文档")
    assert "访客创建成功了" in bugs["test_tc_01_guest_cannot_create"] and "不能创建文档" in bugs["test_tc_01_guest_cannot_create"]
    assert candidate is None or "in (201, 403)" not in candidate  # 顺手改软的断言不收
    assert judge("访客应该收到短信通知")[2] == {}  # 文档里没有这句话：不算


def test_mixed_failures_still_count_as_regression() -> None:
    """套件里混着一直红的测试时，新冒出来的失败仍是被测系统退化，不能整体判成测试待修。"""
    from back.workflows.triage_healing_graph import _never_passed_tests

    class _Store:
        def __init__(self, runs):  # noqa: ANN001
            self.runs = runs

        def list_regression_runs(self, *, suite_id, limit):  # noqa: ANN001, ANN201
            return self.runs

    suite = {"suite_id": "s1", "smoke_passed": False}
    healthy = {"run_id": "r0", "passed": False, "exit_code": 1, "stdout": "FAILED t.py::test_always_red - x", "stderr": ""}
    now = {"run_id": "r1", "passed": False, "exit_code": 1, "stdout": "FAILED t.py::test_always_red\nFAILED t.py::test_new_break", "stderr": ""}
    assert _never_passed_tests(_Store([healthy, now]), now, suite) == []
    only_red = {"run_id": "r2", "passed": False, "exit_code": 1, "stdout": "FAILED t.py::test_always_red", "stderr": ""}
    assert _never_passed_tests(_Store([healthy, only_red]), only_red, suite) == ["test_always_red"]


def test_unavailable_imports_are_dropped() -> None:
    """2026-12-17 第 8 轮评测：脚本 import fcntl（Windows 没有）让整份脚本收集失败、23 个测试全部跑不起来。"""
    from back.workflows.script_quality import drop_unavailable_imports

    code = (
        "import os, no_such_mod_xyz as nm\n"
        "from no_such_pkg_xyz.sub import thing\n"
        "import httpx\n\n\n"
        "def test_a(tp_http):\n    assert os.sep\n"
    )
    cleaned, dropped = drop_unavailable_imports(code)
    assert sorted(dropped) == ["no_such_mod_xyz", "no_such_pkg_xyz.sub"]
    assert "import os\n" in cleaned and "import httpx" in cleaned
    assert "no_such" not in cleaned and "def test_a" in cleaned
    same = "import os\n\n\ndef test_b():\n    assert os.sep\n"
    assert drop_unavailable_imports(same) == (same, [])
