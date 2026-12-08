"""PRD 需求文档结构化解析器。

按业务模块、章节标题、前置条件与状态流转规则切分 PRD 文档，生成带稳定 chunk_id 的知识块。
"""

from __future__ import annotations

import hashlib
import re
from typing import Any

from langchain_core.documents import Document
from langchain_text_splitters import RecursiveCharacterTextSplitter

PRD_CHUNK_SIZE = 380
PRD_CHUNK_OVERLAP = 70

HEADING_RE = re.compile(r"^(#{1,3})\s+(?:(?P<num>\d+(?:\.\d+)*)\s+)?(?P<title>.+?)\s*$")
PRECONDITION_RE = re.compile(r"(?:前置条件|准入条件|前提)[：:]\s*(.+)")
STATE_TRANSITION_RE = re.compile(r"(?:状态流转|状态机|流转规则)[：:]\s*(.+)")


def _slug(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9\u4e00-\u9fff_-]+", "-", value.strip())
    return cleaned.strip("-").lower() or "sec"


def parse_prd_markdown(
    markdown_text: str,
    *,
    source_id: str,
    tenant_id: str = "default",
    filename: str = "prd.md",
) -> list[Document]:
    """将 Markdown 格式的 PRD 按业务模块与章节切分为结构化 Document 列表。"""
    content_hash = hashlib.sha256(markdown_text.encode("utf-8")).hexdigest()
    lines = markdown_text.splitlines()

    current_module = "通用模块"
    current_section_id = "1"
    current_section_title = "总览"
    buffer: list[str] = []
    raw_sections: list[dict[str, Any]] = []
    auto_idx = 0

    def flush() -> None:
        nonlocal buffer
        body = "\n".join(line for line in buffer if line.strip()).strip()
        buffer = []
        if not body:
            return
        preconditions = [m.group(1).strip() for m in PRECONDITION_RE.finditer(body)]
        transitions = [m.group(1).strip() for m in STATE_TRANSITION_RE.finditer(body)]
        raw_sections.append(
            {
                "module": current_module,
                "section_id": current_section_id,
                "section_title": current_section_title,
                "body": body,
                "preconditions": preconditions,
                "state_transitions": transitions,
            }
        )

    for raw_line in lines:
        stripped = raw_line.strip()
        match = HEADING_RE.match(stripped)
        if match:
            flush()
            level = len(match.group(1))
            num = match.group("num")
            title = match.group("title").strip()
            auto_idx += 1
            if level <= 2:
                current_module = title
            current_section_id = num or f"S{auto_idx}"
            current_section_title = title
            continue
        buffer.append(raw_line)
    flush()

    splitter = RecursiveCharacterTextSplitter(
        chunk_size=PRD_CHUNK_SIZE,
        chunk_overlap=PRD_CHUNK_OVERLAP,
        separators=["\n\n", "\n", "。", "；", " "],
    )

    documents: list[Document] = []
    global_idx = 0
    for sec in raw_sections:
        section_id = str(sec["section_id"])
        section_title = str(sec["section_title"])
        module = str(sec["module"])
        body = str(sec["body"])
        sub_texts = splitter.split_text(body) if len(body) > PRD_CHUNK_SIZE else [body]

        for local_idx, sub in enumerate(sub_texts):
            chunk_id = f"prd:{source_id}:{_slug(section_id)}:{local_idx}"
            header = f"[PRD 需求] 模块：{module} | 章节：{section_id} {section_title}"
            page_content = f"{header}\n{sub.strip()}"
            documents.append(
                Document(
                    page_content=page_content,
                    metadata={
                        "tenant_id": tenant_id,
                        "source_id": source_id,
                        "filename": filename,
                        "content_hash": content_hash,
                        "content_type": "text/markdown",
                        "doc_type": "prd",
                        "module": module,
                        "section_id": f"prd-{section_id}",
                        "section_title": section_title,
                        "chunk_index": global_idx,
                        "section_chunk_index": local_idx,
                        "chunk_id": chunk_id,
                        "preconditions": sec["preconditions"],
                        "state_transitions": sec["state_transitions"],
                    },
                )
            )
            global_idx += 1

    return documents
