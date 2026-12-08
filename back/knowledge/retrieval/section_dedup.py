"""章节级去重（Section-aware Deduplication）。

解决原 RAG 基线另一核心痛点：
长章节 PRD 切出 5~8 个高相似子块，在 RRF 合并后占满精排候选槽位（如 Top-12 中占了 7 个），
导致关键的 OpenAPI 契约块与历史缺陷复盘块根本进不了 CrossEncoder 精排窗口。
"""

from __future__ import annotations

from dataclasses import dataclass

from langchain_core.documents import Document


@dataclass(frozen=True)
class SectionDedupStats:
    before_count: int
    after_count: int
    dropped_count: int
    unique_sections: int
    max_per_section: int | None


def deduplicate_by_section(
    documents: list[Document],
    *,
    max_per_section: int | None = 2,
    target_candidates: int = 12,
) -> tuple[list[Document], SectionDedupStats]:
    """在 RRF 排序结果上按 (source_id, section_id) 限制单章节最大占位，再截取 target_candidates。"""
    if not documents:
        return [], SectionDedupStats(
            before_count=0,
            after_count=0,
            dropped_count=0,
            unique_sections=0,
            max_per_section=max_per_section,
        )

    if max_per_section is None or max_per_section <= 0:
        sliced = documents[:target_candidates]
        sections = {
            (
                str(d.metadata.get("source_id", "")),
                str(d.metadata.get("section_id", "")),
            )
            for d in sliced
        }
        return sliced, SectionDedupStats(
            before_count=len(documents),
            after_count=len(sliced),
            dropped_count=0,
            unique_sections=len(sections),
            max_per_section=None,
        )

    section_counts: dict[tuple[str, str], int] = {}
    kept: list[Document] = []
    dropped = 0

    for doc in documents:
        source_id = str(doc.metadata.get("source_id") or "")
        section_id = str(doc.metadata.get("section_id") or "")
        sec_key = (source_id, section_id)
        current = section_counts.get(sec_key, 0)
        if section_id and current >= max_per_section:
            dropped += 1
            continue
        section_counts[sec_key] = current + 1
        kept.append(doc)
        if len(kept) >= target_candidates:
            break

    return kept, SectionDedupStats(
        before_count=len(documents),
        after_count=len(kept),
        dropped_count=dropped,
        unique_sections=len(section_counts),
        max_per_section=max_per_section,
    )
