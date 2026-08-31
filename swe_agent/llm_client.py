from __future__ import annotations

from collections.abc import Iterable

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
        self._client = OpenAI(
            api_key=settings.api_key,
            base_url=settings.base_url,
            timeout=120.0,
            max_retries=0,
        )

    def chat(
        self,
        messages: Iterable[dict[str, str]],
        model: str | None = None,
        max_tokens: int = 1200,
    ) -> str:
        try:
            response = self._client.chat.completions.create(
                model=model or self._default_model,
                messages=list(messages),
                max_tokens=max_tokens,
            )
        except Exception as exc:  # SDK providers expose different exception types.
            raise LLMClientError(f"模型调用失败：{exc}") from exc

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
