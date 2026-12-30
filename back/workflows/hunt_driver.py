"""测接口时怎么执行一步、怎么重放、怎么把结果讲给模型听。网页版在 web_hunt.py 里换掉这一组。"""

from __future__ import annotations

from contextlib import AbstractContextManager, nullcontext
import json
from typing import Any

from langchain_core.messages import HumanMessage

from back.execution.login import Login
from back.execution.probe import MAX_WAIT, Prober, needed_steps, replay
from back.workflows.api_spec import clip
from back.workflows.hunt_contract import lenses as contract_lenses, page_checks, server_error
from back.workflows.hunt_health import Health

RESPONSE_CHARS = 420


class ApiDriver:
    base_url: str
    spec: str
    tokens_by_role: dict[str, str]
    login: Login
    health: Health

    def extra_lenses(self) -> list[tuple[str, str, str]]:
        return contract_lenses(self.spec)

    def session(self) -> AbstractContextManager[Any]:
        """一位探索者从头到尾要开着的东西（网页版是浏览器）。"""
        return nullcontext()

    def open_probe(self) -> Any:
        return Prober(self.base_url, self.tokens_by_role, style=self.login.style)

    def replay_once(self, steps: list[dict[str, Any]], checks: list[dict[str, Any]]) -> dict[str, Any]:
        return replay(self.base_url, self.tokens_by_role, steps, checks, style=self.login.style)

    def racy(self, steps: list[dict[str, Any]]) -> bool:
        return any(int(s.get("parallel") or 1) > 1 for s in steps)

    def brief_step(self, step: dict[str, Any], out: dict[str, Any]) -> str:
        body = out["json"] if out["json"] is not None else out["text"]
        text = body if isinstance(body, str) else json.dumps(body, ensure_ascii=False)
        late = f"（等了 {MAX_WAIT} 秒，until 的条件还没满足）" if out.get("late") else ""
        return f"[{step.get('id')}] {out.get('statuses', out['status'])} {late}{clip(text, RESPONSE_CHARS)}"

    def round_end(self, probe: Any) -> str:
        return ""

    def tell(self, probe: Any, text: str) -> HumanMessage:  # 网页版会附上截图
        return HumanMessage(content=text)

    def crash_of(self, step: dict[str, Any], out: dict[str, Any], probe: Any) -> dict[str, Any] | None:
        """服务端 5xx：不用模型判断，平台自己记下来。"""
        if out["status"] < 500:
            return None
        return server_error(step)

    def page_check(self, history: list[dict[str, Any]], out: dict[str, Any]) -> dict[str, Any] | None:
        return page_checks(self.spec, history, len(history) - 1, out["json"])

    def locked_out(self) -> bool:
        """所有身份都登录不上了：再测下去只是白花钱。"""
        return self.health.locked_out() and not (self.login.gates and any(map(self.login.works, self.tokens_by_role.values())))

    def doubt(self, got: dict[str, Any]) -> str:
        """复现了，但证据不可靠：返回原因，让模型换个办法再报。"""
        denied = {t["as"] for t in got["trace"] if t["login"] and 401 in (t["status"] if isinstance(t["status"], list) else [t["status"]])}
        gone = sorted(r for r in denied if not self.login.works(self.tokens_by_role[r]))
        return f"{'、'.join(gone)} 的登录在测试中途失效了，被拒绝是因为这个，不是系统的 bug。换别的角色测" if gone else ""

    def shortest(self, history: list[dict[str, Any]], index: int) -> list[list[dict[str, Any]]]:
        """重现第 index 步要用的步骤，从短到长依次试。"""
        return [needed_steps(history, index)]
