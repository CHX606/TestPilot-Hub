"""找网页 bug 的考题：一个带界面的报销系统。默认是健康版本，W.bugs 里的每个名字打开一个界面上的 bug。"""

from __future__ import annotations

from datetime import date, datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
import threading
import time
from typing import Any

from fastapi import FastAPI, HTTPException, Query, Request, Response
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

BUGS: dict[str, str] = {
    "total_page_only": "合计只算了当前页",
    "filter_keeps_page": "换筛选后停在原来的页码，看到空列表",
    "search_unescaped": "搜索词没有编码，带 & 或 % 时结果不对",
    "back_loses_filter": "从详情返回后筛选丢了",
    "double_submit": "连点两下提交产生两张单子",
    "amount_drops_cents": "列表里的金额丢了角分",
    "date_shift": "详情里的消费日期少一天",
    "server_error_silent": "被服务器拒绝时页面没有任何提示",
    "server_error_clears_form": "被服务器拒绝后，填好的内容被清空",
    "cancel_still_withdraws": "撤回确认里点取消，还是撤回了",
    "approve_shown_to_all": "员工也能看到通过、驳回按钮",
    "title_as_html": "详情里的标题被当成网页代码执行",
    "stale_after_action": "审批后页面状态没有更新",
    "badge_stale": "审批后待我审批数量不变",
    "no_note_crash": "没填说明的单子打开详情时脚本报错，页面空白",
    "mobile_overflow": "手机上新建页横向溢出，提交按钮在屏幕外",
    "reject_without_reason": "不填原因也能驳回",
    "conflict_silent": "单子已被别人处理时，没有提示",
    "logout_keeps_data": "退出后点后退还能看到数据",
    "limit_silent": "金额超过上限时点提交没有反应，也不说明原因",
}

# 角色：说明、部门、能做什么
USERS: dict[str, dict[str, str]] = {
    "wang": {"name": "王芳", "dept": "研发部", "role": "staff", "desc": "研发部员工"},
    "zhao": {"name": "赵强", "dept": "销售部", "role": "staff", "desc": "销售部员工，和 wang 不同部门"},
    "chen": {"name": "陈静", "dept": "研发部", "role": "manager", "desc": "研发部经理，也可以自己提报销"},
    "sun": {"name": "孙丽", "dept": "财务部", "role": "finance", "desc": "财务，能看全公司的报销单、标记打款"},
}
PASSWORD = "eval-only-pass"  # 只在本机评测里用
PAGE = 5
ACTIONS = {"approve": "已通过", "reject": "已驳回", "withdraw": "已撤回", "pay": "已打款"}
HTML = (Path(__file__).parent / "web_app.html").read_text(encoding="utf-8")


def today() -> date:
    """按北京时间算“今天”，和浏览器一致，不看服务器在哪个时区。"""
    return datetime.now(timezone(timedelta(hours=8))).date()


class World:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.bugs: set[str] = set()
        self.sessions: dict[str, str] = {}
        self.reset()

    def reset(self) -> None:
        self.items: list[dict[str, Any]] = []
        self.next = 1001
        day = lambda n: (today() - timedelta(days=n)).isoformat()  # noqa: E731
        for who, title, cents, days, note, status in [
            ("wang", "客户拜访打车", 8650, 20, "往返机场", "已打款"), ("zhao", "展会物料", 1280000, 18, "易拉宝和宣传册", "已通过"),
            ("wang", "技术书籍", 23990, 15, "", "已通过"), ("wang", "团队午餐", 45600, 9, "6 人", "已驳回"),
            ("zhao", "客户礼品", 99900, 8, "", "待审批"), ("wang", "云服务器续费", 120050, 6, "测试环境", "待审批"),
            ("chen", "出差住宿", 88800, 5, "上海两晚", "待审批"), ("wang", "显示器转接头", 4990, 2, "", "待审批"),
        ]:
            self.add(who, title, cents, day(days), note, status)

    def add(self, who: str, title: str, cents: int, day: str, note: str, status: str = "待审批") -> dict[str, Any]:
        item = {"id": f"BX{self.next}", "owner": who, "owner_name": USERS[who]["name"], "dept": USERS[who]["dept"], "title": title, "cents": cents,
                "day": day, "note": note, "status": status, "reason": "票据不全" if status == "已驳回" else ""}
        self.next += 1
        self.items.insert(0, item)
        return item


W = World()
app = FastAPI(title="报销系统", version="1.0.0")


class LoginBody(BaseModel):
    username: str
    password: str


class NewBody(BaseModel):
    title: str = Field(min_length=1, max_length=40)
    amount: float = Field(gt=0, le=50_000, description="元，最多两位小数")
    day: date
    note: str = Field(default="", max_length=200)


class ActionBody(BaseModel):
    action: str = Field(pattern="^(approve|reject|withdraw|pay)$")
    reason: str = Field(default="", max_length=200, description="驳回时必填")


def me(request: Request) -> str:
    who = W.sessions.get(request.cookies.get("bx_session", ""), "")
    if not who:
        raise HTTPException(401, "请先登录")
    return who


def visible(who: str) -> list[dict[str, Any]]:
    u = USERS[who]
    return [i for i in W.items if i["owner"] == who or u["role"] == "finance" or (u["role"] == "manager" and i["dept"] == u["dept"])]


def allowed(who: str, i: dict[str, Any]) -> list[str]:
    u, out = USERS[who], []
    if i["status"] == "待审批":
        if u["role"] == "manager" and i["dept"] == u["dept"] and i["owner"] != who:
            out += ["approve", "reject"]
        if i["owner"] == who:
            out.append("withdraw")
    if i["status"] == "已通过" and u["role"] == "finance":
        out.append("pay")
    return out


def show(who: str, i: dict[str, Any]) -> dict[str, Any]:
    can = allowed(who, i)
    if "approve_shown_to_all" in W.bugs and i["status"] == "待审批" and "approve" not in can:
        can = ["approve", "reject", *can]
    return {**i, "can": can}


@app.post("/api/login", summary="登录")
def login(body: LoginBody, response: Response) -> dict[str, Any]:
    if body.username not in USERS or body.password != PASSWORD:
        raise HTTPException(400, "账号或密码不对")
    token = secrets.token_hex(12)
    W.sessions[token] = body.username
    response.set_cookie("bx_session", token, httponly=True, samesite="lax")
    return {"username": body.username}


@app.post("/api/logout", summary="退出")
def logout(request: Request) -> dict[str, bool]:
    W.sessions.pop(request.cookies.get("bx_session", ""), None)
    return {"ok": True}


@app.get("/api/me", summary="当前用户和待我审批的数量")
def who_am_i(request: Request) -> dict[str, Any]:
    who = me(request)
    return {"username": who, **{k: USERS[who][k] for k in ("name", "dept", "role")}, "todo": sum("approve" in allowed(who, i) for i in visible(who))}


@app.get("/api/expenses", summary="报销单列表")
def listing(request: Request, status: str = "", q: str = "", page: int = Query(default=1, ge=1)) -> dict[str, Any]:
    who = me(request)
    rows = [i for i in visible(who) if (not status or i["status"] == status) and q.lower() in i["title"].lower()]
    shown = rows[(page - 1) * PAGE: page * PAGE]
    return {"items": [show(who, i) for i in shown], "count": len(rows), "pages": max(1, -(-len(rows) // PAGE)),
            "total_cents": sum(i["cents"] for i in (shown if "total_page_only" in W.bugs else rows))}


@app.post("/api/expenses", status_code=201, summary="新建报销单")
def create(body: NewBody, request: Request) -> dict[str, Any]:
    who, cents = me(request), round(body.amount * 100)
    if abs(body.amount * 100 - cents) > 1e-6:
        raise HTTPException(400, "金额最多两位小数")
    if body.day > today():
        raise HTTPException(400, "消费日期不能晚于今天")
    if not body.title.strip():
        raise HTTPException(400, "请填写标题")
    time.sleep(0.25)  # 真实系统提交总要一会儿，连点两下的问题才显得出来
    with W.lock:
        month = str(body.day)[:7]
        used = sum(i["cents"] for i in W.items if i["owner"] == who and i["day"][:7] == month and i["status"] not in {"已撤回", "已驳回"})
        if used + cents > 10_000_000:
            raise HTTPException(400, f"超过每月 100,000 元的额度，{month} 还剩 {(10_000_000 - used) / 100:.2f} 元")
        return show(who, W.add(who, body.title.strip(), cents, str(body.day), body.note.strip()))


def find(who: str, item_id: str) -> dict[str, Any]:
    item = next((i for i in visible(who) if i["id"] == item_id), None)
    if not item:
        raise HTTPException(404, "没有这张报销单")
    return item


@app.get("/api/expenses/{item_id}", summary="报销单详情")
def detail(item_id: str, request: Request) -> dict[str, Any]:
    who = me(request)
    return show(who, find(who, item_id))


@app.post("/api/expenses/{item_id}/actions", summary="通过、驳回、撤回、打款")
def act(item_id: str, body: ActionBody, request: Request) -> dict[str, Any]:
    who = me(request)
    with W.lock:
        item = find(who, item_id)
        if item["status"] != ("已通过" if body.action == "pay" else "待审批"):
            raise HTTPException(409, "这张单子已经被处理过了")
        if body.action not in allowed(who, item):
            raise HTTPException(403, "你不能做这个操作")
        if body.action == "reject" and not body.reason.strip() and "reject_without_reason" not in W.bugs:
            raise HTTPException(400, "请填写驳回原因")
        item["status"], item["reason"] = ACTIONS[body.action], body.reason.strip() if body.action == "reject" else ""
        return show(who, item)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def page() -> HTMLResponse:
    return HTMLResponse(HTML.replace("__BUGS__", json.dumps(sorted(W.bugs))), headers={"Cache-Control": "no-store"})
