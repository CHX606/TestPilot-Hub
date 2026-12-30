"""OpenAPI / Swagger 3.0 契约结构化解析器。

自动解析 JSON 或 YAML 接口契约，解引用 components/schemas，将每个接口的
method + path、鉴权角色、请求参数约束、响应状态码与错误码拆分为带元数据的检索块。
"""

from __future__ import annotations

import hashlib
import json
import re
from typing import Any

from langchain_core.documents import Document
import yaml

from back.knowledge.ingestion.swagger2 import file_note, login_headers, to_openapi3

MAX_FIELD_DEPTH = 4  # 字段可以自己套自己（比如评论的回复），不限层数会没完没了
HTTP_METHODS = ("get", "post", "put", "patch", "delete", "head", "options")


def _resolve_ref(spec: dict[str, Any], node: Any, depth: int = 0) -> Any:
    if depth > 8 or not isinstance(node, dict):
        return node
    if "$ref" in node and isinstance(node["$ref"], str):
        ref_path = node["$ref"]
        if ref_path.startswith("#/"):
            target: Any = spec
            for part in ref_path[2:].split("/"):
                if isinstance(target, dict):
                    target = target.get(part, {})
                else:
                    return node
            merged = {**_resolve_ref(spec, target, depth + 1)}
            for k, v in node.items():
                if k != "$ref":
                    merged[k] = v
            return merged
    return {k: _resolve_ref(spec, v, depth + 1) if isinstance(v, dict) else v for k, v in node.items()}


def _describe_schema_fields(
    spec: dict[str, Any],
    schema: dict[str, Any] | None,
    prefix: str = "",
    depth: int = 0,
) -> tuple[list[str], list[str]]:
    """提取字段说明列表与字段名集合。"""
    if not schema or depth > MAX_FIELD_DEPTH:
        return [], []
    resolved = _resolve_ref(spec, schema)
    schema_type = resolved.get("type", "object")
    lines: list[str] = []
    field_names: list[str] = []

    if schema_type == "array":
        items = _resolve_ref(spec, resolved.get("items") or {})
        sub_lines, sub_fields = _describe_schema_fields(spec, items, f"{prefix}[]", depth + 1)
        return sub_lines, sub_fields

    required_set = set(resolved.get("required") or [])
    props = resolved.get("properties") or {}
    for prop_name, raw_prop in props.items():
        prop = _resolve_ref(spec, raw_prop) if isinstance(raw_prop, dict) else {}
        full_name = f"{prefix}.{prop_name}" if prefix else prop_name
        field_names.append(prop_name)
        ptype = prop.get("type", "any")
        req_label = "必填" if prop_name in required_set else "可选"
        constraints: list[str] = []
        for key, label in (
            ("minLength", "最小长度"),
            ("maxLength", "最大长度"),
            ("minimum", "最小值"),
            ("maximum", "最大值"),
            ("format", "格式"),
            ("default", "默认"),
        ):
            if key in prop:
                constraints.append(f"{label}={prop[key]}")
        if "enum" in prop:
            constraints.append(f"枚举={prop['enum']}")
        desc = str(prop.get("description") or "").strip()
        constraint_str = f"（{', '.join(constraints)}）" if constraints else ""
        desc_str = f" - {desc}" if desc else ""
        lines.append(f"  - {full_name} [{ptype}, {req_label}]{constraint_str}{desc_str}")
        if prop.get("type") == "object" and prop.get("properties"):
            nested_lines, nested_fields = _describe_schema_fields(spec, prop, full_name, depth + 1)
            lines.extend(nested_lines)
            field_names.extend(nested_fields)
        elif prop.get("type") == "array" and prop.get("items"):
            nested_lines, nested_fields = _describe_schema_fields(
                spec, prop.get("items"), f"{full_name}[]", depth + 1
            )
            lines.extend(nested_lines)
            field_names.extend(nested_fields)
    return lines, field_names


def _slug_endpoint(method: str, path: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9]+", "_", f"{method}_{path}").strip("_").lower()
    return cleaned or "endpoint"


def parse_openapi_spec(
    raw_spec: str | dict[str, Any],
    *,
    source_id: str,
    tenant_id: str = "default",
    filename: str = "openapi.yaml",
) -> list[Document]:
    """解析 OpenAPI 3.0 契约为按接口切分的结构化 Document 列表。"""
    if isinstance(raw_spec, str):
        content_hash = hashlib.sha256(raw_spec.encode("utf-8")).hexdigest()
        spec = yaml.safe_load(raw_spec)
    else:
        serialized = json.dumps(raw_spec, ensure_ascii=False, sort_keys=True)
        content_hash = hashlib.sha256(serialized.encode("utf-8")).hexdigest()
        spec = raw_spec

    if not isinstance(spec, dict) or "paths" not in spec:
        raise ValueError("无效的 OpenAPI 契约：缺少 paths 定义")

    spec = to_openapi3(spec)
    global_security = spec.get("security") or []
    login = login_headers(spec)
    paths: dict[str, Any] = spec.get("paths") or {}
    documents: list[Document] = []
    chunk_idx = 0

    for endpoint_path, path_item in paths.items():
        if not isinstance(path_item, dict):
            continue
        path_level_params = path_item.get("parameters") or []
        for method in HTTP_METHODS:
            operation = path_item.get(method)
            if not isinstance(operation, dict):
                continue

            upper_method = method.upper()
            summary = str(operation.get("summary") or "").strip()
            description = str(operation.get("description") or "").strip()
            operation_id = str(operation.get("operationId") or _slug_endpoint(method, endpoint_path))
            tags = operation.get("tags") or ["默认接口组"]
            module = str(tags[0])

            op_security = operation.get("security", global_security)
            auth_required = bool(op_security)
            roles_allowed = list(operation.get("x-roles") or [])
            written = " 或 ".join(dict.fromkeys(login[name] for rule in op_security for name in rule if name in login))
            allowed = f"（允许角色：{', '.join(roles_allowed)}）" if roles_allowed else ""
            auth_desc = f"需要鉴权{allowed}{'，请求头 ' + written if written else ''}" if auth_required else "公开接口（免登录）"

            # 参数整理
            all_params = [*path_level_params, *(operation.get("parameters") or [])]
            param_lines: list[str] = []
            request_fields: list[str] = []
            for raw_param in all_params:
                param = _resolve_ref(spec, raw_param)
                pname = str(param.get("name") or "")
                pin = str(param.get("in") or "query")
                preq = "必填" if param.get("required") else "可选"
                pschema = _resolve_ref(spec, param.get("schema") or {})
                ptype = pschema.get("type", "string")
                pdesc = str(param.get("description") or "").strip()
                if pname:
                    request_fields.append(pname)
                    param_lines.append(f"  - {pname} ({pin}, {ptype}, {preq}) {pdesc}".rstrip())

            # 请求体整理
            req_body = _resolve_ref(spec, operation.get("requestBody") or {})
            req_content = (req_body.get("content") or {})
            json_media = (
                req_content.get("application/json")
                or req_content.get("multipart/form-data")
                or next(iter(req_content.values()), {})
            )
            body_lines, body_fields = _describe_schema_fields(
                spec, (json_media or {}).get("schema")
            )
            request_fields.extend(body_fields)

            # 响应状态码与错误码整理
            responses = operation.get("responses") or {}
            response_codes: list[str] = []
            resp_lines: list[str] = []
            for status_code, raw_resp in responses.items():
                resp = _resolve_ref(spec, raw_resp)
                code_str = str(status_code)
                response_codes.append(code_str)
                rdesc = str(resp.get("description") or "").strip()
                err_codes = resp.get("x-error-codes") or []
                err_str = f" [错误码: {', '.join(err_codes)}]" if err_codes else ""
                resp_lines.append(f"  - HTTP {code_str}: {rdesc}{err_str}")
                rcontent = (resp.get("content") or {}).get("application/json") or {}
                r_schema_lines, _ = _describe_schema_fields(spec, rcontent.get("schema"))
                for rline in r_schema_lines[:6]:
                    resp_lines.append(f"    {rline.strip()}")

            slug = _slug_endpoint(upper_method, endpoint_path)
            section_id = f"api-{slug}"
            chunk_id = f"api:{source_id}:{slug}:0"

            parts = [
                f"[OpenAPI 接口契约] {upper_method} {endpoint_path} — {summary}{file_note(spec, operation)}",
                f"所属模块：{module} | OperationId：{operation_id}",
                f"鉴权与权限：{auth_desc}",
            ]
            if description:
                parts.append(f"接口规则：{description}")
            if param_lines:
                parts.append("请求参数（Path/Query/Header）：\n" + "\n".join(param_lines))
            if body_lines:
                parts.append("请求体字段约束：\n" + "\n".join(body_lines))
            if resp_lines:
                parts.append("响应状态码与断言依据：\n" + "\n".join(resp_lines))

            documents.append(
                Document(
                    page_content="\n".join(parts),
                    metadata={
                        "tenant_id": tenant_id,
                        "source_id": source_id,
                        "filename": filename,
                        "content_hash": content_hash,
                        "content_type": "application/openapi+yaml",
                        "doc_type": "openapi",
                        "module": module,
                        "section_id": section_id,
                        "section_title": f"{upper_method} {endpoint_path} {summary}".strip(),
                        "chunk_index": chunk_idx,
                        "chunk_id": chunk_id,
                        "http_method": upper_method,
                        "endpoint_path": endpoint_path,
                        "operation_id": operation_id,
                        "auth_required": auth_required,
                        "roles_allowed": roles_allowed,
                        "request_fields": sorted(set(request_fields)),
                        "response_codes": response_codes,
                    },
                )
            )
            chunk_idx += 1

    return documents
