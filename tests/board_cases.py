"""“活动看板”考题里每个 bug 的标准答案：健康版本上全过，只打开那个 bug 时不过。"""

from __future__ import annotations

from typing import Any

from tests.web_cases import Step, go, see

DOING, DONE = {"role": "region", "name": "进行中"}, {"role": "region", "name": "已完成"}
LONG = "{{run}} 联系场地方确认投影设备音响话筒和现场网络并记录负责人电话与到场时间安排"
FILES = {"css": ".files li"}


def add(title: str = "{{run}} 卡片") -> list[Step]:
    return [go("lin"), {"id": "f-new", "do": "fill", "target": {"label": "新卡片标题"}, "value": title}, {"id": "add", "do": "click", "target": {"role": "button", "name": "新建"}}]


def drag(card: str, to: Step, sid: str = "end") -> Step:
    return {"id": sid, "do": "drag", "target": {"role": "article", "name": card}, "to": to}


def put(name: str, kb: float = 5, sid: str = "end") -> Step:
    return {"id": sid, "do": "upload", "target": {"css": "#file"}, "files": [{"name": name, "kb": kb}]}


OPEN = [*add(), {"id": "open", "do": "click", "target": {"role": "link", "name": "{{run}} 卡片"}}]
NEW = "{{run}} 卡片"
HOME = go("lin", sid="end")

CASES: dict[str, tuple[list[Step], list[Step]]] = {
    "overdue_invisible": ([HOME], [see(3, path="contrast", op="ge", target={"text": "已逾期"})]),
    "badge_covers_title": ([HOME], [see(5, path="covered", op="lt", target={"role": "link", "name": "采购伴手礼"})]),
    "title_cut": ([*add(LONG)], [see(False, "add", path="clipped", op="eq", target={"role": "link", "name": LONG})]),
    "bar_wrong_width": ([HOME], [see(30, path="width_pct", op="eq", target={"css": "i", "in": {"role": "article", "name": "制作宣传海报"}})]),
    "thumb_broken": ([*OPEN, put("现场.png")], [see(True, path="loaded", op="eq", target={"role": "img", "name": "现场.png"})]),
    "mobile_save_covered": ([go("lin"), {"id": "v", "do": "viewport", "width": 375, "height": 740}, {"id": "end", "do": "goto", "path": "#/c/C1"}], [see(True, path="clickable", op="eq", target={"text": "上传附件"})]),
    "drag_not_saved": ([*add(), drag(NEW, DONE, "d"), {"id": "end", "do": "reload"}], [see(NEW, target=DONE)]),
    "count_stale": ([go("lin"), drag("准备签到表", DONE)], [see("已完成（2）")]),
    "wip_limit_off": ([go("lin"), drag("准备签到表", DOING, "a"), drag("采购伴手礼", DOING)], [see("最多 3 张", target={"role": "alert"})]),
    "done_can_move": ([go("lin"), drag("预订场地", DOING)], [see("预订场地", target=DONE)]),
    "done_progress_kept": ([go("lin"), drag("准备签到表", DONE)], [see("100%", target={"role": "article", "name": "准备签到表"})]),
    "size_unchecked": ([*OPEN, put("大图.png", 2100)], [see("2 MB", target={"role": "alert"})]),
    "type_unchecked": ([*OPEN, put("工具.exe")], [see("只能上传", target={"role": "alert"})]),
    "same_name_overwrites": ([*OPEN, put("合同.pdf", 5, "a"), put("合同.pdf", 9)], [see(2, path="count", op="eq", target=FILES)]),
    "delete_removes_all": ([*OPEN, put("甲.pdf", sid="a"), put("乙.jpg", sid="b"), {"id": "end", "do": "click", "target": {"role": "button", "name": "删除", "nth": 0}}],
                           [see("乙.jpg", target={"css": ".files"}), see(True, "b", path="loaded", op="eq", target={"role": "img", "name": "乙.jpg"})]),
    "upload_error_silent": ([*OPEN, put("空.pdf", 0)], [see("空文件", target={"role": "alert"})]),
}
