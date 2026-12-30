"""探索找 bug 的网页版：平台真的开浏览器点，流程（探索、重放、评审）沿用 bug_hunt.BugHunter。"""

from __future__ import annotations

import base64
from contextlib import AbstractContextManager
import re
from typing import Any

from langchain_core.messages import HumanMessage
from playwright.sync_api import Error

from back.execution.probe import ProbeError
from back.execution.web_probe import WebProber, replay_web
from back.execution.web_trace import describe, side_effects
from back.execution.web_visual import scan
from back.execution.web_window import WebTarget, browser
from back.workflows.api_spec import clip
from back.workflows.bug_hunt import BugHunter

SNAPSHOT_CHARS = 4500
HOME_CHARS = 1800
PICTURES = 4  # 每轮最多看几张截图
GESTURES = re.compile(r"上传|附件|导入|拖动|拖拽|拖到|排序|upload|drag", re.I)

WEB_LENSES: list[tuple[str, str, str]] = [
    ("form", "表单与提交",
     "每个输入框都试：不填、只填空格、正好等于上限、超过 1、负数、小数位过多、不合理的日期。不合格时页面有没有说清楚哪里不对，已经填的内容还在不在；"
     "能通过页面检查、但会被服务器拒绝的情况（额度、重复、状态冲突）要专门造出来，看页面有没有把原因告诉用户；"
     "提交按钮快速连点两下（double_click），刷新列表或用 api 步骤数一数真的存了几条（同一个名字在页面上出现两处，不等于存了两条）；确认框点取消（dialog: dismiss），看是不是真的什么都没发生。"),
    ("data", "页面显示和数据是否一致",
     "同一条数据在列表、详情、汇总、接口（api 步骤）里的每个字段要一致：金额的小数和千分位、日期有没有差一天、状态、人名。"
     "选填的内容不填时页面怎么显示。内容里带 < > & 引号、换行、很长的文字时，要原样显示，不能变成页面结构。合计、数量要自己重新算一遍。"),
    ("list", "列表、筛选、搜索、分页",
     "先造够两页以上的数据。翻到第二页再换筛选、再搜索；搜索词带 & % + # 空格；几个条件一起用；没有结果时怎么提示；合计和总数是不是跟着条件变、是不是只算了当前页；"
     "进详情再返回、刷新、浏览器后退之后，条件还在不在；排序对不对；第一页和最后一页的翻页按钮。"),
    ("role", "不同角色看到的页面",
     "先列一张“角色 × 页面 × 按钮”的表，写上文档规定该不该出现，再逐个登录去看。包括申请人自己、同部门的人、别的部门、没登录。"
     "直接改网址打开不该看的内容会怎样；退出之后点后退、直接打开网址，还能不能看到数据；没有权限时页面有没有说清楚。"),
    ("flow", "操作流程与状态更新",
     "把每种单据从头走到尾，每一步做完【不要刷新】，马上看状态、按钮、数量角标有没有更新，再刷新看是不是一样。"
     "两个角色同时打开同一条（换 as 就是换人，各自的页面都还开着），一个先处理，另一个再在旧页面上操作，看提示和显示；必填的理由不填会怎样；做完的事再做一次会怎样。"),
    ("look", "画面、手机和键盘",
     "每个页面都打开，在步骤上加 look 看截图，电脑宽度和手机宽度（viewport 375×740）各看一遍；空的、数据多的、标题和数字很长的、逾期或出错的状态都要造出来看。"
     "手机上 overflow 要是 0，主要按钮要 clickable。键盘：输入后按 Enter 能不能提交，弹出的层按 Escape 能不能关。"
     "找：文字被盖住或被截断、颜色太浅看不清、图片或图标没出来、元素叠在一起或跑到外面、固定的栏挡住按钮、进度条和图表画的和旁边的数字对不上。"
     "看到了再用 contrast、covered、clipped、loaded、width_pct、clickable 这些检查量出来，量得出才报。"),
]
GESTURE_LENS = ("gesture", "上传、拖动", "上传：允许的每种类型都传一个，再试不允许的类型、正好等于和超过大小上限、空文件、同名文件、中文和带空格的文件名、超过个数；传完核对列表里的名字、大小、缩略图，删掉一个看其他的还在不在，刷新后再看。"
                "拖动：拖到每个允许和不允许的位置，看马上的显示、数量、提示，再刷新看有没有真的保存；拖不进去时有没有回到原位。被拒绝时页面有没有说原因。")

WEB_PROTOCOL = """每一轮只输出一个 JSON 对象，不要输出别的：
{"think": "这一轮想验证什么，一两句",
 "plan": ["第一轮写：要验证的规则清单，每条一句"],
 "steps": [ 这一轮要做的操作，最多 24 步 ],
 "bugs": [ 已经看到的问题，按下面的格式报 ],
 "done": false}

操作步骤（页面在两轮之间保持打开，接着做就行；as 换成别的角色就是换到他自己的窗口，不写就是同一个人）：
{"id": "s1", "as": "角色名", "do": "goto", "path": "#/orders"}   平台会自动登录，不要自己去填账号密码；as 写 anonymous 是没登录的人
{"id": "s2", "do": "fill", "target": {"label": "标题"}, "value": "{{run}} 差旅"}
{"id": "s3", "do": "click", "target": {"role": "button", "name": "提交"}, "save": {"no": {"path": "url", "match": "NO\\\\d+"}}}
{"id": "s4", "do": "click", "target": {"role": "button", "name": "删除", "in": {"role": "row", "name": "{{run}}"}}, "dialog": "dismiss"}   dialog 是遇到确认框点取消，不写就是点确定
{"id": "s5", "do": "form", "fields": {"标题": "{{run}} 差旅", "类型": "交通"}, "submit": "提交"}   按输入框的名字一次填完一张表，再点提交按钮（submit 可以不写）；能用它就别一格一格填
{"id": "s7", "do": "upload", "target": {"css": "input[type=file]"}, "files": [{"name": "合同.pdf", "kb": 20}]}   文件由平台现做，写名字和大小就行；target 是文件输入框或者上传按钮
{"id": "s8", "do": "drag", "target": {"text": "卡片名"}, "to": {"role": "region", "name": "已完成"}}
{"id": "s9", "do": "goto", "path": "#/orders", "look": true}   任何步骤都能加 look：做完后拍一张截图，和这一轮的结果一起给你看，每轮最多 4 张
{"id": "s6", "do": "api", "as": "角色名", "method": "GET", "path": "/api/x", "query": {}, "json": {}, "save": {"v": "$.id"}}   直接调接口，用来造数据、核对数据
- do 有：goto form click double_click fill select（value 写选项文字）check uncheck press（key）reload back viewport（width、height）wait（seconds，最多 10）upload drag api。
- target 用页面内容里看到的 role 和 name，或者 label、text、placeholder、css；匹配到好几个时用 in 限定在哪一块，或者加 nth（从 0 数）。
- 占位符：{{变量}}、{{n - 1}}、{{run}}（本次唯一前缀，造的数据名字里都带上它）、{{date:+5d}}（日期，日期输入框直接用它）。
- 平台会顺手量一遍画面，用“画面线索”告诉你哪里可能被盖住、看不清、没显示全；线索不一定是问题，自己看过再报。
- 每步的结果会告诉你页面上多了什么（+）、少了什么（-）、发了哪些写请求、弹窗和报错；每轮最后给出当前页面的完整内容。

报 bug 的格式：
{"title": "一句话说清现象", "rule": "违反了文档哪一条（照抄原文）", "severity": "critical|major|minor",
 "steps": [ 从 goto 开始、从零造数据就能复现的最少步骤，不能引用之前轮次的变量 ],
 "checks": [ {"step": "s3", "path": "text", "op": "contains", "value": "提交成功", "target": {"role": "status"}, "why": "应该提示成功"} ]}
- checks 写的是【系统正确时应该满足】的条件，在那一步刚做完时检查，至少有一条在现在的系统上不满足。
- path 有：text（文字，不写 target 就是整页）、number（文字里的第一个数）、value（输入框里的内容）、count、texts、numbers、sum（target 匹配到的全部）、visible、enabled、checked、clickable（真的点得到）、
  url、dialog（弹窗文字）、opened（新标签页的网址，平台记下后会关掉，要看内容就用 goto 打开）、download（下载的文件名和开头内容）、errors（脚本报错列表，正常是 []）、writes（这一步写请求的状态码列表）、overflow（横向多出多少像素，正常是 0）；
  量画面的（都要写 target）：contrast（文字和背景的对比度，正常文字至少 4.5，低于 3 就很难看清）、covered（被别的东西盖住百分之几，正常是 0）、clipped（文字有没有被截断，正常是 false）、loaded（图片出来没有，正常是 true）、
  width_pct（宽度占外层的百分之几，查进度条）、width、height、left、top（像素）；step 是 api 步骤时用 status 或 $. 开头的字段路径。
- op 有：eq ne in not_in contains not_contains lt le gt ge len_eq unique sorted all_eq。
- 别的测试也在往同一个系统里加数据：条数、合计这类会变的数不要写死，操作前先用 save 记下来，再检查 {{n + 1}} 这样的相对变化。
- 检查规则本身，不要检查文档没规定的具体文案；“有没有提示”可以查提示所在的元素是不是空的。
- 平台会马上开新窗口、用新数据重放，告诉你有没有复现；没复现说明步骤或检查写错了，或者根本不是 bug。
- 符合文档就不是 bug，个人审美不是 bug。拿不准的先多试几次再报，宁可少报，不要误报。"""

WEB_JUDGE_EXTRA = """
这批是在网页上操作发现的。除了违反文档，下面这些常识问题也算 bug：点了没有反应也没有任何说明、提示成功其实没成功、点取消还是执行了、页面显示和真实数据不一致、内容被当成代码执行、手机上看不到或点不到主要按钮、页面脚本报错或空白、文字看不清或被盖住、内容被截断又没有办法看全、图片显示不出来、图形和数字对不上。
只是不好看、不整齐、换种文案或布局更好，不算。"""


class WebHunter(BugHunter):
    lenses = WEB_LENSES
    protocol = WEB_PROTOCOL
    judge_extra = WEB_JUDGE_EXTRA
    steps_per_turn = 24

    def __init__(self, *, target: WebTarget, roles: list[tuple[str, str, str]], **kw: Any) -> None:
        self.target = target
        usable = set(target.roles())
        super().__init__(base_url=target.base_url, roles=[r for r in roles if r[0] in usable], **kw)
        self.health.login = target.login.trouble()
        self.phone = bool(re.search(r"手机|移动端|响应式|mobile", kw.get("docs") or "", re.I))

    def extra_lenses(self) -> list[tuple[str, str, str]]:
        return [GESTURE_LENS] if GESTURES.search(self.source) else []

    def locked_out(self) -> bool:
        return False  # 接口令牌不行也不影响点网页

    def page_check(self, history: list[dict[str, Any]], out: dict[str, Any]) -> None:
        return None  # 分页由接口版核对

    def run(self) -> dict[str, Any]:
        self._look_around()
        return super().run()

    def _look_around(self) -> None:
        """先替每个角色登录一遍，把首页给模型看：省掉每位探索者各自摸索的一轮，账号有问题也能马上说清楚。"""
        pages, problems = [], []
        with browser():
            probe = WebProber(self.target)
            try:
                for role, _, _ in list(self.roles):
                    try:
                        w = probe.window(role)
                    except (ProbeError, Error) as exc:
                        problems.append(self.target.hide(f"{role} 登录不了：{str(exc).splitlines()[0]}"))
                        self.roles = [r for r in self.roles if r[0] != role]
                        continue
                    pages.append(f"--- {role}（{self.target.hide(w.page.url)}）\n{clip(self.target.hide(w.snapshot), HOME_CHARS)}")
            finally:
                probe.close()
        if not pages:
            raise RuntimeError("网页打不开或登录不了：" + "；".join(problems))
        for x in problems:
            self.say(x)
        self.brief += "\n\n【各角色登录后的首页】\n" + "\n".join(pages)

    def session(self) -> AbstractContextManager[Any]:
        return browser()

    def open_probe(self) -> WebProber:
        return WebProber(self.target)

    def replay_once(self, steps: list[dict[str, Any]], checks: list[dict[str, Any]]) -> dict[str, Any]:
        return replay_web(self.target, steps, checks, shot=True)

    def racy(self, steps: list[dict[str, Any]]) -> bool:
        return False

    def brief_step(self, step: dict[str, Any], out: dict[str, Any]) -> str:
        if out.get("api"):
            return super().brief_step(step, out)
        notes = [*side_effects(out),
                 *(f"{s['method']} {s['path']} → {s['status']}{' ' + s['said'] if s.get('said') else ''}" for s in out["sent"] if s["method"] != "GET" or s["status"] >= 400)]
        if out["overflow"]:
            notes.append(f"页面横向多出 {out['overflow']} 像素")
        if out["stopped"]:
            return f"[{step.get('id')}] 没做成：{out['stopped']}"
        notes += self._look(step, out["window"])
        return f"[{step.get('id')}] {out['url']} " + "；".join(notes) + (f"\n{out['changes']}" if out["changes"] else " 页面没有变化")

    def _look(self, step: dict[str, Any], w: Any) -> list[str]:
        """量一遍画面、需要时拍照。页面正在跳转时量不了，跳过就行。"""
        try:
            if step.get("look") and len(w.pictures) < PICTURES:
                w.pictures.append(w.page.screenshot(type="jpeg", quality=60))
            fresh = [h for h in scan(w.page) if h not in w.hinted]
        except Error:
            return []
        w.hinted.update(fresh)
        return [f"画面线索：{self.target.hide(h)}" for h in fresh]

    def tell(self, probe: WebProber, text: str) -> HumanMessage:
        shots = [(role, p) for role, w in probe.windows.items() for p in w.pictures][:PICTURES]
        for w in probe.windows.values():
            w.pictures = []
        if not shots:
            return HumanMessage(content=text)
        note = "\n\n下面按顺序是这一轮的截图：" + "、".join(role for role, _ in shots)
        return HumanMessage(content=[{"type": "text", "text": text + note}, *(
            {"type": "image_url", "image_url": {"url": "data:image/jpeg;base64," + base64.b64encode(p).decode(), "detail": "high"}} for _, p in shots)])

    def round_end(self, probe: WebProber) -> str:
        w = probe.windows.get(probe.who)
        return f"\n【{probe.who} 当前页面】\n{clip(self.target.hide(w.snapshot), SNAPSHOT_CHARS)}" if w else ""

    def crash_of(self, step: dict[str, Any], out: dict[str, Any], probe: Any) -> dict[str, Any] | None:
        """页面脚本报错、服务端 5xx、整页空白：不用模型判断，平台自己记。"""
        if out.get("api"):
            return super().crash_of(step, out, probe)
        did = f"{describe({**step, 'value': '…'}, probe.names) if step.get('do') != 'goto' else '打开页面'}"
        check: dict[str, Any] = {"step": step.get("id"), "op": "eq", "value": []}
        if out["errors"]:
            return {"title": f"{did}后页面脚本报错：{clip(out['errors'][0], 60)}", "rule": "通用：正常操作不该让页面脚本报错", "check": {**check, "path": "errors", "why": "页面脚本不该报错"}}
        if out["overflow"] and self.phone and out["window"].page.viewport_size["width"] < 500:
            page = re.sub(r"\d{3,}", "…", out["url"].split("#", 1)[-1] if "#" in out["url"] else out["url"])
            return {"title": f"手机宽度下 {page} 页面会左右滚动", "rule": "文档要求能在手机上用", "check": {**check, "path": "overflow", "value": 0, "why": "手机上不该出现左右滚动"}}
        bad = next((s for s in out["sent"] if s["status"] >= 500), None)
        if bad:
            return {"title": f"{did}时 {bad['method']} {bad['path'].split('?')[0]} 报 {bad['status']}", "rule": "通用：不管怎么操作，服务端都不该报 5xx", "check": {**check, "path": "bad", "why": "服务端不该报错"}}
        return None

    def doubt(self, got: dict[str, Any]) -> str:
        broken = {t["id"] for t in got["trace"] if "脚本报错：" in str(t["response"])}
        if broken and all(f["path"] not in {"errors", "bad"} and f["step"] in broken for f in got["failed"]):
            return "检查的那一步页面脚本报错、没显示完整，不能说明是这条规则的问题。换一组不会触发报错的数据（比如把选填的都填上）再复现一遍"
        return ""

    def shortest(self, history: list[dict[str, Any]], index: int) -> list[list[dict[str, Any]]]:
        """先试同一个人从最近一次打开页面开始的几步；不够再从头。"""
        who, start = history[index].get("as"), index
        while start and history[start].get("do") != "goto":
            start -= 1
        recent = history[start: index + 1]
        return [recent] if start == 0 else [recent, history[: index + 1]] if who or index < 40 else [recent]
