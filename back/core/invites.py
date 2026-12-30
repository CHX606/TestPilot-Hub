"""邀请链接：测试负责人生成，同事点开自己填名字、设密码就能加入（与 BitAgent 同一套做法）。

- 链接里的令牌只在生成时给一次，库里只存摘要：数据库或备份泄露了也拼不出链接；
- 会过期、能限次数、能随时作废；发链接的人被停用或不再是测试负责人，链接也跟着失效；
- 建账号和扣次数在同一个事务里：只能用一次的链接，两个人同时点也只有一个能进。
"""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
import hashlib
import re
import secrets
from typing import Any

from back.core.auth import ROLE_LEAD, HubAuth, hash_password

USERNAME = re.compile(r"^[A-Za-z0-9_.\-]{2,64}$")
GONE = "这个邀请链接已经失效（过期、用完或被作废），请找发给你的人重新要一个"

_USABLE = (
    "i.revoked_at = '' AND i.expires_at > ? AND (i.max_uses = 0 OR i.uses < i.max_uses) "
    f"AND u.role = '{ROLE_LEAD}' AND u.disabled_at IS NULL"
)


class InviteError(Exception):
    def __init__(self, message: str, status: int = 410) -> None:
        super().__init__(message)
        self.status = status


def _hash(token: str) -> str:
    return hashlib.sha256(token.encode()).hexdigest()


def _now() -> str:
    return datetime.now(UTC).isoformat()


class Invites:
    def __init__(self, auth: HubAuth) -> None:
        self._db = auth._db
        with self._db() as db:
            db.execute(
                """
                CREATE TABLE IF NOT EXISTS hub_invites (
                    invite_id TEXT PRIMARY KEY,
                    token_hash TEXT NOT NULL UNIQUE,
                    role TEXT NOT NULL,
                    max_uses INTEGER NOT NULL,
                    uses INTEGER NOT NULL DEFAULT 0,
                    created_by TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    expires_at TEXT NOT NULL,
                    revoked_at TEXT NOT NULL DEFAULT ''
                )
                """
            )

    def create(self, *, role: str, days: int, max_uses: int, actor_id: str) -> dict[str, Any]:
        """返回里的 token 只有这一次机会拿到。"""
        token, invite_id, now = secrets.token_urlsafe(24), f"inv_{secrets.token_hex(5)}", datetime.now(UTC)
        with self._db() as db:
            db.execute(
                "INSERT INTO hub_invites(invite_id, token_hash, role, max_uses, created_by, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?, ?)",
                (invite_id, _hash(token), role, max_uses, actor_id, now.isoformat(), (now + timedelta(days=days)).isoformat()),
            )
        return {"invite_id": invite_id, "token": token}

    def active(self) -> list[dict[str, Any]]:
        """还能用的链接。"""
        with self._db() as db:
            rows = db.execute(
                "SELECT i.invite_id, i.role, i.max_uses, i.uses, i.created_by, i.created_at, i.expires_at "
                f"FROM hub_invites i JOIN hub_users u ON u.user_id = i.created_by WHERE {_USABLE} ORDER BY i.created_at DESC",
                (_now(),),
            ).fetchall()
        return [dict(r) for r in rows]

    def revoke(self, invite_id: str) -> None:
        with self._db() as db:
            cur = db.execute("UPDATE hub_invites SET revoked_at = ? WHERE invite_id = ? AND revoked_at = ''", (_now(), invite_id))
        if not cur.rowcount:
            raise InviteError("这个链接已经作废了", 404)

    @staticmethod
    def _find(db: Any, token: str) -> dict[str, Any]:
        row = db.execute(
            f"SELECT i.*, u.display_name AS inviter FROM hub_invites i JOIN hub_users u ON u.user_id = i.created_by WHERE i.token_hash = ? AND {_USABLE}",
            (_hash(token), _now()),
        ).fetchone()
        if not row:
            raise InviteError(GONE)
        return dict(row)

    def look(self, token: str) -> dict[str, Any]:
        """没登录的人打开链接时看到的：谁邀请、什么角色。"""
        with self._db() as db:
            row = self._find(db, token)
        return {k: row[k] for k in ("role", "inviter", "expires_at")}

    def register(self, token: str, *, username: str, display_name: str, password: str) -> dict[str, Any]:
        username = username.strip()
        if not USERNAME.match(username):
            raise InviteError("账号只能用字母、数字、下划线、点和短横线，至少 2 位", 400)
        self.look(token)  # 链接无效就不用算密码摘要了
        digest = hash_password(password)
        with self._db() as db:
            db.execute("BEGIN IMMEDIATE")
            row = self._find(db, token)
            # 只差大小写也算重名：Wang 和 wang 同时存在，看记录时分不清是谁
            if db.execute("SELECT 1 FROM hub_users WHERE LOWER(user_id) = LOWER(?)", (username,)).fetchone():
                raise InviteError("这个账号名已经有人用了。如果就是你，直接登录就行；不是的话换一个名字", 409)
            db.execute(
                "INSERT INTO hub_users(user_id, display_name, role, password_hash, created_at) VALUES (?, ?, ?, ?, ?)",
                (username, display_name.strip() or username, row["role"], digest, _now()),
            )
            db.execute("UPDATE hub_invites SET uses = uses + 1 WHERE invite_id = ?", (row["invite_id"],))
        return {"user_id": username, "invited_by": row["created_by"], "role": row["role"]}
