"""账号、登录会话、站内提醒与安全日志（与 BitAgent 同一套做法）。

- 两种角色：lead（测试负责人，可评审套件、采纳脚本修复、发布团队经验、切换演示开关、管理账号）
  和 tester（测试工程师，可生成套件、运行回归、分析失败、记经验）；
- 密码用 PBKDF2-SHA256 加随机盐存储；会话令牌只存 SHA-256，可过期、可退出；
- 同一账号连续输错 5 次锁定 5 分钟（次数记在库里，重启不清零）；
- 账号可停用：停用后所有登录立即失效、不能再登录；
- 站内提醒：待评审的套件、评审结果、待采纳的脚本修复；
- 安全日志：登录、退出、账号操作、评审与采纳。
"""

from __future__ import annotations

from contextlib import contextmanager
from datetime import UTC, datetime, timedelta
import hashlib
import hmac
import json
import os
from pathlib import Path
import secrets
import sqlite3
from typing import Any, Iterator

PBKDF2_ROUNDS = 200_000
SESSION_TTL = timedelta(hours=12)
MAX_FAILURES = 5
LOCKOUT_SECONDS = 300

HOT_INDEXES = [
    ("idx_hub_sessions_user", "hub_sessions(user_id)"),
    ("idx_hub_sessions_expires", "hub_sessions(expires_at)"),
    ("idx_hub_failures_user", "hub_auth_failures(username, failed_at)"),
    ("idx_hub_events_time", "hub_security_events(created_at)"),
    ("idx_hub_notes_user", "hub_notifications(user_id, created_at)"),
    ("idx_hub_notes_ref", "hub_notifications(kind, ref_id)"),
    ("idx_hub_notes_read", "hub_notifications(read_at, created_at)"),
    ("idx_hub_identities_user", "hub_identities(user_id)"),
    ("idx_hub_sso_expires", "hub_sso_states(expires_at)"),
]


def _days(name: str, default: int) -> int:
    try:
        return max(1, int(os.getenv(name, "").strip() or default))
    except ValueError:
        return default


ROLE_LEAD = "lead"
ROLE_TESTER = "tester"
ROLES = {ROLE_LEAD, ROLE_TESTER}

# 演示团队：用户 ID 与前端、历史数据里的 creator_id / owner_id 保持一致
DEMO_USERS: list[tuple[str, str, str]] = [
    ("qa_lead_zhou", "周", ROLE_LEAD),
    ("qa_lin", "林", ROLE_TESTER),
    ("qa_chen", "陈", ROLE_TESTER),
    ("qa_alice", "Alice", ROLE_TESTER),
    ("qa_bob", "Bob", ROLE_TESTER),
]


class AuthError(Exception):
    def __init__(self, message: str, *, status: int = 401) -> None:
        super().__init__(message)
        self.status = status


def hash_password(password: str, *, rounds: int = PBKDF2_ROUNDS) -> str:
    salt = secrets.token_bytes(16)
    digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), salt, rounds)
    return f"pbkdf2_sha256${rounds}${salt.hex()}${digest.hex()}"


def verify_password(password: str, stored: str) -> bool:
    try:
        algo, rounds_s, salt_hex, digest_hex = stored.split("$")
        if algo != "pbkdf2_sha256":
            return False
        digest = hashlib.pbkdf2_hmac("sha256", password.encode("utf-8"), bytes.fromhex(salt_hex), int(rounds_s))
        return hmac.compare_digest(digest.hex(), digest_hex)
    except (ValueError, TypeError):
        return False


def _token_hash(token: str) -> str:
    return hashlib.sha256(token.encode("utf-8")).hexdigest()


def csrf_for(token: str) -> str:
    """防伪造校验值：由会话令牌算出，页面在修改类请求里回传。"""
    return hashlib.sha256(f"csrf:{token}".encode()).hexdigest()[:40]


def _now() -> str:
    return datetime.now(UTC).isoformat()


class HubAuth:
    def __init__(self, db_path: str | Path) -> None:
        self.db_path = Path(db_path)
        self.db_path.parent.mkdir(parents=True, exist_ok=True)
        with self._db() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_users (
                    user_id TEXT PRIMARY KEY,
                    display_name TEXT NOT NULL,
                    role TEXT NOT NULL,
                    password_hash TEXT,
                    created_at TEXT NOT NULL
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_sessions (
                    token_hash TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked INTEGER NOT NULL DEFAULT 0
                )
                """
            )
            db.execute("CREATE TABLE IF NOT EXISTS hub_auth_failures (username TEXT NOT NULL, failed_at TEXT NOT NULL)")
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_security_events (
                    event_id TEXT PRIMARY KEY,
                    created_at TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    outcome TEXT NOT NULL,
                    user_id TEXT NOT NULL DEFAULT '',
                    ip TEXT NOT NULL DEFAULT '',
                    target TEXT NOT NULL DEFAULT '',
                    detail_json TEXT NOT NULL DEFAULT '{}'
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_notifications (
                    notification_id TEXT PRIMARY KEY,
                    user_id TEXT NOT NULL,
                    kind TEXT NOT NULL,
                    ref_id TEXT NOT NULL DEFAULT '',
                    title TEXT NOT NULL,
                    body TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    read_at TEXT
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_identities (
                    issuer TEXT NOT NULL,
                    subject TEXT NOT NULL,
                    user_id TEXT NOT NULL,
                    email TEXT NOT NULL DEFAULT '',
                    created_at TEXT NOT NULL,
                    PRIMARY KEY (issuer, subject)
                )
                """
            )
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_sso_states (
                    state TEXT PRIMARY KEY,
                    nonce TEXT NOT NULL,
                    verifier TEXT NOT NULL,
                    next_path TEXT NOT NULL,
                    expires_at TEXT NOT NULL
                )
                """
            )
            # 旧库补列
            cols = {r["name"] for r in db.execute("PRAGMA table_info(hub_users)").fetchall()}
            if "disabled_at" not in cols:
                db.execute("ALTER TABLE hub_users ADD COLUMN disabled_at TEXT")
            if "guide_json" not in cols:
                db.execute("ALTER TABLE hub_users ADD COLUMN guide_json TEXT NOT NULL DEFAULT '{}'")
            scols = {r["name"] for r in db.execute("PRAGMA table_info(hub_sessions)").fetchall()}
            if "created_at" not in scols:
                db.execute("ALTER TABLE hub_sessions ADD COLUMN created_at TEXT NOT NULL DEFAULT ''")
            for name, target in HOT_INDEXES:
                db.execute(f"CREATE INDEX IF NOT EXISTS {name} ON {target}")
            db.execute("PRAGMA journal_mode=WAL")  # 读写互不阻塞，设置一次就记在库文件里

    @contextmanager
    def _db(self) -> Iterator[sqlite3.Connection]:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        try:
            with conn:
                yield conn
        finally:
            conn.close()

    def purge_expired(self) -> dict[str, int]:
        """清理过期数据：失效登录、旧安全日志、已读旧提醒、过期的统一登录记录和失败计数。

        保留天数：TESTPILOT_SECURITY_LOG_DAYS（默认 180）、TESTPILOT_NOTIFICATION_DAYS（默认 90）。
        """
        now = datetime.now(UTC)
        ago = lambda days: (now - timedelta(days=days)).isoformat()  # noqa: E731
        steps = [
            ("hub_sessions", "DELETE FROM hub_sessions WHERE expires_at < ?", (now.isoformat(),)),
            ("hub_security_events", "DELETE FROM hub_security_events WHERE created_at < ?",
             (ago(_days("TESTPILOT_SECURITY_LOG_DAYS", 180)),)),
            ("hub_notifications", "DELETE FROM hub_notifications WHERE read_at IS NOT NULL AND created_at < ?",
             (ago(_days("TESTPILOT_NOTIFICATION_DAYS", 90)),)),
            ("hub_sso_states", "DELETE FROM hub_sso_states WHERE expires_at < ?", (now.isoformat(),)),
            ("hub_auth_failures", "DELETE FROM hub_auth_failures WHERE failed_at < ?", (ago(1),)),
        ]
        counts: dict[str, int] = {}
        with self._db() as db:
            for table, sql, args in steps:
                counts[table] = db.execute(sql, args).rowcount
        if any(counts.values()):
            self.record_event("maintenance.purge", detail=counts)
        return counts

    # ----- 账号 -----

    def upsert_user(self, user_id: str, display_name: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        with self._db() as db:
            db.execute(
                """
                INSERT INTO hub_users(user_id, display_name, role, created_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(user_id) DO UPDATE SET display_name = excluded.display_name, role = excluded.role
                """,
                (user_id, display_name, role, _now()),
            )

    def set_password(self, user_id: str, password: str) -> None:
        if len(password) < 8:
            raise ValueError("密码至少 8 位")
        with self._db() as db:
            cur = db.execute("UPDATE hub_users SET password_hash = ? WHERE user_id = ?", (hash_password(password), user_id))
            if cur.rowcount == 0:
                raise ValueError(f"用户不存在：{user_id}")

    def seed_demo_team(self, password: str | None) -> None:
        """补齐演示团队账号；给了初始密码时，只为还没有密码的演示账号设置。"""
        for uid, name, role in DEMO_USERS:
            with self._db() as db:
                exists = db.execute("SELECT 1 FROM hub_users WHERE user_id = ?", (uid,)).fetchone()
            if not exists:
                self.upsert_user(uid, name, role)
        if password:
            demo = [u[0] for u in DEMO_USERS]
            with self._db() as db:
                rows = db.execute(
                    f"SELECT user_id FROM hub_users WHERE password_hash IS NULL AND user_id IN ({','.join('?' * len(demo))})",
                    demo,
                ).fetchall()
            for r in rows:
                self.set_password(str(r["user_id"]), password)

    def get_user(self, user_id: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute(
                "SELECT user_id, display_name, role, disabled_at FROM hub_users WHERE user_id = ?", (user_id,)
            ).fetchone()
        return dict(row) if row else None

    def list_users(self) -> list[dict[str, Any]]:
        with self._db() as db:
            rows = db.execute(
                """
                SELECT u.user_id, u.display_name, u.role, u.disabled_at, u.created_at,
                       CASE WHEN u.password_hash IS NULL THEN 'sso' ELSE 'password' END AS auth_source,
                       (SELECT MAX(s.created_at) FROM hub_sessions s WHERE s.user_id = u.user_id) AS last_login_at
                FROM hub_users u ORDER BY u.disabled_at IS NOT NULL, u.role, u.user_id
                """
            ).fetchall()
        return [{**dict(r), "disabled": r["disabled_at"] is not None, "last_login_at": r["last_login_at"] or None} for r in rows]

    def active_leads(self) -> list[str]:
        with self._db() as db:
            rows = db.execute("SELECT user_id FROM hub_users WHERE role = ? AND disabled_at IS NULL", (ROLE_LEAD,)).fetchall()
        return [str(r["user_id"]) for r in rows]

    def set_role(self, user_id: str, role: str) -> None:
        if role not in ROLES:
            raise ValueError(f"未知角色：{role}")
        with self._db() as db:
            db.execute("UPDATE hub_users SET role = ? WHERE user_id = ?", (role, user_id))

    def set_disabled(self, user_id: str, disabled: bool) -> None:
        with self._db() as db:
            db.execute("UPDATE hub_users SET disabled_at = ? WHERE user_id = ?", (_now() if disabled else None, user_id))
            if disabled:
                db.execute("UPDATE hub_sessions SET revoked = 1 WHERE user_id = ?", (user_id,))

    def revoke_user_sessions(self, user_id: str) -> None:
        with self._db() as db:
            db.execute("UPDATE hub_sessions SET revoked = 1 WHERE user_id = ?", (user_id,))

    def has_password(self, user_id: str) -> bool:
        with self._db() as db:
            row = db.execute("SELECT password_hash FROM hub_users WHERE user_id = ?", (user_id,)).fetchone()
        return bool(row and row["password_hash"])

    def change_password(self, user_id: str, old: str, new: str, *, keep_token: str) -> None:
        """本人改密码。改完别处的登录都失效，当前这个保留。原密码输错和登录输错一样计次、会锁定。"""
        if self._locked(user_id):
            raise AuthError("密码错误次数过多，请 5 分钟后再试", status=429)
        with self._db() as db:
            row = db.execute("SELECT password_hash FROM hub_users WHERE user_id = ?", (user_id,)).fetchone()
        if not row or not row["password_hash"]:
            raise AuthError("你用的是公司账号，密码请在公司统一登录处修改", status=400)
        if not verify_password(old, str(row["password_hash"])):
            self._record_failure(user_id)
            raise AuthError("原密码不对", status=400)
        self.set_password(user_id, new)
        with self._db() as db:
            db.execute("DELETE FROM hub_auth_failures WHERE username = ?", (user_id,))
            db.execute("UPDATE hub_sessions SET revoked = 1 WHERE user_id = ? AND token_hash <> ?", (user_id, _token_hash(keep_token)))

    # ----- 新手引导：看过哪几段 -----

    def guide(self, user_id: str) -> dict[str, Any]:
        with self._db() as db:
            row = db.execute("SELECT guide_json FROM hub_users WHERE user_id = ?", (user_id,)).fetchone()
        saved = json.loads(row["guide_json"]) if row else {}
        return {"done": saved.get("done", []), "off": bool(saved.get("off"))}

    def save_guide(self, user_id: str, done: list[str], off: bool | None) -> dict[str, Any]:
        old = self.guide(user_id)
        new = {"done": sorted({*old["done"], *(d[:40] for d in done)})[:50], "off": old["off"] if off is None else off}
        with self._db() as db:
            db.execute("UPDATE hub_users SET guide_json = ? WHERE user_id = ?", (json.dumps(new), user_id))
        return new

    # ----- 公司统一登录 -----

    def get_identity(self, issuer: str, subject: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM hub_identities WHERE issuer = ? AND subject = ?", (issuer, subject)).fetchone()
        return dict(row) if row else None

    def identity_of_user(self, user_id: str, issuer: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("SELECT * FROM hub_identities WHERE user_id = ? AND issuer = ?", (user_id, issuer)).fetchone()
        return dict(row) if row else None

    def link_identity(self, issuer: str, subject: str, user_id: str, email: str) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO hub_identities(issuer, subject, user_id, email, created_at) VALUES (?, ?, ?, ?, ?)",
                (issuer, subject, user_id, email, _now()),
            )

    def put_sso_state(self, state: str, *, nonce: str, verifier: str, next_path: str, expires_at: str) -> None:
        with self._db() as db:
            db.execute("DELETE FROM hub_sso_states WHERE expires_at < ?", (_now(),))
            db.execute(
                "INSERT INTO hub_sso_states(state, nonce, verifier, next_path, expires_at) VALUES (?, ?, ?, ?, ?)",
                (state, nonce, verifier, next_path, expires_at),
            )

    def pop_sso_state(self, state: str) -> dict[str, Any] | None:
        with self._db() as db:
            row = db.execute("DELETE FROM hub_sso_states WHERE state = ? RETURNING *", (state,)).fetchone()
        return dict(row) if row else None

    # ----- 登录 -----

    def _locked(self, username: str) -> bool:
        since = (datetime.now(UTC) - timedelta(seconds=LOCKOUT_SECONDS)).isoformat()
        with self._db() as db:
            n = db.execute(
                "SELECT COUNT(*) AS n FROM hub_auth_failures WHERE username = ? AND failed_at >= ?", (username, since)
            ).fetchone()["n"]
        return int(n) >= MAX_FAILURES

    def _record_failure(self, username: str) -> None:
        with self._db() as db:
            db.execute("INSERT INTO hub_auth_failures(username, failed_at) VALUES (?, ?)", (username, _now()))

    def login(self, username: str, password: str) -> tuple[str, dict[str, Any]]:
        username = username.strip()
        if self._locked(username):
            raise AuthError("密码错误次数过多，请 5 分钟后再试", status=429)
        with self._db() as db:
            row = db.execute("SELECT * FROM hub_users WHERE user_id = ?", (username,)).fetchone()
        if not row or not row["password_hash"] or not verify_password(password, str(row["password_hash"])):
            self._record_failure(username)
            raise AuthError("用户名或密码不正确")
        if row["disabled_at"]:
            raise AuthError("账号已停用，请联系测试负责人", status=403)
        with self._db() as db:
            db.execute("DELETE FROM hub_auth_failures WHERE username = ?", (username,))
        return self.issue_session(str(row["user_id"])), {
            "user_id": row["user_id"], "display_name": row["display_name"], "role": row["role"],
        }

    def issue_session(self, user_id: str) -> str:
        token = secrets.token_urlsafe(32)
        expires = (datetime.now(UTC) + SESSION_TTL).isoformat()
        with self._db() as db:
            db.execute(
                "INSERT INTO hub_sessions(token_hash, user_id, expires_at, revoked, created_at) VALUES (?, ?, ?, 0, ?)",
                (_token_hash(token), user_id, expires, _now()),
            )
        return token

    def logout(self, token: str) -> None:
        with self._db() as db:
            db.execute("UPDATE hub_sessions SET revoked = 1 WHERE token_hash = ?", (_token_hash(token),))

    def resolve(self, token: str) -> dict[str, Any]:
        if not token:
            raise AuthError("请先登录")
        with self._db() as db:
            sess = db.execute("SELECT * FROM hub_sessions WHERE token_hash = ?", (_token_hash(token),)).fetchone()
        if not sess or int(sess["revoked"]):
            raise AuthError("登录已失效，请重新登录")
        if datetime.fromisoformat(str(sess["expires_at"])) <= datetime.now(UTC):
            raise AuthError("登录已过期，请重新登录")
        user = self.get_user(str(sess["user_id"]))
        if not user:
            raise AuthError("账号不存在")
        if user.get("disabled_at"):
            raise AuthError("账号已停用，请联系测试负责人")
        user.pop("disabled_at", None)
        return user

    # ----- 安全日志 -----

    def record_event(
        self, kind: str, *, outcome: str = "ok", user_id: str = "", ip: str = "", target: str = "",
        detail: dict[str, Any] | None = None,
    ) -> None:
        with self._db() as db:
            db.execute(
                "INSERT INTO hub_security_events(event_id, created_at, kind, outcome, user_id, ip, target, detail_json) "
                "VALUES (?, ?, ?, ?, ?, ?, ?, ?)",
                (f"se_{secrets.token_hex(8)}", _now(), kind, outcome, user_id[:120], ip[:64], target[:200],
                 json.dumps(detail or {}, ensure_ascii=False)[:2000]),
            )

    def list_events(self, *, kinds: list[str] | None = None, outcome: str = "", limit: int = 100) -> list[dict[str, Any]]:
        where, params = [], []
        if kinds:
            where.append(f"kind IN ({','.join('?' * len(kinds))})")
            params += kinds
        if outcome:
            where.append("outcome = ?")
            params.append(outcome)
        sql = "SELECT * FROM hub_security_events" + (" WHERE " + " AND ".join(where) if where else "")
        sql += " ORDER BY created_at DESC LIMIT ?"
        with self._db() as db:
            rows = db.execute(sql, (*params, limit)).fetchall()
        out = []
        for r in rows:
            d = dict(r)
            d["detail"] = json.loads(d.pop("detail_json") or "{}")
            out.append(d)
        return out

    # ----- 站内提醒 -----

    def notify(self, user_ids: list[str], *, kind: str, title: str, body: str = "", ref_id: str = "") -> int:
        users = sorted(set(u for u in user_ids if u))
        with self._db() as db:
            for u in users:
                db.execute(
                    "INSERT INTO hub_notifications(notification_id, user_id, kind, ref_id, title, body, created_at) "
                    "VALUES (?, ?, ?, ?, ?, ?, ?)",
                    (f"nt_{secrets.token_hex(6)}", u, kind, ref_id, title[:200], body[:500], _now()),
                )
        return len(users)

    def list_notifications(self, user_id: str, limit: int = 30) -> dict[str, Any]:
        with self._db() as db:
            rows = db.execute(
                "SELECT * FROM hub_notifications WHERE user_id = ? ORDER BY created_at DESC LIMIT ?", (user_id, limit)
            ).fetchall()
            unread = db.execute(
                "SELECT COUNT(*) AS n FROM hub_notifications WHERE user_id = ? AND read_at IS NULL", (user_id,)
            ).fetchone()["n"]
        return {"items": [dict(r) for r in rows], "unread": int(unread)}

    def mark_read(self, user_id: str, ids: list[str] | None = None) -> None:
        with self._db() as db:
            if ids:
                db.execute(
                    f"UPDATE hub_notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL "
                    f"AND notification_id IN ({','.join('?' * len(ids))})",
                    (_now(), user_id, *ids),
                )
            else:
                db.execute(
                    "UPDATE hub_notifications SET read_at = ? WHERE user_id = ? AND read_at IS NULL", (_now(), user_id)
                )

    def resolve_notifications(self, *, kind: str, ref_id: str) -> None:
        """某件事有了结论：其他人那里同一件事的待办提醒自动变已读。"""
        with self._db() as db:
            db.execute(
                "UPDATE hub_notifications SET read_at = ? WHERE kind = ? AND ref_id = ? AND read_at IS NULL",
                (_now(), kind, ref_id),
            )
