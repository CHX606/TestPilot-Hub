"""“设备借用”考题：每个 bug 健康时检查全过、打开后必红；接口说明转成旧格式后规则一条不丢。"""

from __future__ import annotations

from collections.abc import Callable
import json
import time
from typing import Any

from fastapi.testclient import TestClient
import pytest

from back.execution.probe import sent
from back.workflows.api_spec import compact_spec, shrink_chunks
from back.workflows.bug_hunt import BugHunter
from back.workflows.hunt_contract import lenses, page_checks
from benchmarks.hunt_eval.hunt_mode import switch
from benchmarks.hunt_eval import stock_app

C = TestClient(stock_app.app, headers={"Authorization": "Bearer tok_keeper"})


def listed(**q: Any) -> dict[str, Any]:
    return C.get("/api/items", params=q).json()


def made(q: dict[str, Any] | None = None, **body: Any) -> dict[str, Any]:
    return C.post("/api/items", params=q, json={"name": "测试机", "category": "工具", "quantity": 1, **body}).json()


def borrowed() -> dict[str, Any]:
    C.post("/api/items/it1/records", json={"kind": "borrow", "count": 1})
    return C.get("/api/items/it1/records").json()


def next_page() -> list[str]:
    return [i["category"] for i in listed(pageToken=listed(category="摄影", pageSize=1)["nextPageToken"], pageSize=9)["items"]]


def patched(**body: Any) -> dict[str, Any]:
    time.sleep(0.01)
    return C.patch("/api/items/it1", json=body).json()


CHECKS: dict[str, Callable[[], bool]] = {
    "page_size_ignored": lambda: len(listed(pageSize=2)["items"]) == 2,
    "record_total_zero": lambda: borrowed()["total"] == 1,
    "next_page_drops_filter": lambda: set(next_page()) == {"摄影"},
    "sort_direction_ignored": lambda: listed(orderBy="quantity", direction="desc")["items"][0]["quantity"] == 8,
    "filter_category_ignored": lambda: len(listed(category="办公")["items"]) == 2,
    "active_ignored_on_create": lambda: made(active=False)["active"] is False,
    "custom_id_ignored": lambda: made({"itemId": "mine"})["id"] == "mine",
    "validate_only_saves": lambda: bool(made({"validateOnly": True})) and listed()["total"] == 5,
    "request_id_not_unique": lambda: made({"requestId": "r"})["id"] == made({"requestId": "r"})["id"],
    "fields_ignored": lambda: set(listed(fields="id,name")["items"][0]) == {"id", "name"},
    "created_at_writable": lambda: not patched(createdAt="2000-01-01T00:00:00Z")["createdAt"].startswith("2000"),
    "updated_at_stale": lambda: C.get("/api/items/it1").json()["updatedAt"] < patched(note="x")["updatedAt"],
    "label_delete_disables": lambda: C.delete("/api/items:-/labels/外拍").json() == {"changed": 2} and listed()["total"] == 5,
    "include_disabled_ignored": lambda: bool(patched(active=False)) and listed(includeDisabled=True)["total"] == 5,
}


@pytest.mark.parametrize("name", stock_app.BUGS)
def test_each_bug_is_real(name: str) -> None:
    switch(stock_app, [])
    assert CHECKS[name]()
    switch(stock_app, [name])
    assert not CHECKS[name]()


def test_old_swagger_keeps_every_hint() -> None:
    text = compact_spec(stock_app.swagger2())
    for hint in ("items:- 表示所有设备", "只检查内容对不对，不保存", "只读。登记时间", "≤100", "asc|desc", "请求体 {name: string"):
        assert hint in text, hint


def test_long_specs_shrink_but_keep_every_endpoint() -> None:
    big = {"openapi": "3.0.0", "paths": {f"/api/x{i}": {"get": {"summary": "很长的说明" * 20, "parameters": [{"name": "q", "in": "query", "description": "说明" * 80, "schema": {"type": "string"}}]}} for i in range(300)}}
    text = compact_spec(big, limit=20_000)
    assert len(text) <= 20_000 and all(f"/api/x{i} " in text for i in range(300))


def _hunt(bugs: list[str], steps: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """探索者只是正常用了一下列表，什么都没报。"""
    from benchmarks.run_hunt_eval import exam_parts, target

    def ask(task: str, messages: list[Any]) -> tuple[str, int]:
        if task == "hunt-judge":
            return json.dumps({"verdicts": [{"id": f"B{i}", "verdict": "bug"} for i in range(1, 9)]}), 1
        return json.dumps({"steps": steps if task == "hunt-contract" and len(messages) == 2 else [], "done": True}), 1

    exam, roles, spec = exam_parts("stock")
    with target(exam.app) as url:
        switch(exam, bugs)
        return BugHunter(base_url=url, roles=roles, docs="", spec=compact_spec(spec), ask=ask, max_turns=2).run()["bugs"]


def test_platform_checks_paging_by_itself() -> None:
    borrow = {"as": "keeper", "method": "POST", "path": "/api/items/it2/records", "json": {"kind": "borrow", "count": 1}}
    steps = [{"id": "l", "as": "member", "path": "/api/items"}, {**borrow, "id": "a"}, {**borrow, "id": "b"}, {"id": "r", "as": "member", "path": "/api/items/it2/records"},
             {"id": "n", "as": "keeper", "method": "POST", "path": "/api/items", "json": {"name": "新", "category": "工具", "quantity": 9}, "save": {"new": "$.id"}},
             *({**borrow, "path": "/api/items/{{new}}/records", "id": f"c{i}"} for i in range(2)), {"id": "r2", "as": "member", "path": "/api/items/{{new}}/records"}]
    assert _hunt([], steps) == []
    found = _hunt(["page_size_ignored", "record_total_zero"], steps)
    assert sorted(b["title"] for b in found) == ["/api/items 的每页条数或总数不对", "/api/items/it2/records 的每页条数或总数不对", "/api/items/{…}/records 的每页条数或总数不对"]
    assert [f["path"] for b in found for f in b["failed"]].count("$.total") == 2


def test_list_of_all_ids_is_not_a_page() -> None:
    """有的系统除了这一页的记录，还给一个全部编号的列表：那个不分页是对的。"""
    spec, step = "GET /tags — 标签\n    参数 query:page_size?=integer", {"id": "l", "as": "a", "path": "/tags"}
    check = lambda body: (page_checks(spec, [step], 0, body) or {"checks": [{}]})["checks"][0].get("path")  # noqa: E731
    assert check({"count": 2, "all": [1, 2], "results": [{"id": 1}, {"id": 2}]}) == "len($.results)" and check({"all": [1, 2], "results": [{"id": 1}]}) is None


def test_contract_lens_lists_every_endpoint_once() -> None:
    spec = "\n".join([*(f"GET /a{i} — 列表\n    参数 query:q?=string" for i in range(100)), "POST /login — 登录\n    请求体 {a: string}", "GET /plain — 没有参数"])
    parts = lenses(spec)
    listed_paths = [x for _, _, how in parts for x in how.split("你负责的接口：\n")[1].split("\n")]
    assert len(parts) == 3 and sorted(listed_paths) == sorted(f"GET /a{i}" for i in range(100))


def test_judge_sees_query_and_body_together() -> None:
    text = sent({"query": {"validateOnly": True}, "json": {"name": "x"}, "parallel": 6})
    assert "validateOnly" in text and '"name"' in text and "同时发 6 份" in text


def test_knowledge_chunks_shrink_without_losing_endpoints() -> None:
    chunks = [f"[OpenAPI 接口契约] GET /a{i} — 说明\n所属模块：x\n请求参数（Path/Query/Header）：\n  - q (query, string, 可选) 很长{'长' * 200}\n响应状态码与断言依据：\n  - HTTP 200: {'好' * 300}" for i in range(100)]
    out = "\n\n".join(shrink_chunks(chunks, 20_000))
    assert len(out) <= 20_000 and all(f"GET /a{i} " in out for i in range(100)) and "- q (query" in out
