"""各家系统的登录写法不一样：要能自己认出来；登录不上就别开始，也别把自己的 401 当成对方的 bug。"""

from __future__ import annotations

from collections.abc import Iterator
import json
from typing import Any

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
import pytest

from back.core.target_profile import TargetProfile, TargetRole, roles_prompt, validate_profile
from back.execution.login import BEARER, Login, find_login, split, styles_in
from back.execution.probe import replay
from back.interfaces.http import hunts as hr, target_login
from back.knowledge.ingestion.openapi_parser import parse_openapi_spec
from back.workflows.api_spec import compact_spec
from back.workflows.bug_hunt import BugHunter
from benchmarks.run_on_system import build
from tests.test_bug_hunt import DONE, Fake
from tests.test_hunts_api import _finished, _setup, hub  # noqa: F401 - hub 是夹具
from tests.test_probe import _serve, url  # noqa: F401

SPEC = "GET /api/logout — 退出\nGET /api/health — 健康检查\nGET /api/orders/{id} — 看一个订单\nGET /api/orders — 订单列表\nGET /api/admin — 管理员才能看"
TOKENS = {"buyer": "k-buyer", "admin": "k-admin"}


class Shop:
    """登录写法可以换的小系统。"""

    def __init__(self) -> None:
        self.header, self.prefix, self.valid, self.always_200 = "authorization", "Token ", dict((t, r) for r, t in TOKENS.items()), False
        self.logouts = 0
        self.app = FastAPI()
        self.app.get("/api/{name}")(self.page)

    def page(self, name: str, request: Request) -> Any:
        self.logouts += name == "logout"
        if name in {"health", "logout"}:
            return {"ok": True}
        value = request.headers.get(self.header, "")
        role = self.valid.get(value.removeprefix(self.prefix)) if value.startswith(self.prefix) else None
        code = 401 if role is None else 403 if name == "admin" and role != "admin" else 200
        body = {"code": code, "msg": {401: "请先登录", 403: "没有权限"}.get(code, ""), "data": [] if code == 200 else None}
        return JSONResponse(body, status_code=200 if self.always_200 else code)


@pytest.fixture()
def shop() -> Iterator[tuple[Shop, str]]:
    s = Shop()
    with _serve(s.app) as base:
        yield s, base


@pytest.mark.parametrize(("header", "prefix", "docs", "style"), [
    ("authorization", "Bearer ", "", BEARER),
    ("authorization", "Token ", "", "Authorization: Token {token}"),
    ("authorization", "", "", "Authorization: {token}"),
    ("x-api-key", "", "", "X-API-Key: {token}"),
    ("x-shop-key", "", "请求头带上 `X-Shop-Key: <你的密钥>`", "X-Shop-Key: {token}"),
    ("cookie", "sid=", "登录后用 Cookie: sid=<会话编号>", "Cookie: sid={token}"),
])
def test_the_way_to_log_in_is_worked_out(shop: Any, header: str, prefix: str, docs: str, style: str) -> None:
    s, base = shop
    s.header, s.prefix = header, prefix
    got = find_login(base, TOKENS, f"{docs}\n{SPEC}")
    assert (got.style, got.lost) == (style, ()) and set(got.gates) == {"/api/orders", "/api/admin"}
    assert s.logouts == 0  # 试登录时不能碰退出接口，不然令牌就作废了
    out = replay(base, TOKENS, [{"id": "a", "as": "buyer", "path": "/api/orders"}], [{"step": "a", "path": "status", "op": "eq", "value": 401}], style=got.style)
    assert out["trace"][0]["status"] == 200 and out["trace"][0]["login"] == style
    assert "k-buyer" not in json.dumps(out)  # 令牌不能留在步骤记录里


def test_who_cannot_log_in(shop: Any) -> None:
    s, base = shop
    got = find_login(base, {**TOKENS, "old": "expired"}, SPEC)
    assert got.lost == ("old",) and got.trouble().startswith("old 登录不上") and got.works("k-buyer") and not got.works("expired")
    assert find_login(base, {"a": "x", "b": "中文"}, SPEC).lost == ("a", "b")
    s.always_200 = True  # 状态码永远是 200，401 写在内容里
    assert find_login(base, {**TOKENS, "old": "expired"}, SPEC).lost == ("old",)
    # 没法判断的不拦着：资料里没有需要登录的接口，或者系统没开
    for where, text in ((base, "GET /api/health — 健康检查"), ("http://127.0.0.1:9", SPEC)):
        assert find_login(where, TOKENS, text) == Login(where)
    assert find_login(base, TOKENS, "", known="X-API-Key: {token}").style == "X-API-Key: {token}"


def test_what_people_paste_is_understood() -> None:
    assert split("abc") == ("", "abc") and split("a:b") == ("", "a:b")
    assert split("Bearer abc") == (BEARER, "abc") and split("Authorization: Token abc") == ("Authorization: Token {token}", "abc")
    assert split("X-API-Key: abc") == ("X-API-Key: {token}", "abc") and split("Cookie: a=1; b=2") == ("Cookie: {token}", "a=1; b=2")
    assert styles_in("价格 price: {amount}，X-CSRF-Token: <x>，`Authorization: ApiKey ${KEY}`") == ["Authorization: ApiKey {token}"]
    p = TargetProfile("http://x", [TargetRole("a", "甲", "X-Key: 1"), TargetRole("b", "乙", "2")], custom=True)
    p.take_styles(known=BEARER)
    validate_profile(p)
    assert p.auth == "X-Key: {token}" and p.tokens() == {"a": "1", "b": "2"} and '{"X-Key": f"{tp_tokens[\'b\']}"}' in roles_prompt(p)
    p.roles[0].token, p.roles[1].token = "X-Key: 1", "Token 2"
    with pytest.raises(ValueError, match="不一样"):
        p.take_styles(known="")


def test_login_is_read_from_the_api_file() -> None:
    schemes = {"basic": {"type": "http", "scheme": "basic"}, "jwt": {"type": "http", "scheme": "bearer"}, "sid": {"type": "apiKey", "in": "cookie", "name": "sessionid"},
               "drf": {"type": "apiKey", "in": "header", "name": "Authorization", "description": 'required prefix "Token"'}, "key": {"type": "apiKey", "in": "header", "name": "X-Shop-Key"}}
    spec = {"openapi": "3.0.0", "info": {"title": "x"}, "components": {"securitySchemes": schemes}, "paths": {
        "/a": {"get": {"security": [{"key": []}, {"basic": []}], "x-roles": ["admin"], "responses": {}}}, "/b": {"get": {"responses": {}}}}}
    assert styles_in(compact_spec(spec)) == [BEARER, "Cookie: sessionid={token}", "Authorization: Token {token}", "X-Shop-Key: {token}"]
    a, b = (d.page_content for d in parse_openapi_spec(spec, source_id="s"))
    assert "需要鉴权（允许角色：admin），请求头 X-Shop-Key: <令牌>" in a and "免登录" in b
    old = {"swagger": "2.0", "securityDefinitions": {"k": {"type": "apiKey", "in": "header", "name": "X-Old-Key"}}, "paths": {}}
    assert styles_in(compact_spec(old)) == ["X-Old-Key: {token}"]


def test_a_login_that_dies_halfway_is_not_a_bug(shop: Any) -> None:
    s, base = shop
    login = find_login(base, TOKENS, SPEC)
    look = {"plan": [], "steps": [{"as": r, "path": "/api/orders"} for r in TOKENS for _ in range(6)], "bugs": []}
    report = {"title": "登录了还说没登录", "rule": "通用：登录后能看", "severity": "critical", "steps": [{"id": "a", "as": "buyer", "path": "/api/orders"}],
              "checks": [{"step": "a", "path": "status", "op": "eq", "value": 200}]}
    turns = [look, {**look, "bugs": [report]}, look, look, DONE]
    fake = Fake({"hunt-input": turns})

    def ask(task: str, messages: list[Any]) -> tuple[str, int]:
        if task == "hunt-input":
            s.valid.clear()  # 刚开始测，令牌就作废了
        return fake(task, messages)

    out = BugHunter(base_url=base, roles=[(r, r, t) for r, t in TOKENS.items()], docs="文档", spec=SPEC, login=login, ask=ask).run()
    assert out["bugs"] == [] and out["dropped"] == []
    assert "buyer、admin 的请求几乎都被当成没登录" in out["troubles"][0]
    assert sum(t == "hunt-input" for t, _ in fake.seen) == 1  # 发现都登录不上了就停，不再花钱


def test_wrong_token_on_purpose_does_not_stop_the_hunt(shop: Any) -> None:
    """故意带错令牌测“会不会被拒绝”是正常测试，不能当成登录失效。"""
    _, base = shop
    bad = {"plan": [], "bugs": [], "steps": [{"as": "buyer", "path": "/api/orders", "headers": {"Authorization": "Token bad"}} for _ in range(8)]}
    fake = Fake({"hunt-input": [bad, bad, DONE]})
    out = BugHunter(base_url=base, roles=[("buyer", "买家", "k-buyer")], docs="文档", spec=SPEC, login=find_login(base, {"buyer": "k-buyer"}, SPEC), ask=fake).run()
    assert out["troubles"] == [] and sum(t == "hunt-input" for t, _ in fake.seen) >= 3


def test_nobody_can_log_in_so_nothing_is_spent(hub: Any, shop: Any, monkeypatch: pytest.MonkeyPatch) -> None:  # noqa: F811
    c, _ = hub
    s, base = shop
    monkeypatch.setattr(target_login, "_text", lambda *_a: SPEC)
    lead, qa, fake = _setup(c, base, monkeypatch, {})
    save = lambda roles: c.put("/api/target/profile", headers=lead, json={"base_url": base, "roles": roles}).json()  # noqa: E731
    role = {"role": "buyer", "description": "买家"}
    got = save([{**role, "token": "wrong"}])
    assert got["login"]["ok"] is False and "buyer 登录不上" in got["login"]["text"]
    r = c.post("/api/hunts", headers=qa, json={"depth": "quick"})
    assert r.status_code == 400 and "buyer 登录不上" in r.json()["detail"] and not fake.seen and not c.get("/api/hunts", headers=qa).json()["items"]
    # 令牌对了：保存时就认出写法，重启也记得
    got = save([{**role, "token": "k-buyer"}])
    assert got["login"] == {"ok": True, "text": "测试角色都能登录"} and c.app.state.store.get_target_profile_json()["auth"] == "Authorization: Token {token}"
    # 先保存配置、后来系统换了写法：找 bug 前会重新认，登录不上的那个角色不用
    s.header, s.prefix = "x-api-key", ""
    save([{**role, "token": "k-buyer"}, {"role": "old", "description": "过期的", "token": "expired"}])
    h = _finished(c, qa, c.post("/api/hunts", headers=qa, json={"depth": "quick"}).json()["hunt_id"])
    assert h["status"] == "DONE" and "old 登录不上" in h["summary"]["troubles"][0] and hr.load_profile(c.app.state.store).auth == "X-API-Key: {token}"
    assert fake.seen and not any("过期的" in text for _, text in fake.seen)


def test_command_line_stops_before_spending(shop: Any, tmp_path: Any, capsys: pytest.CaptureFixture[str]) -> None:
    _, base = shop
    (tmp_path / "docs.md").write_text(SPEC, encoding="utf-8")
    cfg = {"base_url": base, "docs": ["docs.md"], "accounts": [{"role": "buyer", "description": "买家", "token": "Token k-buyer"}]}
    assert build(cfg, tmp_path, "api").login.style == "Authorization: Token {token}" and "登录写法" in capsys.readouterr().out
    cfg["accounts"][0]["token"] = "wrong"
    with pytest.raises(SystemExit, match="没有花钱"):
        build(cfg, tmp_path, "api")
