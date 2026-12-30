"""规则清单：开测前把文档拆成一条条可验证的规则，按实际发出的步骤记录哪些测过、哪些没测。

探索者说“打算验证”不等于真的验证了。以前补漏的人拿到的是计划，列了没测的规则就没人再管，
结果好不好全看这一轮运气。现在由平台记账，补漏只补真的没测到的。
"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from back.workflows.api_spec import clip
from back.workflows.hunt_prompts import DOUBLE_CHECK, LIST_RULES, RULES_NOTE
from back.workflows.team_tips import HINT

MIN_LIMIT, MAX_LIMIT = 60, 150  # 清单每一轮都要发给模型，太长费钱，也会冲淡重点
CHARS_PER_RULE = 100  # 资料越长，允许的条数越多
ENOUGH = 2  # 至少两步才算测过：既试“应该成功”，也试“应该失败”
# 一直是这几种，多半是请求本身没写对、数据没造出来，不能当成“规则验证过了”。0 是没有回应
NOT_REACHED = {0, 400, 404, 405, 415, 422}


def _reached(got: dict[str, Any]) -> bool:
    """这一步真的走到了要测的功能。网页上的操作没有状态码，没中断就算。"""
    codes = got.get("statuses") or [got.get("status")]
    return not got.get("stopped") and any(c not in NOT_REACHED for c in codes)


class RuleBook:
    def __init__(self, texts: list[str], tips: list[str] | None = None) -> None:
        """tips 是团队经验，和规则一样编号记账：没测到的，补漏时会补上。"""
        self.tips = tips or []
        self.rules = {f"R{i + 1}": t for i, t in enumerate([*texts[:MAX_LIMIT], *self.tips])}
        self.tried: Counter[str] = Counter()
        self.reached: set[str] = set()

    @classmethod
    def read(cls, brief: str, ask: Callable[[str, list[Any]], dict[str, Any] | None], tips: list[str] | None = None) -> RuleBook:
        """让模型拆规则。拆不出来就是空清单，照样能测，只是没法记账。"""
        limit = min(MAX_LIMIT, max(MIN_LIMIT, len(brief) // CHARS_PER_RULE))
        rules = (ask("hunt-rules", [SystemMessage(content=LIST_RULES.replace("{limit}", str(limit))), HumanMessage(content=brief)]) or {}).get("rules")
        return cls([str(r).strip() for r in rules if str(r).strip()] if isinstance(rules, list) else [], tips)

    def note(self, step: dict[str, Any], got: dict[str, Any]) -> None:
        """这一步真的发出去了，记到它验证的规则上。"""
        ok = _reached(got)
        for r in set(re.findall(r"R\d+", str(step.get("rule") or ""))):
            if r in self.rules:
                self.tried[r] += 1
                if ok:
                    self.reached.add(r)

    def _done(self, r: str) -> bool:
        return self.tried[r] >= ENOUGH and r in self.reached

    def tested(self) -> list[str]:
        return [t for r, t in self.rules.items() if self._done(r)]

    def untested(self) -> list[str]:
        return [f"{r} {t}" for r, t in self.rules.items() if not self._done(r)]

    def note_for_explorers(self) -> str:
        text = RULES_NOTE.replace("{rules}", "\n".join(f"{r} {t}" for r, t in self.rules.items())) if self.rules else ""
        return f"{text}\n{HINT}" if self.tips else text

    def gaps(self) -> str:
        """交给补漏的那段话。"""
        return "【还没有真正验证过的规则】\n" + ("\n".join(self.untested()) or "都测过了，直接测规则交叉的地方")

    def outcome(self) -> str:
        left = self.untested()
        return f"{len(self.rules)} 条规则验证了 {len(self.rules) - len(left)} 条" + (f"，这次没测到：{clip('；'.join(left), 600)}" if left else "")

    def double_check(self) -> str:
        left = self.untested()
        return DOUBLE_CHECK + ("\n平台记录里还没真正验证过的规则，属于你这个方向的补上：" + "；".join(left) if left else "")
