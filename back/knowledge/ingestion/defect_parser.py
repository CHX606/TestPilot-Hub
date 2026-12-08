"""历史缺陷单与线上故障复盘库解析器。

将历史 Bug 现象、根因分类（越权、并发幂等、空指针、边界溢出等）与回归检查点
切分为结构化知识块，供测试 Agent 生成用例与失败分流时自动召回同类易错点。
"""

from __future__ import annotations

import hashlib
import json
from typing import Any

from langchain_core.documents import Document


def parse_defect_records(
    raw_records: str | list[dict[str, Any]],
    *,
    source_id: str,
    tenant_id: str = "default",
    filename: str = "historical_defects.json",
) -> list[Document]:
    """解析历史缺陷记录列表为结构化 Document。"""
    if isinstance(raw_records, str):
        content_hash = hashlib.sha256(raw_records.encode("utf-8")).hexdigest()
        parsed = json.loads(raw_records)
    else:
        serialized = json.dumps(raw_records, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        parsed = raw_records

    items = parsed.get("defects", parsed) if isinstance(parsed, dict) else parsed
    if not isinstance(items, list):
        raise ValueError("历史缺陷数据必须是列表或包含 defects 字段的对象")

    documents: list[Document] = []
    for idx, item in enumerate(items):
        if not isinstance(item, dict):
            continue
        bug_id = str(item.get("bug_id") or f"BUG-{idx + 1:03d}").strip()
        title = str(item.get("title") or "").strip()
        module = str(item.get("module") or "通用模块").strip()
        category = str(item.get("root_cause_category") or "general").strip()
        severity = str(item.get("severity") or "P1").strip()
        endpoint_path = str(item.get("endpoint_path") or "").strip()
        http_method = str(item.get("http_method") or "").strip().upper()
        symptom = str(item.get("symptom") or "").strip()
        root_cause = str(item.get("root_cause") or "").strip()
        checkpoints = list(item.get("regression_checkpoints") or [])

        chunk_id = f"bug:{source_id}:{bug_id.lower()}:0"
        endpoint_line = f"{http_method} {endpoint_path}".strip()
        cp_text = "\n".join(f"  - {cp}" for cp in checkpoints)

        lines = [
            f"[历史故障复盘] {bug_id}（{severity} | 根因分类：{category}）— {title}",
            f"受影响模块：{module}" + (f" | 关联接口：{endpoint_line}" if endpoint_line else ""),
            f"故障现象：{symptom}",
            f"根因分析：{root_cause}",
        ]
        if cp_text:
            lines.append(f"必测回归检查点：\n{cp_text}")

        documents.append(
            Document(
                page_content="\n".join(lines),
                metadata={
                    "tenant_id": tenant_id,
                    "source_id": source_id,
                    "filename": filename,
                    "content_hash": content_hash,
                    "content_type": "application/json",
                    "doc_type": "defect",
                    "module": module,
                    "section_id": f"bug-{bug_id.lower()}",
                    "section_title": f"{bug_id} {title}".strip(),
                    "chunk_index": idx,
                    "chunk_id": chunk_id,
                    "bug_id": bug_id,
                    "severity": severity,
                    "root_cause_category": category,
                    "http_method": http_method,
                    "endpoint_path": endpoint_path,
                    "regression_checkpoints": checkpoints,
                },
            )
        )
    return documents
