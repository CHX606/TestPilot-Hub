"""看代码的能力考试：用“烤”过的考题代码（看不出哪里动过手脚），标准答案由程序算出，不靠模型判分。

- locate：把以前真实找到的 bug 交给它，看能不能指到真正出错的那几行；
- suspect：只给文档和代码，看能怀疑到几个真 bug、有几条是错怪的。错怪的不会报给用户，只是多花一点验证的请求。

用法：.venv/Scripts/python.exe -m benchmarks.run_code_eval --mode locate --round A --limit 8
"""

from __future__ import annotations

import argparse
from concurrent.futures import ThreadPoolExecutor
import json
from pathlib import Path
import tempfile
from time import perf_counter
from typing import Any

from back.execution.code_tree import CodeTree
from back.workflows.api_spec import compact_spec
from back.workflows.code_clues import locate, suspect
from back.workflows.hunt_model import Ask, Model
from benchmarks.grok_cli import grok_ask
from benchmarks.hunt_eval.baked import booking
from benchmarks.run_hunt_eval import RESULTS, ROLES, ROUND_A, ROUND_B, knowledge_docs

NEAR = 2  # 指到前后两行以内都算对
ROUNDS = {"A": ROUND_A, "B": ROUND_B}


def _hit(line: int, truth: set[int]) -> bool:
    return any(abs(line - t) <= NEAR for t in truth)


def exam_locate(tree: CodeTree, truth: dict[str, set[int]], round_: str, limit: int, model: Model) -> dict[str, Any]:
    detail = json.loads((RESULTS / "hunt_eval_hunt_v3.json").read_text(encoding="utf-8"))["rounds"][round_]["detail"]["bugs"]
    todo = [(b, [n for n in b["score"]["hits"] if truth.get(n)]) for b in detail]
    todo = [(b, names) for b, names in todo if names][:limit]

    def one(item: tuple[dict[str, Any], list[str]]) -> dict[str, Any]:
        bug, names = item
        got = locate(tree, bug, model.json)
        lines = [p["line"] for p in (got or {}).get("places", [])]
        good = set().union(*(truth[n] for n in names))
        return {"bug": names, "title": bug["title"], "lines": lines, "truth": sorted(good), "first": bool(lines) and _hit(lines[0], good),
                "any": any(_hit(x, good) for x in lines), "sure": bool(got and got["sure"]), "cause": (got or {}).get("cause", "")}

    with ThreadPoolExecutor(4) as pool:
        rows = list(pool.map(one, todo))
    return {"asked": len(rows), "first": sum(r["first"] for r in rows), "any": sum(r["any"] for r in rows),
            "sure_but_wrong": sum(r["sure"] and not r["any"] for r in rows), "rows": rows}


def exam_suspect(tree: CodeTree, truth: dict[str, set[int]], model: Model) -> dict[str, Any]:
    prd, spec = knowledge_docs()
    docs = f"【文档】\n{prd}\n\n【接口】\n{compact_spec(spec)}\n\n【可用角色】\n" + "\n".join(f"- {k}：{d}" for k, (d, _) in ROLES.items())
    clues = suspect(tree, docs, model.json)
    rows = [{"line": c["line"], "why": c["why"], "bugs": [n for n, t in truth.items() if t and _hit(c["line"], t)]} for c in clues.values()]
    found = sorted({n for r in rows for n in r["bugs"]})
    return {"clues": len(rows), "found": found, "planted": len(truth), "off": sum(not r["bugs"] for r in rows), "rows": rows}


def run(mode: str, round_: str, limit: int, ask: Ask | None = None) -> dict[str, Any]:
    started, model = perf_counter(), Model(ask)
    with tempfile.TemporaryDirectory() as tmp:
        truth = booking(Path(tmp), set(ROUNDS[round_]))
        tree = CodeTree(tmp)
        out = exam_locate(tree, truth, round_, limit, model) if mode == "locate" else exam_suspect(tree, truth, model)
    return {"mode": mode, "round": round_, **out, "tokens": model.tokens, "cached_tokens": model.cached, "seconds": round(perf_counter() - started)}


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("--mode", choices=["locate", "suspect"], required=True)
    ap.add_argument("--round", choices=list(ROUNDS), default="A")
    ap.add_argument("--limit", type=int, default=99)
    ap.add_argument("--grok", action="store_true", help="改用本机的 grok 命令行，见 grok_cli.py")
    args = ap.parse_args()
    out = run(args.mode, args.round, args.limit, grok_ask if args.grok else None)
    (RESULTS / f"code_eval_{args.mode}_{args.round}{'_grok' if args.grok else ''}.json").write_text(json.dumps(out, ensure_ascii=False, indent=2), encoding="utf-8")
    print(json.dumps({k: v for k, v in out.items() if k != "rows"}, ensure_ascii=False))
    for r in out["rows"]:
        print(json.dumps(r, ensure_ascii=False))


if __name__ == "__main__":
    main()
