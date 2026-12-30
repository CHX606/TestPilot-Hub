"""内置真实被测靶机服务（Enterprise Collaborative Sheet & Document Target App）。

用于 TestPilot Hub 进行 100% 真实 HTTP 接口测试、Playwright 无障碍 UI 回归与故障注入验证。
支持通过环境变量或 /api/v1/target-config 动态切换三类靶标开关：
1. BUG_IDOR_ENABLED：注入机密文档水平/垂直越权漏洞（普通成员可读写管理员 confidential 文档）；
2. BUG_CONCURRENT_IMPORT：注入共享表格并发重复入库与超大/负数输入 500 崩溃缺陷；
3. UI_REFACTOR_V2：切换前端 /app 无障碍按钮文案与 DOM 层级（业务逻辑保持正常，用于验证 Playwright 自愈）。
"""

from __future__ import annotations

import asyncio
from datetime import UTC, datetime, timedelta
import hashlib
import html
import json
import os
from pathlib import Path
import secrets
import sqlite3
from typing import Any

from fastapi import Depends, FastAPI, Header, HTTPException, Query, Request
from fastapi.responses import HTMLResponse, JSONResponse
from pydantic import BaseModel, Field

SEED_ACCOUNTS: list[dict[str, str]] = [
    {"username": "admin_01", "password": "tp_pass_admin_01", "role": "admin", "department": "platform"},
    {"username": "admin_02", "password": "tp_pass_admin_02", "role": "admin", "department": "platform"},
    {"username": "member_a_01", "password": "tp_pass_ma_01", "role": "member_a", "department": "rd_1"},
    {"username": "member_a_02", "password": "tp_pass_ma_02", "role": "member_a", "department": "rd_1"},
    {"username": "member_b_01", "password": "tp_pass_mb_01", "role": "member_b", "department": "rd_2"},
    {"username": "member_b_02", "password": "tp_pass_mb_02", "role": "member_b", "department": "rd_2"},
    {"username": "readonly_guest_01", "password": "tp_pass_guest_01", "role": "readonly_guest", "department": "external"},
    {"username": "readonly_guest_02", "password": "tp_pass_guest_02", "role": "readonly_guest", "department": "external"},
]

WRITE_ROLES = {"admin", "member_a", "member_b"}
FORMULA_PREFIXES = ("=", "+", "-", "@")


def _env_flag(name: str, default: bool = False) -> bool:
    raw = os.getenv(name)
    if raw is None:
        return default
    return raw.strip().lower() in {"1", "true", "yes", "on"}


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


def _err(status_code: int, error_code: str, detail: str) -> HTTPException:
    return HTTPException(
        status_code=status_code,
        detail={"error_code": error_code, "message": detail},
    )


# 评测用的单点缺陷（变异体）：每个只破坏一条业务规则，用来量生成的测试能抓住多少种真实 bug。默认全关。
KNOWN_MUTANTS = {
    "read_confidential_leak": "非所有者成员可读他人 confidential 文档",
    "read_team_cross_dept": "可跨部门读取 team 文档",
    "guest_create_doc": "readonly_guest 可创建文档",
    "patch_ignores_version": "PATCH 不校验 expected_version（乐观锁失效）",
    "archived_editable": "已归档文档仍可编辑",
    "draft_to_archived": "草稿可直接归档",
    "non_owner_edit": "非所有者可修改他人文档",
    "deleted_doc_readable": "软删除的文档仍可读取",
    "list_leaks_confidential": "文档列表泄露他人 confidential 文档",
    "batch_delete_no_owner_check": "批量删除可删他人文档",
    "comment_xss_allowed": "评论不拦截 XSS 载荷",
    "comment_guest_allowed": "readonly_guest 可发表评论",
    "import_negative_amount": "导入接受负数金额",
    "import_formula_allowed": "导入不拦截公式注入",
    "import_idempotency_broken": "相同 Idempotency-Key 重放会重复建表",
    "export_unmasked_phone": "非所有者导出时手机号不脱敏",
    "share_confidential_allowed": "confidential 文档可创建分享",
    "share_draft_allowed": "草稿文档可创建分享",
    "audit_logs_open": "非管理员可查审计日志",
    "maintenance_ignored": "只读维护模式下成员仍可创建文档",
}


class TargetFaultFlags(BaseModel):
    bug_idor_enabled: bool = False
    bug_concurrent_import: bool = False
    ui_refactor_v2: bool = False
    mutants: list[str] = Field(default_factory=list)


class LoginBody(BaseModel):
    username: str = Field(min_length=3, max_length=64)
    password: str = Field(min_length=6, max_length=128)


class DocumentCreateBody(BaseModel):
    title: str = Field(min_length=1, max_length=120)
    content: str = Field(min_length=1, max_length=20000)
    visibility: str = Field(default="team", pattern="^(public|team|confidential)$")
    run_tag: str | None = Field(default=None, max_length=64)


class DocumentPatchBody(BaseModel):
    title: str | None = Field(default=None, min_length=1, max_length=120)
    content: str | None = Field(default=None, min_length=1, max_length=20000)
    expected_version: int = Field(ge=1)


class SheetImportBody(BaseModel):
    sheet_name: str = Field(min_length=1, max_length=120)
    rows: list[dict[str, Any]]
    run_tag: str | None = Field(default=None, max_length=64)


class ShareCreateBody(BaseModel):
    doc_id: str
    expires_in_hours: int = Field(ge=1, le=168)
    max_views: int = Field(default=50, ge=1, le=1000)


class CommentCreateBody(BaseModel):
    body: str = Field(min_length=1, max_length=500)


class BatchDeleteBody(BaseModel):
    doc_ids: list[str] = Field(min_length=1, max_length=50)


class SystemFlagsBody(BaseModel):
    maintenance_readonly: bool
    max_import_rows: int = Field(default=500, ge=10, le=2000)


TARGET_PROJECT_ROOT = Path(__file__).resolve().parents[1]


def _resolve_target_path(raw_path: str | Path) -> Path:
    p = Path(raw_path)
    return p.resolve() if p.is_absolute() else (TARGET_PROJECT_ROOT / p).resolve()


def create_target_app(db_path: str | Path | None = None) -> FastAPI:
    resolved_db = _resolve_target_path(
        db_path or os.getenv("TARGET_DB_PATH", "data/target_demo.db")
    )
    resolved_db.parent.mkdir(parents=True, exist_ok=True)

    fault_state = {
        "bug_idor_enabled": _env_flag("BUG_IDOR_ENABLED", False),
        "bug_concurrent_import": _env_flag("BUG_CONCURRENT_IMPORT", False),
        "ui_refactor_v2": _env_flag("UI_REFACTOR_V2", False),
    }
    system_flags = {
        "maintenance_readonly": False,
        "max_import_rows": 500,
    }
    import_inflight_keys: set[tuple[str, str]] = set()
    active_mutants: set[str] = set()

    def mut(name: str) -> bool:
        return name in active_mutants

    def flags_view() -> dict[str, Any]:
        return {**fault_state, "mutants": sorted(active_mutants)}

    def connect() -> sqlite3.Connection:
        conn = sqlite3.connect(str(resolved_db), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def init_db() -> None:
        with connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS users (
                    username TEXT PRIMARY KEY,
                    password TEXT NOT NULL,
                    role TEXT NOT NULL,
                    department TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS tokens (
                    token TEXT PRIMARY KEY,
                    username TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS documents (
                    doc_id TEXT PRIMARY KEY,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    department TEXT NOT NULL,
                    visibility TEXT NOT NULL,
                    status TEXT NOT NULL DEFAULT 'draft',
                    version INTEGER NOT NULL DEFAULT 1,
                    deleted INTEGER NOT NULL DEFAULT 0,
                    run_tag TEXT DEFAULT '',
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS comments (
                    comment_id TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    body TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS sheets (
                    sheet_id TEXT PRIMARY KEY,
                    sheet_name TEXT NOT NULL,
                    owner_id TEXT NOT NULL,
                    row_count INTEGER NOT NULL,
                    rows_json TEXT NOT NULL,
                    run_tag TEXT DEFAULT '',
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS idempotency_records (
                    owner_id TEXT NOT NULL,
                    idem_key TEXT NOT NULL,
                    payload_hash TEXT NOT NULL,
                    response_json TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (owner_id, idem_key)
                );
                CREATE TABLE IF NOT EXISTS shares (
                    share_token TEXT PRIMARY KEY,
                    doc_id TEXT NOT NULL,
                    creator_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    max_views INTEGER NOT NULL,
                    views_used INTEGER NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL
                );
                CREATE TABLE IF NOT EXISTS audit_logs (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    actor TEXT NOT NULL,
                    action TEXT NOT NULL,
                    target_id TEXT NOT NULL,
                    created_at TEXT NOT NULL
                );
                """
            )
            for acc in SEED_ACCOUNTS:
                conn.execute(
                    """
                    INSERT INTO users(username, password, role, department)
                    VALUES (?, ?, ?, ?)
                    ON CONFLICT(username) DO UPDATE SET
                        password=excluded.password,
                        role=excluded.role,
                        department=excluded.department
                    """,
                    (acc["username"], acc["password"], acc["role"], acc["department"]),
                )
                # 预置确定性测试静态令牌，便于无状态快速调测，同时支持 /auth/login 动态签发
                static_tok = f"tok_{acc['username']}_seed"
                exp = (datetime.now(UTC) + timedelta(days=30)).isoformat()
                conn.execute(
                    "INSERT OR REPLACE INTO tokens(token, username, expires_at) VALUES (?, ?, ?)",
                    (static_tok, acc["username"], exp),
                )
            now = _now_iso()
            conn.execute(
                """
                INSERT OR IGNORE INTO documents(
                    doc_id, title, content, owner_id, department, visibility, status, version, deleted, run_tag, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'published', 1, 0, '', ?, ?)
                """,
                (
                    "doc_seed_admin_secret",
                    "2026 核心战略预算与高管薪酬机密方案",
                    "机密等级：Confidential。仅空间管理员与创建者本人可查阅，严禁跨部门成员直接通过 doc_id 访问。",
                    "admin_01",
                    "platform",
                    "confidential",
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT OR IGNORE INTO documents(
                    doc_id, title, content, owner_id, department, visibility, status, version, deleted, run_tag, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'published', 1, 0, '', ?, ?)
                """,
                (
                    "doc_seed_public_guide",
                    "研发协同空间新人操作指南",
                    "公开文档：所有团队成员与只读访客均可查看。",
                    "member_a_01",
                    "rd_1",
                    "public",
                    now,
                    now,
                ),
            )

    init_db()

    app = FastAPI(title="Target Collaborative Workspace & Sheet Service", version="1.0.0")

    def log_audit(conn: sqlite3.Connection, actor: str, action: str, target_id: str) -> None:
        conn.execute(
            "INSERT INTO audit_logs(actor, action, target_id, created_at) VALUES (?, ?, ?, ?)",
            (actor, action, target_id, _now_iso()),
        )

    def current_user(authorization: str | None = Header(default=None)) -> dict[str, str]:
        if not authorization or not authorization.lower().startswith("bearer "):
            raise _err(401, "AUTH_TOKEN_INVALID", "缺少有效的 Bearer 访问令牌")
        raw_token = authorization.split(" ", 1)[1].strip()
        if not raw_token:
            raise _err(401, "AUTH_TOKEN_INVALID", "访问令牌为空")
        with connect() as conn:
            row = conn.execute(
                """
                SELECT u.username, u.role, u.department, t.expires_at
                FROM tokens t JOIN users u ON u.username = t.username
                WHERE t.token = ?
                """,
                (raw_token,),
            ).fetchone()
        if not row:
            raise _err(401, "AUTH_TOKEN_INVALID", "访问令牌无效或未登录")
        if datetime.fromisoformat(row["expires_at"]) < datetime.now(UTC):
            raise _err(401, "AUTH_TOKEN_EXPIRED", "访问令牌已过期")
        return {
            "user_id": row["username"],
            "username": row["username"],
            "role": row["role"],
            "department": row["department"],
        }

    def check_doc_read_access(doc: sqlite3.Row, user: dict[str, str]) -> None:
        if fault_state["bug_idor_enabled"]:
            # 靶标 1 开启：漏检 confidential / team 归属，产生真实水平/垂直越权漏洞！
            return
        vis = doc["visibility"]
        if vis == "confidential" and user["role"] != "admin" and doc["owner_id"] != user["username"] and not mut("read_confidential_leak"):
            raise _err(403, "DOC_FORBIDDEN_IDOR", "无权读取他人的 confidential 机密文档")
        if vis == "team" and user["role"] != "admin" and doc["department"] != user["department"] and doc["owner_id"] != user["username"] and not mut("read_team_cross_dept"):
            raise _err(403, "DOC_FORBIDDEN_IDOR", "无权跨部门读取非公开团队文档")

    def check_doc_write_access(doc: sqlite3.Row, user: dict[str, str], *, is_delete: bool = False) -> None:
        if user["role"] not in WRITE_ROLES:
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 只读访客禁止执行写操作")
        if system_flags["maintenance_readonly"] and user["role"] != "admin":
            raise _err(403, "SYSTEM_MAINTENANCE_READONLY", "系统当前处于只读维护模式")
        if (fault_state["bug_idor_enabled"] or mut("non_owner_edit")) and not is_delete:
            return
        if user["role"] != "admin" and doc["owner_id"] != user["username"]:
            raise _err(403, "DOC_FORBIDDEN_IDOR", "非文档所有者无权修改或删除该文档")

    @app.get("/health")
    def health() -> dict[str, Any]:
        return {"status": "ok", "service": "target-demo-app", "fault_flags": flags_view()}

    @app.get("/api/v1/target-config")
    def get_target_config() -> dict[str, Any]:
        return {"fault_flags": flags_view(), "system_flags": dict(system_flags)}

    @app.put("/api/v1/target-config")
    def update_target_config(body: TargetFaultFlags) -> dict[str, Any]:
        fault_state["bug_idor_enabled"] = body.bug_idor_enabled
        fault_state["bug_concurrent_import"] = body.bug_concurrent_import
        fault_state["ui_refactor_v2"] = body.ui_refactor_v2
        unknown = sorted(set(body.mutants) - set(KNOWN_MUTANTS))
        if unknown:
            raise _err(422, "UNKNOWN_MUTANT", f"未知的缺陷开关：{unknown}")
        active_mutants.clear()
        active_mutants.update(body.mutants)
        return {"fault_flags": flags_view(), "system_flags": dict(system_flags)}

    @app.post("/api/v1/auth/login")
    def login(body: LoginBody) -> dict[str, Any]:
        with connect() as conn:
            user = conn.execute(
                "SELECT username, password, role, department FROM users WHERE username = ?",
                (body.username,),
            ).fetchone()
            if not user or user["password"] != body.password:
                raise _err(401, "AUTH_INVALID_CREDENTIALS", "用户名或密码错误")
            token = f"tok_{user['username']}_{secrets.token_hex(8)}"
            expires_at = (datetime.now(UTC) + timedelta(hours=8)).isoformat()
            conn.execute(
                "INSERT INTO tokens(token, username, expires_at) VALUES (?, ?, ?)",
                (token, user["username"], expires_at),
            )
        return {
            "access_token": token,
            "token_type": "bearer",
            "username": user["username"],
            "role": user["role"],
            "department": user["department"],
            "expires_in": 28800,
        }

    @app.get("/api/v1/auth/me")
    def get_me(user: dict[str, str] = Depends(current_user)) -> dict[str, str]:
        return user

    @app.post("/api/v1/documents", status_code=201)
    def create_document(
        body: DocumentCreateBody, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        if user["role"] not in WRITE_ROLES and not mut("guest_create_doc"):
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 只读访客禁止创建文档")
        if system_flags["maintenance_readonly"] and user["role"] != "admin" and not mut("maintenance_ignored"):
            raise _err(403, "SYSTEM_MAINTENANCE_READONLY", "系统处于只读维护模式")

        doc_id = f"doc_{secrets.token_hex(6)}"
        now = _now_iso()
        inferred_tag = body.run_tag or (
            body.title.split()[0] if body.title.startswith("tp_run_") else ""
        )
        with connect() as conn:
            active_count = conn.execute(
                "SELECT COUNT(*) AS c FROM documents WHERE deleted = 0"
            ).fetchone()["c"]
            if active_count >= 10000:
                raise _err(429, "QUOTA_EXCEEDED", "超出团队文档数量配额上限")
            conn.execute(
                """
                INSERT INTO documents(
                    doc_id, title, content, owner_id, department, visibility, status, version, deleted, run_tag, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, 'draft', 1, 0, ?, ?, ?)
                """,
                (
                    doc_id,
                    body.title,
                    body.content,
                    user["username"],
                    user["department"],
                    body.visibility,
                    inferred_tag,
                    now,
                    now,
                ),
            )
            log_audit(conn, user["username"], "CREATE_DOCUMENT", doc_id)
        return {
            "doc_id": doc_id,
            "title": body.title,
            "content": body.content,
            "owner_id": user["username"],
            "department": user["department"],
            "visibility": body.visibility,
            "status": "draft",
            "version": 1,
            "run_tag": inferred_tag,
            "created_at": now,
        }

    @app.get("/api/v1/documents")
    def list_documents(
        visibility: str | None = Query(default=None),
        run_tag: str | None = Query(default=None),
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        with connect() as conn:
            rows = conn.execute(
                "SELECT * FROM documents WHERE deleted = 0 ORDER BY created_at DESC"
            ).fetchall()
        visible_docs: list[dict[str, Any]] = []
        for r in rows:
            if visibility and r["visibility"] != visibility:
                continue
            if run_tag and r["run_tag"] != run_tag and not str(r["title"]).startswith(run_tag):
                continue
            if user["role"] != "admin":
                if r["visibility"] == "confidential" and r["owner_id"] != user["username"] and not mut("list_leaks_confidential"):
                    continue
                if (
                    r["visibility"] == "team"
                    and r["department"] != user["department"]
                    and r["owner_id"] != user["username"]
                ):
                    continue
            visible_docs.append(dict(r))
        return {"documents": visible_docs, "total": len(visible_docs)}

    @app.get("/api/v1/documents/{doc_id}")
    def get_document(
        doc_id: str, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        with connect() as conn:
            sql = "SELECT * FROM documents WHERE doc_id = ?" + ("" if mut("deleted_doc_readable") else " AND deleted = 0")
            doc = conn.execute(sql, (doc_id,)).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在或已被软删除")
            check_doc_read_access(doc, user)
            if doc["visibility"] == "confidential" and doc["owner_id"] != user["username"]:
                log_audit(conn, user["username"], "READ_CONFIDENTIAL_DOC", doc_id)
            return dict(doc)

    @app.patch("/api/v1/documents/{doc_id}")
    def update_document(
        doc_id: str,
        body: DocumentPatchBody,
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        with connect() as conn:
            doc = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (doc_id,)
            ).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在或已删除")
            check_doc_write_access(doc, user)
            if doc["status"] == "archived" and not mut("archived_editable"):
                raise _err(409, "INVALID_STATE_TRANSITION", "已归档文档禁止编辑修改")

            new_title = body.title if body.title is not None else doc["title"]
            new_content = body.content if body.content is not None else doc["content"]
            now = _now_iso()
            cur = conn.execute(
                """
                UPDATE documents
                SET title = ?, content = ?, version = version + 1, updated_at = ?
                WHERE doc_id = ? AND deleted = 0 AND (version = ? OR ?)
                """,
                (new_title, new_content, now, doc_id, body.expected_version, int(mut("patch_ignores_version"))),
            )
            if cur.rowcount == 0:
                latest = conn.execute(
                    "SELECT version FROM documents WHERE doc_id = ?", (doc_id,)
                ).fetchone()
                raise _err(
                    409,
                    "VERSION_CONFLICT",
                    f"乐观锁版本冲突：期望 {body.expected_version}，当前 {latest['version'] if latest else 'unknown'}",
                )
            updated = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ?", (doc_id,)
            ).fetchone()
            log_audit(conn, user["username"], "UPDATE_DOCUMENT", doc_id)
            return dict(updated)

    @app.delete("/api/v1/documents/{doc_id}")
    def delete_document(
        doc_id: str, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        with connect() as conn:
            doc = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (doc_id,)
            ).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在或已删除")
            check_doc_write_access(doc, user, is_delete=True)
            conn.execute(
                "UPDATE documents SET deleted = 1, updated_at = ? WHERE doc_id = ?",
                (_now_iso(), doc_id),
            )
            log_audit(conn, user["username"], "DELETE_DOCUMENT", doc_id)
        return {"deleted": True, "doc_id": doc_id}

    @app.post("/api/v1/documents/{doc_id}/publish")
    def publish_document(
        doc_id: str,
        target_status: str = Query(default="published"),
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        if target_status not in {"published", "archived", "draft"}:
            raise _err(422, "INVALID_STATUS", "不支持的目标状态")
        with connect() as conn:
            doc = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (doc_id,)
            ).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在")
            check_doc_write_access(doc, user)
            curr = doc["status"]
            if curr == "archived" and target_status == "draft":
                raise _err(409, "INVALID_STATE_TRANSITION", "不允许从 archived 回退至 draft")
            if curr == "draft" and target_status == "archived" and not mut("draft_to_archived"):
                raise _err(409, "INVALID_STATE_TRANSITION", "草稿必须先发布才能归档")
            conn.execute(
                "UPDATE documents SET status = ?, updated_at = ? WHERE doc_id = ?",
                (target_status, _now_iso(), doc_id),
            )
            updated = conn.execute("SELECT * FROM documents WHERE doc_id = ?", (doc_id,)).fetchone()
        return dict(updated)

    @app.post("/api/v1/documents/batch-delete")
    def batch_delete_documents(
        body: BatchDeleteBody, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        if user["role"] not in WRITE_ROLES:
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 禁止批量删除")
        with connect() as conn:
            docs = []
            for did in body.doc_ids:
                row = conn.execute(
                    "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (did,)
                ).fetchone()
                if not row:
                    raise _err(404, "DOC_NOT_FOUND", f"文档不存在：{did}")
                if user["role"] != "admin" and row["owner_id"] != user["username"] and not mut("batch_delete_no_owner_check"):
                    raise _err(403, "BATCH_FORBIDDEN_ROLLBACK", f"包含无权删除的他人文档：{did}，整批已回滚")
                docs.append(did)
            now = _now_iso()
            for did in docs:
                conn.execute(
                    "UPDATE documents SET deleted = 1, updated_at = ? WHERE doc_id = ?",
                    (now, did),
                )
        return {"deleted_count": len(docs), "doc_ids": docs}

    @app.post("/api/v1/documents/{doc_id}/comments", status_code=201)
    def add_comment(
        doc_id: str,
        body: CommentCreateBody,
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        if user["role"] not in WRITE_ROLES and not mut("comment_guest_allowed"):
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 禁止发表评论")
        cleaned = body.body.strip()
        if not cleaned:
            raise _err(422, "COMMENT_EMPTY", "评论内容不能为空白字符")
        lowered = cleaned.lower()
        if ("<script" in lowered or "javascript:" in lowered or "onerror=" in lowered) and not mut("comment_xss_allowed"):
            raise _err(422, "COMMENT_XSS_BLOCKED", "检测到潜在跨站脚本载荷，已拒绝提交")
        with connect() as conn:
            doc = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (doc_id,)
            ).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在")
            check_doc_read_access(doc, user)
            cid = f"cmt_{secrets.token_hex(5)}"
            safe_body = html.escape(cleaned)
            now = _now_iso()
            conn.execute(
                "INSERT INTO comments(comment_id, doc_id, author_id, body, created_at) VALUES (?, ?, ?, ?, ?)",
                (cid, doc_id, user["username"], safe_body, now),
            )
        return {"comment_id": cid, "doc_id": doc_id, "author_id": user["username"], "body": safe_body}

    @app.post("/api/v1/sheets/import", status_code=201)
    async def import_sheet(
        body: SheetImportBody,
        idempotency_key: str | None = Header(default=None, alias="Idempotency-Key"),
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        if user["role"] not in WRITE_ROLES:
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 无权导入数据表")

        # 靶标 2 开启：模拟未加幂等锁且缺少负值/超大行数保护的真实线上缺陷！
        if fault_state["bug_concurrent_import"]:
            await asyncio.sleep(0.03)
            if len(body.rows) > system_flags["max_import_rows"] or len(body.rows) == 0:
                return JSONResponse(
                    status_code=500,
                    content={
                        "detail": {
                            "error_code": "UNHANDLED_IMPORT_CRASH",
                            "message": "Internal Server Error: BatchBufferOverflowError while parsing rows",
                        }
                    },
                )
            for row in body.rows:
                amt = float(row.get("amount", 0))
                if amt < 0:
                    return JSONResponse(
                        status_code=500,
                        content={
                            "detail": {
                                "error_code": "UNHANDLED_NEGATIVE_AMOUNT_CRASH",
                                "message": "Internal Server Error: Negative ledger entry panic",
                            }
                        },
                    )
            sheet_id = f"sht_{secrets.token_hex(5)}"
            inferred_tag = body.run_tag or (
                body.sheet_name.split()[0] if body.sheet_name.startswith("tp_run_") else ""
            )
            with connect() as conn:
                conn.execute(
                    "INSERT INTO sheets(sheet_id, sheet_name, owner_id, row_count, rows_json, run_tag, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        sheet_id,
                        body.sheet_name,
                        user["username"],
                        len(body.rows),
                        json.dumps(body.rows, ensure_ascii=False),
                        inferred_tag,
                        _now_iso(),
                    ),
                )
            return {
                "sheet_id": sheet_id,
                "sheet_name": body.sheet_name,
                "imported_rows": len(body.rows),
                "idempotent_replayed": False,
            }

        # 健康态：完整校验 Idempotency-Key、边界上限与防公式注入
        if not idempotency_key or not (8 <= len(idempotency_key.strip()) <= 64):
            raise _err(400, "MISSING_IDEMPOTENCY_KEY", "请求头必须携带 8~64 位 Idempotency-Key")
        idem = idempotency_key.strip()
        payload_hash = hashlib.sha256(
            json.dumps({"sheet_name": body.sheet_name, "rows": body.rows}, sort_keys=True, ensure_ascii=False).encode("utf-8")
        ).hexdigest()

        inflight_pair = (user["username"], idem)
        if inflight_pair in import_inflight_keys:
            raise _err(409, "DUPLICATE_IN_FLIGHT", "相同 Idempotency-Key 的导入请求正在处理中")

        import_inflight_keys.add(inflight_pair)
        try:
            with connect() as conn:
                existing = conn.execute(
                    "SELECT payload_hash, response_json FROM idempotency_records WHERE owner_id = ? AND idem_key = ?",
                    (user["username"], idem),
                ).fetchone()
                if existing and not mut("import_idempotency_broken"):
                    if existing["payload_hash"] != payload_hash:
                        raise _err(422, "IDEMPOTENCY_PAYLOAD_MISMATCH", "相同 Idempotency-Key 不允许篡改请求体内容")
                    cached = json.loads(existing["response_json"])
                    cached["idempotent_replayed"] = True
                    return cached

                max_rows = system_flags["max_import_rows"]
                if len(body.rows) > max_rows:
                    raise _err(413, "IMPORT_ROW_LIMIT_EXCEEDED", f"单次导入行数 {len(body.rows)} 超过上限 {max_rows}")
                if len(body.rows) == 0:
                    raise _err(422, "INVALID_CSV_SCHEMA", "导入明细 rows 不能为空数组")

                for idx, row in enumerate(body.rows, start=1):
                    item_name = str(row.get("item_name") or "").strip()
                    if not item_name:
                        raise _err(422, "INVALID_CSV_SCHEMA", f"第 {idx} 行缺少必填字段 item_name")
                    if item_name.startswith(FORMULA_PREFIXES) and not mut("import_formula_allowed"):
                        raise _err(422, "CSV_FORMULA_INJECTION", f"第 {idx} 行触发防公式注入拦截：{item_name[:20]}")
                    try:
                        amount = float(row["amount"])
                    except (KeyError, TypeError, ValueError):
                        raise _err(422, "INVALID_CSV_SCHEMA", f"第 {idx} 行 amount 数值非法")
                    if (amount < 0 and not mut("import_negative_amount")) or amount > 10_000_000:
                        raise _err(422, "INVALID_CSV_SCHEMA", f"第 {idx} 行 amount 超出合法范围 0..10000000")

                sheet_id = f"sht_{secrets.token_hex(5)}"
                inferred_tag = body.run_tag or (
                    body.sheet_name.split()[0] if body.sheet_name.startswith("tp_run_") else ""
                )
                result_payload = {
                    "sheet_id": sheet_id,
                    "sheet_name": body.sheet_name,
                    "imported_rows": len(body.rows),
                    "idempotent_replayed": False,
                }
                conn.execute(
                    "INSERT INTO sheets(sheet_id, sheet_name, owner_id, row_count, rows_json, run_tag, created_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (
                        sheet_id,
                        body.sheet_name,
                        user["username"],
                        len(body.rows),
                        json.dumps(body.rows, ensure_ascii=False),
                        inferred_tag,
                        _now_iso(),
                    ),
                )
                conn.execute(
                    "INSERT OR REPLACE INTO idempotency_records(owner_id, idem_key, payload_hash, response_json, created_at) VALUES (?, ?, ?, ?, ?)",
                    (user["username"], idem, payload_hash, json.dumps(result_payload, ensure_ascii=False), _now_iso()),
                )
                log_audit(conn, user["username"], "IMPORT_SHEET", sheet_id)
                return result_payload
        finally:
            import_inflight_keys.discard(inflight_pair)

    @app.get("/api/v1/sheets/{sheet_id}/export")
    def export_sheet(
        sheet_id: str, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        with connect() as conn:
            row = conn.execute(
                "SELECT * FROM sheets WHERE sheet_id = ?", (sheet_id,)
            ).fetchone()
            if not row:
                raise _err(404, "SHEET_NOT_FOUND", "数据表不存在")
            items = json.loads(row["rows_json"])
            is_privileged = user["role"] == "admin" or row["owner_id"] == user["username"]
            masked = not is_privileged and not mut("export_unmasked_phone")
            if masked:
                sanitized = []
                for item in items:
                    copied = dict(item)
                    phone = str(copied.get("contact_phone") or "")
                    if len(phone) >= 7:
                        copied["contact_phone"] = f"{phone[:3]}****{phone[-4:]}"
                    elif phone:
                        copied["contact_phone"] = "****"
                    sanitized.append(copied)
                items = sanitized
            if len(items) > 100:
                log_audit(conn, user["username"], "EXPORT_LARGE_SHEET", sheet_id)
        return {
            "sheet_id": sheet_id,
            "sheet_name": row["sheet_name"],
            "owner_id": row["owner_id"],
            "masked": masked,
            "rows": items,
        }

    @app.post("/api/v1/shares", status_code=201)
    def create_share(
        body: ShareCreateBody, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        if user["role"] not in WRITE_ROLES:
            raise _err(403, "ROLE_READ_ONLY", "readonly_guest 无权创建外部分享")
        with connect() as conn:
            doc = conn.execute(
                "SELECT * FROM documents WHERE doc_id = ? AND deleted = 0", (body.doc_id,)
            ).fetchone()
            if not doc:
                raise _err(404, "DOC_NOT_FOUND", "文档不存在")
            if user["role"] != "admin" and doc["owner_id"] != user["username"]:
                raise _err(403, "SHARE_CONFIDENTIAL_FORBIDDEN", "非文档所有者无权外发分享")
            if doc["visibility"] == "confidential" and not mut("share_confidential_allowed"):
                raise _err(403, "SHARE_CONFIDENTIAL_FORBIDDEN", "confidential 机密文档严禁创建公开分享链接")
            if doc["status"] != "published" and not mut("share_draft_allowed"):
                raise _err(409, "SHARE_DRAFT_FORBIDDEN", "仅已发布（published）文档允许创建分享链接")
            token = f"shr_{secrets.token_hex(8)}"
            expires_at = (datetime.now(UTC) + timedelta(hours=body.expires_in_hours)).isoformat()
            conn.execute(
                "INSERT INTO shares(share_token, doc_id, creator_id, expires_at, max_views, views_used, created_at) VALUES (?, ?, ?, ?, ?, 0, ?)",
                (token, body.doc_id, user["username"], expires_at, body.max_views, _now_iso()),
            )
        return {"share_token": token, "doc_id": body.doc_id, "expires_at": expires_at, "max_views": body.max_views}

    @app.get("/api/v1/quotas")
    def get_quotas(user: dict[str, str] = Depends(current_user)) -> dict[str, Any]:
        with connect() as conn:
            docs_used = conn.execute("SELECT COUNT(*) AS c FROM documents WHERE deleted = 0").fetchone()["c"]
            sheets_used = conn.execute("SELECT COUNT(*) AS c FROM sheets").fetchone()["c"]
        return {
            "tenant_user": user["username"],
            "documents_used": docs_used,
            "documents_limit": 10000,
            "daily_imports_used": sheets_used,
            "daily_imports_limit": 200,
        }

    @app.get("/api/v1/admin/audit-logs")
    def get_audit_logs(
        limit: int = Query(default=50, ge=1, le=200),
        user: dict[str, str] = Depends(current_user),
    ) -> dict[str, Any]:
        if user["role"] != "admin" and not mut("audit_logs_open"):
            raise _err(403, "ADMIN_ONLY", "仅 admin 角色可查询审计日志")
        with connect() as conn:
            rows = conn.execute(
                "SELECT * FROM audit_logs ORDER BY id DESC LIMIT ?", (limit,)
            ).fetchall()
        return {"logs": [dict(r) for r in rows]}

    @app.put("/api/v1/admin/system-flags")
    def put_system_flags(
        body: SystemFlagsBody, user: dict[str, str] = Depends(current_user)
    ) -> dict[str, Any]:
        if user["role"] != "admin":
            raise _err(403, "ADMIN_ONLY", "仅 admin 角色可修改全局运维配置")
        system_flags["maintenance_readonly"] = body.maintenance_readonly
        system_flags["max_import_rows"] = body.max_import_rows
        with connect() as conn:
            log_audit(conn, user["username"], "UPDATE_SYSTEM_FLAGS", json.dumps(system_flags))
        return {"system_flags": dict(system_flags)}

    @app.delete("/api/v1/test-support/cleanup/{run_prefix}")
    def cleanup_test_run_data(run_prefix: str) -> dict[str, Any]:
        """任务级测试数据标签强制 Teardown 清理端点。"""
        if not run_prefix.startswith("tp_run_"):
            raise _err(400, "INVALID_RUN_PREFIX", "清理前缀必须以 tp_run_ 开头")
        like_pat = f"{run_prefix}%"
        with connect() as conn:
            doc_ids = [
                r["doc_id"]
                for r in conn.execute(
                    "SELECT doc_id FROM documents WHERE run_tag = ? OR title LIKE ?",
                    (run_prefix, like_pat),
                ).fetchall()
            ]
            deleted_comments = 0
            deleted_shares = 0
            if doc_ids:
                placeholders = ",".join("?" for _ in doc_ids)
                deleted_comments = conn.execute(
                    f"DELETE FROM comments WHERE doc_id IN ({placeholders})", doc_ids
                ).rowcount
                deleted_shares = conn.execute(
                    f"DELETE FROM shares WHERE doc_id IN ({placeholders})", doc_ids
                ).rowcount
            deleted_docs = conn.execute(
                "DELETE FROM documents WHERE run_tag = ? OR title LIKE ?",
                (run_prefix, like_pat),
            ).rowcount
            deleted_sheets = conn.execute(
                "DELETE FROM sheets WHERE run_tag = ? OR sheet_name LIKE ?",
                (run_prefix, like_pat),
            ).rowcount
            deleted_idem = conn.execute(
                "DELETE FROM idempotency_records WHERE idem_key LIKE ?",
                (like_pat,),
            ).rowcount
        return {
            "run_prefix": run_prefix,
            "deleted_documents": deleted_docs,
            "deleted_sheets": deleted_sheets,
            "deleted_comments": deleted_comments,
            "deleted_shares": deleted_shares,
            "deleted_idempotency_keys": deleted_idem,
        }

    @app.get("/app", response_class=HTMLResponse)
    def render_workspace_ui(request: Request, token: str = Query(default="tok_member_a_01_seed")) -> str:
        """可交互的企业协作空间 Web 页面（支持 V1 标准版与 UI_REFACTOR_V2 改版双态渲染）。"""
        is_v2 = fault_state["ui_refactor_v2"]
        btn_new_doc = "创建协作空间文档" if is_v2 else "新建团队文档"
        btn_import = "批量上传表格" if is_v2 else "导入数据表"
        lbl_title = "空间文档名称" if is_v2 else "文档标题"
        btn_submit = "立即创建" if is_v2 else "确认保存"
        version_badge = "UI v2.0 视觉改版" if is_v2 else "UI v1.0 标准基线"

        return f"""<!doctype html>
<html lang="zh-CN">
<head>
  <meta charset="utf-8" />
  <meta name="viewport" content="width=device-width, initial-scale=1" />
  <title>协同文档与数据表中心 — Target App</title>
  <style>
    body {{ font-family: system-ui, -apple-system, sans-serif; margin: 0; background: #f6f7f9; color: #16181d; }}
    header {{ display: flex; justify-content: space-between; align-items: center; padding: 14px 24px; background: #fff; border-bottom: 1px solid #e2e5ec; }}
    .badge {{ padding: 4px 10px; border-radius: 999px; font-size: 12px; background: #eef2ff; color: #3730a3; font-weight: 600; }}
    main {{ max-width: 960px; margin: 24px auto; padding: 0 20px; }}
    .toolbar {{ display: flex; gap: 12px; margin-bottom: 18px; }}
    button {{ padding: 9px 16px; border-radius: 8px; border: 1px solid #d0d5dd; background: #fff; cursor: pointer; font-weight: 600; }}
    button.primary {{ background: #2563eb; color: #fff; border-color: #2563eb; }}
    .card {{ background: #fff; border: 1px solid #e2e5ec; border-radius: 12px; padding: 18px; margin-bottom: 16px; }}
    .form-row {{ display: grid; gap: 6px; margin-bottom: 12px; }}
    input, textarea, select {{ padding: 8px 10px; border: 1px solid #cbd5e1; border-radius: 6px; font: inherit; }}
    #status-banner {{ padding: 10px 14px; border-radius: 8px; background: #ecfdf5; color: #065f46; margin-bottom: 14px; display: none; }}
    ul#doc-list {{ list-style: none; padding: 0; margin: 0; display: grid; gap: 8px; }}
    ul#doc-list li {{ padding: 10px 12px; border: 1px solid #e5e7eb; border-radius: 8px; display: flex; justify-content: space-between; }}
  </style>
</head>
<body data-ui-version="{'v2' if is_v2 else 'v1'}">
  <header>
    <div>
      <strong>企业协同空间 · 被测业务靶机</strong>
      <span class="badge" id="ui-version-badge">{version_badge}</span>
    </div>
    <span id="current-token-hint" style="font-size:12px;color:#64748b">已连接业务 API</span>
  </header>
  <main>
    <section class="toolbar" aria-label="工作台主操作栏">
      <button type="button" class="primary" id="trigger-create-doc">{btn_new_doc}</button>
      <button type="button" id="trigger-import-sheet">{btn_import}</button>
    </section>

    <div id="status-banner" role="status" aria-live="polite"></div>

    <section id="create-panel" class="card" hidden aria-label="文档编辑面板">
      <form id="doc-form">
        <div class="form-row">
          <label for="doc-title-field">{lbl_title}</label>
          <input id="doc-title-field" name="title" required placeholder="输入文档名称" />
        </div>
        <div class="form-row">
          <label for="doc-vis-field">文档可见性</label>
          <select id="doc-vis-field" name="visibility">
            <option value="team">部门内可见 (team)</option>
            <option value="public">全员公开 (public)</option>
            <option value="confidential">高度机密 (confidential)</option>
          </select>
        </div>
        <div class="form-row">
          <label for="doc-content-field">文档正文</label>
          <textarea id="doc-content-field" name="content" rows="3">自动化回归验证内容</textarea>
        </div>
        <button type="submit" class="primary">{btn_submit}</button>
      </form>
    </section>

    <section class="card" aria-labelledby="doc-list-heading">
      <h2 id="doc-list-heading" style="font-size:16px;margin:0 0 12px">团队文档列表</h2>
      <ul id="doc-list"></ul>
    </section>
  </main>
  <script>
    const TOKEN = {json.dumps(token)};
    const panel = document.getElementById('create-panel');
    const banner = document.getElementById('status-banner');
    const listEl = document.getElementById('doc-list');

    async function refreshDocs() {{
      const res = await fetch('/api/v1/documents', {{ headers: {{ Authorization: 'Bearer ' + TOKEN }} }});
      if (!res.ok) return;
      const data = await res.json();
      listEl.innerHTML = '';
      for (const d of data.documents) {{
        const li = document.createElement('li');
        li.innerHTML = '<span>' + d.title + '</span><small>' + d.visibility + ' · v' + d.version + '</small>';
        listEl.appendChild(li);
      }}
    }}

    document.getElementById('trigger-create-doc').addEventListener('click', () => {{
      panel.hidden = false;
      document.getElementById('doc-title-field').focus();
    }});

    document.getElementById('doc-form').addEventListener('submit', async (e) => {{
      e.preventDefault();
      const title = document.getElementById('doc-title-field').value.trim();
      const visibility = document.getElementById('doc-vis-field').value;
      const content = document.getElementById('doc-content-field').value.trim() || '正文';
      const res = await fetch('/api/v1/documents', {{
        method: 'POST',
        headers: {{ 'Content-Type': 'application/json', Authorization: 'Bearer ' + TOKEN }},
        body: JSON.stringify({{ title, visibility, content }})
      }});
      const payload = await res.json();
      if (res.ok) {{
        banner.style.display = 'block';
        banner.textContent = '创建成功：' + payload.title + ' (' + payload.doc_id + ')';
        panel.hidden = true;
        await refreshDocs();
      }} else {{
        banner.style.display = 'block';
        banner.textContent = '提交失败：' + JSON.stringify(payload);
      }}
    }});

    refreshDocs();
  </script>
</body>
</html>"""

    return app


app = create_target_app()
