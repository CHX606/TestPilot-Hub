"""这一轮到底测成了没有。

模型连不上、系统中途停了、登录令牌过期，结果都是“发现 0 个问题”，看着和“系统没毛病”一模一样。
这比报错更害人，所以平台自己数着，没测成就照实说。
"""

from __future__ import annotations

from collections import Counter
import threading
from typing import Any

from back.execution.login import not_logged_in

ENOUGH = 5  # 一个身份至少发过这么多请求，才判断它的令牌是不是失效了


class Health:
    def __init__(self, login: str = "") -> None:
        self.login = login  # 开跑前就发现有角色登录不上
        self.sent: Counter[str] = Counter()
        self.denied: Counter[str] = Counter()
        self.silent = 0
        self.unfinished: list[str] = []  # 因为连不上模型没测完的方向
        self._lock = threading.Lock()

    def note(self, step: dict[str, Any], out: dict[str, Any]) -> None:
        status = out.get("status")
        if not isinstance(status, int):  # 网页上的操作没有状态码
            return
        who = str(step.get("as") or "anonymous")
        if not (out.get("request") or {}).get("login", True):  # 故意带错令牌的，被拒绝是应该的，和没登录一样看
            who = "anonymous"
        with self._lock:
            self.sent[who] += 1
            self.silent += status == 0
            self.denied[who] += not_logged_in((status, out.get("json")))

    def dead(self) -> bool:
        """发出去的请求一个回应都没有。"""
        return bool(self.silent) and self.silent == self.sent.total()

    def _shut_out(self) -> list[str]:
        return [w for w, n in self.sent.items() if w != "anonymous" and n >= ENOUGH and self.denied[w] >= n * 0.8]

    def locked_out(self) -> bool:
        """所有身份都被当成没登录：再测下去只是白花钱。"""
        with self._lock:
            used = {w for w in self.sent if w != "anonymous"}
            return bool(used) and used == set(self._shut_out())

    def troubles(self) -> list[str]:
        out = [self.login] if self.login else []
        if self.unfinished:
            out.append(f"有 {len(self.unfinished)} 个方向因为连不上大模型没测完")
        if self.silent >= ENOUGH and self.silent * 3 >= self.sent.total():
            out.append(f"{self.sent.total()} 个请求里有 {self.silent} 个没有回应，被测系统中途可能停过")
        if shut := self._shut_out():
            out.append(f"{'、'.join(shut)} 的请求几乎都被当成没登录，令牌可能过期或者填错了，请到“运行环境”检查")
        return out
