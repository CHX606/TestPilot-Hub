"""看代码的考题：代码里不能有泄题的痕迹，标准答案要真的指到出错的地方。"""

from __future__ import annotations

import json
from pathlib import Path

from benchmarks import run_code_eval as ev
from benchmarks.hunt_eval.baked import bake, booking


def test_switches_are_gone_and_answers_point_at_the_change(tmp_path: Path) -> None:
    for names in (ev.ROUND_A, ev.ROUND_B):
        truth = booking(tmp_path, set(names))
        text = (tmp_path / "booking" / "service.py").read_text(encoding="utf-8")
        compile(text, "service", "exec")
        assert not [w for w in ("bug(", "BUGS", "bugs", "open_bug", *names) if w in text]
        assert [n for n, t in truth.items() if not t] in ([], ["ledger_cross_dept"])


def test_folding_keeps_only_the_live_branch() -> None:
    src = 'def f(a):\n    """说明"""\n    if bug("x"):\n        a += 1\n    return a if a > 1 or bug("y") else 0\n'
    assert bake(src, {"x"}) == "def f(a):\n    a += 1\n    return a if a > 1 else 0\n"
    assert bake(src, {"y"}) == "def f(a):\n    return a\n"


def test_scoring_uses_real_lines() -> None:
    def right(task: str, messages: list) -> tuple[str, int]:
        if len(messages) == 2:
            return json.dumps({"search": ["capacity"]}), 10
        quote = next(x for x in str(messages[-1].content).splitlines() if "attendees > " in x)
        at, code = quote.split("| ", 1)
        return json.dumps({"answer": {"places": [{"file": "booking/service.py", "line": int(at.rsplit(":", 1)[1]), "quote": code}], "cause": "", "sure": True}}), 10

    out = ev.run("locate", "A", 99, right)
    by = {tuple(r["bug"]): r for r in out["rows"]}
    assert out["asked"] >= 15 and by[("capacity_plus_one",)]["first"] and out["sure_but_wrong"] > 0
