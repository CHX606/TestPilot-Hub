"""Phase 1b：检索延迟定位与精排候选数取舍（质量 / 延迟曲线）。

背景：升级方案（术语改写 + 章节去重）把 Hit@1 从 68.2% 提到 75.0%，但 P50 延迟从约 2.9s 涨到约 5.6s。
做法：
1. 分阶段计时（改写 / 向量 / 召回 / 融合去重 / 精排），定位耗时来源；
2. 召回侧：多路子查询批量算向量、并行检索（结果与串行逐条一致）；
3. 精排侧：在同一数据集上扫描 CrossEncoder 候选数 4 / 6 / 8 / 12，记录 Hit@1、MRR@5 与延迟，据此选参数。

用法：.venv\\Scripts\\python.exe -m benchmarks.run_rerank_tradeoff
输出：benchmarks/results/phase1b_rerank_tradeoff.json
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
from pathlib import Path

from back.core.paths import PROJECT_ROOT
from back.knowledge.retrieval.rd_retriever import TestKnowledgeService
from benchmarks.run_retrieval_eval import DATASET_PATH, RESOURCES_DIR, _evaluate_variant

OUTPUT_PATH = PROJECT_ROOT / "benchmarks" / "results" / "phase1b_rerank_tradeoff.json"
POOLS = (12, 8, 6, 4)


def _brief(v: dict) -> dict:
    keys = ("hit_at_1", "hit_at_3", "hit_at_5", "mrr_at_5", "latency_mean_ms", "latency_p50_ms", "latency_p95_ms", "stage_mean_ms")
    return {"variant": v["variant"], "config": v["config"], **{k: v[k] for k in keys}}


def main() -> None:
    queries = json.loads(Path(DATASET_PATH).read_text(encoding="utf-8"))["queries"]
    service = TestKnowledgeService()
    tenant_id = "eval_benchmark"
    ingest = service.ingest_default_bundle(RESOURCES_DIR, tenant_id=tenant_id, reset_first=True)
    valid_ids = {str(c["chunk_id"]) for c in service.list_chunks(tenant_id=tenant_id)}
    for warm in ("预热测试查询", "预热 越权 权限 并发"):
        service.retrieve(warm, tenant_id=tenant_id, top_k=3)

    variants = [
        _evaluate_variant(
            service, queries, tenant_id=tenant_id, label="baseline_no_rewrite_pool8",
            enable_rewrite=False, max_per_section=None, coarse_per_query=8, rerank_Pool_size=8,
            valid_corpus_ids=valid_ids,
        )
    ]
    for pool in POOLS:
        variants.append(
            _evaluate_variant(
                service, queries, tenant_id=tenant_id, label=f"upgraded_pool{pool}",
                enable_rewrite=True, max_per_section=2, coarse_per_query=18, rerank_Pool_size=pool,
                valid_corpus_ids=valid_ids,
            )
        )
    report = {
        "benchmark": "phase1b_rerank_pool_tradeoff",
        "measured_at": datetime.now(UTC).isoformat(),
        "corpus": ingest,
        "dataset_size": len(queries),
        "reranker": "BAAI/bge-reranker-v2-m3 ONNX INT8（CPU）",
        "variants": [_brief(v) for v in variants],
        "full": variants,
    }
    OUTPUT_PATH.write_text(json.dumps(report, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    for v in report["variants"]:
        print(v["variant"], "Hit@1", v["hit_at_1"], "MRR@5", v["mrr_at_5"], "P50", v["latency_p50_ms"], "stages", v["stage_mean_ms"])


if __name__ == "__main__":
    main()
