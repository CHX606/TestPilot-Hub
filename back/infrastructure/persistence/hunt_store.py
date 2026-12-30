"""探索找 bug 的任务和发现的问题。和其他数据放在同一个库里。"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from datetime import UTC, datetime
import json
import re
import secrets
import sqlite3
from typing import Any

from back.workflows.hunt_words import compare, said

# OPEN 待确认 / CONFIRMED 已确认，等修 / FIXED 复测通过 / IGNORED 人说不是问题 / REJECTED 评审没采纳，可以捡回来
OPEN_STATES = ("OPEN", "CONFIRMED")
INTERRUPTED = "服务重启，这次没跑完，可以重新开始"


def _now() -> str:
    return datetime.now(UTC).isoformat()


NOT_MODULE = re.compile(r"^(api|rest|v\d+|\{.*|\d+|[0-9a-f]{8,}.*)$", re.I)


def module_of(d: dict[str, Any]) -> str:
    """问题属于哪个功能：看出错那一步的地址。接口取第一段有意义的，网页取最近打开的页面。"""
    bad = {str(x.get("step")) for x in d.get("failed") or []}
    steps = d.get("steps") or []
    at = next((i for i, s in enumerate(steps) if str(s.get("id")) in bad), len(steps) - 1)
    paths = [str(s.get("path") or "") for s in steps[: at + 1] if s.get("path") and (d.get("kind") != "web" or s.get("do") == "goto")]
    parts = [p for p in re.split(r"[/#?]", re.sub(r"\{\{.*?\}\}", "{}", paths[-1]) if paths else "") if p and not NOT_MODULE.match(p)]
    return parts[0] if parts else ("首页" if d.get("kind") == "web" else "其他")


class HuntStore:
    def __init__(self, hub_store: Any) -> None:
        self._connect = hub_store._connect
        with self._connect() as c:
            c.executescript("""
            CREATE TABLE IF NOT EXISTS bug_hunts (
                hunt_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, creator_id TEXT NOT NULL, focus TEXT NOT NULL DEFAULT '',
                depth TEXT NOT NULL DEFAULT 'normal', status TEXT NOT NULL, target_url TEXT NOT NULL, error TEXT NOT NULL DEFAULT '',
                events_json TEXT NOT NULL DEFAULT '[]', summary_json TEXT NOT NULL DEFAULT '{}', started_at TEXT NOT NULL, finished_at TEXT NOT NULL DEFAULT '');
            CREATE TABLE IF NOT EXISTS bug_findings (
                finding_id TEXT PRIMARY KEY, tenant_id TEXT NOT NULL, hunt_id TEXT NOT NULL, title TEXT NOT NULL, rule TEXT NOT NULL,
                severity TEXT NOT NULL, status TEXT NOT NULL DEFAULT 'OPEN', detail_json TEXT NOT NULL, note TEXT NOT NULL DEFAULT '',
                handled_by TEXT NOT NULL DEFAULT '', created_at TEXT NOT NULL, checked_at TEXT NOT NULL DEFAULT '', updated_at TEXT NOT NULL);
            CREATE INDEX IF NOT EXISTS idx_findings_tenant ON bug_findings(tenant_id, status, created_at);
            CREATE TABLE IF NOT EXISTS bug_shots (finding_id TEXT PRIMARY KEY, image BLOB NOT NULL);
            CREATE TABLE IF NOT EXISTS bug_stash (hunt_id TEXT NOT NULL, kind TEXT NOT NULL, bug_json TEXT NOT NULL, image BLOB);
            """)
            # 旧库补列
            if "kind" not in {r["name"] for r in c.execute("PRAGMA table_info(bug_hunts)").fetchall()}:
                c.execute("ALTER TABLE bug_hunts ADD COLUMN kind TEXT NOT NULL DEFAULT 'api'")
            if "owner" not in {r["name"] for r in c.execute("PRAGMA table_info(bug_findings)").fetchall()}:
                c.execute("ALTER TABLE bug_findings ADD COLUMN owner TEXT NOT NULL DEFAULT ''")

    # ----- 任务 -----

    def start(self, *, tenant_id: str, creator_id: str, focus: str, depth: str, target_url: str, kind: str = "api") -> str | None:
        """同一个系统同时只跑一个，不然两边互相改数据会误报。已经有在跑的返回 None。"""
        hid = f"hunt_{secrets.token_hex(5)}"
        with self._connect() as c:
            cur = c.execute(
                "INSERT INTO bug_hunts(hunt_id, tenant_id, creator_id, focus, depth, kind, status, target_url, started_at) "
                "SELECT ?, ?, ?, ?, ?, ?, 'RUNNING', ?, ? WHERE NOT EXISTS (SELECT 1 FROM bug_hunts WHERE tenant_id = ? AND status = 'RUNNING')",
                (hid, tenant_id, creator_id, focus, depth, kind, target_url, _now(), tenant_id),
            )
        return hid if cur.rowcount == 1 else None

    def event(self, hunt_id: str, text: str) -> None:
        with self._connect() as c:
            row = c.execute("SELECT events_json FROM bug_hunts WHERE hunt_id = ?", (hunt_id,)).fetchone()
            if row:
                events = [*json.loads(row["events_json"]), {"at": _now(), "text": text[:300]}][-200:]
                c.execute("UPDATE bug_hunts SET events_json = ? WHERE hunt_id = ?", (json.dumps(events, ensure_ascii=False), hunt_id))

    def finish(self, hunt_id: str, *, status: str, summary: dict[str, Any] | None = None, error: str = "") -> None:
        with self._connect() as c:
            c.execute("UPDATE bug_hunts SET status = ?, summary_json = ?, error = ?, finished_at = ? WHERE hunt_id = ? AND status = 'RUNNING'",
                      (status, json.dumps(summary or {}, ensure_ascii=False), error[:500], _now(), hunt_id))
            if status != "FAILED":  # 正常结束的已经评审入库，用不着了
                c.execute("DELETE FROM bug_stash WHERE hunt_id = ?", (hunt_id,))

    def close_interrupted(self) -> list[dict[str, Any]]:
        """后端重启后，上次没跑完的标成中断，否则会一直占着不能再开。返回这些任务。"""
        with self._connect() as c:
            rows = [dict(r) for r in c.execute("SELECT hunt_id, creator_id, tenant_id FROM bug_hunts WHERE status = 'RUNNING'").fetchall()]
            c.execute("UPDATE bug_hunts SET status = 'FAILED', error = ?, finished_at = ? WHERE status = 'RUNNING'", (INTERRUPTED, _now()))
        return [{**r, "error": INTERRUPTED} for r in rows]

    def stash(self, hunt_id: str, bug: dict[str, Any], *, kind: str, shot: bytes | None = None) -> None:
        """复现了就先存着，等评审完再正式入库。跑十几分钟，断了不能全没了。"""
        with self._connect() as c:
            c.execute("INSERT INTO bug_stash(hunt_id, kind, bug_json, image) VALUES (?, ?, ?, ?)", (hunt_id, kind, json.dumps(bug, ensure_ascii=False), shot))

    def rescue(self, tenant_id: str, hunt_id: str) -> int:
        """没跑完的任务里已经复现的，标成要人工确认，放进看板。返回几个。"""
        with self._connect() as c:
            rows = c.execute("SELECT * FROM bug_stash WHERE hunt_id = ?", (hunt_id,)).fetchall()
            c.execute("DELETE FROM bug_stash WHERE hunt_id = ?", (hunt_id,))
        for r in rows:
            bug = {**json.loads(r["bug_json"]), "unsure": True, "reason": "需要人工确认：这次没跑完，还没有评审过，可能有重复"}
            self.add(tenant_id=tenant_id, hunt_id=hunt_id, bug=bug, kind=r["kind"], shot=r["image"])
        return len(rows)

    @staticmethod
    def _hunt(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        return {**d, "events": json.loads(d.pop("events_json")), "summary": json.loads(d.pop("summary_json"))}

    def get(self, hunt_id: str) -> dict[str, Any] | None:
        with self._connect() as c:
            row = c.execute("SELECT * FROM bug_hunts WHERE hunt_id = ?", (hunt_id,)).fetchone()
        return self._hunt(row) if row else None

    def list(self, tenant_id: str, limit: int = 20) -> list[dict[str, Any]]:
        with self._connect() as c:
            rows = c.execute("SELECT * FROM bug_hunts WHERE tenant_id = ? ORDER BY started_at DESC LIMIT ?", (tenant_id, limit)).fetchall()
        return [self._hunt(r) for r in rows]

    # ----- 发现的问题 -----

    def add(self, *, tenant_id: str, hunt_id: str, bug: dict[str, Any], kind: str = "api", shot: bytes | None = None, status: str = "OPEN") -> str:
        fid = f"BUG-{secrets.token_hex(3).upper()}"
        detail = {k: bug.get(k) for k in ("steps", "checks", "failed", "trace", "lens", "reproduced", "reason", "suggestion", "impact", "unsure", "twins", "code")} | {"kind": kind}
        with self._connect() as c:
            c.execute(
                "INSERT INTO bug_findings(finding_id, tenant_id, hunt_id, title, rule, severity, detail_json, created_at, checked_at, updated_at, status) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
                (fid, tenant_id, hunt_id, bug["title"], bug.get("rule") or "", bug.get("severity") or "major", json.dumps(detail, ensure_ascii=False), _now(), _now(), _now(), status),
            )
        if shot:
            self.save_shot(fid, shot)
        return fid

    def save_shot(self, finding_id: str, image: bytes) -> None:
        with self._connect() as c:
            c.execute("INSERT OR REPLACE INTO bug_shots(finding_id, image) VALUES (?, ?)", (finding_id, image))

    def shot(self, finding_id: str) -> bytes | None:
        with self._connect() as c:
            row = c.execute("SELECT image FROM bug_shots WHERE finding_id = ?", (finding_id,)).fetchone()
        return bytes(row["image"]) if row else None

    @staticmethod
    def _finding(row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        empty = {"kind": "api", "log": [], "twins": [], "impact": "", "unsure": False, "code": None, "in_regression": False}
        full = {**empty, **d, **{k: v for k, v in json.loads(d.pop("detail_json")).items() if v is not None}}
        full.pop("detail_json", None)
        full["failed"] = [{**x, "said": said(x)} for x in full.get("failed") or []]
        return {**full, "module": module_of(full)}

    def finding(self, finding_id: str) -> dict[str, Any] | None:
        with self._connect() as c:
            row = c.execute("SELECT * FROM bug_findings WHERE finding_id = ?", (finding_id,)).fetchone()
        return self._finding(row) if row else None

    def findings(self, tenant_id: str, *, statuses: tuple[str, ...] = (), limit: int = 200) -> list[dict[str, Any]]:
        """没修好的一条不少地全给，limit 只限制已经处理完的：不然攒多了，还没修的会悄悄从看板上消失。"""
        sql, args = "SELECT * FROM bug_findings WHERE tenant_id = ?", [tenant_id]
        if statuses:
            sql += f" AND status IN ({','.join('?' * len(statuses))})"
            args += list(statuses)
        live = f"status IN {OPEN_STATES}"
        sql += (f" ORDER BY {live} DESC, CASE severity WHEN 'critical' THEN 0 WHEN 'major' THEN 1 ELSE 2 END, created_at DESC"
                f" LIMIT ? + (SELECT COUNT(*) FROM bug_findings WHERE tenant_id = ? AND {live})")
        with self._connect() as c:
            return [self._finding(r) for r in c.execute(sql, (*args, limit, tenant_id)).fetchall()]

    @contextmanager
    def _editing(self, finding_id: str) -> Iterator[tuple[sqlite3.Connection, sqlite3.Row, dict[str, Any]]]:
        """先拿到写锁再读：复测要跑几分钟，期间别人改的状态、指派和记录不能被旧内容盖掉。"""
        with self._connect() as c:
            c.execute("BEGIN IMMEDIATE")
            row = c.execute("SELECT * FROM bug_findings WHERE finding_id = ?", (finding_id,)).fetchone()
            detail = json.loads(row["detail_json"])
            yield c, row, detail
            c.execute("UPDATE bug_findings SET detail_json = ?, updated_at = ? WHERE finding_id = ?", (json.dumps(detail, ensure_ascii=False), _now(), finding_id))

    @staticmethod
    def _log(detail: dict[str, Any], **entry: Any) -> None:
        detail["log"] = [*(detail.get("log") or []), {"at": _now(), **entry}][-50:]

    def assign(self, finding_id: str, owner: str, *, by: str) -> None:
        with self._editing(finding_id) as (c, _, detail):
            self._log(detail, by=by, what="owner", to=owner)
            c.execute("UPDATE bug_findings SET owner = ? WHERE finding_id = ?", (owner, finding_id))

    def set_status(self, finding_id: str, status: str, *, by: str = "", note: str = "") -> None:
        with self._editing(finding_id) as (c, row, detail):
            if status != row["status"] or note:  # 谁在什么时候改成了什么
                self._log(detail, by=by, what="status", to=status, note=note)
            c.execute(
                "UPDATE bug_findings SET status = ?, note = CASE WHEN ? <> '' THEN ? ELSE note END, "
                "handled_by = CASE WHEN ? <> '' THEN ? ELSE handled_by END WHERE finding_id = ?", (status, note, note, by, by, finding_id))

    def set_regression(self, finding_id: str, on: bool, *, by: str) -> None:
        with self._editing(finding_id) as (_, _, detail):
            if on != bool(detail.get("in_regression")):
                self._log(detail, by=by, what="regression", to="on" if on else "off")
            detail["in_regression"] = on

    def in_regression(self, tenant_id: str) -> list[dict[str, Any]]:
        """加进回归的。后来说不算问题的不跑，重新打开就又算上。"""
        return [f for f in self.findings(tenant_id, statuses=(*OPEN_STATES, "FIXED"), limit=1000) if f["in_regression"]]

    def save_code(self, finding_id: str, code: dict[str, Any]) -> None:
        with self._editing(finding_id) as (_, _, detail):
            detail["code"] = {**code, "at": _now(), "tokens": code.get("tokens", 0) + ((detail.get("code") or {}).get("tokens") or 0)}

    def save_check(self, f: dict[str, Any], got: dict[str, Any], *, by: str) -> str:
        """记下一次复测：还在、修好了，还是步骤跑不下去；连同前后各看到什么。返回新的状态。

        人已经说了不算问题的，复测多少次都不改：机器只管现象还在不在，算不算问题由人定。"""
        with self._editing(f["finding_id"]) as (c, row, detail):
            now = row["status"]  # 用现在的状态，不用复测开始前的
            status = now if got["error"] or now not in {*OPEN_STATES, "FIXED"} else "FIXED" if not got["failed"] else "OPEN" if now == "FIXED" else now
            seen_as = "FIXED" if not got["failed"] else status if status in OPEN_STATES else "OPEN"
            if got["error"]:
                self._log(detail, by=by, what="check", to="ERROR", note=got["error"])
            else:
                was, seen = compare(f["failed"], got["failed"])
                if twin := got.get("twin"):  # 主问题好了，是并进来的还在：说清是哪条，主问题的证据不动，免得标题和步骤对不上
                    seen = f"并进来的「{twin}」没修好：{said(got['failed'][0])}"
                else:
                    detail["trace"], detail["failed"] = got["trace"], got["failed"] or detail.get("failed")
                note = f"并进来的{'、'.join(f'「{t}」' for t in got['unsure'])}没法重放，没有核对" if got.get("unsure") else ""
                self._log(detail, by=by, what="check", to=seen_as, note=note, was=was, now=seen)
            c.execute("UPDATE bug_findings SET status = ?, checked_at = ? WHERE finding_id = ?", (status, _now(), f["finding_id"]))
        return status

    def tokens(self, tenant_id: str) -> int:
        """找 bug 和看代码一共用了多少 Token。"""
        with self._connect() as c:
            hunts = c.execute("SELECT COALESCE(SUM(json_extract(summary_json, '$.tokens')), 0) FROM bug_hunts WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
            code = c.execute("SELECT COALESCE(SUM(json_extract(detail_json, '$.code.tokens')), 0) FROM bug_findings WHERE tenant_id = ?", (tenant_id,)).fetchone()[0]
        return int(hunts) + int(code)
