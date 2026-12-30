"""可重放的网页操作：把“谁、点哪里、填什么、正确时应该看到什么”写成数据，由平台开浏览器执行。

和 probe.py 是同一个思路：模型只给步骤和检查，不写代码；每个发现都能用新数据从头重放。

步骤（as 是角色；第一次用到某个角色时，平台自己用配置好的账号登录，密码不给模型）：
  {"id": "s1", "as": "staff", "do": "goto", "path": "/orders"}
  {"id": "s2", "do": "fill", "target": {"label": "标题"}, "value": "{{run}} 差旅"}
  {"id": "s3", "do": "click", "target": {"role": "button", "name": "提交", "in": {"role": "row", "name": "{{run}}"}}, "dialog": "dismiss"}
  {"id": "s4", "do": "form", "fields": {"标题": "x", "类型": "差旅"}, "submit": "提交"}   按输入框的名字一次填完，再点提交
  {"id": "s6", "do": "upload", "target": {"label": "附件"}, "files": [{"name": "发票.png", "kb": 20}]}   文件由平台现做
  {"id": "s7", "do": "drag", "target": {"text": "卡片"}, "to": {"role": "region", "name": "已完成"}}
  {"id": "s5", "do": "api", "method": "GET", "path": "/api/orders", ...}   写法同 probe.py，用来造数据或核对
检查（在那一步做完时马上看）：
  {"step": "s3", "path": "text", "op": "contains", "value": "提交成功"}，加 "target" 就只看那个元素
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta, timezone
import re
from typing import Any
from urllib.parse import urlsplit

from playwright.sync_api import Error

from back.execution.probe import ProbeError, Prober, _short, compare, fill
from back.execution.web_files import upload
from back.execution.web_trace import VERBS, WRITES, changes, describe, trace_item
from back.execution.web_visual import MEASURES, measure
from back.execution.web_window import WebTarget, Window, browser, clickable, drag, snapshot

NUMBER = re.compile(r"-?\d[\d,]*(?:\.\d+)?")


class WebProber:
    """按步骤操作网页。names 是跨步骤的变量，和接口步骤共用。"""

    def __init__(self, target: WebTarget) -> None:
        self.target = target
        self.api = Prober(target.base_url, {r: t for r, t in target.tokens.items() if t and r not in target.login.lost}, style=target.login.style)
        self.names = self.api.names
        self.results: dict[str, dict[str, Any]] = {}
        self.windows: dict[str, Window] = {}
        self.who = ""

    def close(self) -> None:
        for w in self.windows.values():
            w.context.close()

    def window(self, role: str) -> Window:
        if role not in self.windows:
            if role != "anonymous" and role not in self.target.roles():
                raise ProbeError(f"{role} 不能登录网页，可用：{', '.join(self.target.roles())}，或 anonymous（没登录）")
            w = Window(self.target, role)
            self.windows[role] = w
            w.login()
            w.snapshot = snapshot(w.page)
        return self.windows[role]

    def locate(self, page: Any, spec: dict[str, Any], *, many: bool = False) -> Any:
        """many=False 时必须正好找到一个。名字先按完全一致找，没有再按包含找。"""
        spec = fill(spec, self.names)
        root = self.locate(page, spec["in"]) if spec.get("in") else page

        def find(exact: bool) -> Any:
            if spec.get("role"):
                return root.get_by_role(spec["role"], **({"name": str(spec["name"]), "exact": exact} if spec.get("name") else {}))
            for key, how in (("label", root.get_by_label), ("text", root.get_by_text), ("placeholder", root.get_by_placeholder)):
                if spec.get(key):
                    return how(str(spec[key]), exact=exact)
            if spec.get("css"):
                return root.locator(spec["css"])
            raise ProbeError("target 要写 role+name、label、text、placeholder 或 css 其中一种")

        loc = find(True)
        if not loc.count():
            loc = find(False)
        if "nth" in spec:
            return loc.nth(int(spec["nth"]))
        if many:
            return loc
        n = loc.count()
        if n > 1:
            seen = loc.locator("visible=true")
            if seen.count() == 1:
                return seen
            raise ProbeError(f"{describe({'do': 'click', 'target': spec}, self.names)} 匹配到 {n} 个，用 in 限定在哪一行里，或者加 nth")
        return loc

    def _act(self, w: Window, step: dict[str, Any]) -> None:
        do, page = str(step.get("do")), w.page
        if do == "goto":
            path = str(fill(step.get("path") or "/", self.names))
            if not path.startswith(("/", "#", "?")):
                raise ProbeError("path 要以 / 或 # 开头，只能打开被测网页")
            page.goto(w.target.address(w.role, path), wait_until="domcontentloaded", timeout=20_000)
        elif do == "reload":
            page.reload(wait_until="domcontentloaded")
        elif do == "back":
            page.go_back(wait_until="commit")
        elif do == "viewport":
            page.set_viewport_size({"width": int(step.get("width") or 375), "height": int(step.get("height") or 812)})
        elif do == "wait":
            page.wait_for_timeout(min(10.0, float(step.get("seconds") or 1)) * 1000)
        elif do == "form":
            self._form(page, fill(step.get("fields") or {}, self.names), str(step.get("submit") or ""))
        elif do == "press" and not step.get("target"):
            page.keyboard.press(str(step["key"]))
        elif do == "upload":
            upload(page, self.locate(page, step.get("target") or {}), fill(step.get("files") or [], self.names))
        elif do == "drag":
            drag(page, self.locate(page, step.get("target") or {}), self.locate(page, step.get("to") or {}))
        elif do in VERBS:
            loc, value = self.locate(page, step.get("target") or {}), fill(step.get("value"), self.names)
            {"click": loc.click, "double_click": lambda: loc.dblclick(delay=20), "fill": lambda: loc.fill("" if value is None else str(value)),
             "select": lambda: loc.select_option(label=str(value)), "check": loc.check, "uncheck": loc.uncheck, "press": lambda: loc.press(str(step["key"]))}[do]()
        else:
            raise ProbeError(f"不认识的操作：{do}，可用：{'、'.join(VERBS)}")

    def _form(self, page: Any, fields: dict[str, Any], submit: str) -> None:
        for name, value in fields.items():
            box = self.locate(page, {"label": name})
            if not box.count():
                box = self.locate(page, {"placeholder": name})
            kind = box.evaluate("e => e.tagName === 'SELECT' ? 'select' : e.type || ''")
            if kind == "select":
                box.select_option(label=str(value))
            elif kind in {"checkbox", "radio"}:
                box.set_checked(bool(value))
            else:
                box.fill("" if value is None else str(value))
        if submit:
            self.locate(page, {"role": "button", "name": submit}).click()

    def run(self, step: dict[str, Any]) -> dict[str, Any]:
        sid, at = str(step.get("id") or f"s{len(self.results) + 1}"), datetime.now(UTC).astimezone(timezone(timedelta(hours=8))).isoformat(timespec="seconds")
        if step.get("do") == "api":
            out = {**self.api.run({**step, "as": step.get("as") or self.who or "anonymous"}), "api": True, "at": at}
            self.results[sid] = out
            return out
        self.who = str(step.get("as") or self.who or "anonymous")
        w, stopped = self.window(self.who), ""
        w.reset()
        w.dialog_mode = "dismiss" if step.get("dialog") == "dismiss" else "accept"
        try:
            self._act(w, step)
            w.settle()
            self._stay(w)
        except (Error, KeyError, ValueError) as exc:
            stopped = self.target.hide(f"{type(exc).__name__}: {str(exc).splitlines()[0]}")[:200]
        now = snapshot(w.page)
        out = {"at": at, "as": self.who, "stopped": stopped, "overflow": self.look(w, {"path": "overflow"}) if not stopped else 0, "url": self.target.hide(w.page.url), "sent": w.sent, "dialogs": w.dialogs, "errors": w.errors, "opened": w.opened, "downloads": w.downloads,
               "changes": self.target.hide(changes(w.snapshot, now)), "snapshot": self.target.hide(now), "window": w}
        w.snapshot = now
        self.results[sid] = out
        for name, src in (step.get("save") or {}).items():
            got = self.look(w, {"path": src} if isinstance(src, str) else src)
            if isinstance(src, dict) and src.get("match"):
                m = re.search(str(src["match"]), str(got))
                got = plain((m[1] if m.groups() else m[0]).strip()) if m else None
            if got is not None:
                self.names[str(name)] = got
        return out

    def _stay(self, w: Window) -> None:
        """点到了站外链接：记下来并退回，不在别人的网站上操作。"""
        here, home = urlsplit(w.page.url), urlsplit(w.target.home(w.role))
        if here.scheme in {"http", "https"} and here.netloc != home.netloc:
            w.dialogs.append(f"跳到了站外 {here.netloc}，已经退回")
            w.page.go_back(wait_until="commit")

    def look(self, w: Window, c: dict[str, Any]) -> Any:
        """看一眼页面上的东西。返回能直接比较的值。"""
        path, page = str(c.get("path") or "text"), w.page
        whole = {"url": lambda: self.target.hide(page.url), "dialog": lambda: "\n".join(w.dialogs), "errors": lambda: list(w.errors),
                 "opened": lambda: "\n".join(w.opened), "download": lambda: "\n".join(w.downloads),
                 "bad": lambda: [f"{s['method']} {s['path']} {s['status']}" for s in w.sent if s["status"] >= 500],
                 "writes": lambda: [s["status"] for s in w.sent if s["method"] in WRITES],
                 "overflow": lambda: page.evaluate("Math.max(0, document.documentElement.scrollWidth - window.innerWidth)")}
        if path in whole:
            return whole[path]()
        if path in {"count", "texts", "numbers", "sum"}:
            loc = self.locate(page, c.get("target") or {}, many=True).locator("visible=true")
            texts = [t.strip() for t in loc.all_inner_texts()]
            nums = [n for n in map(number, texts) if n is not None]
            return {"count": len(texts), "texts": texts, "numbers": nums, "sum": round(sum(nums), 4)}[path]
        loc = self.locate(page, c["target"]) if c.get("target") else page.locator("body")
        if path in {"visible", "enabled", "checked", "clickable"}:
            if not loc.count():
                return False
            if path == "checked":  # 下拉框里的选项看的是选中没有
                return loc.evaluate("e => e.tagName === 'OPTION' ? e.selected : e.checked ?? e.getAttribute('aria-checked') === 'true'")
            return clickable(loc) if path == "clickable" else getattr(loc, f"is_{path}")()
        if path in MEASURES:
            return measure(loc, path)
        if path == "value":
            return loc.input_value()
        if path in {"text", "number"}:
            text = loc.inner_text().strip()
            return text if path == "text" else number(text)
        raise ProbeError(f"不认识的 path：{path}")

    def check(self, c: dict[str, Any]) -> tuple[bool, str]:
        res = self.results[str(c.get("step"))]
        if res.get("api"):
            return self.api.check(c)
        try:
            got = self.look(res["window"], c)
        except Error as exc:
            raise ProbeError(f"检查里的元素没找到：{str(exc).splitlines()[0][:160]}") from exc
        op, want = str(c.get("op") or "eq"), fill(c.get("value"), self.names)
        if op in {"contains", "not_contains"} and isinstance(got, str):  # 页面上分成两行的字，也算连在一起
            got, want = " ".join(got.split()), " ".join(str(want).split())
        return compare(got, op, want, c.get("of")), _short(got)


def plain(text: str) -> Any:
    """从页面上取出来的“25”存成数字，才能和页面上的数比、做加减；编号“007”这类保持原样。"""
    v = number(text)
    return v if v is not None and str(v) == text.replace(",", "") else text


def number(text: str) -> float | int | None:
    m = NUMBER.search(text)
    if not m:
        return None
    v = float(m[0].replace(",", ""))
    return int(v) if v.is_integer() else v


def replay_web(target: WebTarget, steps: list[dict[str, Any]], checks: list[dict[str, Any]], *, shot: bool = False) -> dict[str, Any]:
    """开新窗口、用新数据从头操作一遍。failed 是没达到预期的检查；error 表示中途做不下去；shot 是第一个不对的地方的截图。"""
    trace, failed, image = [], [], None
    ids = {str(s.get("id")) for s in steps}
    lost = [str(c.get("step")) for c in checks if str(c.get("step")) not in ids]
    if lost:
        return {"error": f"检查里的步骤 {'、'.join(lost)} 不存在", "failed": [], "trace": [], "shot": None}
    with browser():
        p = WebProber(target)
        try:
            for s in steps:
                out = p.run(s)
                trace.append(trace_item(s, out, p.names))
                if out.get("stopped"):
                    raise ProbeError(f"第 {s.get('id')} 步做不下去：{out['stopped']}")
                for c in [c for c in checks if str(c.get("step")) == str(s.get("id"))]:
                    ok, got = p.check(c)
                    if not ok:
                        failed.append({"step": c.get("step"), "path": c.get("path") or "text", "op": c.get("op") or "eq", "expected": fill(c.get("value"), p.names),
                                       "actual": p.target.hide(got), "why": c.get("why") or "", "where": describe({"do": "click", "target": c["target"]}, p.names) if c.get("target") else ""})
                        if shot and image is None and not out.get("api"):
                            image = out["window"].page.screenshot(type="jpeg", quality=55)
        except ProbeError as exc:
            return {"error": str(exc), "failed": failed, "trace": trace, "shot": image}
        finally:
            p.close()
    return {"error": "", "failed": failed, "trace": trace, "shot": image}
