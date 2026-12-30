"""“Bug 复查”套件：把找到的 bug 加进回归，每次回归都重放一遍，看有没有复发。不用模型。

每个系统一个，第一次加入时自动建。步骤和检查条件只存在问题那边，这里不另存一份脚本，和“再测一次”走的是同一段重放。
"""

from __future__ import annotations

from collections.abc import Callable
from time import perf_counter
from typing import Any

from back.infrastructure.persistence.hunt_store import HuntStore
from back.interfaces.http.hunt_report import SEVERITY, must_text, sent_values, step_text

KIND = "bugs"  # 套件的 target_type
TITLE = "Bug 复查"


def suite_id(system: str) -> str:
    return f"bugs_{system}"


def _case(f: dict[str, Any]) -> dict[str, Any]:
    return {"case_id": f["finding_id"], "title": f["title"], "dimension": SEVERITY[f["severity"]], "endpoint": "", "preconditions": "",
            "steps": [" ".join([step_text(t), *sent_values(t)]) for t in f["trace"]], "expected_result": "；".join(map(must_text, f["failed"]))}


def _line(before: dict[str, Any], after: dict[str, Any]) -> str:
    """这一条的结果，一行。页面按开头的词认。"""
    check = after["log"][-1]
    state = {"ERROR": "没测成", "FIXED": "通过"}.get(check["to"]) or ("复发" if before["status"] == "FIXED" else "没修好")
    note = check["note"] or ("" if state == "通过" else check["now"])
    return f"{state} {after['finding_id']} {after['title']}" + (f"：{note}" if note else "")


class BugSuite:
    def __init__(self, store: Any, hunts: HuntStore, recheck: Callable[[list[dict[str, Any]], str, str], None]) -> None:
        self.store, self.hunts, self._recheck = store, hunts, recheck

    def sync(self, system: str, by: str) -> dict[str, Any]:
        """用例跟着加进来的问题走。停用了的保持停用，要负责人重新启用。"""
        cases = [_case(f) for f in self.hunts.in_regression(system)]
        sid = suite_id(system)
        if self.store.get_suite(sid):
            self.store.set_suite_cases(sid, cases)
        else:
            self.store.create_suite({"suite_id": sid, "tenant_id": system, "title": TITLE, "requirement_input": "", "target_type": KIND, "visibility_tier": "team_mainline",
                                     "status": "APPROVED", "creator_id": by, "cases": cases, "script_code": "", "smoke_passed": True, "change_reason": "第一次把 bug 加入回归"})
        return self.store.get_suite(sid)

    def run(self, suite: dict[str, Any], *, by: str) -> dict[str, Any]:
        system, started = suite["tenant_id"], perf_counter()
        todo = self.hunts.in_regression(system)
        if not todo:
            raise ValueError("还没有把 bug 加进来")
        self._recheck(todo, system, by)
        lines = [_line(f, self.hunts.finding(f["finding_id"])) for f in todo]
        back, stuck = [x for x in lines if x.startswith(("复发", "没修好"))], [x for x in lines if x.startswith("没测成")]
        passed = not back and not stuck
        return self.store.record_regression_run({
            "suite_id": suite["suite_id"], "suite_title": suite["title"], "suite_version": suite["version"], "target_type": KIND, "trigger_mode": "ci_deterministic",
            "passed": passed, "exit_code": 0 if passed else 1, "duration_ms": (perf_counter() - started) * 1000,
            "triage_status": "REAL_BUG" if back else "BLOCKED" if stuck else "PASSED", "stdout": "\n".join(lines)})
