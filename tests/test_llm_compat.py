"""模型只接受默认 temperature 时自动去掉这个参数重发，并记住这个模型。"""

from __future__ import annotations

from langchain_core.messages import AIMessage
from langchain_core.outputs import ChatGeneration, ChatResult
from langchain_openai import ChatOpenAI
import pytest

from back.core import llm


def test_drops_temperature_once_and_remembers(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: list[float | None] = []

    def fake_generate(self, *args, **kwargs):  # noqa: ANN001, ANN202
        seen.append(self.temperature)
        if self.temperature is not None:
            raise ValueError("Error code: 400 - Unsupported value: 'temperature' does not support 0 with this model.")
        return ChatResult(generations=[ChatGeneration(message=AIMessage(content="收到"))])

    monkeypatch.setattr(ChatOpenAI, "_generate", fake_generate)
    monkeypatch.setenv("API_KEY", "x")
    monkeypatch.setenv("BASE_URL", "http://gw/v1")
    monkeypatch.setenv("MODEL", "reasoning-model-x")
    monkeypatch.setattr(llm, "_NO_TEMPERATURE", set())
    assert llm.build_chat_model().invoke("hi").content == "收到"
    assert seen == [0.0, None]
    assert llm.build_chat_model().temperature is None  # 记住了，下次直接不传


def test_other_errors_are_not_swallowed(monkeypatch: pytest.MonkeyPatch) -> None:
    def fake_generate(self, *args, **kwargs):  # noqa: ANN001, ANN202
        raise ValueError("context length exceeded")

    monkeypatch.setattr(ChatOpenAI, "_generate", fake_generate)
    monkeypatch.setenv("API_KEY", "x")
    monkeypatch.setenv("BASE_URL", "http://gw/v1")
    monkeypatch.setenv("MODEL", "m2")
    with pytest.raises(ValueError, match="context length"):
        llm.build_chat_model().invoke("hi")


def test_streaming_path_also_drops_temperature(monkeypatch: pytest.MonkeyPatch) -> None:
    """生成整套测试用流式（避开网关 100 秒断开）：流式不走 _generate，同样要能去掉被拒的 temperature。"""
    from langchain_core.messages import AIMessageChunk
    from langchain_core.outputs import ChatGenerationChunk

    seen: list[float | None] = []

    def fake_stream(self, *args, **kwargs):  # noqa: ANN001, ANN202
        seen.append(self.temperature)
        if self.temperature is not None:
            raise ValueError("Error code: 400 - Unsupported value: 'temperature' does not support 0 with this model.")
        yield ChatGenerationChunk(message=AIMessageChunk(content="收到"))

    monkeypatch.setattr(ChatOpenAI, "_stream", fake_stream)
    monkeypatch.setenv("API_KEY", "x")
    monkeypatch.setenv("BASE_URL", "http://gw/v1")
    monkeypatch.setenv("MODEL", "reasoning-stream-x")
    monkeypatch.setattr(llm, "_NO_TEMPERATURE", set())
    assert llm.build_chat_model(streaming=True).invoke("hi").content == "收到"
    assert seen == [0.0, None]
