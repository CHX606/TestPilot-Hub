"""找 bug 的稳定性评测：同一个系统跑多轮，看结果波动、误报、重复和花费。

run_hunt_eval 只看“一轮能找到几个”，规则又都写在文档里，成绩接近满分，看不出改动好坏。这里换四种处境：
- full_a / full_b：文档齐全，带着一半 bug；
- healthy：系统没有 bug，报出来的都是误报；
- stock：另一个系统，说明很短，规则大多只在旧格式的接口说明里，专考参数和字段有没有生效；
- partial：文档缺了几条规则（真实项目的常态），带着 A 轮的 bug。

用法：
    python -m benchmarks.run_hunt_stability --scenario partial --repeat 2 --tag before
输出：<out>/hunt_stability_<tag>_<scenario>.json（每轮跑完就存）
"""

from __future__ import annotations

import argparse
import asyncio
import json
from pathlib import Path
import time
from typing import Any

from benchmarks.hunt_eval.hunt_mode import hunt_and_score
from benchmarks.hunt_eval import stock_app
from benchmarks.run_hunt_eval import RESULTS, ROUND_A, ROUND_B, exam_parts, knowledge_docs, target

# partial 去掉的规则：都是“不看文档就容易想错”的
CUT_RULES = (
    "- 一个预订 10:00 结束，另一个 10:00 开始，不算冲突。\n",
    "- 开始前 24 小时以上取消，全额退款；不足 24 小时退一半。\n",
    "- 停用的房间不能再预订；已有的预订不受影响。\n",
    "- 按半小时计费，不足半小时按半小时算。费用从预订人所在部门的余额里扣，单位是分。\n",
)
SCENARIOS: dict[str, list[str]] = {"full_a": ROUND_A, "full_b": ROUND_B, "healthy": [], "partial": ROUND_A, "stock": list(stock_app.BUGS), "stock_healthy": []}


def docs_for(scenario: str) -> str:
    if scenario.startswith("stock"):
        return (Path(stock_app.__file__).parent / "stock_prd.md").read_text(encoding="utf-8")
    prd, _ = knowledge_docs()
    for rule in CUT_RULES if scenario == "partial" else ():
        if rule not in prd:
            raise ValueError(f"文档里找不到要去掉的规则：{rule}")
        prd = prd.replace(rule, "")
    return prd


def brief(r: dict[str, Any]) -> dict[str, Any]:
    """一轮的关键数字。noise：报出来的里，重复的和说不清是哪个 bug 的。"""
    bugs = r["detail"]["bugs"]
    return {"found": len(r["found"]), "reported": len(bugs), "false_alarms": r["false_alarms"], "false_unsure": r["false_unsure"], "unsure": r["unsure"], "judge_lost": r["judge_lost"],
            "noise": len(bugs) - r["false_alarms"] - len(r["found"]), "tokens": r["tokens"], "cached": r["cached_tokens"], "seconds": r["seconds"]}


def summarize(runs: list[dict[str, Any]], planted: list[str]) -> dict[str, Any]:
    found = [set(r["found"]) for r in runs]
    return {"planted": len(planted), "each": [brief(r) for r in runs], "every_run": len(set.intersection(*found)),
            "any_run": len(set.union(*found)), "never": sorted(set(planted) - set.union(*found))}


async def main_async(args: argparse.Namespace) -> None:
    path = Path(args.out) / f"hunt_stability_{args.tag}_{args.scenario}.json"
    planted, runs = SCENARIOS[args.scenario], []
    exam = "stock" if args.scenario.startswith("stock") else "booking"
    with target(exam_parts(exam)[0].app) as url:
        for i in range(args.repeat):
            started = time.perf_counter()
            runs.append(await hunt_and_score(url, planted, docs_for(args.scenario), exam_name=exam))
            path.write_text(json.dumps({"summary": summarize(runs, planted), "runs": runs}, ensure_ascii=False, indent=1), encoding="utf-8")
            print(f"== {args.scenario} 第 {i + 1} 轮 {round(time.perf_counter() - started)} 秒 {json.dumps(brief(runs[-1]), ensure_ascii=False)}", flush=True)
    print(f"[done] {json.dumps(summarize(runs, planted), ensure_ascii=False)}\n{path}")


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--scenario", choices=list(SCENARIOS), required=True)
    ap.add_argument("--repeat", type=int, default=2)
    ap.add_argument("--tag", default="last")
    ap.add_argument("--out", default=str(RESULTS))
    asyncio.run(main_async(ap.parse_args()))


if __name__ == "__main__":
    main()
