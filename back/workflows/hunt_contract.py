"""核对接口说明里的每个参数和字段有没有真的生效。

功能文档通常不写分页、排序、筛选这些，只按功能文档找会整类漏掉（独立对比测试里漏得最多的就是它们）。
分两部分：一个专门的探索方向，按接口清单逐个过；平台再拿探索时真实用过的列表请求，自己核对每页条数和总数，不花 token。
"""

from __future__ import annotations

from collections.abc import Iterator
import re
from typing import Any

from back.execution.probe import needed_steps

ENDPOINT = re.compile(r"^(?:\[OpenAPI 接口契约\] )?(GET|POST|PUT|PATCH|DELETE) (/\S+)", re.M)
SKIP = re.compile(r"login|logout|password", re.I)
SIZE = re.compile(r"\b(pageSize|page_size|perPage|per_page|pagesize|limit|size)\b")
TOTAL = {"total", "totalSize", "totalCount", "total_count", "total_size", "count"}
GROUP, MAX_GROUPS = 40, 3

HOW = """这些规则大多不在功能文档里，写在【接口】的参数和字段说明里。按下面的清单逐个接口、逐个参数过。
判断有没有生效的办法：其他都不变，只改这一个参数，结果应该跟着变；没变就是没生效。
- 分页：先造够 3 条以上，每页 1 条时只该返回 1 条；用返回的下一页标记或链接接着翻，不重复不遗漏，筛选条件还在；总数和实际条数一致。
- 排序：每个能排序的字段都试，正序和倒序的结果要相反。筛选：每个条件单独试，再两个一起试，结果里不能有不符合的。
- 新建和修改：把所有能填的字段一次都填上和默认值不同的值，读回来逐个对；标明只读的字段传了也不该变；改了内容，更新时间要变。
- 选填的参数和字段：每个都要单独试一次不填，其他照常。结果要和说明里写的默认值一样；没写默认值的，新建出来也要马上能查到、能用；筛选条件一个都不带时应该返回全部，不该是空的。
- 开关类参数（只校验不保存、自己指定编号、请求编号防重复、包含已停用、只返回部分字段等）：每个都用一次，再查数据核对它真的照做了。
- 路径里的参数按说明写的格式填。得到 404 或 400 先怀疑自己填错了格式，别急着报。
你负责的接口：
"""


def blocks(spec: str) -> Iterator[tuple[str, str, str]]:
    """（方法, 路径, 这个接口的整段说明）。"""
    found = list(ENDPOINT.finditer(spec))
    for m, after in zip(found, [*found[1:], None]):
        yield m[1], m[2], spec[m.start(): after.start() if after else len(spec)]


def lenses(spec: str) -> list[tuple[str, str, str]]:
    todo = [f"{method} {path}" for method, path, text in blocks(spec) if not SKIP.search(path) and ("query" in text or "请求体" in text)]
    size = max(GROUP, -(-len(todo) // MAX_GROUPS))
    groups = [todo[i: i + size] for i in range(0, len(todo), size)]
    return [(f"contract{i or ''}", "参数和字段有没有生效", HOW + "\n".join(g)) for i, g in enumerate(groups)]


def _size_param(spec: str, path: str) -> str:
    """这个地址对应的接口里，控制每页条数的参数叫什么。"""
    want = path.split("?")[0].strip("/").split("/")
    for method, template, text in blocks(spec):
        have = template.strip("/").split("/")
        if method == "GET" and len(have) == len(want) and all(h == w or h.startswith("{") or w.startswith("{{") for h, w in zip(have, want)):
            if m := SIZE.search(text):
                return m[1]
    return ""


def page_checks(spec: str, history: list[dict[str, Any]], index: int, body: Any) -> dict[str, Any] | None:
    """探索时读到过两条以上的列表：每页改成 1 条再读一次，核对条数和总数。返回可以直接重放的报告。"""
    step = history[index]
    if str(step.get("method") or "GET").upper() != "GET" or not isinstance(body, dict):
        return None
    # 只认一条条的记录：有的系统还会另外给一个全部编号的列表，那个本来就不分页
    rows = next((k for k, v in body.items() if isinstance(v, list) and len(v) > 1 and isinstance(v[0], dict)), "")
    name = _size_param(spec, str(step.get("path") or "")) if rows else ""
    if not name:
        return None
    # 往这个列表里加数据的步骤没有产生变量，也要带上，不然重放时列表是空的
    adds = [s for s in history[:index] if s.get("path") == step.get("path") and str(s.get("method")).upper() == "POST"]
    chain = [s for s in needed_steps(history, index)[:-1] if s not in adds] + adds
    checks = [{"step": "page", "path": f"len($.{rows})", "op": "le", "value": 1, "why": f"{name}=1 时最多返回 1 条"}]
    if total := next((k for k in body if k in TOTAL), ""):
        checks.append({"step": "page", "path": f"$.{total}", "op": "ge", "value": 1, "why": "列表里有数据，总数不该是 0"})
    query = {**{k: v for k, v in (step.get("query") or {}).items() if "token" not in k.lower() and k != "page"}, name: 1}
    return {"title": f"{re.sub(r'{{[^}]+}}', '{…}', str(step['path']))} 的每页条数或总数不对", "severity": "major", "rule": "通用：接口说明里写了的分页参数要生效，总数要和实际数据对得上",
            "steps": [*chain, {**step, "id": "page", "query": query, "save": {}}], "checks": checks}


def server_error(step: dict[str, Any]) -> dict[str, Any]:
    """服务端报了 5xx：不管文档怎么写都不该这样。"""
    where = f"{str(step.get('method') or 'GET').upper()} {step.get('path')}"
    return {"title": f"{where} 会让服务端报 5xx", "rule": "通用：不管输入什么，服务端都不该报 5xx",
            "check": {"step": step.get("id"), "path": "status", "op": "lt", "value": 500, "why": "应该给出明确的错误，而不是服务端报错"}}
