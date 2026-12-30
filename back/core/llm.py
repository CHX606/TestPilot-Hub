"""统一的大模型客户端与 Token 计量封装（兼容 OpenAI 接口与 AegisGate 网关）。"""

from __future__ import annotations

from dataclasses import dataclass
import json
import os
import re
from typing import Any

from langchain_openai import ChatOpenAI

from back.core.paths import load_project_env

load_project_env()


@dataclass(frozen=True)
class LlmCallMetrics:
    model: str
    prompt_tokens: int
    completion_tokens: int
    total_tokens: int
    cached_tokens: int = 0  # prompt_tokens 里命中缓存的部分


def get_llm_config() -> dict[str, Any]:
    load_project_env()
    api_key = (os.getenv("API_KEY") or "").strip()
    base_url = (os.getenv("BASE_URL") or "").strip()
    model_name = (os.getenv("MODEL") or "deepseek-flash").strip()
    timeout_s = float(os.getenv("MODEL_TIMEOUT_SECONDS", "120"))
    max_retries = int(os.getenv("MODEL_MAX_RETRIES", "2"))
    project_id = (os.getenv("AEGISGATE_PROJECT_ID") or "testpilot-hub").strip()
    return {
        "api_key": api_key,
        "base_url": base_url,
        "model": model_name,
        "timeout": timeout_s,
        "max_retries": max_retries,
        "project_id": project_id,
    }


def is_llm_configured() -> bool:
    cfg = get_llm_config()
    return bool(cfg["api_key"] and cfg["base_url"] and cfg["model"])


# 新一代推理模型只接受默认 temperature：第一次被拒后记住这个模型，之后直接不传。
_NO_TEMPERATURE: set[str] = set()


def rejects_temperature(exc: Exception) -> bool:
    text = str(exc).casefold()
    return "temperature" in text and ("unsupported" in text or "not support" in text)


class _AdaptiveChatOpenAI(ChatOpenAI):
    """模型拒绝 temperature 时自动去掉这个参数重发一次，换模型不用改代码。"""

    def _drop_temperature(self, exc: Exception) -> bool:
        if self.temperature is None or not rejects_temperature(exc):
            return False
        _NO_TEMPERATURE.add(self.model_name)
        self.temperature = None
        return True

    def _generate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return super()._generate(*args, **kwargs)
        except Exception as exc:
            if not self._drop_temperature(exc):
                raise
            return super()._generate(*args, **kwargs)

    async def _agenerate(self, *args: Any, **kwargs: Any) -> Any:
        try:
            return await super()._agenerate(*args, **kwargs)
        except Exception as exc:
            if not self._drop_temperature(exc):
                raise
            return await super()._agenerate(*args, **kwargs)

    # 流式调用不经过 _generate，而是直接走 _stream / _astream：同样要兜住 temperature 被拒。
    # 模型拒绝参数时还没有输出任何内容，此时去掉参数重来是安全的。
    def _stream(self, *args: Any, **kwargs: Any) -> Any:
        started = False
        try:
            for chunk in super()._stream(*args, **kwargs):
                started = True
                yield chunk
        except Exception as exc:
            if started or not self._drop_temperature(exc):
                raise
            yield from super()._stream(*args, **kwargs)

    async def _astream(self, *args: Any, **kwargs: Any) -> Any:
        started = False
        try:
            async for chunk in super()._astream(*args, **kwargs):
                started = True
                yield chunk
        except Exception as exc:
            if started or not self._drop_temperature(exc):
                raise
            async for chunk in super()._astream(*args, **kwargs):
                yield chunk


def build_chat_model(
    *,
    task_id: str | None = None,
    temperature: float = 0.0,
    timeout: float | None = None,
    streaming: bool = False,
    model: str | None = None,
) -> ChatOpenAI:
    """按当前环境变量与任务上下文构建 ChatOpenAI，自动注入 AegisGate 追踪头。

    model 不传就用 MODEL；某些环节（比如列规则清单）可以换成更便宜的模型。"""
    cfg = get_llm_config()
    if not cfg["api_key"] or not cfg["base_url"] or not cfg["model"]:
        raise ValueError("未完整配置 API_KEY / BASE_URL / MODEL")
    model_name = model or cfg["model"]

    headers: dict[str, str] = {"X-Project-Id": cfg["project_id"]}
    if task_id:
        headers["X-Task-Id"] = task_id

    return _AdaptiveChatOpenAI(
        model=model_name,
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        temperature=None if model_name in _NO_TEMPERATURE else temperature,
        timeout=max(cfg["timeout"], timeout or 0),
        max_retries=cfg["max_retries"],
        default_headers=headers,
        # 长输出用流式：网关前的 Cloudflare 在 100 秒没收到任何字节时会直接断开（524），流式边写边发就不会
        streaming=streaming,
        stream_usage=streaming,
    )


def extract_usage_metrics(message: Any) -> LlmCallMetrics:
    """从 LangChain AIMessage 提取真实 Token 用量。"""
    cfg = get_llm_config()
    usage = getattr(message, "usage_metadata", None) or {}
    if not usage and hasattr(message, "response_metadata"):
        raw_usage = (message.response_metadata or {}).get("token_usage") or {}
        usage = {
            "input_tokens": raw_usage.get("prompt_tokens", 0),
            "output_tokens": raw_usage.get("completion_tokens", 0),
            "total_tokens": raw_usage.get("total_tokens", 0),
        }
    prompt_tokens = int(usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("output_tokens") or 0)
    total_tokens = int(usage.get("total_tokens") or (prompt_tokens + completion_tokens))
    return LlmCallMetrics(
        model=cfg["model"],
        prompt_tokens=prompt_tokens,
        completion_tokens=completion_tokens,
        total_tokens=total_tokens,
        cached_tokens=int((usage.get("input_token_details") or {}).get("cache_read") or 0),
    )


def extract_json_object(raw_text: str) -> dict[str, Any]:
    """从模型输出（可能包裹在 ```json 代码块中）提取结构化 JSON 对象。"""
    cleaned = (raw_text or "").strip()
    fenced = re.search(r"```(?:json)?\s*(\{.*?\})\s*```", cleaned, flags=re.DOTALL)
    if fenced:
        cleaned = fenced.group(1).strip()
    else:
        start = cleaned.find("{")
        end = cleaned.rfind("}")
        if start != -1 and end != -1 and end > start:
            cleaned = cleaned[start : end + 1]
    parsed = json.loads(cleaned)
    if not isinstance(parsed, dict):
        raise ValueError("模型未返回 JSON 对象")
    return parsed
