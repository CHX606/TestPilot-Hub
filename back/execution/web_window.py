"""被测网页的一个浏览器窗口：登录、等页面安静下来、记下这一步里的请求、弹窗和报错。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
import re
import threading
import time
from typing import Any
from urllib.parse import urljoin, urlsplit

from playwright.sync_api import Error, sync_playwright

from back.execution.login import Login
from back.execution.probe import ProbeError

ACTION_MS = 4000  # 点不到、填不了等多久
SETTLE_S = 5.0  # 一步做完后最多等页面多久
MAX_HEIGHT = 6000  # 拖动时窗口最高拉到多少
FILE_CHARS = 2000  # 下载的文件最多看开头多少字
LOGIN_WORDS = re.compile(r"^\s*(登录|登入|登陆|去登录|sign in|log in|login)\s*$", re.I)
_local = threading.local()


class WebTarget:
    """被测网页：地址和各角色的登录办法。"""

    def __init__(self, web_url: str, base_url: str, tokens: dict[str, str], logins: dict[str, tuple[str, str]], login: Login | None = None) -> None:
        self.web_url, self.base_url, self.tokens, self.logins = web_url, base_url, tokens, logins
        self.login = login or Login(base_url)  # 步骤里直接调接口造数据时用

    @property
    def by_token(self) -> bool:
        """网页地址里写了 {token}：带着令牌打开就是登录状态，没有登录页。"""
        return "{token}" in self.web_url

    def roles(self) -> list[str]:
        return [r for r in self.tokens if (self.tokens[r] if self.by_token else self.logins.get(r, ("", ""))[0])]

    def home(self, role: str) -> str:
        return self.web_url.replace("{token}", self.tokens.get(role, "") if role != "anonymous" else "")

    def address(self, role: str, path: str) -> str:
        home = urlsplit(self.home(role))
        url = urlsplit(urljoin(home.geturl(), path))
        if self.by_token and not url.query:  # 网址里带令牌才算登录：换页面时要接着带，否则变成别的身份
            url = url._replace(query=home.query)
        return url.geturl()

    def hide(self, text: str) -> str:
        for secret in [*self.tokens.values(), *(p for _, p in self.logins.values())]:
            if len(secret) >= 6:
                text = text.replace(secret, "***")
        return text


@contextmanager
def browser() -> Iterator[Any]:
    """同一个线程里共用一个浏览器：每次重放只新开窗口，不用重新启动。"""
    if getattr(_local, "browser", None):
        yield _local.browser
        return
    with sync_playwright() as p:
        for channel in (None, "msedge", "chrome"):
            try:
                _local.browser = p.chromium.launch(headless=True, channel=channel)
                break
            except Error as exc:
                reason = str(exc).splitlines()[0]
        else:
            raise RuntimeError(f"打不开浏览器：{reason}。运行 playwright install chromium 安装")
        _local.logged_in = {}
        try:
            yield _local.browser
        finally:
            _local.browser.close()
            _local.browser = None


class Window:
    """一个角色的浏览器窗口，记下这一步里发生的请求、弹窗和报错。"""

    def __init__(self, target: WebTarget, role: str) -> None:
        self.target, self.role = target, role
        self.pending: set[Any] = set()
        self.last_net = 0.0
        self.dialog_mode = "accept"
        self.reset()
        self.context = _local.browser.new_context(locale="zh-CN", timezone_id="Asia/Shanghai", viewport={"width": 1280, "height": 800},
                                                  storage_state=_local.logged_in.get((target.web_url, role)))
        self.page = self.context.new_page()
        self.page.set_default_timeout(ACTION_MS)
        self.page.on("request", self._request)
        self.page.on("requestfinished", self._finished)
        self.page.on("requestfailed", lambda r: self._done(r))
        self.page.on("dialog", self._dialog)
        self.page.on("popup", lambda p: self._popups.append(p))
        self.page.on("download", lambda d: self._saves.append(d))
        self.page.on("pageerror", lambda e: self.errors.append(str(e).splitlines()[0][:300]))
        self.snapshot = ""
        self.pictures: list[bytes] = []  # 这一轮拍下来、还没给 AI 看的画面
        self.hinted: set[str] = set()  # 已经提醒过的画面线索

    def reset(self) -> None:
        self.sent: list[dict[str, Any]] = []
        self.dialogs: list[str] = []
        self.errors: list[str] = []
        self.opened: list[str] = []  # 新标签页的网址
        self.downloads: list[str] = []  # 下载的文件：名字和开头的内容
        self._popups: list[Any] = []
        self._saves: list[Any] = []

    def _request(self, r: Any) -> None:
        if r.resource_type in {"fetch", "xhr", "document", "image"}:  # 图片也要等，不然会把没加载完当成坏了
            self.pending.add(r)
            self.last_net = time.monotonic()

    def _done(self, r: Any) -> None:
        self.pending.discard(r)
        self.last_net = time.monotonic()

    def _finished(self, r: Any) -> None:
        if r in self.pending:
            resp = r.response()
            path = urlsplit(r.url)
            self.sent.append({"method": r.method, "path": self.target.hide(path.path + (f"?{path.query}" if path.query else "")), "status": resp.status if resp else 0, "resp": resp})
        self._done(r)

    def _dialog(self, d: Any) -> None:
        self.dialogs.append(d.message)
        d.accept() if self.dialog_mode == "accept" else d.dismiss()

    def settle(self) -> None:
        """等到没有正在进行的请求、并且安静了一小会儿。"""
        self.page.wait_for_timeout(120)
        end = time.monotonic() + SETTLE_S
        while time.monotonic() < end and (self.pending or time.monotonic() - self.last_net < 0.25):
            self.page.wait_for_timeout(60)
        for s in self.sent:  # 被拒绝的请求带上服务器说的原因：页面有没有把它告诉用户，一对照就知道
            resp = s.pop("resp", None)
            if resp and s["status"] >= 400:
                try:
                    s["said"] = " ".join(resp.text().split())[:160]
                except Error:  # 页面已经跳走，内容读不到了
                    s["said"] = ""

        self._collect()

    def _collect(self) -> None:
        """新标签页记下网址就关掉，下载的文件读开头：步骤始终在同一个页面上继续。"""
        for p in self._popups:
            try:
                p.wait_for_load_state("domcontentloaded")
            except Error:  # 打不开的网址也要记下来
                pass
            self.opened.append(self.target.hide(p.url))
            p.close()
        for d in self._saves:
            try:
                text = Path(d.path()).read_bytes()[:FILE_CHARS * 4].decode("utf-8-sig", "replace")[:FILE_CHARS]
            except Error as exc:
                text = f"下载失败：{str(exc).splitlines()[0]}"
            self.downloads.append(f"{d.suggested_filename}\n{text}")
        self._popups, self._saves = [], []

    def login(self) -> None:
        self.page.goto(self.target.home(self.role), wait_until="domcontentloaded", timeout=20_000)
        self.settle()
        box = self.page.locator("input[type=password]:visible")
        if self.role == "anonymous" or self.target.by_token or (not box.count() and (self.target.web_url, self.role) in _local.logged_in):
            return
        user, password = self.target.logins[self.role]
        if not box.count():
            link = self.page.get_by_role("link", name=LOGIN_WORDS).or_(self.page.get_by_role("button", name=LOGIN_WORDS)).first
            if link.count():
                link.click()
                self.settle()
        account = self.page.locator("input:visible:not([type=password]):not([type=checkbox]):not([type=radio]):not([type=submit]):not([type=button])").first
        if not account.count():
            seen = " ".join(self.page.locator("body").inner_text().split())[:80]
            raise ProbeError(f"没有找到登录页的账号输入框，检查网页地址是不是平时登录用的那个。页面上显示的是：{seen or '一片空白'}")
        account.fill(user)
        if not box.count():  # 先填账号、下一页再填密码的登录
            account.press("Enter")
        box.first.fill(password)
        box.first.press("Enter")
        self.settle()
        for _ in range(20):
            if not box.count():
                _local.logged_in[(self.target.web_url, self.role)] = self.context.storage_state()
                return
            self.page.wait_for_timeout(150)
        hint = " ".join(self.page.locator("[role=alert]:visible, .error:visible").all_inner_texts())[:120]
        raise ProbeError(f"{self.role} 登录网页没有成功{'：' + hint if hint else '，检查网页账号和密码'}")


def clickable(loc: Any) -> bool:
    """真的点得到：看得见、没被别的东西盖住、没被禁用。"""
    try:
        loc.click(trial=True, timeout=1500)
        return True
    except Error:
        return False


def drag(page: Any, source: Any, dest: Any) -> None:
    """两头不能同时看到时，拖到一半页面会滚动，容易拖错对象：先把窗口临时拉高，拖完再还原。"""
    size = page.viewport_size
    source.scroll_into_view_if_needed()
    boxes = [source.bounding_box(), dest.bounding_box()]
    if any(b and (b["y"] < 0 or b["y"] + b["height"] > size["height"]) for b in boxes):
        page.set_viewport_size({"width": size["width"], "height": min(MAX_HEIGHT, max(size["height"], page.evaluate("document.documentElement.scrollHeight")))})
    try:
        source.drag_to(dest)
    finally:
        page.set_viewport_size(size)


def snapshot(page: Any) -> str:
    try:
        return page.locator("body").aria_snapshot(timeout=3000)
    except Error:  # 页面正在跳转
        return ""
