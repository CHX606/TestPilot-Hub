"""Phase 2 Redis Lua 测试账号池 24 并发协程高竞争零冲突压力测试脚本。

测试场景：
- 仅投放 4 个同角色测试账号（stress_user_01 .. stress_user_04）；
- 启动 24 个并发异步 Worker 协程（6:1 超额争抢），每个协程循环借锁、持锁业务模拟（含看门狗续期）、校验排他性并释放锁，共完成 240 次完整租约周期；
- 额外执行伪造令牌攻击拦截验证与 Worker 崩溃 TTL 自动回收延迟测量；
- 输出真实压测 JSON 到 benchmarks/results/phase2_account_pool_stress.json。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime
import json
import math
from pathlib import Path
from statistics import mean
import time
from typing import Any

from back.execution.account_pool import AccountPoolService

ROOT_DIR = Path(__file__).resolve().parents[1]
OUTPUT_PATH = ROOT_DIR / "benchmarks" / "results" / "phase2_account_pool_stress.json"


def _percentile(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    ordered = sorted(values)
    idx = max(0, min(len(ordered) - 1, math.ceil((p / 100.0) * len(ordered)) - 1))
    return round(ordered[idx], 2)


async def run_stress_benchmark(
    *,
    concurrency: int = 24,
    loops_per_worker: int = 10,
    pool_size: int = 4,
) -> dict[str, Any]:
    pool = AccountPoolService(namespace="tp:stress_bench")
    stress_accounts = [
        {
            "username": f"stress_user_{i:02d}",
            "password": f"pass_{i:02d}",
            "role": "stress_member",
            "department": "qa_bench",
        }
        for i in range(1, pool_size + 1)
    ]

    try:
        # 清理旧压测命名空间
        old_keys = await pool.client.keys("tp:stress_bench:*")
        if old_keys:
            await pool.client.delete(*old_keys)
        await pool.seed_accounts(stress_accounts, clear_leases=True)

        active_holders: dict[str, str] = {}
        overlap_violations = 0
        forged_release_blocked = 0
        wait_latencies_ms: list[float] = []
        usage_counter: dict[str, int] = {acc["username"]: 0 for acc in stress_accounts}
        total_completed = 0

        async def worker(worker_idx: int) -> None:
            nonlocal overlap_violations, forged_release_blocked, total_completed
            holder = f"worker-{worker_idx:02d}"
            for step in range(loops_per_worker):
                t0 = time.perf_counter()
                async with pool.lease_context(
                    "stress_member",
                    holder_id=holder,
                    ttl_ms=450,
                    wait_timeout_s=20.0,
                ) as lease:
                    wait_ms = (time.perf_counter() - t0) * 1000.0
                    wait_latencies_ms.append(wait_ms)

                    # 核心排他性不变量断言：同一时刻一个测试账号绝不能被两个协程同时持有
                    if lease.username in active_holders:
                        overlap_violations += 1
                    active_holders[lease.username] = f"{holder}#s{step}"
                    usage_counter[lease.username] += 1

                    # 随机在持锁期间由旁路伪造令牌尝试恶意释放该账号锁，必须 100% 被 Lua 拒绝
                    if step == 0:
                        hijack = await pool.release(lease.username, "hijack_wrong_token")
                        if not hijack:
                            forged_release_blocked += 1
                        else:
                            overlap_violations += 1

                    # 模拟测试脚本运行（跨过一次看门狗续期窗口 > 150ms）
                    await asyncio.sleep(0.025 if step % 3 != 0 else 0.18)

                    if active_holders.get(lease.username) != f"{holder}#s{step}":
                        overlap_violations += 1
                    active_holders.pop(lease.username, None)
                    total_completed += 1

        bench_start = time.perf_counter()
        await asyncio.gather(*(worker(i) for i in range(1, concurrency + 1)))
        total_wall_ms = round((time.perf_counter() - bench_start) * 1000.0, 2)

        # 验证崩溃未释放锁的 TTL 自动回收能力
        crashed_leases = []
        for i in range(pool_size):
            cl = await pool.acquire("stress_member", holder_id=f"crashed-{i}", ttl_ms=320)
            crashed_leases.append(cl)
        # 此时池已满，新任务等待崩溃锁 TTL 过期回收
        t_rec = time.perf_counter()
        recovered = await pool.acquire("stress_member", holder_id="recovery-probe", ttl_ms=1000)
        crash_recovery_ms = round((time.perf_counter() - t_rec) * 1000.0, 2)
        await pool.release(recovered.username, recovered.lease_token)

        result = {
            "benchmark": "phase2_redis_lua_account_pool_stress",
            "measured_at": datetime.now(UTC).isoformat(),
            "redis_url": pool.redis_url,
            "parameters": {
                "concurrent_workers": concurrency,
                "loops_per_worker": loops_per_worker,
                "expected_total_leases": concurrency * loops_per_worker,
                "account_pool_size": pool_size,
                "contention_ratio": f"{concurrency}:{pool_size}",
                "lease_ttl_ms": 450,
            },
            "results": {
                "completed_leases": total_completed,
                "overlap_violations": overlap_violations,
                "forged_release_attempts_blocked": forged_release_blocked,
                "total_wall_time_ms": total_wall_ms,
                "throughput_leases_per_sec": round(total_completed / (total_wall_ms / 1000.0), 2),
                "acquire_wait_mean_ms": round(mean(wait_latencies_ms), 2),
                "acquire_wait_p50_ms": _percentile(wait_latencies_ms, 50),
                "acquire_wait_p95_ms": _percentile(wait_latencies_ms, 95),
                "crash_ttl_recovery_ms": crash_recovery_ms,
                "per_account_lease_distribution": usage_counter,
            },
        }
        OUTPUT_PATH.parent.mkdir(parents=True, exist_ok=True)
        OUTPUT_PATH.write_text(
            json.dumps(result, ensure_ascii=False, indent=2) + "\n", encoding="utf-8"
        )
        return result
    finally:
        cleanup_keys = await pool.client.keys("tp:stress_bench:*")
        if cleanup_keys:
            await pool.client.delete(*cleanup_keys)
        await pool.close()


if __name__ == "__main__":
    summary = asyncio.run(run_stress_benchmark())
    res = summary["results"]
    print(
        f"[Phase 2 Stress] Workers={summary['parameters']['concurrent_workers']} | Pool={summary['parameters']['account_pool_size']} | "
        f"Leases={res['completed_leases']} | OverlapViolations={res['overlap_violations']} | "
        f"Throughput={res['throughput_leases_per_sec']} leases/s | WaitP95={res['acquire_wait_p95_ms']}ms | "
        f"CrashRecovery={res['crash_ttl_recovery_ms']}ms"
    )
