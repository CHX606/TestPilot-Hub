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


def build_chat_model(*, task_id: str | None = None, temperature: float = 0.0) -> ChatOpenAI:
    """按当前环境变量与任务上下文构建 ChatOpenAI，自动注入 AegisGate 追踪头。"""
    cfg = get_llm_config()
    if not cfg["api_key"] or not cfg["base_url"] or not cfg["model"]:
        raise ValueError("未完整配置 API_KEY / BASE_URL / MODEL")

    headers: dict[str, str] = {"X-Project-Id": cfg["project_id"]}
    if task_id:
        headers["X-Task-Id"] = task_id

    return ChatOpenAI(
        model=cfg["model"],
        api_key=cfg["api_key"],
        base_url=cfg["base_url"],
        temperature=temperature,
        timeout=cfg["timeout"],
        max_retries=cfg["max_retries"],
        default_headers=headers,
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
