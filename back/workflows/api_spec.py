"""把 OpenAPI 压成给模型看的短文本。"""

from __future__ import annotations

from collections.abc import Iterator
from dataclasses import dataclass
import re
from typing import Any

from back.knowledge.ingestion.swagger2 import file_note, login_headers, to_openapi3

LIMITS = (("minimum", "≥"), ("maximum", "≤"), ("exclusiveMinimum", ">"), ("exclusiveMaximum", "<"), ("minLength", "长度≥"), ("maxLength", "长度≤"), ("pattern", "格式"), ("default", "默认"))


def clip(text: str, n: int) -> str:
    return text if len(text) <= n else text[:n] + "…"


@dataclass(frozen=True)
class Detail:
    """写多细。接口多时先省返回值，再省嵌套字段和说明；宁可每个接口都简略，也不能只看到前面一部分。"""

    depth: int = 3
    note: int = 40  # 字段说明最多几个字
    param_note: int = 160  # 参数说明常常写着该怎么填，要留长一点
    returns: bool = True


LEVELS = (Detail(), Detail(returns=False), Detail(depth=1, note=20, param_note=80, returns=False), Detail(depth=1, note=0, param_note=30, returns=False), Detail(depth=0, note=0, param_note=0, returns=False))


def _shape(s: Any, schemas: dict[str, Any], how: Detail, depth: int = 0) -> str:
    if not isinstance(s, dict):
        return "any"
    if "$ref" in s:
        return _shape(schemas.get(s["$ref"].rsplit("/", 1)[-1], {}), schemas, how, depth)
    for k in ("anyOf", "oneOf", "allOf"):
        if s.get(k):
            return "|".join(dict.fromkeys(_shape(x, schemas, how, depth) for x in s[k]))
    if s.get("type") == "array":
        return f"[{_shape(s.get('items'), schemas, how, depth + 1)}]"
    if s.get("properties"):
        if depth >= max(how.depth, 1):
            return "object"
        need = set(s.get("required") or [])
        if not how.depth:
            return "{" + ", ".join(k + ("" if k in need else "?") for k in s["properties"]) + "}"
        return "{" + ", ".join(f"{k}{'' if k in need else '?'}: {_shape(v, schemas, how, depth + 1)}" for k, v in s["properties"].items()) + "}"
    limits = [f"{label}{s[k]}" for k, label in LIMITS if s.get(k) not in (None, "")]
    note = " ".join(str(s.get("description") or "").split())
    kind = "|".join(map(str, s["enum"])) if s.get("enum") else str(s.get("format") or s.get("type") or "any")
    return kind + (f"({' '.join(limits)})" if limits else "") + (f"/*{clip(note, how.note)}*/" if note and how.note else "")


def _param(p: dict[str, Any], schemas: dict[str, Any], how: Detail) -> str:
    note = " ".join(str(p.get("description") or "").split())
    schema = {k: v for k, v in (p.get("schema") or {}).items() if k != "description"}  # 说明只写一遍
    return f"{p.get('in')}:{p.get('name')}{'' if p.get('required') else '?'}={_shape(schema, schemas, how)}" + (f"/*{clip(note, how.param_note)}*/" if note and how.param_note else "")


def _schema_of(holder: Any) -> Any:
    return next(iter(((holder or {}).get("content") or {}).values()), {}).get("schema")


def endpoints(spec: dict[str, Any]) -> Iterator[tuple[str, str, dict[str, Any], list[dict[str, Any]]]]:
    """（方法, 路径, 接口, 参数）。登录用的请求头不算参数。"""
    for path, ops in (spec.get("paths") or {}).items():
        for method, op in ops.items():
            if method in {"get", "post", "put", "patch", "delete"}:
                params = [p for p in [*(ops.get("parameters") or []), *(op.get("parameters") or [])] if "$ref" not in p and p.get("name", "").lower() != "authorization"]
                yield method.upper(), path, op, params


def _render(spec: dict[str, Any], how: Detail) -> str:
    schemas, login = (spec.get("components") or {}).get("schemas") or {}, " 或 ".join(dict.fromkeys(login_headers(spec).values()))
    lines = [f"登录用的请求头：{login}"] if login else []
    for method, path, op, params in endpoints(spec):
        text = f"{method} {path} — {clip(str(op.get('summary') or ''), 80 if how.param_note else 24)}{file_note(spec, op)}"
        detail = str(op.get("description") or "").strip().replace("\n", " ")
        if detail and how.param_note:
            text += f"（{clip(detail, how.param_note + 40)}）"
        if params:
            text += f"\n    参数 {'; '.join(_param(p, schemas, how) for p in params)}"
        if body := _schema_of(op.get("requestBody")):
            text += f"\n    请求体 {_shape(body, schemas, how)}"
        if how.returns:
            ok = next((_shape(_schema_of(r), schemas, how) for c, r in (op.get("responses") or {}).items() if str(c).startswith("2")), "")
            if ok and ok not in {"any", "object"}:
                text += f"\n    返回 {clip(ok, 500)}"
        lines.append(text)
    return "\n".join(lines)


def shrink_chunks(chunks: list[str], limit: int) -> list[str]:
    """知识库里存的是每个接口一段详细说明，放不下时同样逐级省略，不能只留前面几个接口。"""
    def brief(text: str, level: int) -> str:
        text = text.split("\n响应状态码与断言依据：")[0] if level else text
        lines = [x for x in text.split("\n") if not x.startswith("所属模块：")] if level else text.split("\n")
        if level > 1:  # 只留第一层字段
            lines = [x for x in lines if not re.match(r"  - [^ ]*(?:\.|\[\])", x)]
        return "\n".join(clip(x, 90) for x in lines) if level == 3 else lines[0] if level > 3 else "\n".join(lines)

    for level in range(5):
        out = [brief(c, level) for c in chunks]
        if sum(map(len, out)) + 2 * len(out) <= limit:
            break
    return out


def compact_spec(spec: dict[str, Any], limit: int = 40_000) -> str:
    """一行一个接口：整份 JSON 又长又啰嗦，模型反而看漏。放不下就写得更简略，最后仍可能略超。"""
    spec, text = to_openapi3(spec), ""
    for how in LEVELS:
        text = _render(spec, how)
        if len(text) <= limit:
            break
    return text
