"""可重放的接口探测：把“依次发哪些请求、正确时应该怎样”写成数据，执行、检查、重放都由平台来做。

探索找 bug（workflows/bug_hunt.py）里，模型只给出步骤和检查，不写代码：
- 每个发现天生能重放：换一批新数据再跑一遍，还失败才算复现；
- 同一份步骤直接就是回归用例（conftest 里的 tp_replay），修好以后变绿。

只依赖标准库和 httpx：执行回归时会原样复制进隔离目录。

步骤：{"id": "s1", "as": "角色名或 anonymous", "method": "POST", "path": "/api/x/{{room}}", "query": {}, "headers": {}, "json": {},
       "save": {"room": "$.room_id", "paid": "sum($.items[*].amount)"}, "parallel": 5}
上传文件加 "files": [{"field": "document", "name": "a.pdf", "text": "", "kb": 1}]，json 里的字段跟着按表单发；
查后台任务的结果加 "until": {"path": "$.status", "op": "eq", "value": "done"}，满足了才往下走。
占位符：{{变量}}、{{before - 5000}}（加减乘除）、{{run}}（本次运行的唯一前缀）、
       {{t:+5d@10:00@+08:00}}（5 天后当地 10:00）、{{t:+3h}}（3 小时后）、{{date:+5d}}
检查：{"step": "s2", "path": "status" 或 "$.a.b" 或 "text" 或 "statuses", "op": "eq", "value": 409}
"""

from __future__ import annotations

import ast
from concurrent.futures import ThreadPoolExecutor
from datetime import UTC, datetime, timedelta, timezone
from functools import lru_cache
import json
import operator
import re
import secrets
import ssl
import time
from typing import Any

import httpx

from back.execution.login import BEARER, header_of
from back.execution.made_files import as_form

MAX_PARALLEL = 20
MAX_WAIT = 30  # 等后台任务最多几秒
_TOKEN = re.compile(r"\{\{\s*(.+?)\s*\}\}")
_DELTA = re.compile(r"^([+-]\d+)([dhms])$")
_AGG = re.compile(r"^(sum|len|min|max|unique)\((.+)\)$")
_MISSING = object()


class ProbeError(Exception):
    """步骤本身写错了（占位符没有值、路径不对），不是被测系统的问题。"""


# ===== 占位符 =====

_OPS = {ast.Add: operator.add, ast.Sub: operator.sub, ast.Mult: operator.mul, ast.Div: operator.truediv, ast.FloorDiv: operator.floordiv}


def _calc(expr: str, names: dict[str, Any]) -> Any:
    def ev(n: ast.AST) -> Any:
        if isinstance(n, ast.Expression):
            return ev(n.body)
        if isinstance(n, ast.Constant) and isinstance(n.value, (int, float, str)):
            return n.value
        if isinstance(n, ast.Name):
            if n.id not in names:
                raise ProbeError(f"变量 {n.id} 还没有值")
            return names[n.id]
        if isinstance(n, ast.BinOp) and type(n.op) in _OPS:
            out = _OPS[type(n.op)](ev(n.left), ev(n.right))
            return int(out) if isinstance(out, float) and out.is_integer() else out
        if isinstance(n, ast.UnaryOp) and isinstance(n.op, ast.USub):
            return -ev(n.operand)
        raise ProbeError(f"占位符里只能用变量和加减乘除：{expr}")

    try:
        return ev(ast.parse(expr, mode="eval"))
    except (SyntaxError, TypeError, ZeroDivisionError) as exc:
        raise ProbeError(f"占位符算不出来：{expr}（{exc}）") from exc


def _when(spec: str, *, date_only: bool) -> str:
    parts = [p.strip() for p in spec.split("@")]
    m = _DELTA.match(parts[0])
    if not m:
        raise ProbeError(f"时间写法不对：{spec}，例如 +5d@10:00@+08:00")
    unit = {"d": "days", "h": "hours", "m": "minutes", "s": "seconds"}[m[2]]
    offset = parts[2] if len(parts) > 2 else ("+08:00" if len(parts) > 1 or date_only else "+00:00")
    tz: Any = UTC if offset == "Z" else timezone(timedelta(hours=int(offset[:3]), minutes=int(offset[0] + offset[4:6]))) if len(offset) == 6 else None
    if tz is None:
        raise ProbeError(f"时区写法不对：{offset}")
    t = datetime.now(UTC).astimezone(tz) + timedelta(**{unit: int(m[1])})
    if date_only:
        return t.strftime("%Y-%m-%d")
    if len(parts) > 1:
        hh, mm, *rest = (int(x) for x in parts[1].split(":"))
        t = t.replace(hour=hh, minute=mm, second=rest[0] if rest else 0, microsecond=0)
    text = t.isoformat(timespec="seconds" if t.microsecond == 0 or len(parts) > 1 else "milliseconds")
    return text.replace("+00:00", "Z") if offset == "Z" else text


def fill(value: Any, names: dict[str, Any]) -> Any:
    if isinstance(value, dict):
        return {fill(k, names) if isinstance(k, str) else k: fill(v, names) for k, v in value.items()}
    if isinstance(value, list):
        return [fill(v, names) for v in value]
    if not isinstance(value, str):
        return value

    def one(expr: str) -> Any:
        if expr.startswith("t:"):
            return _when(expr[2:], date_only=False)
        if expr.startswith("date:"):
            return _when(expr[5:], date_only=True)
        return _calc(expr, names)

    whole = _TOKEN.fullmatch(value.strip())
    if whole:  # 整个值就是一个占位符：保留数字、布尔等类型
        return one(whole[1])
    return _TOKEN.sub(lambda m: str(one(m[1])), value)


def sent(t: dict[str, Any]) -> str:
    """这一步发了什么：网址参数、内容、并发数都要写全。只写其中一样，看的人会以为别的没填。"""
    parts = [f"{label}{json.dumps(t[k], ensure_ascii=False)}" for k, label in (("query", "网址参数 "), ("json", "内容 "), ("files", "文件 ")) if t.get(k)]
    return "，".join([*parts, *([f"同时发 {t['parallel']} 份"] if (t.get("parallel") or 1) > 1 else [])])


def used_names(value: Any) -> set[str]:
    out: set[str] = set()
    for expr in _TOKEN.findall(json.dumps(value, ensure_ascii=False)):
        if not expr.startswith(("t:", "date:")):
            out |= set(re.findall(r"[A-Za-z_]\w*", expr))
    return out - {"run"}


# ===== 取值 =====


def dig(data: Any, path: str) -> Any:
    """$.a.b[0].c、$.items[*].id；取不到返回 _MISSING。"""
    path = path.strip()
    agg = _AGG.match(path)
    if agg:
        got = dig(data, agg[2])
        if got is _MISSING:
            return _MISSING
        items = got if isinstance(got, list) else [got]
        try:
            return {"sum": sum, "len": len, "min": min, "max": max, "unique": lambda x: len({json.dumps(i, sort_keys=True, default=str) for i in x})}[agg[1]](items)
        except (TypeError, ValueError):
            return _MISSING
    if not path.startswith("$"):
        raise ProbeError(f"取值路径要以 $ 开头：{path}")
    cur: Any = data
    spread = False
    for m in re.finditer(r"\.([^.\[\]]+)|\[(\*|-?\d+)\]", path[1:]):
        key, idx = m[1], m[2]

        def step(x: Any) -> Any:
            if key is not None:
                return x.get(key, _MISSING) if isinstance(x, dict) else _MISSING
            if not isinstance(x, list):
                return _MISSING
            try:
                return x[int(idx)]
            except IndexError:
                return _MISSING

        if idx == "*":
            if spread:
                cur = [y for x in cur if isinstance(x, list) for y in x]
            elif isinstance(cur, list):
                spread = True
            else:
                return _MISSING
        elif spread:
            cur = [v for v in (step(x) for x in cur) if v is not _MISSING]
        else:
            cur = step(cur)
            if cur is _MISSING:
                return _MISSING
    return cur


def _short(v: Any, limit: int = 300) -> str:
    if v is _MISSING:
        return "（没有这个字段）"
    text = v if isinstance(v, str) else json.dumps(v, ensure_ascii=False, default=str)
    return text if len(text) <= limit else text[:limit] + f"…（共 {len(text)} 字）"


# ===== 执行 =====


@lru_cache(maxsize=1)
def _ssl() -> ssl.SSLContext:
    """全进程共用一份证书：Windows 上每次新建要零点几秒，一次复测几十步就白等十几秒。"""
    return ssl.create_default_context()


class Prober:
    """对一个被测系统发请求。names 是跨步骤的变量。"""

    def __init__(self, base_url: str, tokens: dict[str, str], *, style: str = BEARER, timeout: float = 15.0, names: dict[str, Any] | None = None) -> None:
        self.base_url, self.tokens, self.style, self.timeout = base_url, tokens, style, timeout
        self.names: dict[str, Any] = {"run": f"tp{secrets.token_hex(3)}", **(names or {})}
        self.results: dict[str, dict[str, Any]] = {}

    def _send(self, client: httpx.Client, req: dict[str, Any]) -> dict[str, Any]:
        try:
            r = client.request(req["method"], req["path"], params=req["query"] or None, headers=req["headers"], **req["body"])
        except httpx.TimeoutException:
            return {"status": 0, "json": None, "text": f"超过 {self.timeout:.0f} 秒没有响应"}
        except httpx.HTTPError as exc:
            return {"status": 0, "json": None, "text": f"请求失败：{type(exc).__name__}"}
        try:
            body = r.json()
        except ValueError:
            body = None
        return {"status": r.status_code, "json": body, "text": r.text[:20_000]}

    def _body(self, req: dict[str, Any]) -> dict[str, Any]:
        """请求内容：平时是 JSON，带文件时是表单。"""
        if not req["files"]:
            return {"json": req["json"]}
        for k in [k for k in req["headers"] if k.lower() == "content-type"]:  # 表单的分隔符由 httpx 生成，自己写的一定对不上
            del req["headers"][k]
        try:
            return as_form(req["files"], req["json"], self.names["run"])
        except ValueError as exc:
            raise ProbeError(str(exc)) from exc

    def _wait(self, client: httpx.Client, req: dict[str, Any], sid: str, until: dict[str, Any]) -> dict[str, Any]:
        """每秒查一次，直到满足 until：上传、导出这类交给后台做的，结果要过一会儿才有。"""
        if req["method"] != "GET" or not isinstance(until, dict):
            raise ProbeError('until 只能写在 GET 上，写法是 {"path": "$.status", "op": "eq", "value": "done"}')
        end = time.monotonic() + MAX_WAIT
        while True:
            out = self.results[sid] = self._send(client, req)
            if self.check({**until, "step": sid})[0] or out["status"] in {401, 403} or out["status"] >= 500:  # 没权限、服务端报错，再等也不会变
                return out
            if time.monotonic() >= end:
                return {**out, "late": True}
            time.sleep(1)

    def run(self, step: dict[str, Any]) -> dict[str, Any]:
        path = str(step.get("path") or "")
        if not path.startswith("/"):
            raise ProbeError("path 要以 / 开头，只能访问被测系统")
        who = str(step.get("as") or "anonymous")
        if who != "anonymous" and who not in self.tokens:
            raise ProbeError(f"没有 {who} 这个角色，可用：{', '.join(self.tokens)}")
        headers = {str(k): str(v) for k, v in fill(step.get("headers") or {}, self.names).items()}
        name, value = header_of(self.tokens.get(who, ""), self.style)
        signed = who != "anonymous" and name.lower() not in {k.lower() for k in headers}
        if signed:
            headers[name] = value
        req = {"method": str(step.get("method") or "GET").upper(), "path": fill(path, self.names), "query": fill(step.get("query") or {}, self.names),
               "headers": headers, "json": fill(step.get("json"), self.names), "files": fill(step.get("files") or [], self.names)}
        req["body"], sid = self._body(req), str(step.get("id") or f"s{len(self.results) + 1}")
        n = max(1, min(int(step.get("parallel") or 1), MAX_PARALLEL))
        with httpx.Client(base_url=self.base_url, timeout=self.timeout, trust_env=False, verify=_ssl()) as client:
            if step.get("until"):
                out = self._wait(client, req, sid, step["until"])
            elif n == 1:
                out = self._send(client, req)
            else:
                with ThreadPoolExecutor(n) as pool:
                    many = list(pool.map(lambda _: self._send(client, req), range(n)))
                first_ok = next((m for m in many if 200 <= m["status"] < 300), many[0])
                out = {**first_ok, "statuses": [m["status"] for m in many], "bodies": [m["json"] for m in many]}
        out["request"] = {"at": datetime.now(timezone(timedelta(hours=8))).isoformat(timespec="seconds"), **{k: req[k] for k in ("method", "path", "query", "json", "files")}, "as": who, "parallel": n,
                          "headers": {k: v for k, v in headers.items() if k.lower() not in {"authorization", name.lower()}}, "login": self.style if signed else ""}
        self.results[sid] = out
        for name, src in (step.get("save") or {}).items():
            got = out["status"] if src == "status" else dig(out["json"], str(src))
            if got is not _MISSING:
                self.names[str(name)] = got
        return out

    def check(self, c: dict[str, Any]) -> tuple[bool, str]:
        """返回 (是否符合预期, 实际值)。"""
        res = self.results.get(str(c.get("step")))
        if res is None:
            raise ProbeError(f"检查里的步骤 {c.get('step')} 不存在")
        path, op = str(c.get("path") or "status"), str(c.get("op") or "eq")
        want = fill(c.get("value"), self.names)
        got = {"status": res["status"], "text": res["text"], "statuses": res.get("statuses", [res["status"]])}.get(path, _MISSING)
        if got is _MISSING and path not in {"status", "text", "statuses"}:
            got = dig(res.get("bodies", res["json"]) if path.startswith("$[*]") and "bodies" in res else res["json"], path)
        return compare(got, op, want, c.get("of")), _short(got)


def _num(v: Any) -> Any:
    return v if isinstance(v, (int, float)) and not isinstance(v, bool) else None


def compare(got: Any, op: str, want: Any, of: Any = None) -> bool:
    if op == "exists":
        return got is not _MISSING
    if op == "absent":
        return got is _MISSING or got is None
    if op == "count_eq":  # statuses 里等于 of 的有几个
        return isinstance(got, list) and got.count(of) == want
    if got is _MISSING:
        return op in {"ne", "not_in", "not_contains"}
    if op in {"eq", "ne"}:
        same = got == want or (_num(got) is not None and _num(want) is not None and abs(got - want) < 1e-9)
        return same if op == "eq" else not same
    if op in {"in", "not_in"}:
        return (got in (want or [])) == (op == "in")
    if op in {"contains", "not_contains"}:
        inside = want in got if isinstance(got, list) else str(want) in (got if isinstance(got, str) else json.dumps(got, ensure_ascii=False))
        return inside == (op == "contains")
    if op in {"lt", "le", "gt", "ge"}:
        try:
            return {"lt": operator.lt, "le": operator.le, "gt": operator.gt, "ge": operator.ge}[op](got, want)
        except TypeError:
            return False
    if op == "len_eq":
        return isinstance(got, (list, str, dict)) and len(got) == want
    if op == "unique":
        return isinstance(got, list) and len({json.dumps(i, sort_keys=True, default=str) for i in got}) == len(got)
    if op == "sorted":
        return isinstance(got, list) and got == sorted(got, reverse=want == "desc")
    if op == "all_eq":
        return isinstance(got, list) and all(x == want for x in got)
    raise ProbeError(f"不认识的比较方式：{op}")


def replay(base_url: str, tokens: dict[str, str], steps: list[dict[str, Any]], checks: list[dict[str, Any]], **kw: Any) -> dict[str, Any]:
    """用一批新数据从头跑一遍。failed 是没达到预期的检查；error 表示步骤本身跑不下去。"""
    p = Prober(base_url, tokens, **kw)
    trace, failed = [], []
    try:
        for s in steps:
            out = p.run(s)
            trace.append({"id": s.get("id"), **out["request"], "status": out.get("statuses", out["status"]), "response": _short(out["json"] if out["json"] is not None else out["text"], 700)})
        for c in checks:
            ok, got = p.check(c)
            if not ok:
                failed.append({"step": c.get("step"), "path": c.get("path") or "status", "op": c.get("op") or "eq", "expected": fill(c.get("value"), p.names), "actual": got, "why": c.get("why") or ""})
    except ProbeError as exc:
        return {"error": str(exc), "failed": failed, "trace": trace}
    return {"error": "", "failed": failed, "trace": trace}


def needed_steps(history: list[dict[str, Any]], index: int) -> list[dict[str, Any]]:
    """要重放第 index 步，前面哪些步骤必须带上：往回找产生它用到的变量的步骤。"""
    want, keep = used_names({k: v for k, v in history[index].items() if k != "save"}), [index]
    for i in range(index - 1, -1, -1):
        gives = set(history[i].get("save") or {})
        if gives & want:
            keep.append(i)
            want = (want - gives) | used_names({k: v for k, v in history[i].items() if k != "save"})
    return [history[i] for i in sorted(keep)]
