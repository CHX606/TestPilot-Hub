"""找接口 bug 的第三套考题：设备借用。功能说明很短，规则大多只写在接口说明里，而且用旧版 Swagger 2.0 格式。

独立对比测试暴露出来的弱点：分页、排序、筛选、字段写了不生效这类问题几乎都漏了，这里专门考它们。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import itertools
import threading
from typing import Annotated, Any, Literal

from fastapi import Body, FastAPI, Header, HTTPException, Path, Query
from pydantic import BaseModel, ConfigDict, Field

BUGS: dict[str, str] = {
    "page_size_ignored": "设备列表的每页条数不生效",
    "record_total_zero": "借用记录有数据，总数却是 0",
    "next_page_drops_filter": "下一页标记没带上筛选条件，翻页混进别的分类",
    "sort_direction_ignored": "按数量倒序和正序结果一样",
    "filter_category_ignored": "按分类筛选不生效",
    "active_ignored_on_create": "登记时指定停用，结果仍是启用",
    "custom_id_ignored": "登记时指定的设备编号被忽略",
    "validate_only_saves": "只校验不保存的请求真的保存了",
    "request_id_not_unique": "同一个请求编号重试，登记了两台",
    "fields_ignored": "只要求返回部分字段，仍返回全部",
    "created_at_writable": "只读的登记时间能被修改",
    "updated_at_stale": "修改设备后更新时间不变",
    "label_delete_disables": "移除标签时把设备停用了",
    "include_disabled_ignored": "要求包含停用设备，仍然不返回",
}
USERS = {"keeper": ("设备管理员", "tok_keeper"), "member": ("普通成员，能借还，不能登记和修改设备", "tok_member")}


class World:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.bugs: set[str] = set()
        self.reset()

    def reset(self) -> None:
        self.ids, self.items, self.records, self.requests = itertools.count(1), {}, [], {}
        for name, category, quantity, labels in [("投影仪", "办公", 3, ["会议"]), ("三脚架", "摄影", 8, ["外拍"]), ("相机", "摄影", 2, ["外拍", "贵重"]), ("白板", "办公", 5, []), ("补光灯", "摄影", 6, [])]:
            self.add({"name": name, "category": category, "quantity": quantity, "labels": labels, "note": "", "active": True})

    def add(self, data: dict[str, Any], item_id: str = "") -> dict[str, Any]:
        n = next(self.ids)
        now = (datetime.now(UTC) + timedelta(microseconds=n)).isoformat()  # 同一瞬间登记的也要分得出先后
        item = {"id": item_id or f"it{n}", **data, "createdAt": now, "updatedAt": now}
        self.items[item["id"]] = item
        return item


W = World()
bug = lambda name: name in W.bugs  # noqa: E731
app = FastAPI(title="设备借用", version="1.0")


class ItemIn(BaseModel):
    name: str = Field(min_length=1, max_length=50, description="设备名称")
    category: Literal["办公", "摄影", "工具"] = Field(description="分类")
    quantity: int = Field(ge=0, le=1000, description="总数量")
    note: str = Field(default="", max_length=200, description="备注")
    labels: list[str] = Field(default=[], description="标签")
    active: bool = Field(default=True, description="是否启用。登记时就可以设为 false")


class ItemPatch(BaseModel):
    model_config = ConfigDict(extra="allow")
    name: str | None = Field(default=None, min_length=1, max_length=50)
    quantity: int | None = Field(default=None, ge=0, le=1000)
    note: str | None = Field(default=None, max_length=200)
    active: bool | None = None
    createdAt: str | None = Field(default=None, description="只读。登记时间，传了也不会改")


def who(authorization: str) -> str:
    name = next((u for u, (_, t) in USERS.items() if authorization == f"Bearer {t}"), "")
    if not name:
        raise HTTPException(401, "请先登录")
    return name


def keeper(authorization: str) -> None:
    if who(authorization) != "keeper":
        raise HTTPException(403, "只有设备管理员能操作")


def find(item_id: str) -> dict[str, Any]:
    if item_id not in W.items:
        raise HTTPException(404, "没有这台设备")
    return W.items[item_id]


Auth = Annotated[str, Header()]


@app.get("/api/items", summary="设备列表")
def list_items(
    authorization: Auth = "", pageSize: Annotated[int, Query(ge=1, le=100, description="每页最多几条")] = 20,
    pageToken: Annotated[str, Query(description="上一页返回的 nextPageToken。会沿用上一页的筛选和排序")] = "",
    orderBy: Annotated[Literal["createdAt", "quantity", "name"], Query(description="按什么排序")] = "createdAt",
    direction: Annotated[Literal["asc", "desc"], Query(description="asc 从小到大，desc 从大到小")] = "asc",
    category: Annotated[str, Query(description="只看这个分类")] = "",
    includeDisabled: Annotated[bool, Query(description="设为 true 时，停用的设备也返回")] = False,
    fields: Annotated[str, Query(description="只返回这些字段，用逗号分隔，例如 id,name。不填返回全部")] = "",
) -> dict[str, Any]:
    who(authorization)
    offset = 0
    if pageToken:
        try:
            start, orderBy, direction, category, disabled = pageToken.split("~")
            offset, includeDisabled = int(start), disabled == "1"
            if orderBy not in {"createdAt", "quantity", "name"} or direction not in {"asc", "desc"} or offset < 0:
                raise ValueError
        except ValueError:
            raise HTTPException(400, "pageToken 不对") from None
    rows = [i for i in W.items.values() if (i["active"] or (includeDisabled and not bug("include_disabled_ignored"))) and (not category or i["category"] == category or bug("filter_category_ignored"))]
    rows.sort(key=lambda i: (i[orderBy], i["createdAt"]), reverse=direction == "desc" and not (orderBy == "quantity" and bug("sort_direction_ignored")))
    page = rows[offset:] if bug("page_size_ignored") else rows[offset: offset + pageSize]
    kept = "" if bug("next_page_drops_filter") else category
    more = f"{offset + pageSize}~{orderBy}~{direction}~{kept}~{int(includeDisabled)}" if offset + pageSize < len(rows) and not bug("page_size_ignored") else ""
    want = [f.strip() for f in fields.split(",") if f.strip()]
    return {"items": [{k: v for k, v in i.items() if not want or k in want or bug("fields_ignored")} for i in page], "total": len(rows), "nextPageToken": more}


@app.post("/api/items", status_code=201, summary="登记设备（设备管理员）")
def create_item(
    body: ItemIn, authorization: Auth = "", itemId: Annotated[str, Query(max_length=30, description="自己指定设备编号，不填由系统生成。已经存在时返回 409")] = "",
    validateOnly: Annotated[bool, Query(description="设为 true 时只检查内容对不对，不保存")] = False,
    requestId: Annotated[str, Query(max_length=60, description="请求编号。用同一个编号重试，不会重复登记，返回第一次的结果。不填或留空就是不用这个功能")] = "",
) -> dict[str, Any]:
    keeper(authorization)
    with W.lock:
        if requestId and requestId in W.requests and not bug("request_id_not_unique"):
            return W.requests[requestId]
        if itemId in W.items and not bug("custom_id_ignored"):
            raise HTTPException(409, "编号已经存在")
        data = body.model_dump() | ({"active": True} if bug("active_ignored_on_create") else {})
        if validateOnly and not bug("validate_only_saves"):
            return {"id": itemId or "未保存", **data, "createdAt": "", "updatedAt": ""}
        item = W.add(data, "" if bug("custom_id_ignored") else itemId)
        if requestId:
            W.requests[requestId] = {**item}  # 存一份，后来修改设备不影响“第一次的结果”
        return item


@app.get("/api/items/{item_id}", summary="设备详情")
def get_item(item_id: str, authorization: Auth = "") -> dict[str, Any]:
    who(authorization)
    return find(item_id)


@app.patch("/api/items/{item_id}", summary="修改设备（设备管理员）", description="只改传了的字段。updatedAt 会变成当前时间")
def patch_item(item_id: str, body: ItemPatch, authorization: Auth = "") -> dict[str, Any]:
    keeper(authorization)
    with W.lock:
        item, sent = find(item_id), body.model_dump(exclude_none=True)
        item.update({k: sent[k] for k in ("name", "quantity", "note", "active", *(["createdAt"] if bug("created_at_writable") else [])) if k in sent})
        if not bug("updated_at_stale"):
            item["updatedAt"] = datetime.now(UTC).isoformat()
        return item


@app.delete("/api/{parent}/labels/{label}", summary="移除标签（设备管理员）")
def drop_label(parent: Annotated[str, Path(description="从哪里移除。格式是 items:设备编号，用 items:- 表示所有设备")], label: str, authorization: Auth = "") -> dict[str, int]:
    keeper(authorization)
    kind, _, target = parent.partition(":")
    if kind != "items" or (target != "-" and target not in W.items):
        raise HTTPException(404, "parent 不对")
    with W.lock:
        hit = [i for i in W.items.values() if label in i["labels"] and target in {"-", i["id"]}]
        for i in hit:
            i["labels"] = [x for x in i["labels"] if x != label]
            i["active"] = i["active"] and not bug("label_delete_disables")
    return {"changed": len(hit)}


@app.post("/api/items/{item_id}/records", status_code=201, summary="借出或归还")
def add_record(item_id: str, authorization: Auth = "", kind: Annotated[Literal["borrow", "return"], Body(description="borrow 借出，return 归还")] = "borrow", count: Annotated[int, Body(ge=1, le=1000)] = 1) -> dict[str, Any]:
    user = who(authorization)
    with W.lock:
        item = find(item_id)
        out = sum(r["count"] * (1 if r["kind"] == "borrow" else -1) for r in W.records if r["itemId"] == item_id)
        if (kind == "borrow" and out + count > item["quantity"]) or (kind == "return" and count > out):
            raise HTTPException(409, "数量不够")
        W.records.append({"itemId": item_id, "kind": kind, "count": count, "user": user, "at": datetime.now(UTC).isoformat()})
        return W.records[-1]


@app.get("/api/items/{item_id}/records", summary="借还记录，新的在前")
def list_records(item_id: str, authorization: Auth = "", pageSize: Annotated[int, Query(ge=1, le=100, description="每页最多几条")] = 20) -> dict[str, Any]:
    who(authorization)
    rows = [r for r in reversed(W.records) if r["itemId"] == find(item_id)["id"]]
    return {"records": rows[:pageSize], "total": 0 if bug("record_total_zero") else len(rows)}


def swagger2() -> dict[str, Any]:
    """把自动生成的新格式说明改写成旧版 Swagger 2.0。"""
    new = app.openapi()

    def flat(s: dict[str, Any]) -> dict[str, Any]:
        s = {**s, **next((x for x in s.get("anyOf") or [] if x.get("type") != "null"), {})}
        s.pop("anyOf", None)
        return {k: ({n: flat(v) for n, v in x.items()} if k == "properties" else x.replace("#/components/schemas/", "#/definitions/") if k == "$ref" else x) for k, x in s.items() if k != "title"}

    def params(op: dict[str, Any]) -> list[dict[str, Any]]:
        out = [{**{k: v for k, v in p.items() if k != "schema"}, **{k: v for k, v in flat(p["schema"]).items() if k != "description"}} for p in op.get("parameters") or [] if p["name"] != "authorization"]
        body = ((op.get("requestBody") or {}).get("content") or {}).get("application/json")
        return [*out, *([{"name": "body", "in": "body", "required": True, "schema": flat(body["schema"])}] if body else [])]

    paths = {p: {m: {"summary": op["summary"], "description": op.get("description", ""), "parameters": params(op), "responses": {"200": {"description": "成功"}}} for m, op in ops.items()} for p, ops in new["paths"].items()}
    return {"swagger": "2.0", "info": new["info"], "paths": paths, "definitions": {k: flat(v) for k, v in new["components"]["schemas"].items()}}
