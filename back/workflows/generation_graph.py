"""Generate evidence-grounded regression suites and store drafts for review."""
from __future__ import annotations

import ast
import re
from time import perf_counter
from typing import Any, TypedDict

from langchain_core.documents import Document
from langchain_core.messages import HumanMessage, SystemMessage
from langgraph.graph import END, START, StateGraph

from back.core.llm import build_chat_model, extract_json_object, extract_usage_metrics
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.infrastructure.search.opensearch import get_vector_store
from back.knowledge.retrieval.grounding import validate_generation_grounding
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService

XPATH_BAN_RE = re.compile(r"xpath\s*=|/html/body", re.IGNORECASE)

GENERATION_PROMPT = (
    "根据已提供的需求和 OpenAPI 证据，为正常业务流程生成回归测试。"
    "输出 JSON 对象，包含 cases、assumptions_and_questions 和 script_code。"
    "每条用例提供 case_id、title、endpoint、expected_result 和 evidence_chunk_ids。"
    "用例引用真实 chunk_id，接口和字段来自契约，缺失信息记入待确认问题。"
    "API 用例使用 pytest，UI 用例使用 Playwright 的角色或标签选择器。"
)


class GenerationGraphState(TypedDict, total=False):
    tenant_id: str
    creator_id: str
    title: str
    requirement_input: str
    target_type: str  # "api" | "ui"
    role_required: str
    exclusive_env: bool
    visibility_tier: str
    target_version: str

    retrieved_docs: list[Document]
    known_openapi_docs: list[Document]
    evidence_chunks: list[dict[str, Any]]
    raw_cases: list[dict[str, Any]]
    valid_cases: list[dict[str, Any]]
    quarantined_cases: list[dict[str, Any]]
    assumptions_and_questions: list[str]
    script_code: str
    grounding_passed: bool
    ungrounded_endpoints: list[str]
    tokens_used: int
    generation_ms: float
    saved_suite: dict[str, Any]

def _format_evidence_block(docs: list[Document]) -> str:
    blocks: list[str] = []
    for idx, d in enumerate(docs, start=1):
        cid = d.metadata.get("chunk_id", f"chunk-{idx}")
        dtype = d.metadata.get("doc_type", "unknown")
        sec = d.metadata.get("section_title", "")
        blocks.append(
            f"--- 证据块 #{idx} | chunk_id={cid} | doc_type={dtype} | title={sec} ---\n{d.page_content[:700]}"
        )
    return "\n\n".join(blocks)

class TestGenerationWorkflow:
    """Retrieve, generate, validate and persist a reviewable test suite."""
    __test__ = False

    def __init__(self, knowledge_service: TestKnowledgeService, store: TestPilotStore):
        self.knowledge = knowledge_service
        self.store = store
        self.graph = self._build_graph()


    def _build_graph(self):
        builder = StateGraph(GenerationGraphState)
        builder.add_node("retrieve_evidence", self._node_retrieve_evidence)
        builder.add_node("synthesize_suite", self._node_synthesize_suite)
        builder.add_node("verify_grounding", self._node_verify_grounding)
        builder.add_node("persist", self._persist)

        builder.add_edge(START, "retrieve_evidence")
        builder.add_edge("retrieve_evidence", "synthesize_suite")
        builder.add_edge("synthesize_suite", "verify_grounding")
        builder.add_edge("verify_grounding", "persist")
        builder.add_edge("persist", END)
        return builder.compile()


    def _load_known_openapi_docs(self, tenant_id: str) -> list[Document]:
        raw = get_vector_store(tenant_id).get(where={"doc_type": "openapi"})
        docs: list[Document] = []
        for content, meta in zip(raw.get("documents", []), raw.get("metadatas", [])):
            docs.append(Document(page_content=content, metadata=meta or {}))
        return docs


    def _node_retrieve_evidence(self, state: GenerationGraphState) -> dict[str, Any]:
        tenant_id = state.get("tenant_id") or "default"
        req_text = state["requirement_input"]
        if state.get("target_type") == "ui":
            req_text = f"{req_text} Web 协作工作台 /app 无障碍按钮定位器 文案规范"

        trace = self.knowledge.retrieve(
            req_text,
            tenant_id=tenant_id,
            top_k=6,
            enable_rewrite=True,
            max_per_section=2,
            enable_rerank=True,
        )
        evidence_chunks = [
            {
                "chunk_id": d.metadata.get("chunk_id", ""),
                "doc_type": d.metadata.get("doc_type", ""),
                "section_title": d.metadata.get("section_title", ""),
                "rerank_score": d.metadata.get("rerank_score"),
                "rrf_score": d.metadata.get("rrf_score"),
                "snippet": d.page_content[:260],
            }
            for d in trace.documents
        ]
        known_openapi = self._load_known_openapi_docs(tenant_id)
        return {
            "retrieved_docs": trace.documents,
            "known_openapi_docs": known_openapi,
            "evidence_chunks": evidence_chunks,
        }


    def _node_synthesize_suite(self, state: GenerationGraphState) -> dict[str, Any]:
        started = perf_counter()
        docs = state["retrieved_docs"]
        if not docs:
            raise ValueError("未检索到证据，请先导入知识资料并检查租户。")
        model = build_chat_model(task_id="generate-regression-suite", temperature=0.0)
        question = (
            f"测试类型：{state['target_type']}\n需求：{state['requirement_input']}\n"
            f"证据：\n{_format_evidence_block(docs)}"
        )
        message = model.invoke([SystemMessage(content=GENERATION_PROMPT), HumanMessage(content=question)])
        payload = extract_json_object(str(message.content))
        return {
            "raw_cases": payload["cases"],
            "script_code": payload["script_code"],
            "assumptions_and_questions": payload.get("assumptions_and_questions", []),
            "tokens_used": extract_usage_metrics(message).total_tokens,
            "generation_ms": round((perf_counter() - started) * 1000, 2),
        }


    def _node_verify_grounding(self, state: GenerationGraphState) -> dict[str, Any]:
        retrieved_docs = state.get("retrieved_docs") or []
        known_openapi = state.get("known_openapi_docs") or []
        script_code = state.get("script_code") or ""
        target_type = state.get("target_type") or "api"

        audit = validate_generation_grounding(
            test_cases=state.get("raw_cases") or [],
            script_code=script_code,
            retrieved_docs=retrieved_docs,
            known_openapi_docs=known_openapi,
            existing_questions=state.get("assumptions_and_questions") or [],
        )
        questions = list(audit.assumptions_and_questions)

        if target_type == "ui" and XPATH_BAN_RE.search(script_code):
            questions.append("[UI 定位器门禁] 检测到禁用 XPath 定位器，已拦截要求改用 get_by_role / get_by_label。")
            grounding_ok = False
        else:
            grounding_ok = audit.passed

        try:
            ast.parse(script_code)
        except SyntaxError as exc:
            questions.append(f"[Python 语法门禁] 生成脚本存在语法错误：{exc.msg} (line {exc.lineno})")
            grounding_ok = False

        return {
            "valid_cases": audit.valid_cases,
            "quarantined_cases": audit.quarantined_cases,
            "assumptions_and_questions": questions,
            "grounding_passed": grounding_ok,
            "ungrounded_endpoints": audit.ungrounded_endpoints,
        }


    def _persist(self, state: GenerationGraphState) -> dict[str, Any]:
        if not state["grounding_passed"] or not state["script_code"].strip():
            return {"saved_suite": None}
        draft = {
            "title": state["title"],
            "requirement_input": state["requirement_input"],
            "target_type": state["target_type"],
            "tenant_id": state["tenant_id"],
            "creator_id": state["creator_id"],
            "cases": state["valid_cases"],
            "script_code": state["script_code"],
            "evidence_chunks": state["evidence_chunks"],
            "assumptions_and_questions": state["assumptions_and_questions"],
            "tokens_used": state["tokens_used"],
            "generation_ms": state["generation_ms"],
            "visibility_tier": "pending_review",
        }
        return {"saved_suite": self.store.create_suite(draft)}

    async def generate(self, *, title: str, requirement_input: str, tenant_id: str,
                       creator_id: str, target_type: str = "api") -> dict[str, Any]:
        if target_type not in {"api", "ui"}:
            raise ValueError("target_type must be api or ui")
        result = await self.graph.ainvoke({
            "title": title, "requirement_input": requirement_input, "target_type": target_type,
            "tenant_id": tenant_id, "creator_id": creator_id,
        })
        return {key: result[key] for key in (
            "saved_suite", "grounding_passed", "quarantined_cases", "assumptions_and_questions"
        )}
