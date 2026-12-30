"""Phase 4 HTTP API 服务集成测试：验证协同工作台 REST 接口、CAS 冲突拦截与在线压测端点。"""

from __future__ import annotations

from contextlib import contextmanager
from pathlib import Path
import socket
import threading
import time
from typing import Iterator

from fastapi.testclient import TestClient
import httpx
import uvicorn

from back.interfaces.http.app import create_hub_app
from target_demo_app.app import create_target_app


def _pick_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as s:
        s.bind(("127.0.0.1", 0))
        return int(s.getsockname()[1])


@contextmanager
def _target_server(db_path: Path) -> Iterator[str]:
    port = _pick_port()
    app = create_target_app(db_path=db_path)
    server = uvicorn.Server(uvicorn.Config(app, host="127.0.0.1", port=port, log_level="error"))
    t = threading.Thread(target=server.run, daemon=True)
    t.start()
    url = f"http://127.0.0.1:{port}"
    for _ in range(50):
        try:
            if httpx.get(f"{url}/health", timeout=1.0).status_code == 200:
                break
        except Exception:
            time.sleep(0.1)
    try:
        yield url
    finally:
        server.should_exit = True
        t.join(timeout=5.0)


PW = "demo-pass-123"


def _login(client: TestClient, user_id: str) -> dict[str, str]:
    r = client.post("/api/auth/login", json={"username": user_id, "password": PW, "token_in_body": True})
    assert r.status_code == 200, r.text
    client.cookies.clear()  # 这些测试用 Authorization 头区分身份
    return {"Authorization": f"Bearer {r.json()['token']}"}


def test_hub_http_endpoints_and_cas_governance(tmp_path: Path) -> None:
    with _target_server(tmp_path / "target_p4.db") as target_url:
        hub_app = create_hub_app(
            db_path=tmp_path / "hub_p4.db",
            redis_url="redis://127.0.0.1:16379/0",
            target_base_url=target_url,
            demo_password=PW,
        )
        # 第二位测试负责人，用来演示并发评审冲突
        hub_app.state.auth.upsert_user("qa_lead_qian", "钱", "lead")
        hub_app.state.auth.set_password("qa_lead_qian", PW)
        with TestClient(hub_app) as client:
            lead = _login(client, "qa_lead_zhou")
            lead2 = _login(client, "qa_lead_qian")
            alice = _login(client, "qa_alice")
            health = client.get("/api/health")
            assert health.status_code == 200
            assert health.json()["target_reachable"] is True

            # 切换靶机故障开关并验证透传
            put_cfg = client.put(
                "/api/target/config",
                headers=lead,
                json={"bug_idor_enabled": False, "bug_concurrent_import": False, "ui_refactor_v2": True},
            )
            assert put_cfg.status_code == 200
            assert put_cfg.json()["fault_flags"]["ui_refactor_v2"] is True

            # 生成套件 -> CAS 审批 -> 二次旧版本审批返回 409
            gen_resp = client.post(
                "/api/suites/generate",
                headers=alice,
                json={
                    "title": "HTTP API 端到端套件治理验证",
                    "requirement_input": "验证文档越权 403 与表格导入幂等防重",
                    "target_type": "api",
                    "role_required": "member_a",
                    "exclusive_env": False,
                    "visibility_tier": "pending_review",
                    "creator_id": "qa_alice",
                    "run_smoke_check": True,
                    "use_live_llm": False,
                },
            )
            assert gen_resp.status_code == 200
            suite = gen_resp.json()["suite"]
            suite_id = suite["suite_id"]

            rev_ok = client.post(
                f"/api/suites/{suite_id}/review",
                headers=lead,
                json={"action": "approve", "expected_version": 1},
            )
            assert rev_ok.status_code == 200
            assert rev_ok.json()["status"] == "APPROVED"

            rev_conflict = client.post(
                f"/api/suites/{suite_id}/review",
                headers=lead2,
                json={"action": "approve", "expected_version": 1},
            )
            assert rev_conflict.status_code == 409

            # 执行 Mode B 确定性回归
            run_resp = client.post(f"/api/runs/{suite_id}", headers=alice)
            assert run_resp.status_code == 200
            assert run_resp.json()["passed"] is True
            assert run_resp.json()["llm_tokens_used"] == 0

            # 在线 Redis Lua 16 协程突发压测接口
            burst = client.post("/api/accounts/stress", headers=lead)
            assert burst.status_code == 200
            assert burst.json()["overlap_violations"] == 0
            assert burst.json()["total_leases"] == 64

            # 经验治理与看板总览聚合
            exp_create = client.post(
                "/api/experiences",
                headers=alice,
                json={
                    "owner_id": "qa_alice",
                    "tier": "pending_review",
                    "module": "鉴权测试",
                    "title": "注意子路由权限继承",
                    "content": "评论与导出接口需同步断言角色裁剪。",
                    "applicable_version": "v1.0",
                },
            )
            assert exp_create.status_code == 200
            note_id = exp_create.json()["note_id"]
            assert (
                client.post(
                    f"/api/experiences/{note_id}/review",
                    headers=lead,
                    json={"action": "approve"},
                ).status_code
                == 200
            )
            # 已经处理过的不能再审一次；别人的私人草稿也不能被发布
            assert client.post(f"/api/experiences/{note_id}/review", headers=lead, json={"action": "freeze"}).status_code == 409
            draft = client.post(
                "/api/experiences", headers=alice,
                json={"tier": "personal", "module": "鉴权测试", "title": "我的草稿", "content": "还没想好，先记一下。"},
            ).json()["note_id"]
            assert client.post(f"/api/experiences/{draft}/review", headers=lead, json={"action": "approve"}).status_code == 409

            overview = client.get("/api/dashboard/overview", headers=lead)
            assert overview.status_code == 200
            ov = overview.json()
            assert ov["efficiency"]["totals"]["suites"] == 1
            assert ov["efficiency"]["token_cost_metrics"]["ci_regression_tokens"] == 0


def test_hub_requires_login_and_lead_review(tmp_path: Path) -> None:
    hub_app = create_hub_app(
        db_path=tmp_path / "hub_auth.db",
        redis_url="redis://127.0.0.1:16379/0",
        target_base_url="http://127.0.0.1:9",
        demo_password=PW,
    )
    with TestClient(hub_app) as client:
        # 没登录、伪造令牌、密码错误都进不来；健康检查不用登录
        assert client.get("/api/health").status_code == 200
        assert client.get("/api/suites").status_code == 401
        assert client.get("/api/suites", headers={"Authorization": "Bearer forged"}).status_code == 401
        assert client.post("/api/auth/login", json={"username": "qa_alice", "password": "wrong"}).status_code == 401

        lead = _login(client, "qa_lead_zhou")
        alice = _login(client, "qa_alice")
        assert client.get("/api/auth/me", headers=alice).json()["user"]["role"] == "tester"

        # 请求体里自报身份无效：生成者记成登录的人
        gen = client.post(
            "/api/suites/generate",
            headers=alice,
            json={
                "title": "权限校验套件",
                "requirement_input": "验证文档越权 403",
                "creator_id": "qa_lead_zhou",
                "run_smoke_check": False,
                "use_live_llm": False,
            },
        )
        assert gen.status_code == 200, gen.text
        suite = gen.json()["suite"]
        assert suite["creator_id"] == "qa_alice"

        # 测试工程师不能评审、不能切换演示开关
        tester_review = client.post(
            f"/api/suites/{suite['suite_id']}/review",
            headers=alice,
            json={"action": "approve", "expected_version": 1},
        )
        assert tester_review.status_code == 403
        assert client.put("/api/target/config", headers=alice, json={}).status_code == 403

        # 团队里只有一位测试负责人时，可以自己启用自己的套件（否则永远卡住），并记进安全日志
        assert client.get("/api/auth/me", headers=lead).json()["user"]["sole_lead"] is True
        solo = client.post(
            "/api/suites/generate",
            headers=lead,
            json={"title": "唯一负责人的套件", "requirement_input": "验证导入幂等", "run_smoke_check": False, "use_live_llm": False},
        )
        assert solo.status_code == 200, solo.text
        solo_review = client.post(
            f"/api/suites/{solo.json()['suite']['suite_id']}/review",
            headers=lead,
            json={"action": "approve", "expected_version": 1},
        )
        assert solo_review.status_code == 200, solo_review.text

        # 有了第二位测试负责人之后，不能再评审自己生成的套件
        assert client.post("/api/admin/users/qa_lin/role", headers=lead, json={"role": "lead"}).status_code == 200
        assert client.get("/api/auth/me", headers=lead).json()["user"]["sole_lead"] is False
        own = client.post(
            "/api/suites/generate",
            headers=lead,
            json={"title": "负责人自己的套件", "requirement_input": "验证导入幂等", "run_smoke_check": False, "use_live_llm": False},
        )
        assert own.status_code == 200, own.text
        own_review = client.post(
            f"/api/suites/{own.json()['suite']['suite_id']}/review",
            headers=lead,
            json={"action": "approve", "expected_version": 1},
        )
        assert own_review.status_code == 403
        assert "不能评审自己" in own_review.json()["detail"]

        # 退出后令牌失效
        assert client.post("/api/auth/logout", headers=alice).status_code == 200
        assert client.get("/api/auth/me", headers=alice).status_code == 401
