"""任务级测试数据标签隔离、强制 Teardown 清理与环境排他串行锁。"""

from __future__ import annotations

from contextlib import asynccontextmanager
from dataclasses import dataclass
import os
import secrets
from typing import Any, AsyncIterator

import httpx
from back.core.http_client import shared_ssl_context

from back.core.target_profile import DEMO_CLEANUP_PATH
from back.execution.account_pool import AccountPoolService

EXCLUSIVE_ACQUIRE_LUA = """
if redis.call('EXISTS', KEYS[1]) == 0 then
    redis.call('SET', KEYS[1], ARGV[1], 'PX', tonumber(ARGV[2]), 'NX')
    return 1
end
return 0
"""

EXCLUSIVE_RELEASE_LUA = """
if redis.call('GET', KEYS[1]) == ARGV[1] then
    return redis.call('DEL', KEYS[1])
end
return 0
"""


@dataclass(frozen=True)
class IsolatedRunContext:
    run_id: str
    run_prefix: str
    target_base_url: str
    exclusive_env: bool


class TestIsolationCoordinator:
    """保证每次回归运行的 tp_run_<id> 数据在结束或异常时自动清理，并串行化全局配置测试。"""

    __test__ = False

    def __init__(
        self,
        account_pool: AccountPoolService,
        *,
        target_base_url: str | None = None,
    ) -> None:
        self.account_pool = account_pool
        self.target_base_url = (
            target_base_url or os.getenv("TARGET_APP_URL") or "http://127.0.0.1:18100"
        ).rstrip("/")

    @staticmethod
    def new_run_prefix(run_id: str | None = None) -> tuple[str, str]:
        rid = run_id or secrets.token_hex(5)
        clean = "".join(c for c in rid if c.isalnum())[:12] or secrets.token_hex(4)
        return clean, f"tp_run_{clean}"

    async def cleanup_prefix(
        self,
        run_prefix: str,
        *,
        http_client: httpx.AsyncClient | None = None,
        base_url: str | None = None,
        cleanup_path: str = DEMO_CLEANUP_PATH,
    ) -> dict[str, Any]:
        """调用被测系统的清理接口，清除本次运行造的带前缀数据；没配清理接口就跳过。"""
        if not cleanup_path:
            return {"skipped": True, "reason": "被测系统没有配置清理接口"}
        url = f"{(base_url or self.target_base_url).rstrip('/')}{cleanup_path.replace('{prefix}', run_prefix)}"
        if http_client is not None:
            resp = await http_client.delete(url, timeout=10.0)
            resp.raise_for_status()
            return resp.json()

        async with httpx.AsyncClient(timeout=10.0, verify=shared_ssl_context()) as client:
            resp = await client.delete(url)
            resp.raise_for_status()
            try:
                return resp.json()
            except ValueError:
                return {"status_code": resp.status_code}

    @asynccontextmanager
    async def isolated_run(
        self,
        *,
        run_id: str | None = None,
        exclusive_env: bool = False,
        http_client: httpx.AsyncClient | None = None,
        cleanup_logs: list[dict[str, Any]] | None = None,
        base_url: str | None = None,
        cleanup_path: str = DEMO_CLEANUP_PATH,
    ) -> AsyncIterator[IsolatedRunContext]:
        import asyncio

        rid, prefix = self.new_run_prefix(run_id)
        lock_key = f"{self.account_pool.ns}:exclusive_env_lock"
        lock_token = f"excl_{secrets.token_hex(8)}"

        if exclusive_env:
            for _ in range(200):
                ok = await self.account_pool.client.eval(
                    EXCLUSIVE_ACQUIRE_LUA, 1, lock_key, lock_token, "15000"
                )
                if int(ok or 0) == 1:
                    break
                await asyncio.sleep(0.05)
            else:
                raise TimeoutError("等待全局排他测试环境锁超时")

        ctx = IsolatedRunContext(
            run_id=rid,
            run_prefix=prefix,
            target_base_url=(base_url or self.target_base_url).rstrip("/"),
            exclusive_env=exclusive_env,
        )
        try:
            yield ctx
        finally:
            try:
                summary = await self.cleanup_prefix(
                    prefix, http_client=http_client, base_url=ctx.target_base_url, cleanup_path=cleanup_path
                )
                if cleanup_logs is not None:
                    cleanup_logs.append(summary)
            finally:
                if exclusive_env:
                    await self.account_pool.client.eval(
                        EXCLUSIVE_RELEASE_LUA, 1, lock_key, lock_token
                    )
