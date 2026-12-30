"""Phase 2 内置被测靶机、Redis Lua 账号池锁与数据前缀自动清理测试。"""

from __future__ import annotations

import asyncio
from pathlib import Path

import httpx
import pytest

from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from target_demo_app.app import create_target_app


@pytest.fixture()
def target_app(tmp_path: Path):
    return create_target_app(tmp_path / "target_test.db")


async def test_target_app_healthy_security_idempotency_and_optimistic_lock(target_app) -> None:
    transport = httpx.ASGITransport(app=target_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://target.local") as client:
        # 1. 未认证拦截
        r_unauth = await client.get("/api/v1/auth/me")
        assert r_unauth.status_code == 401

        # 2. admin 创建 confidential 文档，member_b 越权访问返回 403 DOC_FORBIDDEN_IDOR
        admin_hdr = {"Authorization": "Bearer tok_admin_01_seed"}
        mb_hdr = {"Authorization": "Bearer tok_member_b_01_seed"}
        guest_hdr = {"Authorization": "Bearer tok_readonly_guest_01_seed"}

        r_create = await client.post(
            "/api/v1/documents",
            headers=admin_hdr,
            json={
                "title": "tp_run_unit 季度并购机密",
                "content": "绝密内容",
                "visibility": "confidential",
            },
        )
        assert r_create.status_code == 201
        doc_id = r_create.json()["doc_id"]

        r_idor = await client.get(f"/api/v1/documents/{doc_id}", headers=mb_hdr)
        assert r_idor.status_code == 403
        assert r_idor.json()["detail"]["error_code"] == "DOC_FORBIDDEN_IDOR"

        # 3. 乐观锁 CAS 版本冲突校验
        r_patch1 = await client.patch(
            f"/api/v1/documents/{doc_id}",
            headers=admin_hdr,
            json={"content": "第二次修订", "expected_version": 1},
        )
        assert r_patch1.status_code == 200
        assert r_patch1.json()["version"] == 2

        r_patch_stale = await client.patch(
            f"/api/v1/documents/{doc_id}",
            headers=admin_hdr,
            json={"content": "过期修订", "expected_version": 1},
        )
        assert r_patch_stale.status_code == 409
        assert r_patch_stale.json()["detail"]["error_code"] == "VERSION_CONFLICT"

        # 4. 共享表格幂等重放、防公式注入与导出手机号脱敏
        ma_hdr = {"Authorization": "Bearer tok_member_a_01_seed"}
        rows = [{"item_name": "云服务器采购", "amount": 3200.5, "contact_phone": "13812345678"}]
        r_imp1 = await client.post(
            "/api/v1/sheets/import",
            headers={**ma_hdr, "Idempotency-Key": "idem-unit-key-001"},
            json={"sheet_name": "tp_run_unit 采购表", "rows": rows},
        )
        assert r_imp1.status_code == 201
        assert r_imp1.json()["idempotent_replayed"] is False
        sheet_id = r_imp1.json()["sheet_id"]

        r_imp2 = await client.post(
            "/api/v1/sheets/import",
            headers={**ma_hdr, "Idempotency-Key": "idem-unit-key-001"},
            json={"sheet_name": "tp_run_unit 采购表", "rows": rows},
        )
        assert r_imp2.status_code == 201
        assert r_imp2.json()["idempotent_replayed"] is True
        assert r_imp2.json()["sheet_id"] == sheet_id

        r_formula = await client.post(
            "/api/v1/sheets/import",
            headers={**ma_hdr, "Idempotency-Key": "idem-unit-formula-01"},
            json={
                "sheet_name": "恶意表",
                "rows": [{"item_name": "=CMD|' /C calc'!A0", "amount": 10}],
            },
        )
        assert r_formula.status_code == 422
        assert r_formula.json()["detail"]["error_code"] == "CSV_FORMULA_INJECTION"

        r_exp_guest = await client.get(
            f"/api/v1/sheets/{sheet_id}/export", headers=guest_hdr
        )
        assert r_exp_guest.status_code == 200
        assert r_exp_guest.json()["masked"] is True
        assert r_exp_guest.json()["rows"][0]["contact_phone"] == "138****5678"


async def test_target_app_fault_switches_and_teardown_cleanup(target_app) -> None:
    transport = httpx.ASGITransport(app=target_app)
    async with httpx.AsyncClient(transport=transport, base_url="http://target.local") as client:
        # V1 UI 包含「新建团队文档」
        html_v1 = (await client.get("/app")).text
        assert "新建团队文档" in html_v1

        # 注入三类靶标开关
        await client.put(
            "/api/v1/target-config",
            json={
                "bug_idor_enabled": True,
                "bug_concurrent_import": True,
                "ui_refactor_v2": True,
            },
        )
        html_v2 = (await client.get("/app")).text
        assert "创建协作空间文档" in html_v2
        assert "批量上传表格" in html_v2

        # 开启 BUG_IDOR_ENABLED 后，member_b 可越权读取管理员机密文档
        r_leak = await client.get(
            "/api/v1/documents/doc_seed_admin_secret",
            headers={"Authorization": "Bearer tok_member_b_01_seed"},
        )
        assert r_leak.status_code == 200

        # 开启 BUG_CONCURRENT_IMPORT 后，负数金额触发 500 崩溃
        r_crash = await client.post(
            "/api/v1/sheets/import",
            headers={
                "Authorization": "Bearer tok_member_a_01_seed",
                "Idempotency-Key": "idem-crash-001",
            },
            json={"sheet_name": "tp_run_clean1 异常表", "rows": [{"item_name": "坏账", "amount": -5}]},
        )
        assert r_crash.status_code == 500


@pytest.mark.live_infra
async def test_redis_lua_account_pool_ownership_watchdog_and_ttl_recovery(target_app) -> None:
    pool = AccountPoolService(namespace="tp:pytest_pool")
    try:
        await pool.seed_accounts(clear_leases=True)

        # admin 角色仅有 admin_01、admin_02 两个账号
        l1 = await pool.try_acquire("admin", holder_id="worker-1", ttl_ms=1500)
        l2 = await pool.try_acquire("admin", holder_id="worker-2", ttl_ms=1500)
        l3 = await pool.try_acquire("admin", holder_id="worker-3", ttl_ms=1500)
        assert l1 is not None and l2 is not None
        assert l1.username != l2.username
        assert l3 is None

        # 伪造 lease_token 尝试续期或释放他人锁必须返回 False
        assert await pool.renew(l1.username, "forged_token", ttl_ms=5000) is False
        assert await pool.release(l1.username, "forged_token") is False

        # 合法释放 l1 后可立即再次借出
        assert await pool.release(l1.username, l1.lease_token) is True
        l4 = await pool.try_acquire("admin", holder_id="worker-4", ttl_ms=400)
        assert l4 is not None and l4.username == l1.username

        # 模拟 worker-4 崩溃不调用 release，等待 450ms 后 TTL 自动回收
        await asyncio.sleep(0.48)
        l5 = await pool.try_acquire("admin", holder_id="worker-5", ttl_ms=1500)
        assert l5 is not None and l5.username == l1.username
        await pool.release(l5.username, l5.lease_token)
        await pool.release(l2.username, l2.lease_token)

        # 验证任务级异常中断时 tp_run_<id> 仍被强制清理
        transport = httpx.ASGITransport(app=target_app)
        cleanup_logs: list[dict] = []
        async with httpx.AsyncClient(transport=transport, base_url="http://target.local") as client:
            coord = TestIsolationCoordinator(pool, target_base_url="http://target.local")
            captured_prefix = ""
            with pytest.raises(RuntimeError, match="boom"):
                async with coord.isolated_run(
                    exclusive_env=True, http_client=client, cleanup_logs=cleanup_logs
                ) as ctx:
                    captured_prefix = ctx.run_prefix
                    await client.post(
                        "/api/v1/documents",
                        headers={"Authorization": "Bearer tok_member_a_01_seed"},
                        json={
                            "title": f"{ctx.run_prefix} 临时测试文档",
                            "content": "temp",
                            "visibility": "team",
                            "run_tag": ctx.run_prefix,
                        },
                    )
                    raise RuntimeError("boom")

            assert len(cleanup_logs) == 1
            assert cleanup_logs[0]["deleted_documents"] == 1
            rem = await client.get(
                f"/api/v1/documents?run_tag={captured_prefix}",
                headers={"Authorization": "Bearer tok_admin_01_seed"},
            )
            assert rem.json()["total"] == 0
    finally:
        await pool.close()
