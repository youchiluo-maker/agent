from __future__ import annotations

from dataclasses import dataclass
import os

from dotenv import load_dotenv


load_dotenv()


@dataclass(frozen=True)
class Settings:
    api_key: str | None
    base_url: str
    default_model: str
    request_timeout_seconds: float = 90.0
    max_attempts: int = 2

    @property
    def model_configured(self) -> bool:
        return bool(self.api_key)


def load_settings() -> Settings:
    """Load local model settings without exposing the API key to the UI."""
    try:
        timeout = max(10.0, float(os.getenv("DEEPSEEK_TIMEOUT_SECONDS", "90")))
    except ValueError:
        timeout = 90.0
    try:
        attempts = min(3, max(1, int(os.getenv("DEEPSEEK_MAX_ATTEMPTS", "2"))))
    except ValueError:
        attempts = 2
    return Settings(
        api_key=os.getenv("DEEPSEEK_API_KEY") or os.getenv("SILICONFLOW_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/"),
        default_model=os.getenv("DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4-Pro"),
        request_timeout_seconds=timeout,
        max_attempts=attempts,
    )
