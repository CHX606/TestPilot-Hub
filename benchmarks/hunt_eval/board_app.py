"""找网页 bug 的第二套考题：活动看板，专门考画面、拖动和上传。默认健康，W.bugs 里的名字各打开一个 bug。"""

from __future__ import annotations

from datetime import datetime, timedelta, timezone
import json
from pathlib import Path
import secrets
import threading
from typing import Any

from fastapi import FastAPI, File, HTTPException, Request, Response, UploadFile
from fastapi.responses import HTMLResponse
from pydantic import BaseModel, Field

BUGS: dict[str, str] = {
    "overdue_invisible": "“已逾期”的字和背景几乎一个颜色",
    "badge_covers_title": "负责人标签压住了卡片标题",
    "title_cut": "长标题被截断，看不到后半截",
    "bar_wrong_width": "进度条长度和百分比不一致",
    "thumb_broken": "图片附件的缩略图显示不出来",
    "mobile_save_covered": "手机上底部栏盖住了详情页的上传按钮",
    "drag_not_saved": "拖动后没有保存，刷新又回到原来的列",
    "count_stale": "拖动后列标题里的数量没变",
    "wip_limit_off": "“进行中”能放超过 3 张",
    "done_can_move": "已完成的卡片还能拖回去",
    "done_progress_kept": "拖到已完成后进度没有变成 100%",
    "size_unchecked": "超过 2 MB 的附件也能上传",
    "type_unchecked": "不允许的文件类型也能上传",
    "same_name_overwrites": "同名附件把前一个覆盖了",
    "delete_removes_all": "删除一个附件，同一张卡片的附件全没了",
    "upload_error_silent": "上传被拒绝时没有任何提示",
}
USERS = {"lin": {"name": "林一", "desc": "看板成员"}, "he": {"name": "何苗", "desc": "看板成员，和 lin 权限一样"}}
PASSWORD = "eval-only-pass"  # 只在本机评测里用
CN = timezone(timedelta(hours=8))  # 和浏览器用同一个“今天”
KINDS = {"png", "jpg", "pdf"}
HTML = (Path(__file__).parent / "board_app.html").read_text(encoding="utf-8")


class World:
    def __init__(self) -> None:
        self.lock = threading.RLock()
        self.bugs: set[str] = set()
        self.sessions: dict[str, str] = {}
        self.reset()

    def reset(self) -> None:
        self.cards: dict[str, dict[str, Any]] = {}
        self.blobs: dict[str, tuple[str, bytes]] = {}
        for title, column, days, progress, who in [
            ("预订场地", "done", -6, 100, "林一"), ("确认嘉宾名单", "doing", 4, 60, "何苗"), ("制作宣传海报", "doing", 7, 30, "林一"),
            ("采购伴手礼", "todo", -2, 10, "何苗"), ("准备签到表", "todo", 9, 0, "林一"),
        ]:
            self.add(title, column, days, progress, who)

    def add(self, title: str, column: str, days: int, progress: int, who: str) -> dict[str, Any]:
        cid = f"C{len(self.cards) + 1}"
        self.cards[cid] = {"id": cid, "title": title, "column": column, "due": (datetime.now(CN).date() + timedelta(days=days)).isoformat(), "progress": progress, "owner": who, "files": []}
        return self.cards[cid]


W = World()
app = FastAPI(title="活动看板", version="1.0.0")


class LoginBody(BaseModel):
    username: str
    password: str


class CardBody(BaseModel):
    title: str = Field(min_length=1, max_length=60)


class MoveBody(BaseModel):
    column: str = Field(pattern="^(todo|doing|done)$")


def me(request: Request) -> str:
    who = W.sessions.get(request.cookies.get("board_session", ""), "")
    if not who:
        raise HTTPException(401, "请先登录")
    return who


def card(cid: str) -> dict[str, Any]:
    if cid not in W.cards:
        raise HTTPException(404, "没有这张卡片")
    return W.cards[cid]


@app.post("/api/login", summary="登录")
def login(body: LoginBody, response: Response) -> dict[str, Any]:
    if body.username not in USERS or body.password != PASSWORD:
        raise HTTPException(400, "账号或密码不对")
    token = secrets.token_hex(12)
    W.sessions[token] = body.username
    response.set_cookie("board_session", token, httponly=True, samesite="lax")
    return {"name": USERS[body.username]["name"]}


@app.get("/api/cards", summary="全部卡片")
def cards(request: Request) -> dict[str, Any]:
    return {"me": USERS[me(request)]["name"], "items": list(W.cards.values())}


@app.post("/api/cards", status_code=201, summary="新建卡片")
def create(body: CardBody, request: Request) -> dict[str, Any]:
    who = me(request)
    if not body.title.strip():
        raise HTTPException(400, "请填写标题")
    with W.lock:
        return W.add(body.title.strip(), "todo", 7, 0, USERS[who]["name"])


@app.post("/api/cards/{cid}/move", summary="移动到另一列")
def move(cid: str, body: MoveBody, request: Request) -> dict[str, Any]:
    me(request)
    with W.lock:
        c = card(cid)
        if c["column"] == "done" and body.column != "done" and "done_can_move" not in W.bugs:
            raise HTTPException(409, "已完成的不能再改")
        busy = sum(x["column"] == "doing" and x is not c for x in W.cards.values())
        if body.column == "doing" and busy >= 3 and "wip_limit_off" not in W.bugs:
            raise HTTPException(409, "进行中最多 3 张")
        after = {**c, "column": body.column}
        if body.column == "done" and "done_progress_kept" not in W.bugs:
            after["progress"] = 100
        if "drag_not_saved" not in W.bugs:
            c.update(after)
        return after


def refuse(c: dict[str, Any], name: str, size: int) -> str:
    if name.rsplit(".", 1)[-1].lower() not in KINDS and "type_unchecked" not in W.bugs:
        return "只能上传 png、jpg、pdf"
    if size > 2 * 1024 * 1024 and "size_unchecked" not in W.bugs:
        return "每个附件不能超过 2 MB"
    if not size:
        return "不能上传空文件"
    return "每张卡片最多 3 个附件" if len(c["files"]) >= 3 else ""


@app.post("/api/cards/{cid}/files", status_code=201, summary="上传附件")
def attach(cid: str, request: Request, file: UploadFile = File()) -> dict[str, Any]:
    me(request)
    data, name = file.file.read(), (file.filename or "").replace("%22", '"')  # 浏览器提交时会把引号写成 %22
    with W.lock:
        c = card(cid)
        if why := refuse(c, name, len(data)):
            raise HTTPException(400, why)
        if "same_name_overwrites" in W.bugs:
            c["files"] = [f for f in c["files"] if f["name"] != name]
        fid = secrets.token_hex(4)
        W.blobs[fid] = (file.content_type or "application/octet-stream", data)
        c["files"] = [*c["files"], {"id": fid, "name": name, "size": len(data)}]
        return c


@app.post("/api/cards/{cid}/files/{fid}/delete", summary="删除附件")
def detach(cid: str, fid: str, request: Request) -> dict[str, Any]:
    me(request)
    with W.lock:
        c = card(cid)
        c["files"] = [] if "delete_removes_all" in W.bugs else [f for f in c["files"] if f["id"] != fid]
        return c


@app.get("/api/files/{fid}", summary="附件内容")
def blob(fid: str, request: Request) -> Response:
    me(request)
    if fid not in W.blobs or "thumb_broken" in W.bugs:
        raise HTTPException(404, "没有这个附件")
    kind, data = W.blobs[fid]
    return Response(data, media_type=kind)


@app.get("/", response_class=HTMLResponse, include_in_schema=False)
def page() -> HTMLResponse:
    return HTMLResponse(HTML.replace("__BUGS__", json.dumps(sorted(W.bugs))), headers={"Cache-Control": "no-store"})
