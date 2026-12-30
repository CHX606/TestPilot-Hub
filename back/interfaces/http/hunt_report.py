"""把找到的问题整理成一份能直接发给别人的报告：一个 HTML 文件，截图都在里面，浏览器打开就能看、能打印成 PDF。"""

from __future__ import annotations

import base64
from datetime import datetime, timedelta, timezone
from html import escape
import json
from typing import Any

SEVERITY = {"critical": "严重", "major": "一般", "minor": "轻微"}
STATUS = {"OPEN": "待确认", "CONFIRMED": "等修复", "FIXED": "已修好", "IGNORED": "不算问题", "REJECTED": "没采纳"}
OPS = {"eq": "是", "ne": "不是", "in": "是其中之一", "not_in": "不是", "contains": "包含", "not_contains": "不包含", "lt": "小于", "le": "不大于", "gt": "大于", "ge": "不小于"}
CSS = """
body{font:15px/1.7 system-ui,'Microsoft YaHei',sans-serif;color:#171a23;max-width:900px;margin:0 auto;padding:32px 20px}
h1{font-size:24px;margin:0;padding-top:14px;border-top:4px solid #3352e0}h2{font-size:18px;margin:36px 0 12px}h3{font-size:16px;margin:0}.muted{color:#61687a}
table{border-collapse:collapse;width:100%}th,td{text-align:left;padding:6px 10px;border-bottom:1px solid #e6e8ef;vertical-align:top;overflow-wrap:anywhere}
article{border:1px solid #e6e8ef;border-radius:12px;padding:16px 18px;margin:14px 0;break-inside:avoid}
.sev{font-size:13px;padding:1px 8px;border-radius:4px;background:#eee;margin-right:8px}.critical{background:#fbe4e1;color:#8f1d14}.major{background:#fbefd5;color:#714a00}
.pair{display:grid;grid-template-columns:1fr 1fr;gap:12px;margin:12px 0}.pair div{padding:12px 14px;border-radius:10px;overflow-wrap:anywhere}
.want{background:#eaf4ec}.got{background:#fbeceb}ol{padding-left:22px}code{overflow-wrap:anywhere}img{max-width:100%;border:1px solid #ddd;margin-top:8px}
@media(max-width:600px){.pair{grid-template-columns:1fr}}
"""


def _value(v: Any) -> str:
    return "" if v is None else (v or "空的") if isinstance(v, str) else json.dumps(v, ensure_ascii=False)


def must_text(f: dict[str, Any]) -> str:
    rule = f"{OPS.get(f['op'], f['op'])} {_value(f.get('expected'))}"
    return f["why"] + ("" if isinstance(f.get("expected"), bool) else f"（{rule}）") if f.get("why") else rule


def _pair(f: dict[str, Any]) -> str:
    return f"<div class='pair'><div class='want'><b>应该</b><br>{escape(must_text(f))}</div><div class='got'><b>实际</b><br>{escape(f['said'])}</div></div>"


def step_text(t: dict[str, Any]) -> str:
    who = "不登录" if t["as"] == "anonymous" else f"用 {t['as']}"
    many = f"同时 {t['parallel']} 次 " if (t.get("parallel") or 1) > 1 else ""
    return f"{who} {many}{t['method']} {t['path']}"


def sent_values(t: dict[str, Any]) -> list[str]:
    return [_value(t[k]) for k in ("query", "json", "files") if t.get(k)]


def _step(t: dict[str, Any]) -> str:
    sent = "".join(f" <code>{escape(v)}</code>" for v in sent_values(t))
    result = "" if t.get("web") else f" → {escape(_value(t.get('status')))}"
    return f"<li>{escape(step_text(t))}{sent}{result}</li>"


def _finding(n: int, f: dict[str, Any], shot: bytes | None, name: Any) -> str:
    picture = f"<img alt='截图' src='data:image/jpeg;base64,{base64.b64encode(shot).decode()}'>" if shot else ""
    facts = [("影响", f.get("impact")), ("依据", f.get("rule")), ("排查方向", f.get("suggestion")), ("需要确认", f.get("reason") if f.get("unsure") else ""), ("负责人", name(f["owner"]) if f.get("owner") else "")]
    return (f"<article><h3><span class='sev {f['severity']}'>{SEVERITY[f['severity']]}</span>{n}. {escape(f['title'])}</h3>"
            f"<p class='muted'>{f['finding_id']} · {escape(f['module'])} · {STATUS[f['status']]}</p>"
            + "".join(f"<p><b>{k}</b>　{escape(str(v))}</p>" for k, v in facts if v) + "".join(map(_pair, f["failed"]))
            + "<p><b>复现步骤</b></p><ol>" + "".join(map(_step, f["trace"])) + f"</ol>{picture}</article>")


def _table(head: tuple[str, ...], rows: list[tuple[Any, ...]]) -> str:
    return "<table><tr>" + "".join(f"<th>{h}</th>" for h in head) + "</tr>" + "".join("<tr>" + "".join(f"<td>{escape(str(c))}</td>" for c in r) + "</tr>" for r in rows) + "</table>"


def _coverage(hunts: list[dict[str, Any]]) -> str:
    """最近一次接口和最近一次网页各测了什么、没测到什么。"""
    parts = []
    for kind, label in (("api", "接口"), ("web", "网页")):
        h = next((h for h in hunts if h["kind"] == kind and h["status"] in {"DONE", "STOPPED"}), None)
        if not h:
            parts.append(f"<p>{label}：还没测过</p>")
            continue
        s, left = h["summary"], h["summary"].get("rules_untested") or []
        parts.append(f"<p>{label}：最近一次 {h['started_at'][:10]}，操作 {s.get('requests', 0)} 次，验证了 {len(s.get('rules_tested') or [])} 条规则"
                     + (f"，还有 {len(left)} 条没测到：</p><ul>" + "".join(f"<li>{escape(x)}</li>" for x in left) + "</ul>" if left else "。</p>"))
    return "".join(parts)


def render(findings: list[dict[str, Any]], hunts: list[dict[str, Any]], shot: Any, name: Any, target: str) -> str:
    live = [f for f in findings if f["status"] in {"OPEN", "CONFIRMED"}]
    fixed, rejected = [f for f in findings if f["status"] == "FIXED"], [f for f in findings if f["status"] == "REJECTED"]
    modules = sorted({f["module"] for f in live}, key=lambda m: -sum(f["module"] == m for f in live))
    now = datetime.now(timezone(timedelta(hours=8))).strftime("%Y-%m-%d %H:%M")
    counts = _table(("模块", *SEVERITY.values(), "合计"), [(m, *(sum(f["module"] == m and f["severity"] == s for f in live) for s in SEVERITY), sum(f["module"] == m for f in live)) for m in modules])
    body = [f"<h1>测试报告</h1><p class='muted'>{escape(target)} · {now}（北京时间）</p>",
            f"<p>待处理 <b>{len(live)}</b> 个，其中严重 <b>{sum(f['severity'] == 'critical' for f in live)}</b> 个；已修好 <b>{len(fixed)}</b> 个。</p>", counts if live else "",
            "<h2>测了哪些，没测哪些</h2>", _coverage(hunts), "<h2>待处理的问题</h2>" if live else "",
            *(_finding(i, f, shot(f["finding_id"]), name) for i, f in enumerate(live, 1))]
    if fixed:
        body += ["<h2>已修好</h2>", _table(("编号", "问题", "模块"), [(f["finding_id"], f["title"], f["module"]) for f in fixed])]
    if rejected:
        body += ["<h2>没采纳的</h2><p class='muted'>复现过，但评审认为不是问题。如果判错了，可以在页面上捡回来。</p>", _table(("问题", "理由"), [(f["title"], f.get("reason") or "") for f in rejected])]
    return f"<!doctype html><html lang='zh-CN'><meta charset='utf-8'><meta name='viewport' content='width=device-width'><title>测试报告</title><style>{CSS}</style><body>{''.join(body)}</body></html>"
