"""TestPilot Hub 核心持久化存储层（SQLite WAL + 乐观锁 CAS + 三层资产治理）。

承载：
1. 测试套件与版本历史（personal_draft -> pending_review -> team_mainline，支持一键冻结与按版本回滚）；
2. 零模型确定性回归运行记录（记录精确耗时、退出码、HTTP 报文快照、Playwright 无障碍树快照与数据清理凭证）；
3. 真实系统缺陷单（REAL_BUG 分流产物，严禁篡改脚本掩盖真故障）；
4. AI 自愈补丁提案（SCRIPT_STALE 分流产物，含 unified diff、沙箱验证状态与 CAS 乐观锁审批）；
5. 团队测试踩坑经验三层治理与实时四大效能指标聚合。
"""

from __future__ import annotations

from datetime import UTC, datetime
import json
import os
from pathlib import Path
import secrets
import sqlite3
from statistics import mean
from typing import Any


from back.core.paths import load_project_env, resolve_project_path

load_project_env()


def _now_iso() -> str:
    return datetime.now(UTC).isoformat()


class OptimisticLockError(RuntimeError):
    """乐观锁版本号不匹配（并发审批或修改冲突）。"""


# 回归、缺陷单、修复提案自己不记属于哪个系统，跟着套件走
EVERY_SYSTEM = "*"  # 团队经验的系统编号写它，表示所有系统都适用
OF_SYSTEM = "suite_id IN (SELECT suite_id FROM test_suites WHERE tenant_id = ?)"


class TestPilotStore:
    __test__ = False

    def __init__(self, db_path: str | Path | None = None) -> None:
        resolved = resolve_project_path(
            db_path or os.getenv("TESTPILOT_DB_PATH") or "data/testpilot.db"
        )
        resolved.parent.mkdir(parents=True, exist_ok=True)
        self.db_path = resolved
        self._init_schema()

    def _connect(self) -> sqlite3.Connection:
        conn = sqlite3.connect(str(self.db_path), timeout=15.0)
        conn.row_factory = sqlite3.Row
        conn.execute("PRAGMA journal_mode=WAL")
        return conn

    def _init_schema(self) -> None:
        with self._connect() as conn:
            conn.executescript(
                """
                CREATE TABLE IF NOT EXISTS test_suites (
                    suite_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    title TEXT NOT NULL,
                    requirement_input TEXT NOT NULL,
                    target_type TEXT NOT NULL,
                    role_required TEXT NOT NULL DEFAULT 'member_a',
                    exclusive_env INTEGER NOT NULL DEFAULT 0,
                    visibility_tier TEXT NOT NULL DEFAULT 'pending_review',
                    status TEXT NOT NULL DEFAULT 'PENDING_REVIEW',
                    target_version TEXT NOT NULL DEFAULT 'v1.0',
                    version INTEGER NOT NULL DEFAULT 1,
                    creator_id TEXT NOT NULL DEFAULT 'qa_alice',
                    reviewer_id TEXT,
                    cases_json TEXT NOT NULL,
                    assumptions_json TEXT NOT NULL,
                    evidence_chunks_json TEXT NOT NULL,
                    script_code TEXT NOT NULL,
                    smoke_passed INTEGER NOT NULL DEFAULT 0,
                    smoke_output TEXT DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    generation_ms REAL NOT NULL DEFAULT 0,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS suite_versions (
                    id INTEGER PRIMARY KEY AUTOINCREMENT,
                    suite_id TEXT NOT NULL,
                    version INTEGER NOT NULL,
                    target_version TEXT NOT NULL,
                    script_code TEXT NOT NULL,
                    change_reason TEXT NOT NULL,
                    author_id TEXT NOT NULL,
                    created_at TEXT NOT NULL,
                    UNIQUE(suite_id, version)
                );

                CREATE TABLE IF NOT EXISTS regression_runs (
                    run_id TEXT PRIMARY KEY,
                    suite_id TEXT NOT NULL,
                    suite_title TEXT NOT NULL,
                    suite_version INTEGER NOT NULL,
                    target_type TEXT NOT NULL,
                    trigger_mode TEXT NOT NULL,
                    run_prefix TEXT NOT NULL,
                    account_leased TEXT NOT NULL,
                    passed INTEGER NOT NULL,
                    exit_code INTEGER NOT NULL,
                    duration_ms REAL NOT NULL,
                    llm_tokens_used INTEGER NOT NULL DEFAULT 0,
                    stdout TEXT NOT NULL,
                    stderr TEXT NOT NULL,
                    http_snapshots_json TEXT NOT NULL DEFAULT '[]',
                    aria_snapshot TEXT NOT NULL DEFAULT '',
                    cleanup_summary_json TEXT NOT NULL DEFAULT '{}',
                    triage_status TEXT NOT NULL DEFAULT 'NONE',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS defect_reports (
                    defect_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    suite_id TEXT NOT NULL,
                    title TEXT NOT NULL,
                    severity TEXT NOT NULL,
                    root_cause_category TEXT NOT NULL,
                    endpoint TEXT NOT NULL,
                    hypothesis TEXT NOT NULL,
                    reproduction_steps_json TEXT NOT NULL,
                    http_snapshot_json TEXT NOT NULL,
                    evidence_chunk_ids_json TEXT NOT NULL,
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'OPEN',
                    created_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS healing_proposals (
                    proposal_id TEXT PRIMARY KEY,
                    run_id TEXT NOT NULL,
                    suite_id TEXT NOT NULL,
                    base_suite_version INTEGER NOT NULL,
                    failure_summary TEXT NOT NULL,
                    diagnosis_rationale TEXT NOT NULL,
                    aria_snapshot TEXT NOT NULL,
                    evidence_chunk_ids_json TEXT NOT NULL,
                    original_script TEXT NOT NULL,
                    healed_script TEXT NOT NULL,
                    unified_diff TEXT NOT NULL,
                    sandbox_verified INTEGER NOT NULL DEFAULT 0,
                    sandbox_verify_ms REAL NOT NULL DEFAULT 0,
                    sandbox_output TEXT NOT NULL DEFAULT '',
                    tokens_used INTEGER NOT NULL DEFAULT 0,
                    healing_ms REAL NOT NULL DEFAULT 0,
                    status TEXT NOT NULL DEFAULT 'PENDING_APPROVAL',
                    reviewer_id TEXT,
                    version INTEGER NOT NULL DEFAULT 1,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                CREATE TABLE IF NOT EXISTS experience_notes (
                    note_id TEXT PRIMARY KEY,
                    tenant_id TEXT NOT NULL DEFAULT 'default',
                    owner_id TEXT NOT NULL,
                    tier TEXT NOT NULL DEFAULT 'personal',
                    module TEXT NOT NULL,
                    title TEXT NOT NULL,
                    content TEXT NOT NULL,
                    applicable_version TEXT NOT NULL DEFAULT 'v1.0',
                    status TEXT NOT NULL DEFAULT 'DRAFT',
                    version INTEGER NOT NULL DEFAULT 1,
                    reviewer_id TEXT,
                    created_at TEXT NOT NULL,
                    updated_at TEXT NOT NULL
                );

                -- 被测系统配置，一个系统一行，tenant_id 就是系统编号。default 没有这一行时是内置演示应用
                CREATE TABLE IF NOT EXISTS target_profiles (
                    tenant_id TEXT PRIMARY KEY,
                    profile_json TEXT NOT NULL,
                    updated_by TEXT,
                    updated_at TEXT NOT NULL
                );

                -- 常用查询的索引：列表按时间倒序、按套件看回归
                CREATE INDEX IF NOT EXISTS idx_suites_tenant_updated ON test_suites(tenant_id, updated_at);
                CREATE INDEX IF NOT EXISTS idx_suites_status ON test_suites(status);
                CREATE INDEX IF NOT EXISTS idx_versions_suite ON suite_versions(suite_id, version);
                CREATE INDEX IF NOT EXISTS idx_runs_suite_created ON regression_runs(suite_id, created_at);
                CREATE INDEX IF NOT EXISTS idx_runs_created ON regression_runs(created_at);
                CREATE INDEX IF NOT EXISTS idx_runs_mode ON regression_runs(trigger_mode);
                CREATE INDEX IF NOT EXISTS idx_defects_created ON defect_reports(created_at);
                CREATE INDEX IF NOT EXISTS idx_healings_created ON healing_proposals(created_at);
                CREATE INDEX IF NOT EXISTS idx_notes_updated ON experience_notes(updated_at);
                """
            )

    # ===== 测试套件与三层治理 =====

    def create_suite(self, data: dict[str, Any]) -> dict[str, Any]:
        suite_id = str(data.get("suite_id") or f"suite_{secrets.token_hex(5)}")
        now = _now_iso()
        tier = str(data.get("visibility_tier") or "pending_review")
        status = str(data.get("status") or ("DRAFT" if tier == "personal_draft" else "PENDING_REVIEW"))
        target_version = str(data.get("target_version") or "v1.0")
        creator_id = str(data.get("creator_id") or "qa_alice")
        script_code = str(data["script_code"])

        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO test_suites(
                    suite_id, tenant_id, title, requirement_input, target_type, role_required,
                    exclusive_env, visibility_tier, status, target_version, version, creator_id,
                    cases_json, assumptions_json, evidence_chunks_json, script_code,
                    smoke_passed, smoke_output, tokens_used, generation_ms, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    suite_id,
                    str(data.get("tenant_id") or "default"),
                    str(data["title"]),
                    str(data["requirement_input"]),
                    str(data["target_type"]),
                    str(data.get("role_required") or "member_a"),
                    1 if data.get("exclusive_env") else 0,
                    tier,
                    status,
                    target_version,
                    creator_id,
                    json.dumps(data.get("cases", []), ensure_ascii=False),
                    json.dumps(data.get("assumptions_and_questions", []), ensure_ascii=False),
                    json.dumps(data.get("evidence_chunks", []), ensure_ascii=False),
                    script_code,
                    1 if data.get("smoke_passed") else 0,
                    str(data.get("smoke_output") or ""),
                    int(data.get("tokens_used") or 0),
                    float(data.get("generation_ms") or 0.0),
                    now,
                    now,
                ),
            )
            conn.execute(
                """
                INSERT INTO suite_versions(suite_id, version, target_version, script_code, change_reason, author_id, created_at)
                VALUES (?, 1, ?, ?, ?, ?, ?)
                """,
                (suite_id, target_version, script_code, str(data.get("change_reason") or "AI 初始探索生成并通过冒烟检查"), creator_id, now),
            )
        return self.get_suite(suite_id)  # type: ignore[return-value]

    def set_suite_cases(self, suite_id: str, cases: list[dict[str, Any]]) -> None:
        with self._connect() as conn:
            conn.execute("UPDATE test_suites SET cases_json = ?, updated_at = ? WHERE suite_id = ?", (json.dumps(cases, ensure_ascii=False), _now_iso(), suite_id))

    def _deserialize_suite(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["exclusive_env"] = bool(d["exclusive_env"])
        d["smoke_passed"] = bool(d["smoke_passed"])
        d["cases"] = json.loads(d.pop("cases_json"))
        d["assumptions_and_questions"] = json.loads(d.pop("assumptions_json"))
        d["evidence_chunks"] = json.loads(d.pop("evidence_chunks_json"))
        return d

    # ===== 被测系统配置 =====

    def get_target_profile_json(self, tenant_id: str = "default") -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT profile_json FROM target_profiles WHERE tenant_id = ?", (tenant_id,)
            ).fetchone()
        return json.loads(row["profile_json"]) if row else None

    def set_target_profile_json(
        self, data: dict[str, Any] | None, *, tenant_id: str = "default", updated_by: str = ""
    ) -> None:
        """data 为 None 表示删掉配置、回到内置演示应用。"""
        with self._connect() as conn:
            if data is None:
                conn.execute("DELETE FROM target_profiles WHERE tenant_id = ?", (tenant_id,))
                return
            conn.execute(
                """
                INSERT INTO target_profiles(tenant_id, profile_json, updated_by, updated_at) VALUES (?, ?, ?, ?)
                ON CONFLICT(tenant_id) DO UPDATE SET
                    profile_json = excluded.profile_json, updated_by = excluded.updated_by, updated_at = excluded.updated_at
                """,
                (tenant_id, json.dumps(data, ensure_ascii=False), updated_by, _now_iso()),
            )

    def list_target_profiles(self) -> list[dict[str, Any]]:
        """存过的系统，按添加的先后。"""
        with self._connect() as conn:
            rows = conn.execute("SELECT tenant_id, profile_json FROM target_profiles ORDER BY rowid").fetchall()
        return [{"id": r["tenant_id"], "profile": json.loads(r["profile_json"])} for r in rows]

    def set_target_auth(self, style: str, *, base_url: str, tenant_id: str = "default") -> None:
        """只改登录写法这一项，不碰别人同时在改的其他内容；地址已经换掉的就不改。"""
        with self._connect() as conn:
            conn.execute("UPDATE target_profiles SET profile_json = json_set(profile_json, '$.auth', ?) WHERE tenant_id = ? AND json_extract(profile_json, '$.base_url') = ?",
                         (style, tenant_id, base_url))

    def get_suite(self, suite_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM test_suites WHERE suite_id = ?", (suite_id,)
            ).fetchone()
            if not row:
                return None
            suite = self._deserialize_suite(row)
            versions = conn.execute(
                "SELECT version, target_version, change_reason, author_id, created_at FROM suite_versions WHERE suite_id = ? ORDER BY version DESC",
                (suite_id,),
            ).fetchall()
            suite["version_history"] = [dict(v) for v in versions]
            return suite

    # 列表用不到、又可能很大的列：脚本全文、冒烟输出、用例 / 假设 / 证据全文（详情接口仍然完整返回）
    _SUITE_LIST_COLS = (
        "suite_id, tenant_id, title, requirement_input, target_type, role_required, exclusive_env, visibility_tier, "
        "status, target_version, version, creator_id, reviewer_id, smoke_passed, tokens_used, generation_ms, "
        "created_at, updated_at, json_array_length(cases_json) AS cases_count"
    )

    def list_suites(
        self,
        *,
        tenant_id: str = "default",
        viewer_id: str | None = None,
        status: str | None = None,
    ) -> list[dict[str, Any]]:
        sql = f"SELECT {self._SUITE_LIST_COLS} FROM test_suites WHERE tenant_id = ?"
        args: list[Any] = [tenant_id]
        if status:
            sql += " AND status = ?"
            args.append(status)
        if viewer_id:  # 别人的私人草稿不显示
            sql += " AND (visibility_tier <> 'personal_draft' OR creator_id = ?)"
            args.append(viewer_id)
        sql += " ORDER BY updated_at DESC"
        with self._connect() as conn:
            rows = conn.execute(sql, args).fetchall()
        results: list[dict[str, Any]] = []
        for r in rows:
            d = dict(r)
            d["exclusive_env"] = bool(d["exclusive_env"])
            d["smoke_passed"] = bool(d["smoke_passed"])
            # 兼容前端类型：列表里只给条数，不给用例全文
            d["cases"] = []
            d["assumptions_and_questions"] = []
            d["evidence_chunks"] = []
            d["script_code"] = ""
            results.append(d)
        return results

    def review_suite(
        self,
        suite_id: str,
        *,
        action: str,
        reviewer_id: str,
        expected_version: int,
        target_version: str = "v1.0",
    ) -> dict[str, Any]:
        """Reviewer 审批入库 / 驳回 / 冻结团队回归套件（带乐观锁 CAS 防并发重复审批）。"""
        if action not in {"approve", "reject", "freeze"}:
            raise ValueError(f"不支持的审批动作：{action}")

        new_status = {
            "approve": "APPROVED",
            "reject": "REJECTED",
            "freeze": "FROZEN",
        }[action]
        new_tier = "team_mainline" if action == "approve" else (
            "frozen" if action == "freeze" else "personal_draft"
        )
        now = _now_iso()
        with self._connect() as conn:
            cur = conn.execute(
                """
                UPDATE test_suites
                SET status = ?, visibility_tier = ?, reviewer_id = ?, target_version = ?,
                    version = version + 1, updated_at = ?
                WHERE suite_id = ? AND version = ?
                """,
                (new_status, new_tier, reviewer_id, target_version, now, suite_id, expected_version),
            )
            if cur.rowcount == 0:
                raise OptimisticLockError(
                    f"套件 {suite_id} 版本冲突（期望 version={expected_version}），请刷新后重试"
                )
            suite_row = conn.execute(
                "SELECT version, script_code FROM test_suites WHERE suite_id = ?", (suite_id,)
            ).fetchone()
            conn.execute(
                """
                INSERT OR REPLACE INTO suite_versions(suite_id, version, target_version, script_code, change_reason, author_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    suite_id,
                    suite_row["version"],
                    target_version,
                    suite_row["script_code"],
                    f"评审动作：{action}",
                    reviewer_id,
                    now,
                ),
            )
        return self.get_suite(suite_id)  # type: ignore[return-value]

    def rollback_suite(
        self,
        suite_id: str,
        *,
        to_version: int,
        operator_id: str,
    ) -> dict[str, Any]:
        """发现高误报脚本或错误自愈后，按历史版本号一键回滚脚本。"""
        now = _now_iso()
        with self._connect() as conn:
            hist = conn.execute(
                "SELECT * FROM suite_versions WHERE suite_id = ? AND version = ?",
                (suite_id, to_version),
            ).fetchone()
            if not hist:
                raise ValueError(f"未找到套件 {suite_id} 的历史版本 v{to_version}")
            cur_row = conn.execute(
                "SELECT version FROM test_suites WHERE suite_id = ?", (suite_id,)
            ).fetchone()
            if not cur_row:
                raise ValueError(f"套件不存在：{suite_id}")
            next_ver = int(cur_row["version"]) + 1
            conn.execute(
                """
                UPDATE test_suites
                SET script_code = ?, target_version = ?, version = ?, status = 'APPROVED',
                    visibility_tier = 'team_mainline', updated_at = ?
                WHERE suite_id = ?
                """,
                (hist["script_code"], hist["target_version"], next_ver, now, suite_id),
            )
            conn.execute(
                """
                INSERT INTO suite_versions(suite_id, version, target_version, script_code, change_reason, author_id, created_at)
                VALUES (?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    suite_id,
                    next_ver,
                    hist["target_version"],
                    hist["script_code"],
                    f"从历史版本 v{to_version} 一键回滚",
                    operator_id,
                    now,
                ),
            )
        return self.get_suite(suite_id)  # type: ignore[return-value]

    # ===== 确定性回归运行记录 =====

    def record_regression_run(self, data: dict[str, Any]) -> dict[str, Any]:
        run_id = str(data.get("run_id") or f"run_{secrets.token_hex(5)}")
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO regression_runs(
                    run_id, suite_id, suite_title, suite_version, target_type, trigger_mode,
                    run_prefix, account_leased, passed, exit_code, duration_ms, llm_tokens_used,
                    stdout, stderr, http_snapshots_json, aria_snapshot, cleanup_summary_json,
                    triage_status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)
                """,
                (
                    run_id,
                    str(data["suite_id"]),
                    str(data.get("suite_title") or data["suite_id"]),
                    int(data.get("suite_version") or 1),
                    str(data.get("target_type") or "api"),
                    str(data.get("trigger_mode") or "ci_deterministic"),
                    str(data.get("run_prefix") or ""),
                    str(data.get("account_leased") or ""),
                    1 if data.get("passed") else 0,
                    int(data.get("exit_code", 0)),
                    round(float(data.get("duration_ms") or 0.0), 2),
                    int(data.get("llm_tokens_used") or 0),
                    str(data.get("stdout") or ""),
                    str(data.get("stderr") or ""),
                    json.dumps(data.get("http_snapshots", []), ensure_ascii=False),
                    str(data.get("aria_snapshot") or ""),
                    json.dumps(data.get("cleanup_summary", {}), ensure_ascii=False),
                    str(data.get("triage_status") or ("PASSED" if data.get("passed") else "NEEDS_TRIAGE")),
                    now,
                ),
            )
        return self.get_regression_run(run_id)  # type: ignore[return-value]

    def update_run_triage_status(self, run_id: str, triage_status: str) -> None:
        with self._connect() as conn:
            conn.execute(
                "UPDATE regression_runs SET triage_status = ? WHERE run_id = ?",
                (triage_status, run_id),
            )

    def get_regression_run(self, run_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM regression_runs WHERE run_id = ?", (run_id,)
            ).fetchone()
        if not row:
            return None
        return self._deserialize_run(row)

    def _deserialize_run(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["passed"] = bool(d["passed"])
        d["http_snapshots"] = json.loads(d.pop("http_snapshots_json"))
        d["cleanup_summary"] = json.loads(d.pop("cleanup_summary_json"))
        return d

    def list_regression_runs(self, *, suite_id: str | None = None, tenant_id: str = "default", limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            if suite_id:
                rows = conn.execute(
                    "SELECT * FROM regression_runs WHERE suite_id = ? ORDER BY created_at DESC LIMIT ?",
                    (suite_id, limit),
                ).fetchall()
            else:
                rows = conn.execute(
                    f"SELECT * FROM regression_runs WHERE {OF_SYSTEM} ORDER BY created_at DESC LIMIT ?",
                    (tenant_id, limit),
                ).fetchall()
        return [self._deserialize_run(r) for r in rows]

    # ===== 真实缺陷单（REAL_BUG） =====

    def create_defect_report(self, data: dict[str, Any]) -> dict[str, Any]:
        defect_id = str(data.get("defect_id") or f"BUG-AUTO-{secrets.token_hex(3).upper()}")
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO defect_reports(
                    defect_id, run_id, suite_id, title, severity, root_cause_category,
                    endpoint, hypothesis, reproduction_steps_json, http_snapshot_json,
                    evidence_chunk_ids_json, tokens_used, status, created_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'OPEN', ?)
                """,
                (
                    defect_id,
                    str(data["run_id"]),
                    str(data["suite_id"]),
                    str(data["title"]),
                    str(data.get("severity") or "P0"),
                    str(data.get("root_cause_category") or "idor"),
                    str(data.get("endpoint") or ""),
                    str(data.get("hypothesis") or ""),
                    json.dumps(data.get("reproduction_steps", []), ensure_ascii=False),
                    json.dumps(data.get("http_snapshot", {}), ensure_ascii=False),
                    json.dumps(data.get("evidence_chunk_ids", []), ensure_ascii=False),
                    int(data.get("tokens_used") or 0),
                    now,
                ),
            )
        return self.get_defect_report(defect_id)  # type: ignore[return-value]

    def get_defect_report(self, defect_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM defect_reports WHERE defect_id = ?", (defect_id,)
            ).fetchone()
        if not row:
            return None
        return self._deserialize_defect(row)

    def _deserialize_defect(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["reproduction_steps"] = json.loads(d.pop("reproduction_steps_json"))
        d["http_snapshot"] = json.loads(d.pop("http_snapshot_json"))
        d["evidence_chunk_ids"] = json.loads(d.pop("evidence_chunk_ids_json"))
        return d

    def list_defect_reports(self, *, tenant_id: str = "default", limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM defect_reports WHERE {OF_SYSTEM} ORDER BY created_at DESC LIMIT ?", (tenant_id, limit)
            ).fetchall()
        return [self._deserialize_defect(r) for r in rows]

    # ===== AI 自愈提案与 CAS 审批（SCRIPT_STALE） =====

    def create_healing_proposal(self, data: dict[str, Any]) -> dict[str, Any]:
        proposal_id = str(data.get("proposal_id") or f"heal_{secrets.token_hex(5)}")
        now = _now_iso()
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO healing_proposals(
                    proposal_id, run_id, suite_id, base_suite_version, failure_summary,
                    diagnosis_rationale, aria_snapshot, evidence_chunk_ids_json,
                    original_script, healed_script, unified_diff, sandbox_verified,
                    sandbox_verify_ms, sandbox_output, tokens_used, healing_ms,
                    status, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?, 'PENDING_APPROVAL', 1, ?, ?)
                """,
                (
                    proposal_id,
                    str(data["run_id"]),
                    str(data["suite_id"]),
                    int(data["base_suite_version"]),
                    str(data.get("failure_summary") or ""),
                    str(data.get("diagnosis_rationale") or ""),
                    str(data.get("aria_snapshot") or ""),
                    json.dumps(data.get("evidence_chunk_ids", []), ensure_ascii=False),
                    str(data["original_script"]),
                    str(data["healed_script"]),
                    str(data["unified_diff"]),
                    1 if data.get("sandbox_verified") else 0,
                    float(data.get("sandbox_verify_ms") or 0.0),
                    str(data.get("sandbox_output") or ""),
                    int(data.get("tokens_used") or 0),
                    float(data.get("healing_ms") or 0.0),
                    now,
                    now,
                ),
            )
        return self.get_healing_proposal(proposal_id)  # type: ignore[return-value]

    def _deserialize_proposal(self, row: sqlite3.Row) -> dict[str, Any]:
        d = dict(row)
        d["sandbox_verified"] = bool(d["sandbox_verified"])
        d["evidence_chunk_ids"] = json.loads(d.pop("evidence_chunk_ids_json"))
        return d

    def get_healing_proposal(self, proposal_id: str) -> dict[str, Any] | None:
        with self._connect() as conn:
            row = conn.execute(
                "SELECT * FROM healing_proposals WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
        return self._deserialize_proposal(row) if row else None

    def list_healing_proposals(self, *, tenant_id: str = "default", limit: int = 50) -> list[dict[str, Any]]:
        with self._connect() as conn:
            rows = conn.execute(
                f"SELECT * FROM healing_proposals WHERE {OF_SYSTEM} ORDER BY created_at DESC LIMIT ?", (tenant_id, limit)
            ).fetchall()
        return [self._deserialize_proposal(r) for r in rows]

    def review_healing_proposal(
        self,
        proposal_id: str,
        *,
        action: str,
        reviewer_id: str,
        expected_version: int,
        target_version: str = "v2.0",
    ) -> dict[str, Any]:
        """审批自愈 Diff：批准时原子更新测试套件代码并记录新版本（支持后续回滚）。"""
        if action not in {"approve", "reject"}:
            raise ValueError("action 仅支持 approve 或 reject")
        now = _now_iso()
        with self._connect() as conn:
            prop = conn.execute(
                "SELECT * FROM healing_proposals WHERE proposal_id = ?", (proposal_id,)
            ).fetchone()
            if not prop:
                raise ValueError(f"自愈提案不存在：{proposal_id}")
            if action == "approve" and not prop["sandbox_verified"]:
                raise ValueError("自愈脚本尚未通过隔离沙箱重跑验证，禁止入库")

            new_status = "APPROVED" if action == "approve" else "REJECTED"
            cur = conn.execute(
                """
                UPDATE healing_proposals
                SET status = ?, reviewer_id = ?, version = version + 1, updated_at = ?
                WHERE proposal_id = ? AND version = ? AND status = 'PENDING_APPROVAL'
                """,
                (new_status, reviewer_id, now, proposal_id, expected_version),
            )
            if cur.rowcount == 0:
                raise OptimisticLockError("自愈提案已被处理或版本冲突")

            if action == "approve":
                suite_id = prop["suite_id"]
                s_row = conn.execute(
                    "SELECT version FROM test_suites WHERE suite_id = ?", (suite_id,)
                ).fetchone()
                if s_row:
                    next_s_ver = int(s_row["version"]) + 1
                    conn.execute(
                        """
                        UPDATE test_suites
                        SET script_code = ?, target_version = ?, version = ?, status = 'APPROVED',
                            visibility_tier = 'team_mainline', reviewer_id = ?, updated_at = ?
                        WHERE suite_id = ?
                        """,
                        (
                            prop["healed_script"],
                            target_version,
                            next_s_ver,
                            reviewer_id,
                            now,
                            suite_id,
                        ),
                    )
                    conn.execute(
                        """
                        INSERT INTO suite_versions(suite_id, version, target_version, script_code, change_reason, author_id, created_at)
                        VALUES (?, ?, ?, ?, ?, ?, ?)
                        """,
                        (
                            suite_id,
                            next_s_ver,
                            target_version,
                            prop["healed_script"],
                            f"批准 AI 自愈提案 {proposal_id}",
                            reviewer_id,
                            now,
                        ),
                    )
                conn.execute(
                    "UPDATE regression_runs SET triage_status = 'HEALED' WHERE run_id = ?",
                    (prop["run_id"],),
                )
        return self.get_healing_proposal(proposal_id)  # type: ignore[return-value]

    # ===== 测试经验三层治理 =====

    def create_experience_note(self, data: dict[str, Any]) -> dict[str, Any]:
        note_id = str(data.get("note_id") or f"exp_{secrets.token_hex(4)}")
        now = _now_iso()
        tier = str(data.get("tier") or "personal")
        status = "PENDING_REVIEW" if tier == "pending_review" else "DRAFT"
        with self._connect() as conn:
            conn.execute(
                """
                INSERT INTO experience_notes(
                    note_id, tenant_id, owner_id, tier, module, title, content,
                    applicable_version, status, version, created_at, updated_at
                ) VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, 1, ?, ?)
                """,
                (
                    note_id,
                    str(data.get("tenant_id") or "default"),
                    str(data.get("owner_id") or "qa_alice"),
                    tier,
                    str(data.get("module") or "通用"),
                    str(data["title"]),
                    str(data["content"]),
                    str(data.get("applicable_version") or "v1.0"),
                    status,
                    now,
                    now,
                ),
            )
            row = conn.execute("SELECT * FROM experience_notes WHERE note_id = ?", (note_id,)).fetchone()
        return dict(row)

    def review_experience_note(
        self, note_id: str, *, action: str, reviewer_id: str
    ) -> dict[str, Any]:
        if action not in {"approve", "freeze"}:
            raise ValueError("action 仅支持 approve 或 freeze")
        tier = "team_shared" if action == "approve" else "frozen"
        status = "PUBLISHED" if action == "approve" else "FROZEN"
        with self._connect() as conn:
            # 只审“待审核”的：私人草稿不能被别人发布；两个人同时审，只有先到的生效
            cur = conn.execute(
                """
                UPDATE experience_notes
                SET tier = ?, status = ?, reviewer_id = ?, version = version + 1, updated_at = ?
                WHERE note_id = ? AND status = 'PENDING_REVIEW'
                """,
                (tier, status, reviewer_id, _now_iso(), note_id),
            )
            row = conn.execute("SELECT * FROM experience_notes WHERE note_id = ?", (note_id,)).fetchone()
        if not row:
            raise ValueError("经验记录不存在")
        if cur.rowcount != 1:
            raise OptimisticLockError("这条经验不在待审核状态（可能已被别人处理，或是个人草稿），请刷新后再看")
        return dict(row)

    def list_experience_notes(self, *, viewer_id: str | None = None, tenant_id: str | None = None) -> list[dict[str, Any]]:
        """给了 tenant_id 就只要这个系统的，加上所有系统都适用的。"""
        where, args = ("WHERE tenant_id IN (?, ?)", (tenant_id, EVERY_SYSTEM)) if tenant_id else ("", ())
        with self._connect() as conn:
            rows = conn.execute(f"SELECT * FROM experience_notes {where} ORDER BY updated_at DESC", args).fetchall()
        out = []
        for r in rows:
            item = dict(r)
            if item["tier"] == "personal" and viewer_id and item["owner_id"] != viewer_id:
                continue
            out.append(item)
        return out

    # ===== 四大核心质量效能度量聚合 =====

    def compute_efficiency_metrics(self, tenant_id: str = "default") -> dict[str, Any]:
        # 只取统计要用的几个数，在库里算好，不把整行（含用例脚本、日志）读进内存
        with self._connect() as conn:
            su = conn.execute(
                """
                SELECT COUNT(*) AS n,
                       SUM(status IN ('APPROVED','REJECTED','FROZEN')) AS reviewed,
                       SUM(status = 'APPROVED') AS approved,
                       COALESCE(SUM(tokens_used), 0) AS tokens,
                       COALESCE(SUM(CASE WHEN generation_ms > 0 THEN generation_ms END), 0) AS ms_sum,
                       SUM(generation_ms > 0) AS ms_n
                FROM test_suites WHERE tenant_id = ?
                """, (tenant_id,)
            ).fetchone()
            hp = conn.execute(
                f"""
                SELECT COUNT(*) AS n,
                       SUM(status IN ('APPROVED','REJECTED')) AS reviewed,
                       SUM(status = 'APPROVED') AS approved,
                       COALESCE(SUM(tokens_used), 0) AS tokens,
                       COALESCE(SUM(CASE WHEN healing_ms > 0 THEN healing_ms END), 0) AS ms_sum,
                       SUM(healing_ms > 0) AS ms_n
                FROM healing_proposals WHERE {OF_SYSTEM}
                """, (tenant_id,)
            ).fetchone()
            df = conn.execute(f"SELECT COUNT(*) AS n, COALESCE(SUM(tokens_used), 0) AS tokens FROM defect_reports WHERE {OF_SYSTEM}", (tenant_id,)).fetchone()
            ci = conn.execute(
                f"""
                SELECT COUNT(*) AS n,
                       SUM(passed = 0 AND triage_status IN ('HEALING_PROPOSED','HEALED')) AS false_pos,
                       SUM(passed = 0 AND triage_status = 'REAL_BUG') AS real_bug,
                       AVG(duration_ms) AS mean_ms,
                       COALESCE(SUM(llm_tokens_used), 0) AS tokens,
                       SUM(llm_tokens_used = 0) AS zero_token
                FROM regression_runs WHERE trigger_mode = 'ci_deterministic' AND {OF_SYSTEM}
                """, (tenant_id,)
            ).fetchone()
        return self._metrics_from_counts(su, hp, df, ci)

    @staticmethod
    def _metrics_from_counts(su: Any, hp: Any, df: Any, ci: Any) -> dict[str, Any]:
        n = lambda v: int(v or 0)  # noqa: E731
        suites_reviewed, suites_approved = n(su["reviewed"]), n(su["approved"])
        heal_reviewed, heal_approved = n(hp["reviewed"]), n(hp["approved"])
        total_reviewed = suites_reviewed + heal_reviewed
        total_adopted = suites_approved + heal_approved
        adoption_rate = round(total_adopted / total_reviewed, 4) if total_reviewed else 0.0

        ci_count = n(ci["n"])
        false_pos, real_bug = n(ci["false_pos"]), n(ci["real_bug"])
        false_positive_rate = round(false_pos / ci_count, 4) if ci_count else 0.0

        ai_n = n(su["ms_n"]) + n(hp["ms_n"])
        mean_ci_ms = round(float(ci["mean_ms"]), 2) if ci_count and ci["mean_ms"] is not None else 0.0
        mean_ai_ms = round((float(su["ms_sum"]) + float(hp["ms_sum"])) / ai_n, 2) if ai_n else 0.0
        speedup = round(mean_ai_ms / mean_ci_ms, 2) if mean_ci_ms > 0 and mean_ai_ms > 0 else 0.0

        gen_tokens, heal_tokens, triage_tokens, ci_tokens = n(su["tokens"]), n(hp["tokens"]), n(df["tokens"]), n(ci["tokens"])
        ai_task_count = n(su["n"]) + n(hp["n"]) + n(df["n"])
        return {
            "adoption_metrics": {
                "overall_adoption_rate": adoption_rate,
                "suites_approved": suites_approved,
                "suites_reviewed": suites_reviewed,
                "healings_approved": heal_approved,
                "healings_reviewed": heal_reviewed,
            },
            "false_positive_metrics": {
                "false_positive_rate": false_positive_rate,
                "false_positive_runs": false_pos,
                "real_bug_catches": real_bug,
                "total_ci_runs": ci_count,
                "defect_reports_count": n(df["n"]),
            },
            "latency_comparison": {
                "ci_deterministic_mean_ms": mean_ci_ms,
                "ai_exploration_or_healing_mean_ms": mean_ai_ms,
                "speedup_factor": speedup,
            },
            "token_cost_metrics": {
                "ci_regression_tokens": ci_tokens,
                "ai_generation_tokens": gen_tokens,
                "ai_healing_and_triage_tokens": heal_tokens + triage_tokens,
                "total_tokens": gen_tokens + heal_tokens + triage_tokens + ci_tokens,
                "avg_tokens_per_ai_task": (
                    round((gen_tokens + heal_tokens + triage_tokens) / ai_task_count, 1) if ai_task_count else 0.0
                ),
                "zero_token_ci_runs": n(ci["zero_token"]),
            },
            "totals": {
                "suites": n(su["n"]),
                "ci_runs": ci_count,
                "defects": n(df["n"]),
                "healing_proposals": n(hp["n"]),
            },
        }

