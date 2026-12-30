"""画面测量、上传、拖动：每个考题 bug 都要量得出来，健康版本不能误判。"""

from __future__ import annotations

from collections.abc import Iterator

import pytest

from back.execution.probe import ProbeError
from back.execution.made_files import make_file
from back.execution.web_probe import WebProber, replay_web
from back.execution.web_trace import trace_item
from back.execution.web_visual import scan
from back.execution.web_window import WebTarget, browser
from benchmarks.hunt_eval import board_app
from benchmarks.hunt_eval.web_target import switch, web_target
from tests.board_cases import CASES, DONE, OPEN, drag, put
from tests.web_cases import go, see


@pytest.fixture(scope="module")
def board() -> Iterator[WebTarget]:
    with web_target(board_app) as target, browser():
        yield target


def test_every_planted_bug_has_an_answer() -> None:
    assert set(CASES) == set(board_app.BUGS)


@pytest.mark.parametrize("bug", CASES)
def test_answer_separates_healthy_from_buggy(board: WebTarget, bug: str) -> None:
    steps, checks = CASES[bug]
    switch([], board_app)
    healthy = replay_web(board, steps, checks)
    assert not healthy["error"] and not healthy["failed"], healthy
    switch([bug], board_app)
    broken = replay_web(board, steps, checks)
    assert not broken["error"] and broken["failed"], broken


@pytest.mark.parametrize("bug,hint", [("", ""), ("overdue_invisible", "已逾期"), ("badge_covers_title", "盖住"), ("title_cut", "没有显示完整")])
def test_scan_points_at_real_problems_only(board: WebTarget, bug: str, hint: str) -> None:
    switch([bug] if bug else [], board_app)
    board_app.W.add("联系场地方确认投影设备音响话筒和现场网络并记录负责人电话与到场时间安排", "todo", 3, 0, "林一")
    p = WebProber(board)
    try:
        found = scan(p.run(go("lin"))["window"].page)
    finally:
        p.close()
    assert any(hint in f for f in found) if hint else found == [], found


def test_files_are_made_up_not_read_from_disk() -> None:
    f = make_file({"name": "C:/Windows/win.ini", "kb": 2})
    assert len(f["buffer"]) == 2048 and set(f["buffer"]) == {ord("a")}
    assert make_file({"name": "空.pdf", "kb": 0})["buffer"] == b""
    for bad in ({"kb": 1}, {"name": "x", "kb": 99_999}):
        with pytest.raises(ValueError):
            make_file(bad)


def test_new_tabs_and_downloads_are_not_mistaken_for_no_reaction(board: WebTarget) -> None:
    switch([], board_app)
    p = WebProber(board)
    try:
        page = p.run(go("lin"))["window"].page
        page.evaluate("""() => document.body.insertAdjacentHTML('beforeend',
            '<a href="/?new" target="_blank">看说明</a><a download="名单.csv" href="data:text/csv;charset=utf-8,%E5%A7%93%E5%90%8D%0A%E6%9E%97%E4%B8%80">导出</a>')""")
        tab = p.run({"id": "tab", "do": "click", "target": {"text": "看说明"}})
        save = p.run({"id": "save", "do": "click", "target": {"text": "导出"}})
        assert tab["opened"][0].endswith("/?new") and not any(x.url.endswith("/?new") for x in page.context.pages)
        assert save["downloads"] == ["名单.csv\n姓名\n林一"]
        assert p.check({"step": "save", "path": "download", "op": "contains", "value": "林一"})[0]
        assert "打开了新标签页" in trace_item({"id": "tab", "do": "click", "target": {"text": "看说明"}}, tab, p.names)["response"]
    finally:
        p.close()


@pytest.mark.parametrize("width", [1280, 375])
def test_drag_takes_the_right_card_when_page_must_scroll(board: WebTarget, width: int) -> None:
    switch([], board_app)
    for i in range(12):
        board_app.W.add(f"很多卡片 {i:02}", "todo", 3, 0, "林一")
    out = replay_web(board, [go("lin"), {"id": "v", "do": "viewport", "width": width, "height": 700}, drag("很多卡片 11", DONE)],
                     [see("很多卡片 11", target=DONE), see("很多卡片 10", op="not_contains", target=DONE)])
    assert not out["error"] and not out["failed"], out


def test_progress_bar_and_split_text_are_measured_as_people_see_them(board: WebTarget) -> None:
    switch([], board_app)
    bar = {"role": "progressbar", "in": {"role": "article", "name": "制作宣传海报"}}
    checks = [see(30, path="width_pct", op="eq", target=bar), see("林一 30%", target={"role": "article", "name": "制作宣传海报"})]
    assert replay_web(board, [go("lin", sid="end")], checks)["failed"] == []


def test_broken_picture_is_hinted_right_after_upload(board: WebTarget) -> None:
    switch(["thumb_broken"], board_app)
    p = WebProber(board)
    try:
        for s in OPEN:
            p.run(s)
        assert any("图片没有显示出来：现场.png" in h for h in scan(p.run(put("现场.png"))["window"].page))
    finally:
        p.close()
