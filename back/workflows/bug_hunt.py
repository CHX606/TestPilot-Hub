"""探索找 bug（Mode D）：不假设被测系统是好的，像资深测试那样带着不同思路反复试探，专门找出和文档对不上的地方。
流程：
1. 把文档拆成带编号的规则清单（hunt_rules），后面按实际发出的步骤记录哪些测过；
2. 按不同思路分头探索。模型每轮给一批请求，平台执行后把结果交回去。给了代码目录时多一个方向：先看代码找疑点，再同样去验证；
3. 报 bug 必须附上从零开始的步骤和检查，平台当场用新数据重放，没复现的不收；服务端 5xx 平台自己记；
4. 补漏：只测还没真正验证过的规则；
5. 独立评审：没参与探索、也看不到代码的角色，对照文档逐条判断并合并重复的；拿不准的标成要人确认。
"""

from __future__ import annotations

from collections.abc import Callable
from concurrent.futures import ThreadPoolExecutor
import json
import logging
import threading
from time import perf_counter
from typing import Any

from langchain_core.messages import AIMessage, HumanMessage, SystemMessage

from back.execution.code_tree import CodeTree
from back.execution.login import Login
from back.execution.probe import ProbeError
from back.workflows.api_spec import clip
from back.workflows.code_clues import as_code, clues_how, suspect
from back.workflows.hunt_driver import ApiDriver
from back.workflows.hunt_health import Health
from back.workflows.hunt_judge import Finding, dropped, review
from back.workflows.hunt_model import Ask, Model
from back.workflows.hunt_prompts import EXPLORER, FOLLOW_UP, LENSES, PROTOCOL, brief_of
from back.workflows.hunt_rules import RuleBook

log = logging.getLogger(__name__)

MAX_REPORTS = 150  # 只防失控；重复的靠“同事已经报过”来避免
REPLAYS, RACE_REPLAYS = 2, 4
LENS_SHARE = 0.85  # 用量先平分给各个方向，剩下的留给补漏和评审
FOLLOW_UPS = 2  # 补漏最多几遍；第二遍只在还有规则没测到时才做


class BugHunter(ApiDriver):
    """对一个被测系统找 bug。ask 可以换成假的模型，方便测试。

    探索、重放、评审的流程对接口和网页都一样；怎么执行一步、怎么把结果讲给模型听，在 hunt_driver.py（网页版见 web_hunt.py）。
    """

    lenses = LENSES  # 接口版再加上按接口清单核对参数的方向
    protocol = PROTOCOL
    judge_extra = ""
    steps_per_turn = 14

    def __init__(
        self, *, base_url: str, roles: list[tuple[str, str, str]], docs: str, spec: str,
        max_turns: int = 7, workers: int = 4, token_budget: int = 1_500_000,
        known: list[str] | None = None, code: CodeTree | None = None, login: Login | None = None, tips: list[str] | None = None,
        ask: Ask | None = None, on_event: Callable[[str], None] | None = None, on_found: Callable[[Finding], None] | None = None,
    ) -> None:
        self.base_url = base_url
        self.login = login or Login(base_url)  # 登录用的请求头怎么写；登录不上的角色直接不用，免得把它的 401 当成 bug
        self.roles = roles = [r for r in roles if r[0] not in self.login.lost]
        self.tokens_by_role = {r: t for r, _, t in roles}
        self.max_turns, self.workers, self.budget = max_turns, workers, token_budget
        self.model = Model(ask)
        self.health = Health(self.login.trouble())
        self.say = on_event or (lambda _m: None)
        self.keep = on_found or (lambda _f: None)  # 复现一条就先存一条，中途断了也不丢
        self.spec, self.source = spec, f"{docs}\n{spec}"
        self.brief = brief_of(docs, spec, roles, known or [])
        self.lenses = [*self.lenses, *self.extra_lenses()]
        self.code, self.clues = code, {}  # 给了代码才多一个方向；别的方向和评审都看不到代码，免得跟着错的代码走
        self.stopped = False
        self.book, self.tips = RuleBook([]), tips or []
        self.findings: list[Finding] = []
        self.paged: dict[str, dict[str, Any]] = {}  # 每个列表接口留一份分页核对
        self.requests = 0
        # 同一时刻只让一位探索者动系统：并行探索时，别人的扣款、预订会让“前后对比”失真，造成误报
        self._gate = threading.Lock()
        self._lock = threading.Lock()

    def stop(self) -> None:
        """尽快停下：不再开新的一轮，已经复现的照常评审。"""
        self.stopped = True

    # ----- 探索 -----

    def _replay(self, steps: list[dict[str, Any]], checks: list[dict[str, Any]]) -> tuple[str, dict[str, Any]]:
        """返回 (复现情况, 最后一次失败的记录)。空字符串表示没复现。"""
        racy = self.racy(steps)
        times, bad, last = (RACE_REPLAYS if racy else REPLAYS), 0, {}
        for _ in range(times):
            with self._gate:
                got = self.replay_once(steps, checks)
            if got["error"]:
                return "", got
            if got["failed"]:
                bad, last = bad + 1, got
            elif not racy:
                return "", got
        if not bad:
            return "", got
        return "每次都复现" if bad == times else f"{times} 次里复现 {bad} 次", last

    def _accept(self, raw: Any, lens: str, *, auto: bool = False) -> str:
        """收下一条 bug：当场重放，返回给模型看的结果。auto 是平台自己记的报错。"""
        if not isinstance(raw, dict) or not raw.get("title"):
            return "这条没有标题，忽略了。"
        steps = [s for s in raw.get("steps") or [] if isinstance(s, dict)]
        checks = [c for c in raw.get("checks") or [] if isinstance(c, dict)]
        name = clip(str(raw["title"]), 80)
        if not steps or not checks:
            return f"「{name}」没有写步骤或检查，没有收下。"
        times, got = self._replay(steps, checks)
        if got.get("error"):
            return f"「{name}」重放不下去：{got['error']}。步骤要从零开始、自己造数据。改好再报。"
        if not times:
            return f"「{name}」没有复现：所有检查都满足了。各步结果：" + "；".join(f"{t['id']}={t['status'] or clip(str(t['response']), 80)}" for t in got["trace"]) + "。如果确实有问题，检查一下步骤和 checks；没有问题就算了。"
        if why := self.doubt(got):
            return f"「{name}」先没有收下：{why}"
        f = Finding(title=name, rule=clip(str(raw.get("rule") or ""), 300), severity=str(raw.get("severity") or "major"),
                    steps=steps, checks=checks, lens=lens, failed=got["failed"], trace=got["trace"], reproduced=times, shot=got.get("shot"), auto=auto)
        if clue := self.clues.get(str(raw.get("clue") or "")):  # 看代码猜到、又真的复现了：位置就是当初怀疑的那一处
            f.code = as_code(clue)
        with self._lock:
            self.findings.append(f)
        self.keep(f)
        self.say(f"[{lens}] 复现：{name}")
        return f"「{name}」已复现（{times}），收下了。"

    def _crash(self, lens: str, history: list[dict[str, Any]], index: int, crash: dict[str, Any]) -> None:
        with self._lock:
            if any(f.title == clip(crash["title"], 80) for f in self.findings):
                return
        for steps in self.shortest(history, index):
            before = len(self.findings)
            self._accept({"title": crash["title"], "severity": "major", "rule": crash["rule"], "steps": steps, "checks": [crash["check"]]}, lens, auto=True)
            if len(self.findings) > before:
                return

    def _act(self, probe: Any, wanted: list[Any], turn: int, history: list[dict[str, Any]], lens: str) -> list[str]:
        """执行这一轮的步骤，返回讲给模型听的结果。"""
        lines, crashes = [], []
        with self._gate:
            for s in [x for x in wanted if isinstance(x, dict)][:self.steps_per_turn]:
                s.setdefault("id", f"t{turn}_{len(history)}")
                try:
                    got = probe.run(s)
                except (ProbeError, ValueError, TypeError) as exc:
                    lines.append(f"[{s.get('id')}] 没发出去：{exc}")
                    continue
                self.requests += 1
                self.health.note(s, got)
                history.append(s)
                self.book.note(s, got)
                if page := self.page_check(history, got):
                    self.paged.setdefault(page["title"], page)  # 同一个接口换个编号还是同一个问题，只核对一次
                lines.append(self.brief_step(s, got))
                if crash := self.crash_of(s, got, probe):
                    crashes.append((len(history) - 1, crash))
            lines.append(self.round_end(probe))
        for i, crash in crashes:
            self._crash(lens, history, i, crash)
        return [x for x in lines if x]

    def explore(self, lens: str, system: str, opening: str) -> None:
        """浏览器偶尔会登录超时或崩掉，重来一次，不然整个方向就白丢了。"""
        for attempt in (1, 2):
            with self.session():
                probe = self.open_probe()
                try:
                    return self._explore(probe, lens, system + self.protocol, opening)
                except Exception:
                    if attempt == 2:
                        raise
                    log.exception("[%s] 探索中断，重来一次", lens)
                finally:
                    getattr(probe, "close", lambda: None)()

    def _explore(self, probe: Any, lens: str, system: str, opening: str) -> None:
        history: list[dict[str, Any]] = []
        messages: list[Any] = [SystemMessage(content=system), HumanMessage(content=f"{self.brief}\n\n{opening}")]
        doubled = False
        told: set[int] = set()  # 已经告诉过这位探索者的问题
        task, closing = f"hunt-{lens}", False
        share = self.budget - self.model.tokens if lens == "follow_up" else self.budget * LENS_SHARE / (len(self.lenses) + bool(self.code))
        start = self.model.spent[task]
        for turn in range(self.max_turns):
            if self.stopped or self.model.tokens >= self.budget or self.locked_out():
                return
            before = self.model.spent[task]
            out = self.model.json(task, messages)
            if out is None:
                self.health.unfinished.append(lens)
                self.say(f"[{lens}] 连不上模型，这个方向没测完")
                return
            lines = self._act(probe, out.get("steps") or [], turn, history, lens)
            for raw in (out.get("bugs") or [])[:8]:
                if len(self.findings) >= MAX_REPORTS:
                    lines.append("报的问题已经太多，后面的没有收下")
                    break
                lines.append(self._accept(raw, lens))
            left = 0 if closing else self.max_turns - turn - 1
            if not left:
                return
            # 再来两轮就超出分到的用量：下一轮收尾，把查到的报完，而不是到点直接断掉
            if self.model.spent[task] - start + 2 * (self.model.spent[task] - before) >= share and left > 1:
                left = 1
                self.say(f"[{lens}] 分到的用量快用完，下一轮收尾")
            closing = left == 1
            if out.get("done") and not out.get("bugs"):
                if doubled or left < 2:
                    return
                doubled = True  # 说测完了：让他自己逐条核对一遍再走，免得列了规则却没真测
                lines.append(self.book.double_check())
            with self._lock:
                fresh = [(id(f), f.title) for f in self.findings if f.lens != lens and id(f) not in told]
            if fresh:
                told |= {i for i, _ in fresh}
                lines.append("同事刚确认了这些问题，不用再报：" + "；".join(t for _, t in fresh))
            messages.append(AIMessage(content=json.dumps(out, ensure_ascii=False)))
            messages.append(self.tell(probe, "结果：\n" + "\n".join(lines) + f"\n\n还剩 {left} 轮。" + ("这是最后一轮，把已经确认、还没报的都报出来。" if left == 1 else "")))

    def _explore_code(self, docs: str) -> None:
        """白盒：先看代码找疑点，再像别人一样真的发请求验证。没复现的不算数。"""
        self.say("[code] 正在对照文档看代码")
        self.clues = suspect(self.code, docs, self.model.json)
        self.say(f"[code] 看代码怀疑 {len(self.clues)} 处" + ("，正在逐条验证" if self.clues else ""))
        if self.clues:
            self.explore("code", EXPLORER.replace("{name}", "代码里的疑点").replace("{how}", clues_how(self.clues)), "开始吧。")

    def _fill_gaps(self) -> None:
        """补漏：只测还没真正验证过的规则。"""
        for i in range(FOLLOW_UPS):
            if self.model.tokens >= self.budget or self.stopped or (i and not self.book.untested()):
                break
            self.say(f"补漏第 {i + 1} 遍：还有 {len(self.book.untested())} 条规则没真正验证过")
            known = "\n".join(f"- {f.title}" for f in self.findings) or "- 还没有"
            self.explore("follow_up", FOLLOW_UP, f"{self.book.gaps()}\n\n【已经确认的 bug】\n{known}\n\n开始吧。")
        self.say(self.book.outcome())

    def run(self) -> dict[str, Any]:
        started = perf_counter()
        self.book = RuleBook.read(self.brief, self.model.json, self.tips)
        if not self.model.answered:
            raise RuntimeError(self.model.why())
        self.say(f"从文档里整理出 {len(self.book.rules) - len(self.tips)} 条规则" + (f"，加上 {len(self.tips)} 条团队经验" if self.tips else ""))
        judge_brief, self.brief = self.brief, self.brief + self.book.note_for_explorers()  # 评审不看编号，免得写出“违反 R3”
        with ThreadPoolExecutor(self.workers) as pool:
            jobs = [pool.submit(self.explore, key, EXPLORER.replace("{name}", name).replace("{how}", how), "开始吧。") for key, name, how in self.lenses]
            if self.code:
                jobs.append(pool.submit(self._explore_code, judge_brief))
            for j in jobs:
                try:
                    j.result()
                except Exception:  # noqa: BLE001 - 一位探索者出错不影响其他人
                    log.exception("探索中断")
        for page in self.paged.values():
            self._accept(page, "contract")
        self._fill_gaps()
        if self.health.dead():
            raise RuntimeError("被测系统一直没有回应，这次什么都没测成。先确认它已经启动")
        for trouble in self.health.troubles():
            self.say(f"注意：{trouble}")
        self.say(f"探索完成：{len(self.findings)} 条复现，开始评审")
        kept = review(self.findings, judge_brief, self.source, self.judge_extra, self.model.json)
        return {
            "bugs": [f.public() for f in kept], "shots": [f.shot for f in kept], "dropped": dropped(self.findings, kept),
            "troubles": self.health.troubles(), "clues": len(self.clues), "rules_tested": self.book.tested(), "rules_untested": self.book.untested(), "cached_tokens": self.model.cached, "tokens_by_task": dict(self.model.spent), "requests": self.requests, "tokens": self.model.tokens, "seconds": round(perf_counter() - started),
        }
