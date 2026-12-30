"""Phase 1 研发知识解析、术语改写、章节去重与证据强约束离线单元测试。"""

from __future__ import annotations

from pathlib import Path

from langchain_core.documents import Document

from back.infrastructure.search.opensearch import get_vector_store
from back.knowledge.ingestion.defect_parser import parse_defect_records
from back.knowledge.ingestion.openapi_parser import parse_openapi_spec
from back.knowledge.ingestion.prd_parser import parse_prd_markdown
from back.knowledge.retrieval.grounding import (
    normalize_endpoint_pattern,
    validate_generation_grounding,
)
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from back.knowledge.retrieval.section_dedup import deduplicate_by_section
from back.knowledge.retrieval.term_rewriter import DomainTermRewriter

RESOURCES_DIR = Path(__file__).resolve().parents[1] / "resources" / "knowledge"


def test_prd_parser_extracts_module_preconditions_and_state_transitions() -> None:
    prd_text = (RESOURCES_DIR / "workspace_sheet_prd.md").read_text(encoding="utf-8")
    docs = parse_prd_markdown(prd_text, source_id="prd-workspace", tenant_id="tenant_qa")
    assert len(docs) >= 12
    assert all(d.metadata["tenant_id"] == "tenant_qa" for d in docs)
    assert all(d.metadata["doc_type"] == "prd" for d in docs)

    lifecycle_docs = [d for d in docs if d.metadata["section_id"] == "prd-1.2"]
    assert len(lifecycle_docs) >= 1
    assert any("draft" in t for t in lifecycle_docs[0].metadata["state_transitions"])
    assert len(lifecycle_docs[0].metadata["preconditions"]) >= 1


def test_openapi_parser_resolves_refs_roles_and_error_codes() -> None:
    spec_text = (RESOURCES_DIR / "openapi_v1.yaml").read_text(encoding="utf-8")
    docs = parse_openapi_spec(spec_text, source_id="openapi-workspace-v1", tenant_id="default")
    assert len(docs) == 16

    by_op = {d.metadata["operation_id"]: d for d in docs}
    import_doc = by_op["importSheetRows"]
    assert import_doc.metadata["http_method"] == "POST"
    assert import_doc.metadata["endpoint_path"] == "/api/v1/sheets/import"
    assert "Idempotency-Key" in import_doc.metadata["request_fields"]
    assert "item_name" in import_doc.metadata["request_fields"]
    assert "amount" in import_doc.metadata["request_fields"]
    assert {"201", "400", "403", "409", "413", "422"}.issubset(
        set(import_doc.metadata["response_codes"])
    )
    assert "CSV_FORMULA_INJECTION" in import_doc.page_content


def test_defect_parser_preserves_root_cause_and_checkpoints() -> None:
    raw = (RESOURCES_DIR / "historical_defects.json").read_text(encoding="utf-8")
    docs = parse_defect_records(raw, source_id="defects-history")
    assert len(docs) == 16
    idor_doc = next(d for d in docs if d.metadata["bug_id"] == "BUG-101")
    assert idor_doc.metadata["root_cause_category"] == "idor"
    assert idor_doc.metadata["chunk_id"] == "bug:defects-history:bug-101:0"
    assert "DOC_FORBIDDEN_IDOR" in idor_doc.page_content


def test_domain_term_rewriter_bridges_colloquial_queries() -> None:
    rewriter = DomainTermRewriter()
    res = rewriter.rewrite("普通成员改参数偷看老板文档而且手抖连点两次导入表格")
    assert len(res.queries) == 3
    assert "偷看" in res.matched_terms
    assert "连点" in res.matched_terms
    joined = " ".join(res.queries)
    assert "IDOR" in joined
    assert "Idempotency-Key" in joined
    assert "/api/v1/documents/{doc_id}" in joined


def test_section_dedup_caps_repeated_chunks_from_same_section() -> None:
    candidates = [
        Document(
            page_content=f"prd chunk {i}",
            metadata={"source_id": "prd-workspace", "section_id": "prd-1.1", "chunk_id": f"c{i}"},
        )
        for i in range(5)
    ] + [
        Document(
            page_content="openapi doc detail",
            metadata={
                "source_id": "openapi-workspace-v1",
                "section_id": "api-get_doc",
                "chunk_id": "api1",
            },
        ),
        Document(
            page_content="bug 101 idor",
            metadata={"source_id": "defects-history", "section_id": "bug-101", "chunk_id": "bug1"},
        ),
    ]

    kept, stats = deduplicate_by_section(candidates, max_per_section=2, target_candidates=4)
    kept_ids = [d.metadata["chunk_id"] for d in kept]
    assert kept_ids == ["c0", "c1", "api1", "bug1"]
    assert stats.dropped_count == 3
    assert stats.unique_sections == 3


def test_evidence_grounding_blocks_hallucinated_endpoints_and_uncited_cases() -> None:
    openapi_docs = parse_openapi_spec(
        (RESOURCES_DIR / "openapi_v1.yaml").read_text(encoding="utf-8"),
        source_id="openapi-workspace-v1",
    )
    retrieved = [
        d
        for d in openapi_docs
        if d.metadata["endpoint_path"] in {"/api/v1/documents/{doc_id}", "/api/v1/sheets/import"}
    ]
    valid_cid = retrieved[0].metadata["chunk_id"]

    cases = [
        {
            "case_id": "TC-01",
            "title": "跨用户读取机密文档返回 403",
            "dimension": "idor_auth",
            "endpoint": "GET /api/v1/documents/{doc_id}",
            "evidence_chunk_ids": [valid_cid],
        },
        {
            "case_id": "TC-02",
            "title": "调用未定义的超级导出接口",
            "dimension": "functional",
            "endpoint": "POST /api/v1/super-secret/force-dump",
            "evidence_chunk_ids": [valid_cid],
        },
        {
            "case_id": "TC-03",
            "title": "无证据引用的猜测规则",
            "dimension": "boundary",
            "endpoint": "GET /api/v1/documents/{doc_id}",
            "evidence_chunk_ids": ["non-existent-chunk-id"],
        },
    ]
    bad_script = """
def test_bad(client):
    r1 = client.get("/api/v1/documents/doc_001")
    r2 = client.post("/api/v1/hallucinated/magic-reset")
    assert r1.status_code == 403
"""
    audit = validate_generation_grounding(
        test_cases=cases,
        script_code=bad_script,
        retrieved_docs=retrieved,
        known_openapi_docs=openapi_docs,
    )
    assert not audit.passed
    assert [c["case_id"] for c in audit.valid_cases] == ["TC-01"]
    assert len(audit.quarantined_cases) == 2
    assert "POST /api/v1/super-secret/force-dump" in audit.ungrounded_endpoints
    assert "POST /api/v1/hallucinated/magic-reset" in audit.ungrounded_endpoints
    assert "TC-03" in audit.missing_citations
    assert len(audit.assumptions_and_questions) >= 3
    assert normalize_endpoint_pattern("/api/v1/documents/doc_99a1") == "/api/v1/documents/{param}"


def test_same_file_in_two_tenants_does_not_overwrite() -> None:
    """两个团队上传同一份文件：各有各的一份，后传的不能把先传的抢走。"""
    knowledge = TestKnowledgeService()
    prd = "# 优惠规则\n\n## 满减\n\n满 100 元减 10 元，每人每天限用一次。\n"
    tenants = ("t_same_file_a", "t_same_file_b")
    try:
        counts = [len(knowledge.ingest_prd(prd, source_id="prd-same", tenant_id=t)) for t in tenants]
        assert counts[0] == counts[1] > 0
        assert [len(knowledge.list_chunks(tenant_id=t)) for t in tenants] == counts
        # 同一个团队再传一次是替换，不是多一份
        knowledge.ingest_prd(prd, source_id="prd-same", tenant_id=tenants[0])
        assert len(knowledge.list_chunks(tenant_id=tenants[0])) == counts[0]
    finally:
        for t in tenants:
            get_vector_store(t).reset_collection()
