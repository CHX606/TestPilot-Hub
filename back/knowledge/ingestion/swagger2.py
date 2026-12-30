"""把旧版 Swagger 2.0 转成 OpenAPI 3 的结构，后面的解析只认一种格式；再从里面读出登录用的请求头怎么写、哪些字段是文件。

不转的话不会报错，但参数类型、说明和请求体字段会全部丢掉，AI 只能瞎猜路径该怎么填。
"""

from __future__ import annotations

import re
from typing import Any

OUTSIDE_SCHEMA = {"name", "in", "required", "description", "schema", "$ref", "allowEmptyValue", "collectionFormat"}
METHODS = {"get", "post", "put", "patch", "delete", "head", "options"}


def _refs(node: Any) -> Any:
    if isinstance(node, dict):
        return {k: v.replace("#/definitions/", "#/components/schemas/") if k == "$ref" and isinstance(v, str) else _refs(v) for k, v in node.items()}
    return [_refs(x) for x in node] if isinstance(node, list) else node


def _param(p: dict[str, Any]) -> dict[str, Any]:
    """类型、范围这些原来直接写在参数上，新格式放在 schema 里。"""
    return {k: v for k, v in p.items() if k in OUTSIDE_SCHEMA} | {"schema": {k: v for k, v in p.items() if k not in OUTSIDE_SCHEMA}}


def _operation(op: dict[str, Any], shared: list[dict[str, Any]], known: dict[str, Any]) -> dict[str, Any]:
    params = [known.get(str(p["$ref"]).rsplit("/", 1)[-1], {}) if "$ref" in p else p for p in [*shared, *(op.get("parameters") or [])]]
    out = {**op, "parameters": [_param(p) for p in params if p.get("in") not in {"body", "formData"}]}
    form = [p for p in params if p.get("in") == "formData"]
    if body := next((p for p in params if p.get("in") == "body"), None):
        schema = {**(body.get("schema") or {})}
        out["requestBody"] = {"required": bool(body.get("required")), "description": body.get("description") or "", "content": {"application/json": {"schema": schema}}}
    elif form:
        schema = {"type": "object", "required": [p["name"] for p in form if p.get("required")],
                  "properties": {p["name"]: {**_param(p)["schema"], "description": p.get("description") or ""} for p in form}}
        out["requestBody"] = {"content": {"multipart/form-data": {"schema": schema}}}
    out["responses"] = {c: {**r, "content": {"application/json": {"schema": r["schema"]}}} if isinstance(r, dict) and "schema" in r else r
                        for c, r in (op.get("responses") or {}).items()}
    return out


def to_openapi3(spec: dict[str, Any]) -> dict[str, Any]:
    if not str(spec.get("swagger") or "").startswith("2"):
        return spec
    spec = _refs(spec)
    base, known = str(spec.get("basePath") or "").rstrip("/"), spec.get("parameters") or {}
    paths = {f"{base}{path}": {m: _operation(op, item.get("parameters") or [], known) for m, op in item.items() if m in METHODS}
             for path, item in (spec.get("paths") or {}).items()}
    return {**{k: v for k, v in spec.items() if k not in {"swagger", "definitions", "parameters", "basePath", "securityDefinitions"}},
            "openapi": "3.0.0", "paths": paths, "components": {"schemas": spec.get("definitions") or {}, "securitySchemes": spec.get("securityDefinitions") or {}}}


def _is_file(field: dict[str, Any]) -> bool:
    """单个文件、多个文件、可以不传的文件，写法各不相同。"""
    inner = [field.get("items"), *(field.get("anyOf") or []), *(field.get("oneOf") or [])]
    return field.get("format") == "binary" or field.get("type") == "file" or "contentMediaType" in field or any(_is_file(x) for x in inner if isinstance(x, dict))


def file_note(spec: dict[str, Any], op: dict[str, Any]) -> str:
    """这个接口要上传文件时，写明文件字段叫什么。"""
    for kind, media in ((op.get("requestBody") or {}).get("content") or {}).items():
        if "multipart" in kind:
            schema = media.get("schema") or {}
            if "$ref" in schema:
                schema = ((spec.get("components") or {}).get("schemas") or {}).get(schema["$ref"].rsplit("/", 1)[-1], {})
            names = [k for k, v in (schema.get("properties") or {}).items() if _is_file(v)]
            return f"（要上传文件，文件字段：{'、'.join(names)}）" if names else ""
    return ""


def login_headers(spec: dict[str, Any]) -> dict[str, str]:
    """每种登录方式的请求头怎么写，如 {"key": "X-Shop-Key: <令牌>"}。用户名密码直接登录的（Basic）不算。"""
    out = {}
    for name, s in ((spec.get("components") or {}).get("securitySchemes") or {}).items():
        kind, where, key = s.get("type"), s.get("in"), s.get("name")
        if kind in {"oauth2", "openIdConnect"} or (kind == "http" and str(s.get("scheme")).lower() == "bearer"):
            out[name] = "Authorization: Bearer <令牌>"
        elif kind == "http" and str(s.get("scheme")).lower() != "basic":
            out[name] = f"Authorization: {s.get('scheme')} <令牌>"
        elif kind == "apiKey" and where == "cookie":
            out[name] = f"Cookie: {key}=<令牌>"
        elif kind == "apiKey" and where == "header":
            prefix = re.search(r"prefix\W+(\w+)", str(s.get("description") or ""), re.I) if str(key).lower() == "authorization" else None
            out[name] = f"{key}: {prefix[1] + ' ' if prefix else ''}<令牌>"
    return out
