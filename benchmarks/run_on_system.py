"""让 TestPilot 对任意一个正在运行的系统找一次 bug，不用打开平台页面。独立对比测试用这个入口（见 benchmarks/duel/README.md）。

用法：python -m benchmarks.run_on_system 配置.json --kind api|web --out 结果目录
配置里写被测系统的地址、测试账号和文档路径，例子见 benchmarks/duel/config.example.json。
加 --grok 改用本机的 grok 命令行，不花 .env 里那个模型的钱，见 grok_cli.py。
"""

from __future__ import annotations

import argparse
import json
from pathlib import Path
import sys
from typing import Any

from back.core.llm import get_llm_config
from back.execution.login import find_login, split
from back.execution.probe import sent
from back.execution.web_window import WebTarget
from back.interfaces.http.hunts import DEPTH, DOC_LIMIT, WEB_SPEC_LIMIT, cut_docs
from back.workflows.api_spec import compact_spec
from back.workflows.bug_hunt import BugHunter
from back.workflows.hunt_model import Ask
from back.workflows.web_hunt import WebHunter
from benchmarks.grok_cli import grok_ask


def build(cfg: dict[str, Any], here: Path, kind: str, ask: Ask | None = None) -> BugHunter:
    read = lambda name: (here / name).read_text(encoding="utf-8")  # noqa: E731
    spec = compact_spec(json.loads(read(cfg["openapi"])), WEB_SPEC_LIMIT if kind == "web" else DOC_LIMIT) if cfg.get("openapi") else ""
    docs, spec, note = cut_docs("\n\n".join(map(read, cfg["docs"])), spec)
    if note:
        print(note, flush=True)
    accounts = cfg["accounts"]
    parts = {a["role"]: split(a.get("token", "")) for a in accounts}
    login = find_login(cfg["base_url"], {r: t for r, (_, t) in parts.items() if t}, f"{docs}\n{spec}", known=next((s for s, _ in parts.values() if s), ""))
    print(login.trouble() or f"登录写法：{login.style}" + ("" if login.gates else "（没找到能用来试登录的接口，按默认的来）"), flush=True)
    if kind == "api" and parts and len(login.lost) == len(parts):
        raise SystemExit("一个角色都登录不上，没有开始测，也没有花钱")
    turns, budget = DEPTH[cfg.get("depth", "normal")]
    common = {"roles": [(a["role"], a["description"], parts[a["role"]][1]) for a in accounts], "docs": docs, "spec": spec,
              "max_turns": turns, "token_budget": budget, "ask": ask, "on_event": lambda m: print(m, flush=True)}
    if kind == "api":
        return BugHunter(base_url=cfg["base_url"], login=login, **common)
    target = WebTarget(cfg["web_url"], cfg["base_url"], {r: t for r, (_, t) in parts.items()},
                       {a["role"]: (a["username"], a["password"]) for a in accounts if a.get("username")}, login)
    return WebHunter(target=target, **common)


def report(out: dict[str, Any]) -> str:
    """每条一段，格式固定，方便和别的工具的结果混在一起盲评。"""
    parts = []
    for i, b in enumerate(out["bugs"], 1):
        steps = "\n".join(f"   {n}. {t['as']} {t['method']} {t['path']} {sent(t)}".rstrip()
                          for n, t in enumerate(b["trace"], 1))
        wrong = "；".join(f"应为 {f['op']} {f['expected']}，实际 {f['actual']}" for f in b["failed"])
        parts.append(f"{i}. [{b['severity']}{'，需要人工确认' if b['unsure'] else ''}] {b['title']}\n   依据：{b['rule']}\n   步骤：\n{steps}\n   结果：{wrong}")
    return "\n\n".join(parts) or "没有发现问题"


def main() -> None:
    ap = argparse.ArgumentParser()
    ap.add_argument("config", type=Path)
    ap.add_argument("--kind", choices=["api", "web"], required=True)
    ap.add_argument("--out", type=Path, required=True)
    ap.add_argument("--grok", action="store_true", help="改用本机的 grok 命令行，只能测接口")
    args = ap.parse_args()
    if args.grok and args.kind == "web":
        ap.error("grok 命令行传不了截图，--grok 只能配 --kind api")
    sys.stdout.reconfigure(encoding="utf-8")  # Windows 控制台默认不是 UTF-8，被别的程序读取时会乱码
    out = build(json.loads(args.config.read_text(encoding="utf-8")), args.config.resolve().parent, args.kind, grok_ask if args.grok else None).run()
    args.out.mkdir(parents=True, exist_ok=True)
    for i, shot in enumerate(out.pop("shots"), 1):
        if shot:
            (args.out / f"{args.kind}_{i}.jpg").write_bytes(shot)
    out["model"] = "grok-cli" if args.grok else get_llm_config()["model"]
    (args.out / f"testpilot_{args.kind}.json").write_text(json.dumps(out, ensure_ascii=False, indent=1), encoding="utf-8")
    (args.out / f"testpilot_{args.kind}.md").write_text(report(out), encoding="utf-8")
    print(f"找到 {len(out['bugs'])} 个，{out['tokens']} tokens（缓存 {out['cached_tokens']}），{out['seconds']} 秒，结果在 {args.out}")


if __name__ == "__main__":
    main()
