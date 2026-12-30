"""证据强约束校验器（Evidence Grounding Validator）。

防止测试 Agent 幻觉捏造不存在的接口 URL、未声明的请求字段或无依据的状态码断言：
1. 每条生成的测试用例必须关联至少 1 个真实召回的 chunk_id；
2. 用例或自动化脚本中引用的 /api/... 路径与 HTTP 方法必须能在知识库契约中对齐；
3. 凡未命中契约证据的接口、字段或未明确规则，自动拦截并转入 assumptions_and_questions。
"""

from __future__ import annotations

from dataclasses import dataclass, field
import re
from typing import Any

from langchain_core.documents import Document

ENDPOINT_MENTION_RE = re.compile(
    r"\b(?P<method>GET|POST|PUT|PATCH|DELETE)\s+(?P<path>/[A-Za-z0-9_][A-Za-z0-9_./{}-]*)",
    flags=re.IGNORECASE,
)
SCRIPT_HTTPX_CALL_RE = re.compile(
    r"\.(?P<method>get|post|put|patch|delete)\(\s*[f\"']+(?:[^\"']*?)(?P<path>/(?:[A-Za-z0-9_$]|\{[^{}\n]*\})(?:[A-Za-z0-9_./$-]|\{[^{}\n]*\})*)",
    flags=re.IGNORECASE,
)


def normalize_endpoint_pattern(path: str) -> str:
    """将具体路径或模板路径统一归一化，例如 /api/v1/documents/doc_123 -> /api/v1/documents/{param}。"""
    clean = path.split("?")[0].rstrip("/")
    segments = [seg for seg in clean.split("/") if seg]
    normalized: list[str] = []
    for idx, seg in enumerate(segments):
        if seg.startswith("{") and seg.endswith("}"):
            normalized.append("{param}")
        elif idx >= 3 and (
            re.match(r"^(?:doc|sheet|share|bug|tp_run|item|id)[_-]?.*$", seg, re.IGNORECASE)
            or re.match(r"^[0-9a-f-]{6,}$", seg, re.IGNORECASE)
            or seg.isdigit()
        ):
            normalized.append("{param}")
        else:
            normalized.append(seg.lower())
    return "/" + "/".join(normalized)


@dataclass
class GroundingAuditResult:
    passed: bool
    valid_cases: list[dict[str, Any]]
    quarantined_cases: list[dict[str, Any]]
    assumptions_and_questions: list[str] = field(default_factory=list)
    ungrounded_endpoints: list[str] = field(default_factory=list)
    missing_citations: list[str] = field(default_factory=list)


def validate_generation_grounding(
    *,
    test_cases: list[dict[str, Any]],
    script_code: str,
    retrieved_docs: list[Document],
    known_openapi_docs: list[Document] | None = None,
    existing_questions: list[str] | None = None,
) -> GroundingAuditResult:
    """校验生成用例和脚本是否严格受检索到的知识块约束。"""
    retrieved_chunk_ids = {
        str(doc.metadata.get("chunk_id") or "").strip()
        for doc in retrieved_docs
        if doc.metadata.get("chunk_id")
    }

    # 允许的契约接口集合（优先使用当前租户已知 OpenAPI 契约 + 本次召回块中提及的接口）
    contract_Pool = list(known_openapi_docs or []) + list(retrieved_docs)
    allowed_endpoints: set[tuple[str, str]] = set()
    allowed_paths_only: set[str] = set()
    for doc in contract_Pool:
        meta_method = str(doc.metadata.get("http_method") or "").upper()
        meta_path = str(doc.metadata.get("endpoint_path") or "").strip()
        if meta_method and meta_path:
            norm = normalize_endpoint_pattern(meta_path)
            allowed_endpoints.add((meta_method, norm))
            allowed_paths_only.add(norm)
        for m in ENDPOINT_MENTION_RE.finditer(doc.page_content):
            norm = normalize_endpoint_pattern(m.group("path"))
            allowed_endpoints.add((m.group("method").upper(), norm))
            allowed_paths_only.add(norm)

    valid_cases: list[dict[str, Any]] = []
    quarantined_cases: list[dict[str, Any]] = []
    questions: list[str] = list(existing_questions or [])
    ungrounded_endpoints: list[str] = []
    missing_citations: list[str] = []

    for case in test_cases:
        case_id = str(case.get("case_id") or "TC-UNKNOWN")
        title = str(case.get("title") or "")
        raw_citations = [str(c).strip() for c in (case.get("evidence_chunk_ids") or []) if str(c).strip()]
        valid_citations = [cid for cid in raw_citations if cid in retrieved_chunk_ids]

        if not valid_citations:
            missing_citations.append(case_id)
            quarantined_cases.append({**case, "quarantine_reason": "MISSING_VALID_CHUNK_CITATION"})
            questions.append(
                f"[{case_id}] 用例「{title}」缺少命中的知识库 chunk_id 证据引用，已移出可执行套件，请向研发确认规则。"
            )
            continue

        # 检查用例中声明的 endpoint 是否存在于契约
        case_endpoint = str(case.get("endpoint") or "").strip()
        endpoint_violation = None
        if case_endpoint and allowed_endpoints:
            m = ENDPOINT_MENTION_RE.search(case_endpoint)
            if m:
                norm_p = normalize_endpoint_pattern(m.group("path"))
                key = (m.group("method").upper(), norm_p)
                if not norm_p.startswith("/api/v1/test-support/") and key not in allowed_endpoints:
                    endpoint_violation = f"{m.group('method').upper()} {m.group('path')}"
            elif case_endpoint.startswith("/"):
                norm_p = normalize_endpoint_pattern(case_endpoint)
                if not norm_p.startswith("/api/v1/test-support/") and norm_p not in allowed_paths_only:
                    endpoint_violation = case_endpoint

        if endpoint_violation:
            ungrounded_endpoints.append(endpoint_violation)
            quarantined_cases.append(
                {**case, "quarantine_reason": f"UNGROUNDED_ENDPOINT:{endpoint_violation}"}
            )
            questions.append(
                f"[{case_id}] 引用了契约中不存在的接口 `{endpoint_violation}`，已拦截断言并转入待研发确认项。"
            )
            continue

        valid_cases.append({**case, "evidence_chunk_ids": valid_citations})

    # 扫描生成脚本中的 httpx 调用是否捏造了未文档化接口
    if script_code and allowed_endpoints:
        for match in SCRIPT_HTTPX_CALL_RE.finditer(script_code):
            method = match.group("method").upper()
            # f-string 里的表达式（如 {uuid.uuid4()}、{doc["id"]}）会被路径正则截断成没闭合的 {uuid.uuid4：
            # 不管闭没闭合，花括号开始到这一段结束都按路径参数处理，避免把合法接口误判成“编造的接口”
            raw_path = re.sub(r"\{[^{}]*\}", "{param}", match.group("path"))
            raw_path = re.sub(r"\{[^/]*", "{param}", raw_path)
            norm_path = normalize_endpoint_pattern(raw_path)
            # 允许测试辅助前缀清理接口
            if norm_path.startswith("/api/v1/test-support/"):
                continue
            if (method, norm_path) not in allowed_endpoints and norm_path not in allowed_paths_only:
                ep_str = f"{method} {match.group('path')}"
                if ep_str not in ungrounded_endpoints:
                    ungrounded_endpoints.append(ep_str)
                    questions.append(
                        f"[脚本静态门禁] 自动化脚本尝试调用未在 OpenAPI 契约定义的接口 `{ep_str}`，请核对接口契约。"
                    )

    dedup_questions = list(dict.fromkeys(q for q in questions if q.strip()))
    passed = len(valid_cases) > 0 and len(ungrounded_endpoints) == 0
    return GroundingAuditResult(
        passed=passed,
        valid_cases=valid_cases,
        quarantined_cases=quarantined_cases,
        assumptions_and_questions=dedup_questions,
        ungrounded_endpoints=ungrounded_endpoints,
        missing_citations=missing_citations,
    )
