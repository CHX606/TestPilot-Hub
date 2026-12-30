"""TestPilot Hub 研发测试知识库统一入库与混合精排检索服务。

整合：
1. OpenSearch BM25 + HNSW 向量混合召回 + RRF 融合（按 tenant_id 强制隔离）；
2. 领域术语归一化与轻量多路查询改写（DomainTermRewriter）；
3. 章节级去重（Section-aware Deduplication，默认同一章节最多占 2 个候选槽位）；
4. BAAI/bge-reranker-v2-m3 ONNX INT8 CPU CrossEncoder 精排；
5. 同源同章节邻块上下文扩展（Neighbor Expansion）。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import os
from pathlib import Path
from time import perf_counter
from typing import Any

from langchain_core.documents import Document

from back.core.paths import PROJECT_ROOT, load_project_env, resolve_project_path
from back.infrastructure.search.opensearch import (
    add_source_documents,
    delete_source_documents,
    ensure_search_backend,
    get_vector_store,
)

load_project_env()
from back.knowledge.ingestion.defect_parser import parse_defect_records
from back.knowledge.ingestion.openapi_parser import parse_openapi_spec
from back.knowledge.ingestion.prd_parser import parse_prd_markdown
from back.knowledge.retrieval.embeddings import embed_queries
from back.knowledge.retrieval.expansion import expand_neighbor_chunks
from back.knowledge.retrieval.hybrid import get_document_key
from back.knowledge.retrieval.reranker import rerank_documents, reranker_enabled
from back.knowledge.retrieval.section_dedup import SectionDedupStats, deduplicate_by_section
from back.knowledge.retrieval.term_rewriter import DomainTermRewriter, RewriteResult


@dataclass
class RetrievalTrace:
    query: str
    queries_used: list[str]
    matched_glossary_terms: list[str]
    coarse_Pool_size: int
    dedup_stats: SectionDedupStats
    rerank_enabled: bool
    latency_ms: float
    documents: list[Document]
    stage_ms: dict[str, float] = field(default_factory=dict)


class TestKnowledgeService:
    """研发知识与评测底座核心服务。"""

    __test__ = False

    def __init__(self, rewriter: DomainTermRewriter | None = None) -> None:
        self.rewriter = rewriter or DomainTermRewriter()

    def ingest_prd(
        self,
        markdown_text: str,
        *,
        source_id: str = "prd-workspace",
        tenant_id: str = "default",
        filename: str = "workspace_sheet_prd.md",
    ) -> list[Document]:
        docs = parse_prd_markdown(
            markdown_text, source_id=source_id, tenant_id=tenant_id, filename=filename
        )
        add_source_documents(tenant_id, source_id, docs)
        return docs

    def ingest_openapi(
        self,
        raw_spec: str | dict[str, Any],
        *,
        source_id: str = "openapi-workspace-v1",
        tenant_id: str = "default",
        filename: str = "openapi_v1.yaml",
    ) -> list[Document]:
        docs = parse_openapi_spec(
            raw_spec, source_id=source_id, tenant_id=tenant_id, filename=filename
        )
        add_source_documents(tenant_id, source_id, docs)
        return docs

    def ingest_defects(
        self,
        raw_records: str | list[dict[str, Any]],
        *,
        source_id: str = "defects-history",
        tenant_id: str = "default",
        filename: str = "historical_defects.json",
    ) -> list[Document]:
        docs = parse_defect_records(
            raw_records, source_id=source_id, tenant_id=tenant_id, filename=filename
        )
        add_source_documents(tenant_id, source_id, docs)
        return docs

    def ingest_default_bundle(
        self,
        resources_dir: str | Path | None = None,
        *,
        tenant_id: str = "default",
        reset_first: bool = False,
    ) -> dict[str, int]:
        """一键将 resources/knowledge 下的标准 PRD、OpenAPI 3.0 与历史缺陷单入库 OpenSearch。"""
        ensure_search_backend()
        base = (
            resolve_project_path(resources_dir)
            if resources_dir is not None
            else (PROJECT_ROOT / "resources" / "knowledge")
        )
        if reset_first:
            get_vector_store(tenant_id).reset_collection()

        prd_docs = self.ingest_prd(
            (base / "workspace_sheet_prd.md").read_text(encoding="utf-8"),
            source_id="prd-workspace",
            tenant_id=tenant_id,
            filename="workspace_sheet_prd.md",
        )
        api_docs = self.ingest_openapi(
            (base / "openapi_v1.yaml").read_text(encoding="utf-8"),
            source_id="openapi-workspace-v1",
            tenant_id=tenant_id,
            filename="openapi_v1.yaml",
        )
        bug_docs = self.ingest_defects(
            (base / "historical_defects.json").read_text(encoding="utf-8"),
            source_id="defects-history",
            tenant_id=tenant_id,
            filename="historical_defects.json",
        )
        return {
            "prd_chunks": len(prd_docs),
            "openapi_chunks": len(api_docs),
            "defect_chunks": len(bug_docs),
            "total_chunks": len(prd_docs) + len(api_docs) + len(bug_docs),
        }

    def ingest_upload(
        self,
        kind: str,
        content: str,
        *,
        filename: str,
        tenant_id: str = "default",
        replace_existing: bool = False,
    ) -> dict[str, Any]:
        """页面上传的资料入库：openapi（YAML/JSON）、prd（Markdown）、defects（JSON 数组）。

        同名文件再传一次会替换旧的那份；replace_existing=True 时只留这一份（换成自己的系统时去掉演示资料）。"""
        ensure_search_backend()
        stem = "".join(ch if ch.isalnum() or ch in "-_." else "_" for ch in filename)[:120] or "upload"
        source_id = f"{kind}-{stem}"
        try:
            if kind == "openapi":
                import yaml

                spec = yaml.safe_load(content)
                if not isinstance(spec, dict) or not spec.get("paths"):
                    raise ValueError("没有读到接口：OpenAPI 文档里要有 paths")
                parse = lambda: self.ingest_openapi(spec, source_id=source_id, tenant_id=tenant_id, filename=filename)  # noqa: E731
            elif kind == "prd":
                parse = lambda: self.ingest_prd(content, source_id=source_id, tenant_id=tenant_id, filename=filename)  # noqa: E731
            elif kind == "defects":
                parse = lambda: self.ingest_defects(content, source_id=source_id, tenant_id=tenant_id, filename=filename)  # noqa: E731
            else:
                raise ValueError("资料类型只能是 openapi / prd / defects")
        except ValueError:
            raise
        except Exception as exc:  # noqa: BLE001  YAML 写错等
            raise ValueError(f"读不懂这份文件：{str(exc)[:200]}") from exc
        try:
            docs = parse()
        except Exception as exc:  # noqa: BLE001
            raise ValueError(f"读不懂这份文件：{str(exc)[:200]}") from exc
        if not docs:
            raise ValueError("这份文件里没有解析出内容，请检查格式")
        if replace_existing:  # 新的已经存好了才清旧的：文件是坏的时候，原来的资料不能白丢
            for old in {c["source_id"] for c in self.list_chunks(tenant_id=tenant_id)} - {source_id}:
                delete_source_documents(tenant_id, old)
        return {"source_id": source_id, "filename": filename, "kind": kind, "chunks": len(docs)}

    def list_chunks(
        self,
        *,
        tenant_id: str = "default",
        doc_type: str | None = None,
    ) -> list[dict[str, Any]]:
        where = {"doc_type": doc_type} if doc_type else None
        raw = get_vector_store(tenant_id).get(where=where)
        items: list[dict[str, Any]] = []
        for doc_id, content, meta in zip(
            raw.get("ids", []),
            raw.get("documents", []),
            raw.get("metadatas", []),
        ):
            items.append(
                {
                    "opensearch_id": doc_id,
                    "chunk_id": meta.get("chunk_id", doc_id),
                    "doc_type": meta.get("doc_type", "unknown"),
                    "module": meta.get("module", ""),
                    "section_id": meta.get("section_id", ""),
                    "section_title": meta.get("section_title", ""),
                    "http_method": meta.get("http_method", ""),
                    "endpoint_path": meta.get("endpoint_path", ""),
                    "root_cause_category": meta.get("root_cause_category", ""),
                    "filename": meta.get("filename", ""),
                    "source_id": meta.get("source_id", ""),
                    "content": content,
                }
            )
        items.sort(key=lambda x: (str(x["doc_type"]), str(x["chunk_id"])))
        return items

    def retrieve(
        self,
        query: str,
        *,
        tenant_id: str = "default",
        top_k: int = 5,
        coarse_per_query: int = 18,
        rerank_Pool_size: int | None = None,
        enable_rewrite: bool = True,
        max_per_section: int | None = 2,
        enable_rerank: bool = True,
        enable_neighbor_expansion: bool = False,
        parallel_recall: bool = True,
    ) -> RetrievalTrace:
        """执行完整检索流水线，支持开关消融以便对比基线与升级方案。"""
        started = perf_counter()
        enable_rerank = enable_rerank and reranker_enabled()
        Pool_target = rerank_Pool_size or int(os.getenv("RERANKER_CANDIDATES", "6"))

        if enable_rewrite:
            rewrite_res: RewriteResult = self.rewriter.rewrite(query, max_queries=3)
            queries = rewrite_res.queries
            matched_terms = rewrite_res.matched_terms
        else:
            cleaned = " ".join((query or "").split())
            queries = [cleaned] if cleaned else []
            matched_terms = []

        if not queries:
            return RetrievalTrace(
                query=query,
                queries_used=[],
                matched_glossary_terms=[],
                coarse_Pool_size=0,
                dedup_stats=SectionDedupStats(0, 0, 0, 0, max_per_section),
                rerank_enabled=enable_rerank,
                latency_ms=0.0,
                documents=[],
            )

        stage_ms: dict[str, float] = {"rewrite": round((perf_counter() - started) * 1000, 2)}
        store = get_vector_store(tenant_id)
        fused: dict[tuple[str, str, str, str], dict[str, Any]] = {}
        rrf_k = 60

        t_recall = perf_counter()
        if parallel_recall and len(queries) > 1:
            # 多路子查询：一次批量算出全部查询向量，再并行发出 OpenSearch 混合检索，结果与串行一致
            vectors = embed_queries(queries)
            stage_ms["embed"] = round((perf_counter() - t_recall) * 1000, 2)
            with ThreadPoolExecutor(max_workers=len(queries)) as pool:
                all_hits = list(
                    pool.map(
                        lambda qv: store.hybrid_search_with_score(
                            qv[0],
                            k=coarse_per_query,
                            vector_candidates=coarse_per_query,
                            pagination_depth=coarse_per_query,
                            query_vector=qv[1],
                        ),
                        list(zip(queries, vectors)),
                    )
                )
        else:
            all_hits = [
                store.hybrid_search_with_score(
                    sub_q,
                    k=coarse_per_query,
                    vector_candidates=coarse_per_query,
                    pagination_depth=coarse_per_query,
                )
                for sub_q in queries
            ]
        stage_ms["recall"] = round((perf_counter() - t_recall) * 1000, 2)

        for q_idx, (sub_q, hits) in enumerate(zip(queries, all_hits)):
            # 主查询权重 1.0，改写扩展查询权重 0.85，既拉回跨术语漏检又不淹没原查询精确词匹配
            weight = 1.0 if q_idx == 0 else 0.85
            for rank, (doc, raw_score) in enumerate(hits, start=1):
                key = get_document_key(doc)
                entry = fused.setdefault(
                    key,
                    {
                        "document": doc,
                        "rrf_score": 0.0,
                        "matched_queries": [],
                        "best_rank": rank,
                        "best_score": raw_score,
                    },
                )
                entry["rrf_score"] += weight * (1.0 / (rrf_k + rank))
                entry["matched_queries"].append(sub_q)
                if rank < entry["best_rank"]:
                    entry["best_rank"] = rank
                    entry["best_score"] = raw_score

        ranked_entries = sorted(
            fused.values(),
            key=lambda item: (item["rrf_score"], -item["best_rank"]),
            reverse=True,
        )
        coarse_docs = [
            Document(
                page_content=item["document"].page_content,
                metadata={
                    **item["document"].metadata,
                    "rrf_score": round(float(item["rrf_score"]), 6),
                    "matched_queries": item["matched_queries"],
                    "opensearch_hybrid_rank": item["best_rank"],
                    "opensearch_score": item["best_score"],
                },
            )
            for item in ranked_entries
        ]

        t_dedup = perf_counter()
        dedup_docs, dedup_stats = deduplicate_by_section(
            coarse_docs,
            max_per_section=max_per_section,
            target_candidates=Pool_target,
        )
        stage_ms["fuse_dedup"] = round((perf_counter() - t_dedup) * 1000, 2)

        t_rerank = perf_counter()
        if enable_rerank and dedup_docs:
            # 使用原始查询给 CrossEncoder 打分，保证相关性对齐用户真实问题语义
            final_docs = rerank_documents(query, dedup_docs, limit=top_k)
        else:
            final_docs = dedup_docs[:top_k]
        stage_ms["rerank"] = round((perf_counter() - t_rerank) * 1000, 2)

        if enable_neighbor_expansion and final_docs:
            final_docs = expand_neighbor_chunks(final_docs, tenant_id)

        elapsed_ms = round((perf_counter() - started) * 1000, 2)
        return RetrievalTrace(
            query=query,
            queries_used=queries,
            matched_glossary_terms=matched_terms,
            coarse_Pool_size=len(coarse_docs),
            dedup_stats=dedup_stats,
            rerank_enabled=enable_rerank,
            latency_ms=elapsed_ms,
            documents=final_docs,
            stage_ms=stage_ms,
        )
