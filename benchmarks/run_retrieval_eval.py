"""Phase 1 真实检索与精排 A/B 对比基准脚本。

对比同一份 OpenSearch (BM25 + HNSW + RRF) + ONNX INT8 CrossEncoder 索引上的两组真实管线：
1. Baseline（原粗召回配置）：单路原始查询（enable_rewrite=False）+ 不做章节级去重（max_per_section=None, rerank_Pool_size=8）+ ONNX INT8 精排；
2. Upgraded（TestPilot Hub 升级管线）：领域术语归一化多路改写（enable_rewrite=True）+ 章节级去重（max_per_section=2, rerank_Pool_size=12）+ ONNX INT8 精排。

输出真实测量结果至 benchmarks/results/phase1_retrieval_ab_eval.json。
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import math
from pathlib import Path
from statistics import mean
from time import perf_counter
from typing import Any

from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from benchmarks.build_eval_dataset import DATASET_PATH, build_dataset

ROOT_DIR = Path(__file__).resolve().parents[1]
RESOURCES_DIR = ROOT_DIR / "resources" / "knowledge"
OUTPUT_PATH = ROOT_DIR / "benchmarks" / "results" / "phase1_retrieval_ab_eval.json"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


def _evaluate_variant(
    service: TestKnowledgeService,
    queries: list[dict[str, Any]],
    *,
    tenant_id: str,
    label: str,
    enable_rewrite: bool,
    max_per_section: int | None,
    coarse_per_query: int,
    rerank_Pool_size: int,
    valid_corpus_ids: set[str],
) -> dict[str, Any]:
    hit1 = 0
    hit3 = 0
    hit5 = 0
    mrr_sum = 0.0
    latencies: list[float] = []
    category_stats: dict[str, dict[str, int]] = {}
    misses: list[dict[str, Any]] = []
    total_dropped_by_dedup = 0
    stage_sums: dict[str, float] = {}

    for item in queries:
        qid = item["id"]
        cat = item["category"]
        qtext = item["query"]
        # 仅保留真实存在于当前索引中的黄金 chunk_id，防止拼写失配扭曲评测
        expected = {cid for cid in item["expected_chunk_ids"] if cid in valid_corpus_ids}
        if not expected:
            expected = set(item["expected_chunk_ids"])

        t0 = perf_counter()
        trace = service.retrieve(
            qtext,
            tenant_id=tenant_id,
            top_k=5,
            coarse_per_query=coarse_per_query,
            rerank_Pool_size=rerank_Pool_size,
            enable_rewrite=enable_rewrite,
            max_per_section=max_per_section,
            enable_rerank=True,
            enable_neighbor_expansion=False,
        )
        elapsed_ms = (perf_counter() - t0) * 1000.0
        latencies.append(elapsed_ms)
        total_dropped_by_dedup += trace.dedup_stats.dropped_count
        for stage, ms in (getattr(trace, "stage_ms", None) or {}).items():
            stage_sums[stage] = stage_sums.get(stage, 0.0) + float(ms)

        retrieved_ids = [str(d.metadata.get("chunk_id") or "") for d in trace.documents]
        first_rank: int | None = None
        for rank, cid in enumerate(retrieved_ids, start=1):
            if cid in expected:
                first_rank = rank
                break

        cat_bucket = category_stats.setdefault(cat, {"total": 0, "hit5": 0})
        cat_bucket["total"] += 1

        if first_rank is not None:
            if first_rank <= 1:
                hit1 += 1
            if first_rank <= 3:
                hit3 += 1
            if first_rank <= 5:
                hit5 += 1
                cat_bucket["hit5"] += 1
            mrr_sum += 1.0 / first_rank
        else:
            misses.append(
                {
                    "id": qid,
                    "category": cat,
                    "query": qtext,
                    "expected": sorted(expected),
                    "top5_returned": retrieved_ids,
                }
            )

    total = len(queries)
    return {
        "variant": label,
        "config": {
            "enable_rewrite": enable_rewrite,
            "max_per_section": max_per_section,
            "coarse_per_query": coarse_per_query,
            "rerank_Pool_size": rerank_Pool_size,
            "top_k": 5,
        },
        "total_queries": total,
        "hit_at_1_count": hit1,
        "hit_at_3_count": hit3,
        "hit_at_5_count": hit5,
        "hit_at_1": round(hit1 / total, 4),
        "hit_at_3": round(hit3 / total, 4),
        "hit_at_5": round(hit5 / total, 4),
        "mrr_at_5": round(mrr_sum / total, 4),
        "latency_mean_ms": round(mean(latencies), 2),
        "latency_p50_ms": _percentile(latencies, 50),
        "latency_p95_ms": _percentile(latencies, 95),
        "stage_mean_ms": {k: round(v / len(queries), 2) for k, v in stage_sums.items()},
        "section_dedup_dropped_total": total_dropped_by_dedup,
        "by_category": {
            k: {
                "total": v["total"],
                "hit5": v["hit5"],
                "hit_at_5": round(v["hit5"] / v["total"], 4),
            }
            for k, v in category_stats.items()
        },
        "missed_queries": misses,
    }


def main() -> None:
    if not DATASET_PATH.exists():
        build_dataset()
    else:
        build_dataset()

    dataset = json.loads(DATASET_PATH.read_text(encoding="utf-8"))
    queries = dataset["queries"]

    service = TestKnowledgeService()
    tenant_id = "eval_benchmark"
    ingest_stats = service.ingest_default_bundle(
        RESOURCES_DIR, tenant_id=tenant_id, reset_first=True
    )
    all_chunks = service.list_chunks(tenant_id=tenant_id)
    valid_corpus_ids = {str(c["chunk_id"]) for c in all_chunks}

    # 预热一次 Embedding 与 ONNX INT8 Reranker 避免冷加载计入 P50/P95
    service.retrieve("预热测试查询", tenant_id=tenant_id, top_k=3)

    baseline = _evaluate_variant(
        service,
        queries,
        tenant_id=tenant_id,
        label="baseline_raw_no_section_dedup",
        enable_rewrite=False,
        max_per_section=None,
        coarse_per_query=8,
        rerank_Pool_size=8,
        valid_corpus_ids=valid_corpus_ids,
    )
    upgraded = _evaluate_variant(
        service,
        queries,
        tenant_id=tenant_id,
        label="upgraded_rewrite_and_section_dedup",
        enable_rewrite=True,
        max_per_section=2,
        coarse_per_query=18,
        rerank_Pool_size=12,
        valid_corpus_ids=valid_corpus_ids,
    )

    report = {
        "benchmark": "phase1_rd_testing_retrieval_ab",
        "measured_at": datetime.now(UTC).isoformat(),
        "corpus": ingest_stats,
        "dataset_size": len(queries),
        "baseline": baseline,
        "upgraded": upgraded,
        "improvement": {
            "hit_at_1_delta": round(upgraded["hit_at_1"] - baseline["hit_at_1"], 4),
            "hit_at_3_delta": round(upgraded["hit_at_3"] - baseline["hit_at_3"], 4),
            "hit_at_5_delta": round(upgraded["hit_at_5"] - baseline["hit_at_5"], 4),
            "mrr_at_5_delta": round(upgraded["mrr_at_5"] - baseline["mrr_at_5"], 4),
            "recovered_misses_count": baseline["total_queries"]
            - baseline["hit_at_5_count"]
            - (upgraded["total_queries"] - upgraded["hit_at_5_count"]),
        },
    }
    OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
    OUTPUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    print(
        f"[Phase 1 Eval] Corpus={ingest_stats['total_chunks']} chunks | Queries={len(queries)}\n"
        f"  Baseline : Hit@1={baseline['hit_at_1']:.2%}, Hit@5={baseline['hit_at_5']:.2%} ({baseline['hit_at_5_count']}/{len(queries)}), MRR={baseline['mrr_at_5']:.4f}, P95={baseline['latency_p95_ms']}ms\n"
        f"  Upgraded : Hit@1={upgraded['hit_at_1']:.2%}, Hit@5={upgraded['hit_at_5']:.2%} ({upgraded['hit_at_5_count']}/{len(queries)}), MRR={upgraded['mrr_at_5']:.4f}, P95={upgraded['latency_p95_ms']}ms"
    )


if __name__ == "__main__":
    main()
