"""被测系统怎么认登录：令牌放在哪个请求头里、前面写什么。

各家写法不一样：Authorization: Bearer xxx、Authorization: Token xxx、X-API-Key: xxx、Cookie: sessionid=xxx。
写错了，系统会把每个请求都当成没登录：测试看着跑完了，其实什么都没测到，模型的钱也白花了。
所以开跑前先拿几个需要登录的查询接口试一遍，认出写法，也顺便知道哪个角色登录不上。

写法（style）是一整行请求头，令牌的位置写 {token}。
"""

from __future__ import annotations

from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, field
import re
from typing import Any

import httpx

from back.core.http_client import shared_ssl_context

BEARER = "Authorization: Bearer {token}"
COMMON = (BEARER, "Authorization: Token {token}", "Authorization: {token}", "X-API-Key: {token}", "X-Auth-Token: {token}", "X-Access-Token: {token}", "token: {token}")
MAX_WRITTEN, MAX_GATES, MAX_LOOK = 5, 2, 25  # 资料里写着的最多试几种；用几个需要登录的接口来试；最多翻几个接口去找它们
# 资料里写着的请求头：Authorization: Token <令牌>、X-Shop-Key: {key}、Cookie: sessionid=$SID
WRITTEN = re.compile(r"\b(Authorization|Cookie|[A-Za-z][\w-]*(?:key|token|auth|session|ticket)): ?((?:[A-Za-z][\w-]*[ =])?)[<{\[$%][^\s>}\]]", re.I)
NOT_LOGIN = re.compile(r"csrf|xsrf|idempotency", re.I)
GET = re.compile(r"^(?:\[OpenAPI 接口契约\] )?GET (/[^\s{}]*)(?=\s|$)", re.M)
UNSAFE = re.compile(r"log-?out|sign-?out|log-?in|sign-?in|revoke|refresh|token", re.I)  # 有的系统 GET 一下退出登录，令牌就作废了

Reply = tuple[int, Any]  # 状态码、返回内容


def split(written: str) -> tuple[str, str]:
    """用户填的可能是令牌，也可能是整行请求头。返回（写法, 令牌）；只填了令牌时写法是空的。"""
    name, colon, rest = written.strip().partition(": ")
    if not colon or not re.fullmatch(r"[A-Za-z][\w-]*", name):
        name, rest = "", written.strip()
    if name and name.lower() != "authorization":
        return f"{name}: {{token}}", rest.strip()
    scheme, space, token = rest.strip().partition(" ")
    if space:
        return f"Authorization: {scheme} {{token}}", token.strip()
    return ("Authorization: {token}" if name else ""), rest.strip()


def header_of(token: str, style: str) -> tuple[str, str]:
    name, _, value = style.partition(": ")
    return name, value.replace("{token}", token)


def styles_in(text: str) -> list[str]:
    found = [f"{m[1]}: {m[2]}{{token}}" for m in WRITTEN.finditer(text) if not NOT_LOGIN.search(m[1])]
    return list(dict.fromkeys(found))[:MAX_WRITTEN]


def not_logged_in(reply: Reply) -> bool:
    """系统说“你没登录”。有的系统状态码永远是 200，把 401 写在返回内容的 code 里。"""
    status, body = reply
    return status == 401 or (status == 200 and isinstance(body, dict) and str(body.get("code")) == "401")


def _refused(reply: Reply) -> bool:
    status, body = reply
    return not_logged_in(reply) or status == 403 or (status == 200 and isinstance(body, dict) and str(body.get("code")) == "403")


def _score(reply: Reply, anonymous: Reply) -> int:
    """2 是登录上了；1 是没放行，但说法和没登录时不同，多半是登录了没权限；0 是没登录上。"""
    if not reply[0] or reply[0] >= 500 or not_logged_in(reply):
        return 0
    return int(reply != anonymous) if _refused(reply) else 2


def _get(client: httpx.Client, path: str, headers: dict[str, str]) -> Reply:
    try:
        r = client.get(path, headers=headers)
    except (httpx.HTTPError, UnicodeError):  # UnicodeError：令牌里混进了中文，发不出去
        return 0, None
    try:
        return r.status_code, r.json()
    except ValueError:
        return r.status_code, r.text[:2000]


@dataclass(frozen=True)
class Login:
    base_url: str
    style: str = BEARER
    gates: dict[str, Reply] = field(default_factory=dict)  # 需要登录的接口，和不登录时的回应。空的就是没法判断登没登上
    lost: tuple[str, ...] = ()  # 登录不上的角色

    def _best(self, client: httpx.Client, token: str) -> int:
        name, value = header_of(token, self.style)
        return max(_score(_get(client, path, {name: value}), anonymous) for path, anonymous in self.gates.items())

    def works(self, token: str) -> bool:
        """这个令牌现在还登录得上吗。没法判断时当作可以，不拦着。"""
        if not self.gates:
            return True
        with _client(self.base_url) as client:
            return self._best(client, token) > 0

    def trouble(self) -> str:
        if not self.lost:
            return ""
        return f"{'、'.join(self.lost)} 登录不上被测系统：令牌可能过期或者填错了。如果这个系统的写法比较特别，就把整行请求头填进去，比如 X-API-Key: 你的令牌"


def _client(base_url: str) -> httpx.Client:
    return httpx.Client(base_url=base_url, timeout=5.0, trust_env=False, verify=shared_ssl_context())


def _find_gates(client: httpx.Client, text: str) -> dict[str, Reply]:
    gates: dict[str, Reply] = {}
    paths = [p for p in dict.fromkeys(GET.findall(text)) if not UNSAFE.search(p)]
    for path in paths[:MAX_LOOK]:
        reply = _get(client, path, {})
        if not reply[0]:  # 没有回应：系统没开，别一个个等超时
            return {}
        if _refused(reply):
            gates[path] = reply
        if len(gates) == MAX_GATES:
            break
    return gates


def find_login(base_url: str, tokens: dict[str, str], text: str, known: str = "") -> Login:
    """认出写法。text 是文档和接口说明；known 是上次认出来的或者用户自己写的，先试它。"""
    fallback = known or BEARER
    with _client(base_url) as client, ThreadPoolExecutor(8) as pool:
        gates = _find_gates(client, text)
        if not gates or not tokens:
            return Login(base_url, fallback)
        best, scores = Login(base_url, fallback, gates), dict.fromkeys(tokens, 0)
        for style in list(dict.fromkeys([fallback, *styles_in(text), *COMMON])):
            tried = Login(base_url, style, gates)
            now = dict(zip(tokens, pool.map(lambda t: tried._best(client, t), tokens.values())))
            if sorted(now.values(), reverse=True) > sorted(scores.values(), reverse=True):
                best, scores = tried, now
            if min(now.values()) == 2:
                break
    return Login(base_url, best.style, gates, tuple(r for r, s in scores.items() if not s))
