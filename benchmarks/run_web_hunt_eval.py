"""网页找 bug 的冷启动评测：系统一开始就带着 bug，看能报出几个、误报几个。

A、B 两轮考报销系统（表单、列表、状态），C、D 两轮考活动看板（画面、拖动、上传），healthy 是没有 bug 的活动看板。

判分不靠模型，和 run_hunt_eval 一样靠重放：健康版本上也不过的是误报；只打开某个 bug 时不过的，就是抓到了那个 bug。

用法：python -m benchmarks.run_web_hunt_eval [--rounds A,B,C,D] [--tag X]
输出：benchmarks/results/web_hunt_eval[_X].json
"""

from __future__ import annotations

import argparse
from concurrent.futures import ProcessPoolExecutor
import json
from pathlib import Path
import time
from typing import Any

from back.core.llm import get_llm_config
from back.execution.web_probe import replay_web
from back.execution.web_window import browser
from back.workflows.api_spec import compact_spec
from back.workflows.web_hunt import WebHunter
from benchmarks.hunt_eval.web_target import EXAMS, switch, web_target

HERE = Path(__file__).resolve().parent
RESULTS = HERE / "results"
ROUNDS = {r: (name, bugs) for name, (_, _, rounds) in EXAMS.items() for r, bugs in rounds.items()} | {"healthy": ("board", [])}


def hunt(exam: str, bugs: list[str]) -> dict[str, Any]:
    app, prd, _ = EXAMS[exam]
    switch(bugs, app)
    with web_target(app) as target:
        out = WebHunter(
            target=target, roles=[(u, d["desc"], "") for u, d in app.USERS.items()], docs=(HERE / "hunt_eval" / prd).read_text(encoding="utf-8"),
            spec=compact_spec(app.app.openapi()), on_event=lambda m: print(m, flush=True),
        ).run()
    out.pop("shots")
    return out


def score(finding: dict[str, Any], exam: str, planted: list[str]) -> dict[str, Any]:
    """二分着打开 bug，找出这条发现抓到的是哪几个。"""
    app = EXAMS[exam][0]
    with web_target(app) as target, browser():
        def red(bugs: list[str]) -> bool:
            switch(bugs, app)
            return bool(replay_web(target, finding["steps"], finding["checks"])["failed"])

        def hits(bugs: list[str]) -> list[str]:
            if not bugs or not red(bugs):
                return []
            if len(bugs) == 1:
                return bugs
            half = len(bugs) // 2
            return hits(bugs[:half]) + hits(bugs[half:])

        return {"false_alarm": True, "hits": []} if red([]) else {"false_alarm": False, "hits": hits(planted)}


def judge_round(out: dict[str, Any], exam: str, bugs: list[str]) -> dict[str, Any]:
    every = [*out["bugs"], *out["dropped"]]
    with ProcessPoolExecutor(4) as pool:
        for f, s in zip(every, pool.map(score, every, [exam] * len(every), [bugs] * len(every))):
            f["score"] = s
    found = sorted({b for f in out["bugs"] for b in f["score"]["hits"]})
    for f in out["bugs"]:
        print(f"  [{f['severity']}] {f['title']}  → {'误报' if f['score']['false_alarm'] else ','.join(f['score']['hits']) or '？（单独打开任何一个都不红）'}", flush=True)
    return {"planted": len(bugs), "found": found, "missed": sorted(set(bugs) - set(found)), "false_alarms": sum(f["score"]["false_alarm"] for f in out["bugs"]),
            "unexplained": [f["title"] for f in out["bugs"] if not f["score"]["false_alarm"] and not f["score"]["hits"]],
            "judge_lost": sorted({b for f in out["dropped"] for b in f["score"]["hits"]} - set(found)),
            "tokens": out["tokens"], "steps": out["requests"], "seconds": out["seconds"], "detail": out}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--rounds", default="A,B,C,D")
    ap.add_argument("--tag", default="")
    args = ap.parse_args()
    tag, started = f"_{args.tag}" if args.tag else "", time.perf_counter()
    rounds: dict[str, Any] = {}
    for name in args.rounds.split(","):
        exam, bugs = ROUNDS[name]
        out = hunt(exam, bugs)
        # 先存一份再判分：判分出问题时不用重新花钱跑模型
        (RESULTS / f"hunt_raw_web{tag}_{name}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
        rounds[name] = r = judge_round(out, exam, bugs)
        print(f"== 第 {name} 轮：找到 {len(r['found'])}/{r['planted']}，误报 {r['false_alarms']}，{r['tokens']} tokens，{r['seconds']} 秒；漏：{r['missed']}", flush=True)
    rs = rounds.values()
    result = {"model": get_llm_config()["model"], "rounds": rounds, "summary": {
        "found": sum(len(r["found"]) for r in rs), "planted": sum(r["planted"] for r in rs), "false_alarms": sum(r["false_alarms"] for r in rs),
        "tokens": sum(r["tokens"] for r in rs), "seconds": round(time.perf_counter() - started)}}
    (RESULTS / f"web_hunt_eval{tag}.json").write_text(json.dumps(result, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps(result["summary"], ensure_ascii=False))


if __name__ == "__main__":
    main()
