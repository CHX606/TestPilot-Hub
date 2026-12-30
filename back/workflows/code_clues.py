"""白盒的两件事：已经找到的 bug 是哪段代码造成的；看代码找出值得去测的疑点。"""

from __future__ import annotations

import json
from typing import Any

from back.execution.code_tree import CodeTree
from back.execution.probe import sent
from back.workflows.api_spec import clip
from back.workflows.code_reader import AskJson, place, read_code

LOCATE_TURNS, SUSPECT_TURNS = 7, 9
MAX_PLACES, MAX_CLUES = 3, 14

LOCATE = """你是这个系统的资深开发，同事在测试环境里发现了一个问题，已经稳定复现。请你在代码里找出是哪几行造成的。

answer 的写法：
{"places": [{"file": "文件", "line": 88, "quote": "从那一行原样抄下来的代码", "why": "这里为什么会造成这个现象，一句话"}],
 "cause": "一句大白话说清根本原因，不懂代码的人也能看懂",
 "fix": "建议怎么改，说清改哪里、改成什么逻辑，不用写完整代码",
 "sure": true}
- places 最多 3 处，最关键的放第一个；要指到真正出错的那几行，不要只指到接口入口。如果是少写了一个检查，就指到应该加检查的地方。
- quote 必须是文件里真有的一行，平台会核对。
- 顺着代码能解释清楚这个现象才写 "sure": true；只是猜的写 false，cause 里说明还差什么没确认。
"""

SUSPECT = """你是公司内部的资深开发，正在帮测试同事做上线前的功能验收。你能看代码，同事不能；同事会按你说的去测试环境里真的操作一遍。
请对照【文档】读代码，找出“代码的做法很可能和文档对不上”的地方。

重点看这些从外面不容易碰到的：条件写反或边界差一（> 和 >=）、某个分支漏了检查、只在一个入口检查而另一个入口没有、先查后改中间没有加锁、
算钱的取整和顺序、退回时漏了某一项、异常被吞掉却返回成功、更新了数据没清缓存、统计时没排除无效的数据、时区和日期换算。

answer 的写法：
{"clues": [{"file": "文件", "line": 88, "quote": "从那一行原样抄下来的代码",
  "rule": "从文档里原样抄下它可能违反的那句话；文档没写但任何系统都不该这样的，写“通用：……”",
  "doubt": "代码实际做了什么，和文档哪里不一样",
  "try": "怎么从外面验证：用什么角色、先造什么数据、再做什么、正确时应该看到什么。用接口或页面的说法写，不要提代码里的名字"}]}
- 对错只看文档。代码和文档一致就不要写；代码风格、性能、命名、注释、缺少日志都不要写。
- 按后果从大到小排，最多 14 条，宁少勿滥。每条都要能从外面验证出来。
- quote 必须是文件里真有的一行，平台会核对，对不上的会被去掉。
"""

CLUES_HOW = """同事对照文档看过代码，怀疑下面这些地方有问题。他只是看代码推测，没有真的试过，**很可能猜错**。请你逐条在系统上验证：
{clues}

- 每条都要真的操作一遍，按文档判断对错，不要因为他怀疑就当成 bug。验证下来是对的，就跳过。
- 确认是 bug 的照常报，并加上 "clue": "C3" 写明来自哪一条。
- 验证时顺手试试相邻的情况，发现别的问题也可以报。"""


def _story(f: dict[str, Any]) -> str:
    steps = "\n".join(f"  {t.get('id')} {t.get('as')} {t.get('method')} {t.get('path')} {clip(sent(t), 300)} → {t.get('status') or ''} {clip(str(t.get('response') or ''), 260)}"
                      for t in f.get("trace") or [])
    gaps = "\n".join(f"  第 {x.get('step')} 步 {x.get('path')}：应该 {x.get('op')} {json.dumps(x.get('expected'), ensure_ascii=False)}，实际 {clip(str(x.get('actual')), 200)}。{x.get('why') or ''}"
                     for x in f.get("failed") or [])
    return f"【问题】{f['title']}\n【违反的规则】{f.get('rule') or '没有写明'}\n【复现过程】\n{steps}\n【哪里不对】\n{gaps}"


def locate(tree: CodeTree, f: dict[str, Any], ask: AskJson) -> dict[str, Any] | None:
    """这个 bug 是哪几行造成的。看完也说不准时照实说（sure 为 False），找不到返回 None。"""
    def wrong(answer: Any) -> str:
        good = [p for p in map(lambda r: place(tree, r), answer.get("places") or []) if p] if isinstance(answer, dict) else []
        return "" if good else "places 里的 quote 在文件里都找不到。请用 read 读到那一段，再原样抄一行。"

    answer = read_code(tree, ask, "code-locate", LOCATE, _story(f) + "\n\n开始吧。", wrong, turns=LOCATE_TURNS)
    if answer is None:
        return None
    places = [p for p in (place(tree, r) for r in answer["places"][:MAX_PLACES]) if p]
    return {"places": places, "cause": clip(str(answer.get("cause") or ""), 400), "fix": clip(str(answer.get("fix") or ""), 600), "sure": answer.get("sure") is True}


def suspect(tree: CodeTree, docs: str, ask: AskJson) -> dict[str, dict[str, Any]]:
    """看代码找疑点，编号 → 疑点。只留原文对得上、写清了怎么验证的。"""
    answer = read_code(tree, ask, "code-suspect", SUSPECT, f"{docs}\n\n开始吧。", lambda a: "" if isinstance(a, dict) and isinstance(a.get("clues"), list) else "answer 要按格式写 clues 列表。", turns=SUSPECT_TURNS)
    clues: dict[str, dict[str, Any]] = {}
    for raw in (answer or {}).get("clues", [])[:MAX_CLUES]:
        at = place(tree, raw)
        if at and raw.get("try"):
            clues[f"C{len(clues) + 1}"] = {**at, "why": clip(str(raw.get("doubt") or ""), 300), "rule": clip(str(raw.get("rule") or ""), 300), "try": clip(str(raw["try"]), 500)}
    return clues


def clues_how(clues: dict[str, dict[str, Any]]) -> str:
    """交给测试的话：只说怀疑什么、怎么验证，不给代码，免得他跟着代码走。"""
    return CLUES_HOW.replace("{clues}", "\n".join(f"{k}. 怀疑：{c['why']}\n   文档：{c['rule']}\n   怎么验证：{c['try']}" for k, c in clues.items()))


def as_code(clue: dict[str, Any]) -> dict[str, Any]:
    """疑点验证成了 bug：位置就是当初怀疑的那一处，不用再找一遍。"""
    return {"places": [{k: clue[k] for k in ("file", "line", "from", "code", "why")}], "cause": clue["why"], "fix": "", "sure": True}
