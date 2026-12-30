"""“报销系统”考题里每个界面 bug 的标准答案：健康版本上全过，只打开那个 bug 时不过。"""

from __future__ import annotations

from typing import Any

Step = dict[str, Any]


def btn(name: str) -> Step:
    return {"role": "button", "name": name}


def go(who: str, path: str = "#/", sid: str = "") -> Step:
    return {"id": sid or f"go-{who}", "as": who, "do": "goto", "path": path}


def click(name: str, sid: str = "end", **kw: Any) -> Step:
    return {"id": sid, "do": "click", "target": btn(name), **kw}


def fill(label: str, value: str) -> Step:
    return {"id": f"f-{label}", "do": "fill", "target": {"label": label}, "value": value}


def new(title: str = "{{run}} 差旅", amount: str = "120.5", note: str = "出差", day: str = "{{date:-1d}}") -> list[Step]:
    return [{"id": "new", "do": "goto", "path": "#/new"}, fill("标题", title), fill("金额（元）", amount), fill("消费日期", day), fill("说明", note)]


def see(value: Any, step: str = "end", path: str = "text", op: str = "contains", **kw: Any) -> Step:
    return {"step": step, "path": path, "op": op, "value": value, **kw}


STATUS = {"css": "#d-status"}
MADE = [go("wang"), *new(), {**click("提交"), "id": "made", "save": {"no": {"path": "url", "match": "BX\\d+"}}}]
OVER = [go("wang"), *new(amount="50000"), click("提交", "a"), *new(amount="50000"), click("提交")]

CASES: dict[str, tuple[list[Step], list[Step]]] = {
    "total_page_only": ([go("sun", sid="end")], [see(16719.8, path="number", op="eq", target={"css": "#total"})]),
    "filter_keeps_page": ([go("sun"), click("下一页", "n"), {"id": "end", "do": "select", "target": {"label": "状态"}, "value": "已驳回"}], [see("团队午餐")]),
    "search_unescaped": ([go("wang"), *new("A&B {{run}}"), click("提交", "a"), go("wang", sid="l"), fill("搜索标题", "&B {{run}}"), click("搜索")], [see(1, path="count", op="eq", target={"css": "tbody tr"})]),
    "back_loses_filter": ([go("wang"), {"id": "s", "do": "select", "target": {"label": "状态"}, "value": "已驳回"}, {"id": "o", "do": "click", "target": {"text": "BX1004"}},
                           {"id": "end", "do": "click", "target": {"role": "link", "name": "返回列表"}}], [see(1, path="count", op="eq", target={"css": "tbody tr"})]),
    "double_submit": ([go("wang"), *new(), {**click("提交"), "do": "double_click"}, go("wang", sid="list")], [see(1, "list", path="count", op="eq", target={"text": "{{run}} 差旅"})]),
    "amount_drops_cents": ([go("wang", sid="end")], [see("¥49.90")]),
    "date_shift": ([go("wang"), *new(), click("提交")], [see("{{date:-1d}}")]),
    "server_error_silent": (OVER, [see("额度", target={"role": "alert"})]),
    "server_error_clears_form": (OVER, [see("{{run}} 差旅", path="value", op="eq", target={"label": "标题"})]),
    "cancel_still_withdraws": ([*MADE, click("撤回", dialog="dismiss")], [see("待审批", op="eq", target=STATUS), see("确定撤回", path="dialog")]),
    "approve_shown_to_all": (MADE, [see(False, "made", path="visible", op="eq", target=btn("通过"))]),
    "title_as_html": ([go("wang"), *new("<b>粗</b>"), click("提交")], [see("<b>粗</b>", target={"css": "#d-title"})]),
    "stale_after_action": ([*MADE, go("chen", "#/e/{{no}}"), click("通过")], [see("已通过", op="eq", target=STATUS)]),
    "badge_stale": ([*MADE, {**go("chen", "#/e/{{no}}"), "save": {"n": {"path": "number", "target": {"css": "#todo"}}}}, click("通过")],
                    [see("{{n - 1}}", path="number", op="eq", target={"css": "#todo"})]),
    "no_note_crash": ([go("wang"), *new(note=""), click("提交")], [see([], path="errors", op="eq"), see("待审批")]),
    "mobile_overflow": ([go("wang"), {"id": "v", "do": "viewport", "width": 375, "height": 740}, {"id": "end", "do": "goto", "path": "#/new"}], [see(0, path="overflow", op="eq")]),
    "reject_without_reason": ([*MADE, go("chen", "#/e/{{no}}"), click("驳回")], [see("待审批", op="eq", target=STATUS)]),
    "conflict_silent": ([*MADE, go("chen", "#/e/{{no}}"), {**click("撤回", "w"), "as": "wang"}, {**click("通过"), "as": "chen"}], [see("已经被处理过了")]),
    "logout_keeps_data": ([go("wang"), click("退出", "out"), {"id": "end", "do": "back"}], [see("合计", op="not_contains")]),
    "limit_silent": ([go("wang"), *new(amount="50001"), click("提交")], [see("50,000", target={"role": "alert"})]),
}
