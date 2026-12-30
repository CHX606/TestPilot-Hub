"""找 bug 时和模型的往来：重试、解析 JSON、按方向记用量。"""

from __future__ import annotations

from collections import Counter
from collections.abc import Callable
import json
import logging
import threading
import time
from typing import Any

from langchain_core.messages import HumanMessage

from back.core.llm import build_chat_model, extract_json_object, extract_usage_metrics
from back.workflows.api_spec import clip

log = logging.getLogger(__name__)
RETRY_WAITS = (3, 10, 30, 60, 90, 0)  # 每次失败后等几秒。网关有时一断就是一两分钟，等短了会白丢一个方向
HOPELESS = {401: "密钥不对或者过期了", 403: "密钥没有权限用这个模型", 404: "地址或模型名字不对"}  # 再试多少次都一样
Ask = Callable[[str, list[Any]], tuple[str, int]]


class Model:
    """ask 可以换成假的模型，方便测试。"""

    def __init__(self, ask: Ask | None = None) -> None:
        self.ask = ask or self._call
        self.tokens = self.cached = 0  # cached 是其中命中缓存的，单价低很多
        self.spent: Counter[str] = Counter()  # 每个方向各用了多少
        self.answered = False  # 有没有成功过一次
        self.error: Exception | None = None
        self._lock = threading.Lock()

    def _call(self, task: str, messages: list[Any]) -> tuple[str, int]:
        msg = build_chat_model(task_id=task, timeout=240, streaming=True).invoke(messages)
        used = extract_usage_metrics(msg)
        with self._lock:
            self.cached += used.cached_tokens
        return str(msg.content), used.total_tokens

    def json(self, task: str, messages: list[Any]) -> dict[str, Any] | None:
        """要一个 JSON；偶尔写坏、断线或网关抽风，等一会儿再试。一位探索者中途退出，等于少测一整个方向。"""
        for attempt, wait in enumerate(RETRY_WAITS, 1):
            try:
                text, used = self.ask(task, messages)
            except Exception as exc:  # noqa: BLE001 - 网关偶发断线
                log.warning("%s 第 %s 次调用失败：%s", task, attempt, clip(str(exc), 200))
                self.error = exc
                if getattr(exc, "status_code", None) in HOPELESS:
                    return None
                time.sleep(wait)
                continue
            with self._lock:
                self.answered = True
                self.tokens += used
                self.spent[task] += used
            try:
                return extract_json_object(text)
            except (ValueError, json.JSONDecodeError):
                messages = [*messages, HumanMessage(content="上一次输出不是合法的 JSON，请只输出一个完整的 JSON 对象，少写几步也可以。")]
        return None

    def why(self) -> str:
        """为什么连不上，说人话。原始报错里可能带着密钥的一部分，只写进日志。"""
        return f"连不上大模型：{HOPELESS.get(getattr(self.error, 'status_code', None) or 0, '网络不通，或者模型服务没有响应')}。请检查 .env 里的 API_KEY、BASE_URL、MODEL"
