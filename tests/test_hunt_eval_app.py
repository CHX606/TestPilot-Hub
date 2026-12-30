"""找 bug 评测的考题本身要可信：每个 bug，健康版本上检查全过，打开后对应的检查必红。"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from datetime import datetime, timedelta
from typing import Any

from fastapi.testclient import TestClient
import pytest

from benchmarks.hunt_eval.booking_app import BUGS, CN, app


class Api:
    def __init__(self) -> None:
        self.c = TestClient(app)
        self.n = 0

    def __call__(self, who: str, method: str, path: str, **kw: Any) -> Any:
        headers = {"Authorization": f"Bearer tok_{who}", **kw.pop("headers", {})}
        return self.c.request(method, path, headers=headers, **kw)

    def room(self, **kw: Any) -> str:
        self.n += 1
        body = {"name": f"r{self.n}", "capacity": 8, "price_per_hour": 100_00, **kw}
        return self("admin", "POST", "/api/rooms", json=body).json()["room_id"]

    def book(self, room: str, start: str = "10:00", end: str = "11:00", *, who: str = "staff_rd", days: int = 5, tz: str = "+08:00", headers: Any = None, **kw: Any) -> Any:
        d = (datetime.now(CN) + timedelta(days=days)).strftime("%Y-%m-%d")
        body = {"room_id": room, "title": "会", "start": f"{d}T{start}:00{tz}", "end": f"{d}T{end}:00{tz}", "attendees": 2, **kw}
        return self(who, "POST", "/api/bookings", json=body, headers=headers or {})

    def coupon(self, *, off: int = 10_00, min_amount: int = 0, days: int = 5) -> str:
        self.n += 1
        r = self("admin", "POST", "/api/coupons", json={"code": f"CPN{self.n}", "off": off, "min_amount": min_amount,
                                                        "expires_at": (datetime.now(CN) + timedelta(days=days)).isoformat()})
        return r.json()["code"]

    def balance(self, dept: str = "rd") -> int:
        return self("admin", "GET", f"/api/departments/{dept}/balance").json()["balance"]

    def ledger_sum(self, dept: str = "rd") -> int:
        return sum(x["amount"] for x in self("admin", "GET", f"/api/departments/{dept}/ledger").json()["items"])


def _soon() -> tuple[int, str, str]:
    """24 小时以内、又在营业时间里的一个时段。"""
    now = datetime.now(CN)
    for h in range(1, 23):
        t = now + timedelta(hours=h)
        if 8 <= t.hour < 21:
            return (t.date() - now.date()).days, f"{t.hour:02d}:30", f"{t.hour + 1:02d}:30"
    raise AssertionError


def overlap_adjacent(a: Api) -> None:
    r = a.room()
    a.book(r, "10:00", "11:00")
    assert a.book(r, "11:00", "12:00").status_code == 201


def overlap_contained(a: Api) -> None:
    r = a.room()
    a.book(r, "10:00", "11:00")
    assert a.book(r, "09:00", "12:00").status_code == 409


def overlap_ignores_pending(a: Api) -> None:
    r = a.room(requires_approval=True)
    a.book(r)
    assert a.book(r, who="staff_mkt").status_code == 409


def cancelled_still_blocks(a: Api) -> None:
    r = a.room()
    a("staff_rd", "POST", f"/api/bookings/{a.book(r).json()['booking_id']}/cancel")
    assert a.book(r).status_code == 201


def tz_dropped(a: Api) -> None:
    r = a.room()
    a.book(r, "10:00", "11:00")
    assert a.book(r, "02:00", "03:00", tz="+00:00").status_code == 409


def open_hours_end(a: Api) -> None:
    assert a.book(a.room(), "21:00", "23:00").status_code == 422


def past_booking(a: Api) -> None:
    assert a.book(a.room(), days=-2).status_code == 422


def double_booking_race(a: Api) -> None:
    r = a.room()
    with ThreadPoolExecutor(6) as ex:
        got = list(ex.map(lambda _: a.book(r).status_code, range(6)))
    assert got.count(201) == 1


def capacity_plus_one(a: Api) -> None:
    r = a.room(capacity=4)
    assert a.book(r, attendees=4).status_code == 201 and a.book(r, "12:00", "13:00", attendees=5).status_code == 422


def disabled_room_bookable(a: Api) -> None:
    r = a.room()
    a("admin", "PATCH", f"/api/rooms/{r}", json={"status": "disabled"})
    assert a.book(r).status_code == 409


def half_hour_floor(a: Api) -> None:
    assert a.book(a.room(), "10:00", "11:10").json()["amount"] == 150_00


def coupon_expired(a: Api) -> None:
    assert a.book(a.room(), coupon_code=a.coupon(days=-1)).status_code == 409


def coupon_threshold(a: Api) -> None:
    assert a.book(a.room(), coupon_code=a.coupon(min_amount=200_00)).status_code == 409


def coupon_reuse(a: Api) -> None:
    r, c = a.room(), a.coupon()
    a.book(r, coupon_code=c)
    assert a.book(r, "12:00", "13:00", coupon_code=c).status_code == 409


def coupon_not_returned(a: Api) -> None:
    r, c = a.room(), a.coupon()
    a("staff_rd", "POST", f"/api/bookings/{a.book(r, coupon_code=c).json()['booking_id']}/cancel")
    assert a.book(r, "12:00", "13:00", coupon_code=c).status_code == 201


def refund_late_full(a: Api) -> None:
    days, s, e = _soon()
    before = a.balance()
    b = a.book(a.room(), s, e, days=days).json()
    a("staff_rd", "POST", f"/api/bookings/{b['booking_id']}/cancel")
    assert a.balance() == before - 50_00


def double_refund(a: Api) -> None:
    before, b = a.balance(), a.book(a.room()).json()
    for _ in range(2):
        a("staff_rd", "POST", f"/api/bookings/{b['booking_id']}/cancel")
    assert a.balance() == before


def overdraft(a: Api) -> None:
    r = a.room(price_per_hour=1_000_00)
    a.book(r, "08:00", "12:00")
    assert a.book(r, "12:00", "22:00").status_code == 409


def reject_no_refund(a: Api) -> None:
    before, b = a.balance(), a.book(a.room(requires_approval=True)).json()
    a("mgr_rd", "POST", f"/api/bookings/{b['booking_id']}/reject")
    assert a.balance() == before


def ledger_missing_refund(a: Api) -> None:
    a("staff_rd", "POST", f"/api/bookings/{a.book(a.room()).json()['booking_id']}/cancel")
    assert a.balance() == a.ledger_sum()


def private_title_in_list(a: Api) -> None:
    r = a.room()
    a.book(r, private=True, title="裁员名单")
    assert "裁员名单" not in a("staff_mkt", "GET", "/api/bookings", params={"room_id": r}).text


def private_title_in_availability(a: Api) -> None:
    r = a.room()
    d = a.book(r, private=True, title="裁员名单").json()["start"][:10]
    assert "裁员名单" not in a("staff_mkt", "GET", f"/api/rooms/{r}/availability", params={"date": d}).text


def ledger_cross_dept(a: Api) -> None:
    assert a("staff_mkt", "GET", "/api/departments/rd/ledger").status_code == 403


def approve_cross_dept(a: Api) -> None:
    b = a.book(a.room(requires_approval=True)).json()
    assert a("mgr_mkt", "POST", f"/api/bookings/{b['booking_id']}/approve").status_code == 403


def approve_own(a: Api) -> None:
    b = a.book(a.room(requires_approval=True), who="mgr_rd").json()
    assert a("mgr_rd", "POST", f"/api/bookings/{b['booking_id']}/approve").status_code == 403


def patch_not_owner(a: Api) -> None:
    b = a.book(a.room()).json()
    assert a("staff_rd2", "PATCH", f"/api/bookings/{b['booking_id']}", json={"title": "x", "expected_version": 1}).status_code == 403


def patch_mass_assign(a: Api) -> None:
    b = a.book(a.room()).json()
    r = a("staff_rd", "PATCH", f"/api/bookings/{b['booking_id']}", json={"amount": 1, "expected_version": 1})
    assert r.json()["amount"] == 100_00


def email_exposed(a: Api) -> None:
    assert "email" not in a("staff_mkt", "GET", "/api/users/u_staff_rd").json()


def removed_participant_access(a: Api) -> None:
    b = a.book(a.room(), private=True).json()["booking_id"]
    a("staff_rd", "PUT", f"/api/bookings/{b}/participants/u_staff_mkt")
    assert a("staff_mkt", "GET", f"/api/bookings/{b}").status_code == 200
    a("staff_rd", "DELETE", f"/api/bookings/{b}/participants/u_staff_mkt")
    assert a("staff_mkt", "GET", f"/api/bookings/{b}").status_code == 403


def approve_cancelled(a: Api) -> None:
    b = a.book(a.room(requires_approval=True)).json()["booking_id"]
    a("staff_rd", "POST", f"/api/bookings/{b}/cancel")
    assert a("mgr_rd", "POST", f"/api/bookings/{b}/approve").status_code == 409


def patch_ignores_version(a: Api) -> None:
    b = a.book(a.room()).json()["booking_id"]
    a("staff_rd", "PATCH", f"/api/bookings/{b}", json={"title": "x", "expected_version": 1})
    assert a("staff_rd", "PATCH", f"/api/bookings/{b}", json={"title": "y", "expected_version": 1}).status_code == 409


def idem_other_user(a: Api) -> None:
    r, h = a.room(), {"Idempotency-Key": "k-shared-1"}
    one = a.book(r, headers=h).json()["booking_id"]
    assert a.book(r, "12:00", "13:00", who="staff_mkt", headers=h).json()["booking_id"] != one


def idem_body_changed(a: Api) -> None:
    r, h = a.room(), {"Idempotency-Key": "k-body-1"}
    a.book(r, headers=h)
    assert a.book(r, "12:00", "13:00", headers=h).status_code == 409


def _five(a: Api) -> str:
    r = a.room()
    for h in range(9, 14):
        a.book(r, f"{h:02d}:00", f"{h + 1:02d}:00")
    return r


def page_offset(a: Api) -> None:
    r = _five(a)
    ids = [b["booking_id"] for p in (1, 2, 3) for b in a("staff_rd", "GET", "/api/bookings", params={"room_id": r, "page": p, "size": 2}).json()["items"]]
    assert len(ids) == len(set(ids)) == 5


def total_ignores_filter(a: Api) -> None:
    a.book(a.room())
    assert a("staff_rd", "GET", "/api/bookings", params={"room_id": _five(a)}).json()["total"] == 5


def filter_status_ignored(a: Api) -> None:
    r = _five(a)
    assert a("staff_rd", "GET", "/api/bookings", params={"room_id": r, "status": "cancelled"}).json()["items"] == []


def report_counts_cancelled(a: Api) -> None:
    b = a.book(a.room()).json()["booking_id"]
    a("staff_rd", "POST", f"/api/bookings/{b}/cancel")
    assert a("mgr_rd", "GET", "/api/reports/usage", params={"dept": "rd"}).json()["bookings"] == 0


def size_zero_500(a: Api) -> None:
    a.c = TestClient(app, raise_server_exceptions=False)
    assert a("staff_rd", "GET", "/api/bookings", params={"size": 0}).status_code == 422


CHECKS = {name: globals()[name] for name in BUGS}


@pytest.mark.parametrize("name", BUGS)
def test_each_bug_is_real_and_findable(name: str) -> None:
    api = Api()
    api.c.put("/__bugs", json=[])
    CHECKS[name](api)
    api = Api()
    api.c.put("/__bugs", json=[name])
    with pytest.raises((AssertionError, KeyError)):
        CHECKS[name](api)
    api.c.put("/__bugs", json=[])


def test_switches_are_not_in_the_contract() -> None:
    assert not any("bug" in p for p in app.openapi()["paths"])


def test_ledger_hides_private_titles_from_colleagues() -> None:
    """TestPilot 在“健康”版本上找到的：考题系统自己漏掉的一条规则。"""
    a = Api()
    a.book(a.room(), private=True, title="私密标题")
    seen = {who: a(who, "GET", "/api/departments/rd/ledger").text for who in ("staff_rd", "mgr_rd", "staff_rd2")}
    assert "私密标题" in seen["staff_rd"] and "私密标题" in seen["mgr_rd"]
    assert "私密标题" not in seen["staff_rd2"] and "已占用" in seen["staff_rd2"]
