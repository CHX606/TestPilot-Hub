"""独立评审：换一个没参与探索的角色，对照文档逐条判断是不是真 bug，并合并重复的。

评审会犯两种错：把文档没写的当成规则（误报），把文档没提的真问题删掉（漏报）。
所以要它抄出文档原文，由平台核对有没有这句话；驳回却拿不出原文的不删，标成“需要人工确认”排在最后。
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import dataclass, field
import json
import re
from typing import Any

from langchain_core.messages import HumanMessage, SystemMessage

from back.execution.probe import sent
from back.workflows.api_spec import clip
from back.workflows.hunt_prompts import JUDGE

BATCH = 8
SEVERITY_ORDER = {"critical": 0, "major": 1, "minor": 2}
NO_DOC_NEEDED = ("步骤有误", "个人偏好")  # 驳回理由是这两种时，不用抄文档原文


@dataclass
class Finding:
    title: str
    rule: str
    severity: str
    steps: list[dict[str, Any]]
    checks: list[dict[str, Any]]
    lens: str
    failed: list[dict[str, Any]] = field(default_factory=list)
    trace: list[dict[str, Any]] = field(default_factory=list)
    reproduced: str = ""
    reason: str = ""
    suggestion: str = ""
    shot: bytes | None = None  # 网页问题的截图
    auto: bool = False  # 平台自己记下的报错（5xx、脚本报错），不是模型判断的
    unsure: bool = False  # 文档没写清楚，要人来定
    impact: str = ""  # 一句话说清影响谁
    twin: Finding | None = None  # 和哪条是同一个问题
    code: dict[str, Any] | None = None  # 是哪段代码造成的；从代码疑点查出来的一开始就有

    def public(self) -> dict[str, Any]:
        return {k: getattr(self, k) for k in ("title", "rule", "severity", "steps", "checks", "lens", "failed", "trace", "reproduced", "reason", "suggestion", "unsure", "impact", "code")}


def dropped(findings: list[Finding], kept: list[Finding]) -> list[dict[str, Any]]:
    """没报出来的也完整交出去。same_as 是和第几条重复；None 是评审认为不是问题。"""
    at = {id(f): i for i, f in enumerate(kept)}
    return [{**f.public(), "same_as": at.get(id(f.twin)) if f.twin else None} for f in findings if id(f) not in at]


def _plain(text: str) -> str:
    return re.sub(r"[\W_]+", "", text).lower()


def found_in(text: str, source: str) -> list[str]:
    """这段话里哪几句是文档原文（忽略标点空格）。太短的不算，免得碰巧对上。"""
    where = _plain(source)
    return [s.strip() for s in re.split(r"[。；;\n]", text) if len(_plain(s)) >= 6 and _plain(s) in where]


def quoted(text: str, source: str) -> bool:
    return bool(found_in(text, source))


def source_of(rule: str, chunks: list[dict[str, Any]]) -> dict[str, Any] | None:
    """依据那句话出自哪份资料的哪一节。只找原文，不用模型；找不到就是文档里没有这句。"""
    best: dict[str, Any] | None = None
    for c in chunks:
        meta, text = c.get("metadata") or c, str(c.get("content") or c.get("page_content") or c.get("text") or "")
        hits = found_in(rule, text)
        if hits and (best is None or sum(map(len, hits)) > sum(map(len, best["hits"]))):
            best = {"filename": str(meta.get("filename") or ""), "section": str(meta.get("section_title") or ""), "content": text[:4000], "hits": hits}
    return best


def _crash(f: Finding) -> tuple[str, str, str]:
    """（把服务端弄报错的那个请求, 哪个接口违反了哪句规则, 给评审看的写法）。变量名各人起的不一样，不算不同。"""
    bad = {str(x.get("step")) for x in f.failed}
    for step, t in zip(f.steps, f.trace):
        codes = t["status"] if isinstance(t["status"], list) else [t["status"]]
        if str(t["id"]) in bad and any(isinstance(c, int) and c >= 500 for c in codes):
            asked, where = (re.sub(r"\{\{\s*[A-Za-z_]\w*\s*\}\}", "{{}}", json.dumps([t["method"], *(step.get(k) or None for k in keys)], ensure_ascii=False, sort_keys=True))
                            for keys in (("path", "query", "json", "files"), ("path",)))
            # 同时发才报错的，和填错内容报错不是一回事；写“通用”的没有指明是哪条规则。这两种让评审去判断
            vague = (t.get("parallel") or 1) > 1 or f.rule.startswith("通用")
            return asked, "" if vague else f"{where} {_plain(f.rule)}", sent(t)
    return "", "", ""


def _merge_crashes(findings: list[Finding]) -> None:
    """服务端报错里明摆着是同一个问题的，不用问评审：
    - 同一个接口、违反同一句规则，只是填的内容不一样：留最严重的那条；
    - 平台自动记了一次、测试又报了一次，请求一模一样：留测试写的，标题更清楚。"""
    written, first, auto = {}, {}, [f for f in findings if f.auto]
    for f in sorted((f for f in findings if not f.auto), key=lambda f: SEVERITY_ORDER.get(f.severity, 1)):
        request, broken, _ = _crash(f)
        head = first.setdefault(broken, f) if broken else f
        if head is not f:
            f.twin, f.reason = head, f"与「{head.title}」是同一个接口、违反同一句规则，都是服务端报错"
            head.code = head.code or f.code
        written.setdefault(request, head)
    for f in auto:
        if (request := _crash(f)[0]) and (twin := written.get(request)):
            f.twin, f.reason, twin.auto = twin, f"与「{twin.title}」是同一个请求引起的同一次报错", True  # 服务端报错是平台亲眼看到的，评审不能删


def _headline(f: Finding) -> str:
    """自动记的报错，标题里只有接口：要带上当时的参数，评审才看得出是不是同一个问题。"""
    asked = _crash(f)[2] if f.auto else ""
    return f"{f.title}（{clip(asked, 160)}）" if asked else f.title


def _basis(f: Finding, source: str) -> str:
    if f.auto:
        return "平台自动记录的报错"
    if quoted(f.rule, source):
        return "文档里有这句原文"
    return "文档里没有这句原文，是测试自己的理解或者常识"


def _item(n: int, f: Finding, source: str) -> str:
    trace = "\n".join(
        f"    {t.get('at', '')} {t['id']} {t['as']} {t['method']} {t['path']} {clip(sent(t), 360)}"
        f" → {t['status'] or ''} {clip(str(t['response']), 260)}" for t in f.trace)
    return (f"B{n}（{f.lens}）{f.title}\n  测试认为违反的规则：{f.rule}\n  平台核对：{_basis(f, source)}\n"
            f"  没达到的预期：{json.dumps(f.failed, ensure_ascii=False)}\n  实际过程：\n{trace}")


def _named(text: str, me: Finding, known: dict[str, Finding]) -> str:
    """评审会写“与 B5 相同”，编号只有这一轮的模型看得懂，换成那条的标题。"""
    def name(m: re.Match[str]) -> str:
        other = known.get(m[2])
        return m[0] if other is None else f"{m[1]}{'自己' if other is me else f'「{other.title}」'}"
    return re.sub(r"([与和跟同见])\s*([BK]\d+)(?![A-Za-z0-9_])\s*", name, text)


def _decide(f: Finding, v: dict[str, Any] | None, source: str, known: dict[str, Finding]) -> bool:
    """按评审结论处理一条，返回要不要报出来。"""
    if v is None:  # 评审没给结论：不能悄悄丢掉，照常报出来，标明没评审
        f.reason, f.unsure = "评审没有给出结论，请人工确认", True
        return True
    f.reason, f.suggestion, f.impact = (_named(str(v.get(k) or ""), f, known) for k in ("reason", "suggestion", "impact"))
    twin = known.get(str(v.get("duplicate_of") or ""))
    if twin is not None and twin is not f:
        f.twin = twin.twin or twin
        f.twin.code = f.twin.code or f.code
        return False
    if v.get("severity") in {"critical", "major", "minor"}:
        f.severity = v["severity"]
    if f.auto and all(s.get("do") in {"goto", "reload", "viewport"} for s in f.steps):  # 只是打开页面就报错：往往和当时已有的数据有关
        f.unsure, f.reason = True, "需要人工确认：打开页面时报过错，可能和当时已有的数据有关，换干净环境不一定出现"
        return True
    if v.get("verdict") == "bug" or f.auto:
        return True
    evidence = str(v.get("evidence") or "")
    if v.get("verdict") == "not_bug" and (evidence.startswith(NO_DOC_NEEDED) or quoted(evidence, source)):
        return False
    f.unsure, f.reason = True, f"需要人工确认：{f.reason}"
    return True


def review(findings: list[Finding], brief: str, source: str, extra: str, ask: Callable[[str, list[Any]], dict[str, Any] | None]) -> list[Finding]:
    """source 只能是用户给的文档：brief 里还有 AI 拆的规则清单，拿它核对等于让 AI 给自己作证。"""
    kept: list[Finding] = []
    _merge_crashes(findings)
    todo = [f for f in findings if f.twin is None]
    for at in range(0, len(todo), BATCH):
        batch = todo[at: at + BATCH]
        earlier = "\n".join(f"K{i + 1}：{_headline(f)}" for i, f in enumerate(kept)) or "无"
        items = "\n\n".join(_item(i + 1, f, source) for i, f in enumerate(batch))
        out = ask("hunt-judge", [SystemMessage(content=JUDGE + extra), HumanMessage(
            content=f"{brief}\n\n【之前已经确认的 bug（重复的话 duplicate_of 写它的编号）】\n{earlier}\n\n【疑似 bug】\n{items}")]) or {}
        verdicts = {str(v.get("id")): v for v in out.get("verdicts") or [] if isinstance(v, dict)}
        known = {f"K{i + 1}": f for i, f in enumerate(kept)} | {f"B{i + 1}": f for i, f in enumerate(batch)}
        kept += [f for i, f in enumerate(batch) if _decide(f, verdicts.get(f"B{i + 1}"), source, known)]
    ids = {id(f) for f in kept}
    for f in findings:  # 和它重复的那条自己都没留下：不能跟着一起消失，留一条让人看
        if f.twin is not None and f.twin.twin is not None:  # 那条又并进了别的：跟着指过去
            f.twin = f.twin.twin
        if f.twin is not None and id(f.twin) not in ids:
            f.unsure, f.twin, f.reason = True, None, f"需要人工确认：{f.reason}"
            kept.append(f)
    return sorted(kept, key=lambda f: (f.unsure, SEVERITY_ORDER.get(f.severity, 1)))  # 要人确认的排最后
