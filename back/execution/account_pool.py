"""测试账号池与 Redis 分布式租约锁服务（AccountPoolService）。

解决多人共享测试环境痛点：
多个自动化回归任务同时借用同一测试账号会导致登录态互踢、角色权限篡改与脏会话冲突。
通过 Redis + Lua 原子脚本实现：
1. ACQUIRE：在同角色候选账号池中原子抢占首个空闲账号并写入带 PX 毫秒超时的 owner_token；
2. RENEW：后台看门狗协程校验 owner_token 一致后自动续期 TTL；
3. RELEASE：严格比对 owner_token 后才删除租约锁，杜绝误释放他人锁；Worker 异常崩溃靠 TTL 自动回收。
"""

from __future__ import annotations

import asyncio
from contextlib import asynccontextmanager
from dataclasses import asdict, dataclass
import json
import os
import secrets
import time
from typing import Any, AsyncIterator

import redis.asyncio as aioredis

from back.core.paths import load_project_env
from target_demo_app.app import SEED_ACCOUNTS

load_project_env()

# Lua 1: 原子遍历角色候选池并借出第一个未被锁定的账号
ACQUIRE_LUA = """
local role_set_key = KEYS[1]
local lease_prefix = ARGV[1]
local meta_prefix = ARGV[2]
local lease_token = ARGV[3]
local holder_id = ARGV[4]
local ttl_ms = tonumber(ARGV[5])
local acquired_at = ARGV[6]

local candidates = redis.call('SMEMBERS', role_set_key)
table.sort(candidates)
for _, username in ipairs(candidates) do
    local lock_key = lease_prefix .. username
    if redis.call('EXISTS', lock_key) == 0 then
        local payload = cjson.encode({
            lease_token = lease_token,
            holder_id = holder_id,
            username = username,
            acquired_at = acquired_at,
            ttl_ms = ttl_ms
        })
        redis.call('SET', lock_key, payload, 'PX', ttl_ms, 'NX')
        local account_json = redis.call('GET', meta_prefix .. username)
        return {username, account_json or '{}'}
    end
end
return nil
"""

# Lua 2: 校验 lease_token 归属后原子续期
RENEW_LUA = """
local lock_key = KEYS[1]
local expected_token = ARGV[1]
local ttl_ms = tonumber(ARGV[2])

local raw = redis.call('GET', lock_key)
if not raw then
    return 0
end
local data = cjson.decode(raw)
if data['lease_token'] ~= expected_token then
    return 0
end
return redis.call('PEXPIRE', lock_key, ttl_ms)
"""

# Lua 3: 校验 lease_token 归属后安全释放锁（绝不误删其他协程已重新抢占的锁）
RELEASE_LUA = """
local lock_key = KEYS[1]
local expected_token = ARGV[1]

local raw = redis.call('GET', lock_key)
if not raw then
    return 0
end
local data = cjson.decode(raw)
if data['lease_token'] ~= expected_token then
    return 0
end
return redis.call('DEL', lock_key)
"""



class AccountPoolBusyError(TimeoutError):
    """某个角色的测试账号都被借走了，等了一阵也没空出来（接口返回 503，让人稍后再试）。"""

@dataclass(frozen=True)
class AccountLease:
    username: str
    password: str
    role: str
    department: str
    static_token: str
    lease_token: str
    holder_id: str
    ttl_ms: int


class AccountPoolService:
    """基于 Redis Lua 的多角色测试账号租约池。"""

    def __init__(
        self,
        redis_url: str | None = None,
        *,
        namespace: str = "tp:acctpool",
    ) -> None:
        self.redis_url = (redis_url or os.getenv("REDIS_URL") or "redis://127.0.0.1:16379/0").strip()
        self.ns = namespace
        self._client: aioredis.Redis | None = None

    @property
    def client(self) -> aioredis.Redis:
        if self._client is None:
            self._client = aioredis.from_url(self.redis_url, decode_responses=True)
        return self._client

    async def close(self) -> None:
        if self._client is not None:
            await self._client.aclose()
            self._client = None

    async def reset_namespace(self) -> None:
        keys = await self.client.keys(f"{self.ns}:*")
        if keys:
            await self.client.delete(*keys)

    def _role_key(self, role: str) -> str:
        return f"{self.ns}:role:{role}"

    def _meta_prefix(self) -> str:
        return f"{self.ns}:meta:"

    def _lease_prefix(self) -> str:
        return f"{self.ns}:lease:"

    async def seed_accounts(
        self, accounts: list[dict[str, str]] | None = None, *, clear_leases: bool = False
    ) -> int:
        pool_items = accounts or SEED_ACCOUNTS
        pipe = self.client.pipeline()
        for acc in pool_items:
            uname = acc["username"]
            role = acc["role"]
            meta = {
                "username": uname,
                "password": acc["password"],
                "role": role,
                "department": acc["department"],
                "static_token": f"tok_{uname}_seed",
            }
            pipe.set(f"{self._meta_prefix()}{uname}", json.dumps(meta))
            pipe.sadd(self._role_key(role), uname)
            pipe.sadd(f"{self.ns}:all_accounts", uname)
            if clear_leases:
                pipe.delete(f"{self._lease_prefix()}{uname}")
        await pipe.execute()
        return len(pool_items)

    async def try_acquire(
        self,
        role: str,
        *,
        holder_id: str,
        ttl_ms: int = 8000,
    ) -> AccountLease | None:
        lease_token = f"lease_{secrets.token_hex(10)}"
        res = await self.client.eval(
            ACQUIRE_LUA,
            1,
            self._role_key(role),
            self._lease_prefix(),
            self._meta_prefix(),
            lease_token,
            holder_id,
            str(ttl_ms),
            f"{time.time():.6f}",
        )
        if not res:
            return None
        username, raw_meta = res[0], res[1]
        meta = json.loads(raw_meta)
        return AccountLease(
            username=username,
            password=meta.get("password", ""),
            role=meta.get("role", role),
            department=meta.get("department", ""),
            static_token=meta.get("static_token", f"tok_{username}_seed"),
            lease_token=lease_token,
            holder_id=holder_id,
            ttl_ms=ttl_ms,
        )

    async def acquire(
        self,
        role: str,
        *,
        holder_id: str,
        ttl_ms: int = 8000,
        wait_timeout_s: float = 15.0,
    ) -> AccountLease:
        deadline = time.monotonic() + wait_timeout_s
        attempt = 0
        while True:
            lease = await self.try_acquire(role, holder_id=holder_id, ttl_ms=ttl_ms)
            if lease is not None:
                return lease
            if time.monotonic() >= deadline:
                raise AccountPoolBusyError(f"等待角色 [{role}] 空闲测试账号超时（>{wait_timeout_s}s）")
            attempt += 1
            sleep_s = min(0.12, 0.015 * (1.3 ** min(attempt, 6)))
            await asyncio.sleep(sleep_s)

    async def renew(self, username: str, lease_token: str, *, ttl_ms: int = 8000) -> bool:
        updated = await self.client.eval(
            RENEW_LUA,
            1,
            f"{self._lease_prefix()}{username}",
            lease_token,
            str(ttl_ms),
        )
        return int(updated or 0) == 1

    async def release(self, username: str, lease_token: str) -> bool:
        deleted = await self.client.eval(
            RELEASE_LUA,
            1,
            f"{self._lease_prefix()}{username}",
            lease_token,
        )
        return int(deleted or 0) == 1

    @asynccontextmanager
    async def lease_context(
        self,
        role: str,
        *,
        holder_id: str,
        ttl_ms: int = 6000,
        wait_timeout_s: float = 15.0,
    ) -> AsyncIterator[AccountLease]:
        """自动借出、后台看门狗续期与退出安全释放上下文管理器。"""
        lease = await self.acquire(
            role, holder_id=holder_id, ttl_ms=ttl_ms, wait_timeout_s=wait_timeout_s
        )
        stop_event = asyncio.Event()
        renew_interval = max(0.05, (ttl_ms / 1000.0) / 3.0)

        async def _watchdog() -> None:
            while not stop_event.is_set():
                try:
                    await asyncio.wait_for(stop_event.wait(), timeout=renew_interval)
                    break
                except TimeoutError:
                    ok = await self.renew(lease.username, lease.lease_token, ttl_ms=ttl_ms)
                    if not ok:
                        break

        watchdog_task = asyncio.create_task(_watchdog())
        try:
            yield lease
        finally:
            stop_event.set()
            watchdog_task.cancel()
            await asyncio.gather(watchdog_task, return_exceptions=True)
            await self.release(lease.username, lease.lease_token)

    async def list_pool_status(self) -> list[dict[str, Any]]:
        usernames = sorted(await self.client.smembers(f"{self.ns}:all_accounts"))
        if not usernames:
            await self.seed_accounts()
            usernames = sorted(await self.client.smembers(f"{self.ns}:all_accounts"))

        statuses: list[dict[str, Any]] = []
        for uname in usernames:
            raw_meta = await self.client.get(f"{self._meta_prefix()}{uname}")
            meta = json.loads(raw_meta) if raw_meta else {"username": uname}
            lock_key = f"{self._lease_prefix()}{uname}"
            raw_lease = await self.client.get(lock_key)
            pttl = await self.client.pttl(lock_key)
            lease_info = json.loads(raw_lease) if raw_lease else None
            statuses.append(
                {
                    "username": uname,
                    "role": meta.get("role", ""),
                    "department": meta.get("department", ""),
                    "locked": lease_info is not None and pttl > 0,
                    "holder_id": lease_info.get("holder_id") if lease_info else None,
                    "lease_token_preview": (
                        lease_info["lease_token"][:12] if lease_info else None
                    ),
                    "remaining_ttl_ms": max(0, int(pttl)) if pttl and pttl > 0 else 0,
                }
            )
        return statuses

    @staticmethod
    def serialize_lease(lease: AccountLease) -> dict[str, Any]:
        return asdict(lease)
