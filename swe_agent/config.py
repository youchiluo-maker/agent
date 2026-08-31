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

    @property
    def model_configured(self) -> bool:
        return bool(self.api_key)


def load_settings() -> Settings:
    """Load local model settings without exposing the API key to the UI."""
    return Settings(
        api_key=os.getenv("DEEPSEEK_API_KEY") or os.getenv("SILICONFLOW_API_KEY"),
        base_url=os.getenv("DEEPSEEK_BASE_URL", "https://api.siliconflow.cn/v1").rstrip("/"),
        default_model=os.getenv("DEEPSEEK_MODEL", "deepseek-ai/DeepSeek-V4-Pro"),
    )
