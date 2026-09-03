from __future__ import annotations

from collections.abc import Iterable
import time

from openai import OpenAI

from .config import Settings


class LLMClientError(RuntimeError):
    """A user-facing error raised when a model request cannot complete."""


class DeepSeekClient:
    """Small OpenAI-compatible client for SiliconFlow-hosted models."""

    def __init__(self, settings: Settings):
        if not settings.api_key:
            raise LLMClientError(
                "未找到 API Key。请在项目根目录的 .env 中设置 DEEPSEEK_API_KEY。"
            )
        self._default_model = settings.default_model
        self._timeout = settings.request_timeout_seconds
        self._max_attempts = settings.max_attempts
        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=self._timeout,
            max_retries=0,
        )

    def chat(
        self,
        messages: Iterable[dict[str, str]],
        model: str | None = None,
        max_tokens: int = 1200,
    ) -> str:
        request_messages = list(messages)
        last_error: Exception | None = None
        for attempt in range(1, self._max_attempts + 1):
            try:
                response = self._client.chat.completions.create(
                    model=model or self._default_model,
                    messages=request_messages,
                    max_tokens=max_tokens,
                )
                break
            except Exception as exc:  # SDK providers expose different exception types.
                last_error = exc
                if attempt < self._max_attempts:
                    time.sleep(0.5 * attempt)
        else:
            raise LLMClientError(
                f"模型调用失败（已尝试 {self._max_attempts} 次）：{last_error}"
            ) from last_error

        if not response.choices or not response.choices[0].message.content:
            raise LLMClientError("模型返回了空内容。")

        content = response.choices[0].message.content.strip()
        if getattr(response.choices[0], "finish_reason", None) == "length":
            content += "\n\n[模型输出达到上限，内容可能不完整。]"
        return content

    def ping(self, model: str | None = None) -> str:
        return self.chat(
            [
                {"role": "system", "content": "你是一个连接测试助手。只回复 OK。"},
                {"role": "user", "content": "请确认模型连接正常。"},
            ],
            model=model,
            max_tokens=16,
        )
