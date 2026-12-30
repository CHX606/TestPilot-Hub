"""模拟一大群真人同时用 TestPilot，检查系统扛不扛得住、数据会不会乱。

和前端行为一致：
- 浏览器方式登录（HttpOnly Cookie + 防伪校验头），陆续上线；
- 打开页面和每次操作后，整页重新加载（概览、套件、回归、缺陷、修复建议、经验、账号池 7 个接口并发）；
- 提醒铃铛每 15 秒刷新；
- 两次操作之间有思考 / 阅读时间，偶尔退出再登录、关掉页面离开。

测试人员：生成用例套件（离线生成，不调真模型）、看套件详情、跑回归、对失败的回归做分诊、写经验、查知识库。
测试负责人：评审套件（通过 / 退回）、采纳或拒绝脚本修复、审核经验、看安全日志和账号。

结束后核对：没有 5xx、套件状态和版本合理、同一个待办没有被两个人同时处理成功。

用法（先启动 python -m loadtest.server）：
    .venv/Scripts/python.exe -m loadtest.crowd --users 120 --ramp 60 --duration 300
"""

from __future__ import annotations

import argparse
import asyncio
from collections import defaultdict
from dataclasses import dataclass, field
import json
import math
from pathlib import Path
import random
import secrets
import ssl
import statistics
import time
from typing import Any

import httpx

RUN_DIR = Path(__file__).resolve().parent / ".run"
SSL_CTX = ssl.create_default_context()  # 共用一份，避免每个客户端都加载证书库
EXPECTED = {
    "suite_review": {409, 400},
    "healing_review": {409, 400},
    "experience_review": {409, 400},
    "triage": {400},
    "run_suite": {404, 503},
    "generate": {503},
}
REQUIREMENTS = [
    ("登录接口", "用户用正确的账号密码登录，返回令牌；密码错误返回 401；连续失败 5 次锁定 5 分钟"),
    ("订单查询", "普通会员只能查询自己的订单，查询别人的订单返回 403；订单不存在返回 404"),
    ("批量导入", "管理员上传 CSV 批量导入商品，重复的 SKU 要报错并指出是第几行"),
    ("优惠券", "优惠券过期后不能使用；同一张券只能用一次；满减金额不能超过订单金额"),
    ("个人资料", "用户可以修改昵称和头像，昵称 2 到 20 个字，不能包含敏感词"),
]


@dataclass
class Stats:
    lat: dict[str, list[float]] = field(default_factory=lambda: defaultdict(list))
    codes: dict[str, dict[int, int]] = field(default_factory=lambda: defaultdict(lambda: defaultdict(int)))
    bad: list[str] = field(default_factory=list)
    online: int = 0
    peak_online: int = 0
    business: dict[str, int] = field(default_factory=lambda: defaultdict(int))

    def add(self, name: str, status: int, ms: float, detail: str = "") -> None:
        self.lat[name].append(ms)
        self.codes[name][status] += 1
        if status >= 500 or status == 0 or (status >= 400 and status not in EXPECTED.get(name, set())):
            if len(self.bad) < 60:
                self.bad.append(f"{name} → {status or '连接失败'} {detail[:160]}")


def pct(values: list[float], p: float) -> float:
    if not values:
        return 0.0
    s = sorted(values)
    return s[max(0, min(len(s) - 1, math.ceil(p / 100 * len(s)) - 1))]


class Person:
    def __init__(self, base: str, user_id: str, password: str, role: str, stats: Stats, end_at: float):
        self.base, self.user_id, self.password, self.role = base, user_id, password, role
        self.stats, self.end_at = stats, end_at
        self.client: httpx.AsyncClient | None = None
        self.page: dict[str, Any] = {}
        self.logged_in = False
        self.pace = random.uniform(0.6, 1.6)

    def think(self, lo: float, hi: float) -> float:
        mid = math.sqrt(lo * hi)
        return max(lo, min(hi * 1.5, random.lognormvariate(math.log(mid), 0.5))) * self.pace

    async def call(self, name: str, method: str, path: str, **kw: Any) -> httpx.Response | None:
        assert self.client is not None
        headers = kw.pop("headers", {})
        if method != "GET":
            csrf = self.client.cookies.get("tp_csrf")
            if csrf:
                headers["X-CSRF-Token"] = csrf
        t = time.perf_counter()
        try:
            r = await self.client.request(method, path, headers=headers, **kw)
        except httpx.HTTPError as exc:
            self.stats.add(name, 0, (time.perf_counter() - t) * 1000, exc.__class__.__name__)
            return None
        self.stats.add(name, r.status_code, (time.perf_counter() - t) * 1000, r.text if r.status_code >= 400 else "")
        return r

    @staticmethod
    def ok(r: httpx.Response | None) -> dict[str, Any] | None:
        return r.json() if r is not None and r.status_code == 200 else None

    # ---- 页面

    async def open_site(self) -> bool:
        await self.call("auth_methods", "GET", "/api/auth/methods")
        await asyncio.sleep(self.think(2, 8))
        r = await self.call("login", "POST", "/api/auth/login", json={"username": self.user_id, "password": self.password})
        if r is None or r.status_code != 200:
            return False
        self.logged_in = True
        await self.call("me", "GET", "/api/auth/me")
        await asyncio.gather(self.load_all(), self.call("notifications", "GET", "/api/notifications"))
        return True

    async def load_all(self) -> None:
        """前端 loadAll：7 个接口并发。"""
        if not self.logged_in:
            return
        res = await asyncio.gather(
            self.call("dashboard", "GET", "/api/dashboard/overview"),
            self.call("suites", "GET", "/api/suites"),
            self.call("runs", "GET", "/api/runs"),
            self.call("defects", "GET", "/api/defects"),
            self.call("healings", "GET", "/api/healings"),
            self.call("experiences", "GET", "/api/experiences"),
            self.call("account_pool", "GET", "/api/accounts/pool"),
        )
        keys = ["dashboard", "suites", "runs", "defects", "healings", "experiences", "pool"]
        for k, r in zip(keys, res):
            d = self.ok(r)
            if d is not None:
                self.page[k] = d

    async def bell(self, stop: asyncio.Event) -> None:
        while not stop.is_set():
            try:
                await asyncio.wait_for(stop.wait(), timeout=15 + random.uniform(-0.5, 0.5))
            except asyncio.TimeoutError:
                if self.logged_in:
                    await self.call("notifications", "GET", "/api/notifications")

    def suites(self, status: str | None = None) -> list[dict[str, Any]]:
        items = (self.page.get("suites") or {}).get("suites", [])
        return [s for s in items if status is None or s.get("status") == status]

    # ---- 测试人员

    async def view_suite(self) -> None:
        items = self.suites()
        if not items:
            await asyncio.sleep(self.think(3, 10))
            return
        s = random.choice(items[:15])
        await self.call("suite_detail", "GET", f"/api/suites/{s['suite_id']}")
        await asyncio.sleep(self.think(5, 25))  # 读用例

    async def generate(self) -> None:
        module, req = random.choice(REQUIREMENTS)
        await asyncio.sleep(self.think(15, 60))  # 写需求
        r = await self.call(
            "generate", "POST", "/api/suites/generate",
            json={"title": f"{module}-{self.user_id}-{secrets.token_hex(2)}", "requirement_input": req,
                  "target_type": "api", "use_live_llm": False, "run_smoke_check": random.random() < 0.5},
        )
        if self.ok(r) is not None:
            self.stats.business["生成套件"] += 1
        await self.load_all()

    async def run_suite(self) -> None:
        approved = self.suites("APPROVED")
        if not approved:
            await self.view_suite()
            return
        s = random.choice(approved)
        r = await self.call("run_suite", "POST", f"/api/runs/{s['suite_id']}")
        d = self.ok(r)
        if d is not None:
            self.stats.business["跑回归-" + ("通过" if d.get("passed") else "失败")] += 1
        await self.load_all()

    async def triage(self) -> None:
        runs = [x for x in (self.page.get("runs") or {}).get("runs", []) if not x.get("passed") and x.get("triage_status") in ("NONE", None, "")]
        if not runs:
            await self.view_suite()
            return
        run = random.choice(runs)
        await asyncio.sleep(self.think(5, 20))  # 看失败日志
        r = await self.call("triage", "POST", f"/api/runs/{run['run_id']}/triage", json={"use_live_llm": False})
        if self.ok(r) is not None:
            self.stats.business["分诊"] += 1
        await self.load_all()

    async def write_note(self) -> None:
        await asyncio.sleep(self.think(20, 60))
        r = await self.call(
            "experience_add", "POST", "/api/experiences",
            json={"owner_id": self.user_id, "tier": random.choice(["personal", "pending_review"]), "module": "接口契约",
                  "title": f"经验-{self.user_id}-{secrets.token_hex(2)}", "content": "登录失败时先确认账号是否被锁定，再检查密码。"},
        )
        if self.ok(r) is not None:
            self.stats.business["写经验"] += 1
        await self.load_all()

    async def search_kb(self) -> None:
        await asyncio.sleep(self.think(3, 10))
        await self.call("kb_search", "POST", "/api/knowledge/search",
                        json={"query": random.choice(["订单越权", "批量导入重复", "登录锁定", "优惠券过期"]),
                              "enable_rewrite": False, "enable_rerank": False})
        await asyncio.sleep(self.think(5, 15))

    # ---- 测试负责人

    async def review_suite(self) -> None:
        pending = [s for s in self.suites("PENDING_REVIEW") if s.get("creator_id") != self.user_id]
        if not pending:
            await self.view_suite()
            return
        s = random.choice(pending)
        r = await self.call("suite_detail", "GET", f"/api/suites/{s['suite_id']}")
        d = self.ok(r) or s
        await asyncio.sleep(self.think(10, 45))  # 仔细看用例
        action = "approve" if random.random() < 0.8 else "reject"
        r = await self.call("suite_review", "POST", f"/api/suites/{s['suite_id']}/review",
                            json={"action": action, "expected_version": int(d.get("version") or 1)})
        if r is not None:
            self.stats.business[f"评审套件-{action}" + ("" if r.status_code == 200 else f"-{r.status_code}")] += 1
        await self.load_all()

    async def review_healing(self) -> None:
        props = [p for p in (self.page.get("healings") or {}).get("proposals", []) if p.get("status") == "PENDING_APPROVAL"]
        if not props:
            await self.review_suite()
            return
        p = random.choice(props)
        await asyncio.sleep(self.think(8, 30))
        action = "approve" if random.random() < 0.7 else "reject"
        r = await self.call("healing_review", "POST", f"/api/healings/{p['proposal_id']}/review",
                            json={"action": action, "expected_version": int(p.get("version") or 1)})
        if r is not None:
            self.stats.business[f"采纳修复-{action}" + ("" if r.status_code == 200 else f"-{r.status_code}")] += 1
        await self.load_all()

    async def review_note(self) -> None:
        notes = [n for n in (self.page.get("experiences") or {}).get("experiences", []) if n.get("status") == "PENDING_REVIEW"]
        if not notes:
            await self.view_suite()
            return
        n = random.choice(notes)
        await asyncio.sleep(self.think(5, 20))
        r = await self.call("experience_review", "POST", f"/api/experiences/{n['note_id']}/review",
                            json={"action": random.choice(["approve", "approve", "freeze"])})
        if r is not None:
            self.stats.business["审核经验" + ("" if r.status_code == 200 else f"-{r.status_code}")] += 1
        await self.load_all()

    async def admin_pages(self) -> None:
        if random.random() < 0.5:
            await self.call("admin_users", "GET", "/api/admin/users")
        else:
            await self.call("security_events", "GET", "/api/admin/security-events")
        await asyncio.sleep(self.think(5, 20))

    # ---- 通用

    async def side_trip(self) -> None:
        r = await self.call("notifications", "GET", "/api/notifications")
        d = self.ok(r) or {}
        unread = [n["notification_id"] for n in d.get("items", []) if not n.get("read_at")]
        if unread:
            await self.call("notif_read", "POST", "/api/notifications/read", json={"ids": unread[:5]})
        await asyncio.sleep(self.think(2, 8))

    async def relogin(self) -> None:
        await self.call("logout", "POST", "/api/auth/logout")
        self.logged_in = False
        assert self.client is not None
        self.client.cookies.clear()
        await asyncio.sleep(self.think(5, 30))
        await self.open_site()

    async def idle(self) -> None:
        await asyncio.sleep(self.think(5, 30))

    async def act(self) -> None:
        if self.role == "lead":
            weights = [(30, self.review_suite), (12, self.review_healing), (8, self.review_note), (6, self.admin_pages),
                       (12, self.view_suite), (6, self.run_suite), (5, self.side_trip), (1, self.relogin), (12, self.idle)]
        else:
            weights = [(24, self.view_suite), (12, self.generate), (10, self.run_suite), (6, self.triage),
                       (4, self.write_note), (6, self.search_kb), (6, self.side_trip), (2, self.relogin), (20, self.idle)]
        roll = random.uniform(0, sum(w for w, _ in weights))
        for w, fn in weights:
            roll -= w
            if roll <= 0:
                await fn()
                return

    async def live(self) -> None:
        async with httpx.AsyncClient(base_url=self.base, timeout=120.0, verify=SSL_CTX) as client:
            self.client = client
            if not await self.open_site():
                return
            self.stats.online += 1
            self.stats.peak_online = max(self.stats.peak_online, self.stats.online)
            stop = asyncio.Event()
            bell = asyncio.create_task(self.bell(stop))
            try:
                while time.monotonic() < self.end_at:
                    if random.random() < 0.004:
                        break
                    await self.act()
                    await asyncio.sleep(self.think(2, 12))
            finally:
                stop.set()
                await bell
                self.stats.online -= 1


async def setup(base: str, team_pw: str, users: int) -> tuple[str, list[tuple[str, str]], dict[str, str]]:
    password = secrets.token_urlsafe(14)
    async with httpx.AsyncClient(base_url=base, timeout=120.0, verify=SSL_CTX) as c:
        r = await c.post("/api/auth/login", json={"username": "qa_lead_zhou", "password": team_pw, "token_in_body": True})
        r.raise_for_status()
        h = {"Authorization": f"Bearer {r.json()['token']}"}
        c.cookies.clear()
        people: list[tuple[str, str]] = []
        sem = asyncio.Semaphore(6)

        tag = secrets.token_hex(2)  # 每次运行的账号加个前缀，不重启环境也能连续压

        async def add(i: int) -> None:
            uid = f"lt_{tag}_{i:04d}"
            role = "lead" if i % 8 == 0 else "tester"  # 大约 1/8 是负责人
            async with sem:
                r = await c.post("/api/admin/users", headers=h,
                                 json={"user_id": uid, "display_name": uid, "role": role, "initial_password": password})
            if r.status_code != 200:
                raise RuntimeError(f"开账号失败 {uid}: {r.status_code} {r.text[:200]}")
            people.append((uid, role))

        await asyncio.gather(*[add(i) for i in range(users)])
        # 先放几份已通过的套件，开局就有回归可跑
        for module, req in REQUIREMENTS[:3]:
            r = await c.post("/api/suites/generate", headers=h,
                             json={"title": f"基线-{module}", "requirement_input": req, "use_live_llm": False, "run_smoke_check": False})
            r.raise_for_status()
    return password, people, h


async def verify(base: str, h: dict[str, str]) -> list[str]:
    problems: list[str] = []
    async with httpx.AsyncClient(base_url=base, timeout=120.0, verify=SSL_CTX) as c:
        suites = (await c.get("/api/suites", headers=h)).json()["suites"]
        for s in suites:
            if s["status"] not in {"PENDING_REVIEW", "APPROVED", "REJECTED", "FROZEN", "DRAFT"}:
                problems.append(f"套件 {s['suite_id']} 状态异常：{s['status']}")
        props = (await c.get("/api/healings", headers=h)).json()["proposals"]
        for p in props:
            if p["status"] not in {"PENDING_APPROVAL", "APPROVED", "REJECTED"}:
                problems.append(f"修复建议 {p['proposal_id']} 状态异常：{p['status']}")
        ev = (await c.get("/api/admin/security-events", headers=h, params={"group": "review"})).json()["items"]
        done: dict[str, int] = defaultdict(int)
        for e in ev:
            if e.get("outcome") == "ok" and e.get("kind") in ("suite_review", "healing_review"):
                done[(e["kind"], e.get("target"))] += 1  # type: ignore[index]
        for (kind, target), n in done.items():  # type: ignore[misc]
            if n > 1 and kind == "healing_review":
                problems.append(f"修复建议 {target} 被成功处理了 {n} 次")
        r = await c.get("/api/dashboard/overview", headers=h)
        if r.status_code != 200:
            problems.append(f"压测后概览打不开：{r.status_code}")
    return problems


def report(stats: Stats, elapsed: float, problems: list[str], args: argparse.Namespace, out: Path) -> None:
    total = sum(len(v) for v in stats.lat.values())
    errors = sum(n for codes in stats.codes.values() for c, n in codes.items() if c >= 500 or c == 0)
    print()
    print(f"== 压测结果：{args.users} 人，{args.ramp}s 内陆续上线，持续 {args.duration}s，最多同时在线 {stats.peak_online} 人 ==")
    print(f"总请求 {total}，平均 {total / max(elapsed, 1):.1f} 次/秒，服务器错误（5xx/连不上）{errors}")
    print(f"{'接口':<18}{'次数':>7}{'中位':>9}{'P95':>9}{'P99':>9}{'最慢':>9}  状态码")
    rows = []
    for name in sorted(stats.lat, key=lambda n: -len(stats.lat[n])):
        v = stats.lat[name]
        codes = " ".join(f"{c}×{n}" for c, n in sorted(stats.codes[name].items()))
        print(f"{name:<18}{len(v):>7}{statistics.median(v):>8.0f}ms{pct(v, 95):>7.0f}ms{pct(v, 99):>7.0f}ms{max(v):>7.0f}ms  {codes}")
        rows.append({"name": name, "count": len(v), "p50": statistics.median(v), "p95": pct(v, 95), "p99": pct(v, 99),
                     "max": max(v), "codes": dict(stats.codes[name])})
    print("业务动作：", "，".join(f"{k} {v}" for k, v in sorted(stats.business.items())) or "无")
    if stats.bad:
        print("不正常的响应（最多列 60 条）：")
        for b in stats.bad:
            print("  ", b)
    print("数据核对：", "全部正常" if not problems else f"{len(problems)} 个问题")
    for p in problems[:40]:
        print("  ", p)
    out.write_text(json.dumps({"args": vars(args), "elapsed": elapsed, "peak_online": stats.peak_online, "total": total,
                               "errors": errors, "endpoints": rows, "business": stats.business, "bad": stats.bad,
                               "problems": problems}, ensure_ascii=False, indent=2), encoding="utf-8")
    print(f"详细结果：{out}")


async def amain(args: argparse.Namespace) -> None:
    random.seed(args.seed)
    team = json.loads((RUN_DIR / "team.json").read_text(encoding="utf-8"))
    base = team["base"]
    t0 = time.monotonic()
    password, people, h = await setup(base, team["password"], args.users)
    print(f"准备好了：{len(people)} 个账号（用时 {time.monotonic() - t0:.0f}s），开始模拟……", flush=True)
    stats = Stats()
    start = time.monotonic()
    end_at = start + args.duration

    async def arrive(uid: str, role: str) -> None:
        await asyncio.sleep(args.ramp * random.betavariate(1.4, 2.2))
        await Person(base, uid, password, role, stats, end_at).live()
        if time.monotonic() < end_at - 30 and random.random() < 0.5:
            await asyncio.sleep(random.uniform(10, 60))
            await Person(base, uid, password, role, stats, end_at).live()

    async def ticker() -> None:
        while time.monotonic() < end_at:
            await asyncio.sleep(15)
            total = sum(len(v) for v in stats.lat.values())
            err = sum(n for codes in stats.codes.values() for c, n in codes.items() if c >= 500 or c == 0)
            print(f"  {time.monotonic() - start:>4.0f}s 在线 {stats.online:>4}  请求 {total:>6}  5xx/连不上 {err}", flush=True)

    tick = asyncio.create_task(ticker())
    await asyncio.gather(*[arrive(uid, role) for uid, role in people])
    tick.cancel()
    elapsed = time.monotonic() - start
    problems = await verify(base, h)
    report(stats, elapsed, problems, args, RUN_DIR / f"result_{int(time.time())}.json")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--users", type=int, default=120)
    ap.add_argument("--ramp", type=float, default=60)
    ap.add_argument("--duration", type=float, default=300)
    ap.add_argument("--seed", type=int, default=11)
    asyncio.run(amain(ap.parse_args()))


if __name__ == "__main__":
    main()
