"""测试账号池：只借脚本用到的角色；账号都在用时返回 503 而不是 500。"""

from __future__ import annotations

from pathlib import Path

from fastapi.testclient import TestClient
import pytest

from back.execution.account_pool import AccountPoolBusyError, AccountPoolService
from back.execution.regression_runner import roles_needed
from back.interfaces.http.app import create_hub_app
from tests.test_phase4_http_api import PW, _login


def test_only_roles_the_script_uses_are_leased() -> None:
    script = (
        "def test_idor(tp_http, tp_tokens, tp_run_prefix):\n"
        "    a = tp_tokens['primary']\n"
        "    b = tp_tokens[\"member_b\"]\n"
    )
    assert roles_needed(script, "member_a") == ["member_a", "member_b"]
    # 不用 tp_tokens 的（比如只看页面）只借主角色
    assert roles_needed("def test_ui(tp_page, tp_base_url):\n    pass\n", "admin") == ["admin"]
    # 用变量取令牌，看不出要哪个：保守地全借
    dynamic = "def test_all(tp_tokens):\n    for r in ['admin', 'readonly_guest']:\n        assert tp_tokens[r]\n"
    assert roles_needed(dynamic, "member_a") == ["admin", "member_a", "member_b", "readonly_guest"]


def test_busy_pool_returns_503(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    async def always_busy(self, role, **_kw):  # noqa: ANN001
        raise AccountPoolBusyError(f"等待角色 [{role}] 空闲测试账号超时（>15.0s）")

    monkeypatch.setattr(AccountPoolService, "acquire", always_busy)
    app = create_hub_app(db_path=tmp_path / "busy.db", redis_url="redis://127.0.0.1:16379/0",
                         target_base_url="http://127.0.0.1:9", demo_password=PW)
    with TestClient(app) as client:
        alice = _login(client, "qa_alice")
        suite = client.post(
            "/api/suites/generate", headers=alice,
            json={"title": "忙时测试", "requirement_input": "订单查询只能看自己的订单", "use_live_llm": False,
                  "run_smoke_check": False},
        ).json()["suite"]
        r = client.post(f"/api/runs/{suite['suite_id']}", headers=alice)
        assert r.status_code == 503 and r.headers["retry-after"] == "10"
        assert "测试账号都在用" in r.json()["detail"]
