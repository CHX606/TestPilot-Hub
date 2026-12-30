"""测自己的系统：页面上配置被测地址、测试角色和令牌，上传接口文档。

以前地址、角色、测试账号和清理接口都写死成内置演示应用，TestPilot 只能测它自带的演示应用。
"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from back.core.target_profile import TargetProfile, TargetRole, roles_prompt, validate_profile
from back.execution.account_pool import AccountPoolService
from back.execution.isolation import TestIsolationCoordinator
from back.execution.regression_runner import DeterministicRegressionRunner
from back.infrastructure.persistence.hub_store import TestPilotStore
from back.interfaces.http.app import create_hub_app
from tests.test_phase3_workflows import _live_target_server
from tests.test_phase4_http_api import PW, _login


def test_profile_validation_and_prompt() -> None:
    ok = TargetProfile("https://shop.example.com", [TargetRole("buyer", "买家", "t1"), TargetRole("seller", "卖家", "t2")], custom=True)
    validate_profile(ok)
    text = roles_prompt(ok)
    assert "`buyer`：买家" in text and '"primary"' in text and "member_a" not in text
    for bad, msg in [
        (TargetProfile("shop.example.com", ok.roles), "http"),
        (TargetProfile("https://x", []), "至少"),
        (TargetProfile("https://x", [TargetRole("Buyer", "买家")]), "小写"),
        (TargetProfile("https://x", [TargetRole("buyer", "")]), "说明"),
        (TargetProfile("https://x", [TargetRole("a", "x"), TargetRole("a", "y")]), "重复"),
        (TargetProfile("https://x", ok.roles, cleanup_path="/cleanup"), "{prefix}"),
    ]:
        with pytest.raises(ValueError, match=msg):
            validate_profile(bad)


def test_profile_api_keeps_tokens_secret(tmp_path: Path) -> None:
    app = create_hub_app(db_path=tmp_path / "hub.db", redis_url="redis://127.0.0.1:16379/0", demo_password=PW)
    with TestClient(app) as client:
        lead, alice = _login(client, "qa_lead_zhou"), _login(client, "qa_alice")
        assert client.get("/api/target/profile", headers=lead).json()["custom"] is False  # 默认是演示应用
        body = {
            "base_url": "https://shop.example.com/",
            "cleanup_path": "",
            "roles": [
                {"role": "buyer", "description": "普通买家", "token": "secret-buyer"},
                {"role": "seller", "description": "店铺卖家，只能管自己的店", "token": "secret-seller"},
            ],
        }
        assert client.put("/api/target/profile", headers=alice, json=body).status_code == 403  # 只有负责人能配
        r = client.put("/api/target/profile", headers=lead, json=body)
        assert r.status_code == 200, r.text
        assert "secret" not in r.text and r.json()["roles"][0]["has_token"] is True
        assert r.json()["base_url"] == "https://shop.example.com"

        # 改说明时不填令牌：沿用原来的
        body["roles"][0] = {"role": "buyer", "description": "普通买家（已实名）", "token": ""}
        assert client.put("/api/target/profile", headers=lead, json=body).status_code == 200
        saved = app.state.store.get_target_profile_json()
        assert saved["roles"][0]["token"] == "secret-buyer"
        # 新加的角色没填令牌：拒绝
        body["roles"].append({"role": "admin", "description": "平台管理员", "token": ""})
        r = client.put("/api/target/profile", headers=lead, json=body)
        assert r.status_code == 400 and "admin" in r.json()["detail"]

        assert client.delete("/api/target/profile", headers=lead).json()["custom"] is False


@pytest.mark.asyncio
async def test_runner_uses_configured_roles_and_tokens(tmp_path: Path) -> None:
    """自己的系统：脚本按配置的角色名拿令牌，不经过演示账号池；没配清理接口就跳过清理。"""
    with _live_target_server(tmp_path / "target.db") as target_url:
        store = TestPilotStore(db_path=tmp_path / "hub.db")
        store.set_target_profile_json(
            TargetProfile(
                target_url,
                [TargetRole("writer", "能写文档的成员", "tok_member_a_01_seed"),
                 TargetRole("visitor", "只读访客", "tok_readonly_guest_01_seed")],
                custom=True,
            ).to_json()
        )
        pool = AccountPoolService("redis://127.0.0.1:16379/0", namespace="tp_profile_test")
        runner = DeterministicRegressionRunner(
            store=store, account_pool=pool,
            isolation=TestIsolationCoordinator(pool, target_base_url="http://127.0.0.1:9"),  # 不该用到这个地址
        )
        script = (
            "def test_roles(tp_http, tp_tokens):\n"
            "    assert set(tp_tokens) == {'primary', 'writer', 'visitor'}\n"
            "    assert tp_tokens['primary'] == tp_tokens['writer']\n"
            "    r = tp_http.get('/api/v1/documents', headers={'Authorization': f\"Bearer {tp_tokens['visitor']}\"})\n"
            "    assert r.status_code == 200\n"
        )
        res = await runner.execute_script_raw(script_code=script, role_required="member_a")
        await pool.close()
    assert res["passed"], res["stdout"] + res["stderr"]


def test_upload_openapi_into_knowledge(tmp_path: Path) -> None:
    app = create_hub_app(db_path=tmp_path / "hub.db", redis_url="redis://127.0.0.1:16379/0", demo_password=PW)
    spec = """
openapi: 3.0.0
info: {title: shop, version: '1'}
paths:
  /orders/{order_id}:
    get:
      summary: 查看订单
      description: 只有下单的买家本人和店铺卖家能看，其他人返回 404
      responses: {'200': {description: ok}, '404': {description: 不存在或无权查看}}
"""
    with TestClient(app) as client:
        lead = _login(client, "qa_lead_zhou")
        system = client.post("/api/systems", headers=lead, json={"base_url": "http://127.0.0.1:9", "roles": [{"role": "buyer", "description": "买家", "token": "t"}]}).json()["id"]
        lead = {**lead, "X-System": system}
        bad = client.post("/api/knowledge/upload", headers=lead,
                          json={"kind": "openapi", "filename": "x.yaml", "content": "not: [valid"})
        assert bad.status_code == 400
        r = client.post("/api/knowledge/upload", headers=lead,
                        json={"kind": "openapi", "filename": "shop.yaml", "content": spec, "replace_existing": True})
        assert r.status_code == 200, r.text
        assert r.json()["chunks"] >= 1
        items = client.get("/api/knowledge/sources", headers=lead).json()["items"]
        assert [i["filename"] for i in items] == ["shop.yaml"]
