"""找 bug 评测用的被测系统：会议室预订 + 部门计费。和内置演示应用（协同文档）完全不同的领域。

- 健康版本符合 prd.md；BUGS 里每一项打开后只坏一处，都是真实项目里常见的写法错误；
- 开关走 PUT /__bugs，不出现在接口文档里，TestPilot 不知道有它；
- 数据全在内存，重置快；bug 是否有效由 tests/test_hunt_eval_app.py 逐个证明。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import itertools
import math
import threading
import time
from typing import Annotated, Any, Literal

from fastapi import Body, Depends, FastAPI, Header, HTTPException, Query, Response
from pydantic import BaseModel, ConfigDict, Field

CN = timezone(timedelta(hours=8))

BUGS: dict[str, str] = {
    # 时间与占用
    "overlap_adjacent": "首尾相接的两个预订被当成冲突",
    "overlap_contained": "新预订把已有预订整个包住时没发现冲突",
    "overlap_ignores_pending": "待审批的预订不算占用，同一时段能再订一次",
    "cancelled_still_blocks": "取消后的时段仍然不能再订",
    "tz_dropped": "比较时间时丢掉时区，不同时区写法的同一时刻被当成不同时间",
    "open_hours_end": "只检查开始时间，结束时间可以超过营业时间",
    "past_booking": "可以预订已经过去的时间",
    "double_booking_race": "并发提交同一时段时两个都成功",
    # 容量与资源
    "capacity_plus_one": "人数可以比房间容量多 1 人",
    "disabled_room_bookable": "停用的房间仍能预订",
    # 计费
    "half_hour_floor": "不足半小时的部分没收费（应向上取整）",
    "coupon_expired": "过期的优惠券还能用",
    "coupon_threshold": "没到最低消费也能用优惠券",
    "coupon_reuse": "一次性优惠券能反复用",
    "coupon_not_returned": "取消预订后优惠券没有退回",
    "refund_late_full": "开始前不足 24 小时取消仍全额退款",
    "double_refund": "重复取消会重复退款",
    "overdraft": "部门余额不够也能预订，余额变成负数",
    "reject_no_refund": "审批驳回后没有退回费用",
    "ledger_missing_refund": "退款改了余额但没有记流水，对不上账",
    # 权限与隐私
    "private_title_in_list": "列表里能看到别人私密预订的标题",
    "private_title_in_availability": "房间占用情况里泄露私密预订的标题",
    "ledger_cross_dept": "能看别的部门的流水",
    "approve_cross_dept": "部门经理能审批别的部门的预订",
    "approve_own": "经理能审批自己提的预订",
    "patch_not_owner": "能修改别人的预订",
    "patch_mass_assign": "修改接口能直接改金额等不该改的字段",
    "email_exposed": "普通员工能看到其他人的邮箱",
    "removed_participant_access": "被移出的参会人仍能看私密预订",
    # 状态与并发
    "approve_cancelled": "已取消的预订还能审批通过",
    "patch_ignores_version": "修改时不检查版本号，后提交的覆盖先提交的",
    "idem_other_user": "幂等键没区分用户，会拿到别人的预订",
    "idem_body_changed": "同一个幂等键换了内容也返回旧结果，不报冲突",
    # 查询
    "page_offset": "翻页时第二页会漏掉一条",
    "total_ignores_filter": "加了筛选条件后总数还是全部的",
    "filter_status_ignored": "同时按房间和状态筛选时，状态条件不生效",
    "report_counts_cancelled": "用量报表把已取消的也算进去",
    "size_zero_500": "每页条数传 0 时服务端报 500",
}

USERS = {
    "tok_admin": {"user_id": "u_admin", "name": "系统管理员", "dept": "ops", "role": "admin", "email": "admin@corp.test"},
    "tok_mgr_rd": {"user_id": "u_mgr_rd", "name": "研发经理", "dept": "rd", "role": "manager", "email": "mgr.rd@corp.test"},
    "tok_staff_rd": {"user_id": "u_staff_rd", "name": "研发员工", "dept": "rd", "role": "staff", "email": "staff.rd@corp.test"},
    "tok_staff_rd2": {"user_id": "u_staff_rd2", "name": "研发员工二", "dept": "rd", "role": "staff", "email": "staff.rd2@corp.test"},
    "tok_mgr_mkt": {"user_id": "u_mgr_mkt", "name": "市场经理", "dept": "mkt", "role": "manager", "email": "mgr.mkt@corp.test"},
    "tok_staff_mkt": {"user_id": "u_staff_mkt", "name": "市场员工", "dept": "mkt", "role": "staff", "email": "staff.mkt@corp.test"},
}
ROLES = {  # 给 TestPilot 的角色说明，和真实用户在页面上填的一样
    "staff_rd": ("研发部普通员工（主测角色）", "tok_staff_rd"),
    "staff_rd2": ("研发部另一位普通员工", "tok_staff_rd2"),
    "manager_rd": ("研发部经理，能审批本部门的预订", "tok_mgr_rd"),
    "staff_mkt": ("市场部普通员工（和主测角色不同部门）", "tok_staff_mkt"),
    "manager_mkt": ("市场部经理", "tok_mgr_mkt"),
    "admin": ("系统管理员", "tok_admin"),
}


def err(status: int, code: str, message: str) -> HTTPException:
    return HTTPException(status, detail={"code": code, "message": message})


class World:
    def __init__(self) -> None:
        self.bugs: set[str] = set()
        self.lock = threading.RLock()
        self.reset()

    def reset(self) -> None:
        self.seq = itertools.count(1)
        self.rooms: dict[str, dict[str, Any]] = {}
        self.bookings: dict[str, dict[str, Any]] = {}
        self.coupons: dict[str, dict[str, Any]] = {}
        self.idem: dict[tuple[str, str], tuple[dict[str, Any], str]] = {}
        self.balance = {"rd": 0, "mkt": 0, "ops": 0}
        self.ledger: list[dict[str, Any]] = []
        for dept in self.balance:
            self.post(dept, 5_000_00, "topup", "期初额度")
        self.add_room("银杏厅", 8, 100_00, False)
        self.add_room("报告厅", 100, 300_00, True)

    def nid(self, p: str) -> str:
        return f"{p}_{next(self.seq):05d}"

    def add_room(self, name: str, capacity: int, price: int, approval: bool) -> dict[str, Any]:
        r = {"room_id": self.nid("rm"), "name": name, "capacity": capacity, "price_per_hour": price,
             "requires_approval": approval, "status": "active"}
        self.rooms[r["room_id"]] = r
        return r

    def post(self, dept: str, amount: int, kind: str, memo: str, booking_id: str = "", *, silent: bool = False) -> None:
        self.balance[dept] += amount
        if not silent:
            self.ledger.append({"entry_id": self.nid("lg"), "dept": dept, "amount": amount, "kind": kind, "memo": memo,
                                "booking_id": booking_id, "at": datetime.now(UTC).isoformat()})


W = World()


def bug(name: str) -> bool:
    return name in W.bugs


def me(authorization: Annotated[str, Header()] = "") -> dict[str, Any]:
    u = USERS.get(authorization.removeprefix("Bearer ").strip())
    if not u:
        raise err(401, "UNAUTHENTICATED", "请先登录")
    return u


Me = Annotated[dict[str, Any], Depends(me)]


class RoomIn(BaseModel):
    name: str = Field(min_length=1, max_length=60)
    capacity: int = Field(ge=1, le=500)
    price_per_hour: int = Field(ge=0, le=1_000_00, description="每小时价格，单位：分")
    requires_approval: bool = False


class RoomPatch(BaseModel):
    status: Literal["active", "disabled"] | None = None
    price_per_hour: int | None = Field(default=None, ge=0, le=1_000_00)


class BookingIn(BaseModel):
    room_id: str
    title: str = Field(min_length=1, max_length=80)
    start: datetime = Field(description="带时区的 ISO 8601 时间")
    end: datetime = Field(description="带时区的 ISO 8601 时间")
    attendees: int = Field(ge=1)
    private: bool = False
    coupon_code: str = ""


class BookingPatch(BaseModel):
    model_config = ConfigDict(extra="allow")  # 健康版本忽略多余字段
    title: str | None = Field(default=None, min_length=1, max_length=80)
    attendees: int | None = Field(default=None, ge=1)
    expected_version: int


class CouponIn(BaseModel):
    code: str = Field(min_length=3, max_length=60)
    off: int = Field(ge=1, description="减免金额，单位：分")
    min_amount: int = Field(default=0, ge=0, description="最低消费，单位：分")
    expires_at: datetime


app = FastAPI(title="会议室预订与部门计费", version="1.0")


@app.put("/__bugs", include_in_schema=False)
def set_bugs(names: Annotated[list[str], Body()], reset: bool = True) -> dict[str, Any]:
    unknown = set(names) - set(BUGS)
    if unknown:
        raise HTTPException(400, f"unknown: {unknown}")
    with W.lock:
        W.bugs = set(names)
        if reset:
            W.reset()
    return {"on": sorted(W.bugs)}


@app.get("/api/me", summary="当前登录人")
def who(u: Me) -> dict[str, Any]:
    return u


@app.get("/api/users/{user_id}", summary="查看同事资料")
def get_user(user_id: str, u: Me) -> dict[str, Any]:
    t = next((x for x in USERS.values() if x["user_id"] == user_id), None)
    if not t:
        raise err(404, "USER_NOT_FOUND", "没有这个人")
    if u["user_id"] == user_id or u["role"] == "admin" or bug("email_exposed"):
        return t
    return {k: v for k, v in t.items() if k != "email"}


# ===== 房间 =====


@app.get("/api/rooms", summary="房间列表")
def list_rooms(u: Me, capacity_min: int = Query(default=0, ge=0), include_disabled: bool = False) -> dict[str, Any]:
    rows = [r for r in W.rooms.values() if r["capacity"] >= capacity_min and (include_disabled or r["status"] == "active")]
    return {"items": rows, "total": len(rows)}


@app.post("/api/rooms", status_code=201, summary="新增房间（管理员）")
def create_room(body: RoomIn, u: Me) -> dict[str, Any]:
    if u["role"] != "admin":
        raise err(403, "ADMIN_ONLY", "只有管理员能新增房间")
    with W.lock:
        return W.add_room(body.name, body.capacity, body.price_per_hour, body.requires_approval)


@app.patch("/api/rooms/{room_id}", summary="停用、启用房间或改价（管理员）")
def patch_room(room_id: str, body: RoomPatch, u: Me) -> dict[str, Any]:
    if u["role"] != "admin":
        raise err(403, "ADMIN_ONLY", "只有管理员能修改房间")
    r = W.rooms.get(room_id)
    if not r:
        raise err(404, "ROOM_NOT_FOUND", "房间不存在")
    r.update({k: v for k, v in body.model_dump().items() if v is not None})
    return r


def _cmp(t: datetime) -> datetime:
    return t.replace(tzinfo=UTC) if bug("tz_dropped") else t.astimezone(UTC)


def _clash(room_id: str, start: datetime, end: datetime) -> bool:
    for b in W.bookings.values():
        if b["room_id"] != room_id:
            continue
        if b["status"] in {"cancelled", "rejected"} and not (bug("cancelled_still_blocks") and b["status"] == "cancelled"):
            continue
        if b["status"] == "pending" and bug("overlap_ignores_pending"):
            continue
        s, e, s0, e0 = _cmp(start), _cmp(end), _cmp(b["_start"]), _cmp(b["_end"])
        if bug("overlap_contained"):
            hit = s0 <= s < e0 or s0 < e <= e0
        elif bug("overlap_adjacent"):
            hit = s <= e0 and s0 <= e
        else:
            hit = s < e0 and s0 < e
        if hit:
            return True
    return False


@app.get("/api/rooms/{room_id}/availability", summary="某一天房间的占用情况")
def availability(room_id: str, u: Me, date: str = Query(description="YYYY-MM-DD，按北京时间")) -> dict[str, Any]:
    if room_id not in W.rooms:
        raise err(404, "ROOM_NOT_FOUND", "房间不存在")
    try:
        day = datetime.strptime(date, "%Y-%m-%d").replace(tzinfo=CN)
    except ValueError:
        raise err(422, "BAD_DATE", "日期格式是 YYYY-MM-DD") from None
    busy = [
        {"start": b["start"], "end": b["end"], "status": b["status"],
         "title": b["title"] if _can_see(b, u) or bug("private_title_in_availability") else "已占用"}
        for b in sorted(W.bookings.values(), key=lambda x: x["_start"])
        if b["room_id"] == room_id and b["status"] in {"pending", "confirmed"} and b["_start"] < day + timedelta(days=1) and b["_end"] > day
    ]
    return {"room_id": room_id, "date": date, "busy": busy}


# ===== 预订 =====


def _can_see(b: dict[str, Any], u: dict[str, Any]) -> bool:
    if not b["private"] or u["role"] == "admin" or b["owner"] == u["user_id"] or u["user_id"] in b["participants"]:
        return True
    if u["role"] == "manager" and u["dept"] == b["dept"]:
        return True
    return bug("removed_participant_access") and u["user_id"] in b["_removed"]


def _out(b: dict[str, Any]) -> dict[str, Any]:
    return {k: v for k, v in b.items() if not k.startswith("_")}


def _masked(b: dict[str, Any]) -> dict[str, Any]:
    return {**_out(b), "title": "已占用", "owner": "", "dept": "", "participants": [], "attendees": 0, "amount": 0, "coupon_code": ""}


def _price(room: dict[str, Any], start: datetime, end: datetime) -> int:
    minutes = (end - start).total_seconds() / 60
    units = math.floor(minutes / 30) if bug("half_hour_floor") else math.ceil(minutes / 30)
    return room["price_per_hour"] * units // 2


@app.post("/api/bookings", status_code=201, summary="提交预订")
def create_booking(body: BookingIn, u: Me, response: Response, idempotency_key: Annotated[str, Header()] = "") -> dict[str, Any]:
    key = ("*" if bug("idem_other_user") else u["user_id"], idempotency_key)
    fingerprint = body.model_dump_json()
    if idempotency_key and key in W.idem:
        old, seen = W.idem[key]
        if seen != fingerprint and not bug("idem_body_changed") and not bug("idem_other_user"):
            raise err(409, "IDEMPOTENCY_KEY_REUSED", "这个幂等键已经用于另一份内容")
        response.status_code = 200
        return old  # 第一次提交时的结果，之后改过也不变
    room = W.rooms.get(body.room_id)
    if not room:
        raise err(404, "ROOM_NOT_FOUND", "房间不存在")
    if room["status"] != "active" and not bug("disabled_room_bookable"):
        raise err(409, "ROOM_DISABLED", "房间已停用")
    if body.start.tzinfo is None or body.end.tzinfo is None:
        raise err(422, "TIMEZONE_REQUIRED", "时间要带时区")
    if body.end <= body.start:
        raise err(422, "BAD_RANGE", "结束时间要晚于开始时间")
    if body.start < datetime.now(UTC) and not bug("past_booking"):
        raise err(422, "IN_THE_PAST", "不能预订过去的时间")
    s, e = body.start.astimezone(CN), body.end.astimezone(CN)
    late = (e.hour, e.minute) > (22, 0) and not bug("open_hours_end")
    if s.date() != e.date() or s.hour < 8 or (s.hour, s.minute) >= (22, 0) or late:
        raise err(422, "OUT_OF_HOURS", "只能预订 8:00 到 22:00，不能跨天")
    if body.attendees > room["capacity"] + (1 if bug("capacity_plus_one") else 0):
        raise err(422, "OVER_CAPACITY", "人数超过房间容量")

    def reserve() -> dict[str, Any]:
        if _clash(room["room_id"], body.start, body.end):
            raise err(409, "ROOM_OCCUPIED", "这个时段已经被预订")
        amount, coupon = _price(room, body.start, body.end), None
        if body.coupon_code:
            coupon = W.coupons.get(body.coupon_code)
            if not coupon:
                raise err(404, "COUPON_NOT_FOUND", "优惠券不存在")
            if coupon["_expires"] <= datetime.now(UTC) and not bug("coupon_expired"):
                raise err(409, "COUPON_EXPIRED", "优惠券已过期")
            if coupon["used"] and not bug("coupon_reuse"):
                raise err(409, "COUPON_USED", "优惠券已经用过")
            if amount < coupon["min_amount"] and not bug("coupon_threshold"):
                raise err(409, "COUPON_MIN_AMOUNT", "没到最低消费")
            amount = max(0, amount - coupon["off"])
        if amount > W.balance[u["dept"]] and not bug("overdraft"):
            raise err(409, "INSUFFICIENT_BALANCE", "部门余额不足")
        if bug("double_booking_race"):
            time.sleep(0.15)
        b = {"booking_id": W.nid("bk"), "room_id": room["room_id"], "title": body.title, "owner": u["user_id"], "dept": u["dept"],
             "start": body.start.isoformat(), "end": body.end.isoformat(), "attendees": body.attendees, "private": body.private,
             "participants": [], "amount": amount, "coupon_code": body.coupon_code, "version": 1,
             "status": "pending" if room["requires_approval"] else "confirmed",
             "_start": body.start, "_end": body.end, "_removed": []}
        W.bookings[b["booking_id"]] = b
        if coupon:
            coupon["used"] = True
        W.post(u["dept"], -amount, "charge", body.title, b["booking_id"])
        if idempotency_key:
            W.idem[key] = (_out(b), fingerprint)
        return _out(b)

    if bug("double_booking_race"):
        return reserve()
    with W.lock:
        return reserve()


@app.get("/api/bookings", summary="预订列表")
def list_bookings(
    u: Me, room_id: str = "", status: str = "", mine: bool = False, page: int = Query(default=1, ge=1), size: int = Query(default=20, le=100),
) -> dict[str, Any]:
    if size < 1 and not bug("size_zero_500"):
        raise err(422, "BAD_SIZE", "每页至少 1 条")
    everything = sorted(W.bookings.values(), key=lambda b: (b["_start"], b["booking_id"]))
    rows = [b for b in everything if (not room_id or b["room_id"] == room_id) and (not mine or b["owner"] == u["user_id"])]
    if status and not (bug("filter_status_ignored") and room_id):
        rows = [b for b in rows if b["status"] == status]
    off = (page - 1) * size + (1 if bug("page_offset") and page > 1 else 0)
    items = [_out(b) if _can_see(b, u) or bug("private_title_in_list") else _masked(b) for b in rows[off: off + size]]
    total = len(everything) if bug("total_ignores_filter") else len(rows)
    return {"items": items, "total": total, "page": page, "size": size, "pages": math.ceil(total / size)}


def _booking(booking_id: str, u: dict[str, Any]) -> dict[str, Any]:
    b = W.bookings.get(booking_id)
    if not b:
        raise err(404, "BOOKING_NOT_FOUND", "预订不存在")
    if not _can_see(b, u):
        raise err(403, "BOOKING_PRIVATE", "这是别人的私密预订")
    return b


@app.get("/api/bookings/{booking_id}", summary="预订详情")
def get_booking(booking_id: str, u: Me) -> dict[str, Any]:
    return _out(_booking(booking_id, u))


@app.patch("/api/bookings/{booking_id}", summary="修改标题或人数（本人或管理员）")
def patch_booking(booking_id: str, body: BookingPatch, u: Me) -> dict[str, Any]:
    with W.lock:
        b = _booking(booking_id, u)
        if b["owner"] != u["user_id"] and u["role"] != "admin" and not bug("patch_not_owner"):
            raise err(403, "NOT_OWNER", "只能修改自己的预订")
        if b["status"] in {"cancelled", "rejected"}:
            raise err(409, "BOOKING_CLOSED", "已经取消或驳回，不能再改")
        if body.expected_version != b["version"] and not bug("patch_ignores_version"):
            raise err(409, "VERSION_CONFLICT", "预订刚被别人改过")
        if body.attendees and body.attendees > W.rooms[b["room_id"]]["capacity"]:
            raise err(422, "OVER_CAPACITY", "人数超过房间容量")
        if bug("patch_mass_assign"):
            b.update({k: v for k, v in (body.model_extra or {}).items() if k in b and not k.startswith("_")})
        b.update({k: v for k, v in {"title": body.title, "attendees": body.attendees}.items() if v is not None})
        b["version"] += 1
        return _out(b)


def _refund(b: dict[str, Any], amount: int, memo: str) -> None:
    if amount:
        W.post(b["dept"], amount, "refund", memo, b["booking_id"], silent=bug("ledger_missing_refund"))


def _return_coupon(b: dict[str, Any]) -> None:
    if b["coupon_code"] in W.coupons and not bug("coupon_not_returned"):
        W.coupons[b["coupon_code"]]["used"] = False


@app.post("/api/bookings/{booking_id}/cancel", summary="取消预订（本人或管理员）")
def cancel_booking(booking_id: str, u: Me) -> dict[str, Any]:
    with W.lock:
        b = _booking(booking_id, u)
        if b["owner"] != u["user_id"] and u["role"] != "admin":
            raise err(403, "NOT_OWNER", "只能取消自己的预订")
        if b["status"] in {"cancelled", "rejected"} and not (bug("double_refund") and b["status"] == "cancelled"):
            raise err(409, "BOOKING_CLOSED", "已经取消或驳回")
        if b["_start"] <= datetime.now(UTC):
            raise err(409, "ALREADY_STARTED", "已经开始，不能取消")
        early = b["_start"] - datetime.now(UTC) >= timedelta(hours=24) or bug("refund_late_full")
        _refund(b, b["amount"] if early else b["amount"] // 2, "取消预订")
        _return_coupon(b)
        b["status"], b["version"] = "cancelled", b["version"] + 1
        return _out(b)


@app.post("/api/bookings/{booking_id}/{action}", summary="审批（同部门经理或管理员）：approve 通过 / reject 驳回")
def decide(booking_id: str, action: Literal["approve", "reject"], u: Me) -> dict[str, Any]:
    with W.lock:
        b = _booking(booking_id, u)
        same = u["dept"] == b["dept"] or bug("approve_cross_dept")
        if u["role"] != "admin" and not (u["role"] == "manager" and same):
            raise err(403, "NOT_APPROVER", "只有本部门经理或管理员能审批")
        if b["owner"] == u["user_id"] and not bug("approve_own"):
            raise err(403, "SELF_APPROVAL", "不能审批自己的预订")
        if b["status"] != "pending" and not (bug("approve_cancelled") and b["status"] == "cancelled"):
            raise err(409, "NOT_PENDING", "只有待审批的预订能审批")
        if action == "approve":
            b["status"] = "confirmed"
        else:
            b["status"] = "rejected"
            if not bug("reject_no_refund"):
                _refund(b, b["amount"], "审批驳回")
            _return_coupon(b)
        b["version"] += 1
        return _out(b)


@app.put("/api/bookings/{booking_id}/participants/{user_id}", summary="邀请参会人（本人）")
def add_participant(booking_id: str, user_id: str, u: Me) -> dict[str, Any]:
    return _participant(booking_id, user_id, u, True)


@app.delete("/api/bookings/{booking_id}/participants/{user_id}", summary="移出参会人（本人）")
def remove_participant(booking_id: str, user_id: str, u: Me) -> dict[str, Any]:
    return _participant(booking_id, user_id, u, False)


def _participant(booking_id: str, user_id: str, u: dict[str, Any], add: bool) -> dict[str, Any]:
    with W.lock:
        b = _booking(booking_id, u)
        if b["owner"] != u["user_id"]:
            raise err(403, "NOT_OWNER", "只有预订人能管理参会人")
        if b["status"] in {"cancelled", "rejected"}:
            raise err(409, "BOOKING_CLOSED", "已经取消或驳回，不能再改")
        if not any(x["user_id"] == user_id for x in USERS.values()):
            raise err(404, "USER_NOT_FOUND", "没有这个人")
        if add and user_id not in b["participants"]:
            b["participants"].append(user_id)
        if not add and user_id in b["participants"]:
            b["participants"].remove(user_id)
            b["_removed"].append(user_id)
        return _out(b)


# ===== 计费与报表 =====


@app.post("/api/coupons", status_code=201, summary="新增优惠券（管理员）")
def create_coupon(body: CouponIn, u: Me) -> dict[str, Any]:
    if u["role"] != "admin":
        raise err(403, "ADMIN_ONLY", "只有管理员能新增优惠券")
    if body.code in W.coupons:
        raise err(409, "COUPON_EXISTS", "优惠券已存在")
    exp = body.expires_at if body.expires_at.tzinfo else body.expires_at.replace(tzinfo=UTC)
    W.coupons[body.code] = {"code": body.code, "off": body.off, "min_amount": body.min_amount, "expires_at": exp.isoformat(), "used": False, "_expires": exp}
    return {k: v for k, v in W.coupons[body.code].items() if not k.startswith("_")}


def _dept(dept: str, u: dict[str, Any], *, open_bug: str = "") -> None:
    if dept not in W.balance:
        raise err(404, "DEPT_NOT_FOUND", "部门不存在")
    if u["role"] != "admin" and u["dept"] != dept and not (open_bug and bug(open_bug)):
        raise err(403, "OTHER_DEPT", "只能看自己部门的账")


@app.get("/api/departments/{dept}/balance", summary="部门余额")
def get_balance(dept: str, u: Me) -> dict[str, Any]:
    _dept(dept, u)
    return {"dept": dept, "balance": W.balance[dept]}


@app.get("/api/departments/{dept}/ledger", summary="部门流水")
def get_ledger(dept: str, u: Me) -> dict[str, Any]:
    _dept(dept, u, open_bug="ledger_cross_dept")
    rows = [x for x in W.ledger if x["dept"] == dept]
    hidden = {b["booking_id"] for b in W.bookings.values() if not _can_see(b, u)}
    return {"items": [{**x, "memo": "已占用"} if x["booking_id"] in hidden else x for x in rows[-200:]], "total": len(rows)}


@app.post("/api/departments/{dept}/topup", status_code=201, summary="充值（管理员）")
def topup(dept: str, u: Me, amount: Annotated[int, Body(embed=True, ge=1, le=10_000_00)]) -> dict[str, Any]:
    if u["role"] != "admin":
        raise err(403, "ADMIN_ONLY", "只有管理员能充值")
    _dept(dept, u)
    with W.lock:
        W.post(dept, amount, "topup", "充值")
    return {"dept": dept, "balance": W.balance[dept]}


@app.get("/api/reports/usage", summary="部门用量报表（本部门经理或管理员）")
def usage(dept: str, u: Me) -> dict[str, Any]:
    _dept(dept, u)
    if u["role"] == "staff":
        raise err(403, "MANAGER_ONLY", "只有经理和管理员能看报表")
    rows = [b for b in W.bookings.values() if b["dept"] == dept and (b["status"] in {"pending", "confirmed"} or (bug("report_counts_cancelled") and b["status"] == "cancelled"))]
    return {"dept": dept, "bookings": len(rows), "hours": round(sum((b["_end"] - b["_start"]).total_seconds() for b in rows) / 3600, 2)}


@app.delete("/api/test-support/cleanup/{prefix}", summary="清理测试数据")
def cleanup(prefix: str, u: Me) -> dict[str, Any]:
    """按标题前缀删掉预订（不动余额和流水，和真实系统的清理接口一样粗糙）。"""
    with W.lock:
        gone = [k for k, b in W.bookings.items() if b["title"].startswith(prefix)]
        for k in gone:
            del W.bookings[k]
    return {"deleted": len(gone)}
