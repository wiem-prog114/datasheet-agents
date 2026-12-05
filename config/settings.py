"""Settings read from environment variables (see .env.example).

Secrets are wrapped in SecretStr so they never appear in repr/logs.
Loading the .env file into the environment is left to the CLI entry point.
"""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

from pydantic import BaseModel, ConfigDict, Field, SecretStr

from config import DEFAULT_SOURCES_PATH


class Settings(BaseModel):
    model_config = ConfigDict(frozen=True)

    llm_provider: str = "gemini"
    llm_model: str = ""
    llm_api_key: SecretStr = SecretStr("")
    search_provider: str = "mock"
    search_api_key: SecretStr = SecretStr("")
    data_dir: Path = Path("data")
    request_delay_seconds: float = Field(default=2.0, ge=0)
    sources_path: Path = Field(
        default=DEFAULT_SOURCES_PATH, description="Official domains / aggregator lists"
    )

    @property
    def pdf_dir(self) -> Path:
        return self.data_dir / "pdfs"

    @property
    def db_path(self) -> Path:
        return self.data_dir / "jobs.sqlite"

    @property
    def cache_dir(self) -> Path:
        return self.data_dir / "cache"

    @classmethod
    def from_env(cls, env: Mapping[str, str] | None = None) -> Settings:
        """Build from ``env`` (default: os.environ). Unset variables use defaults."""
        env = os.environ if env is None else env
        keys = {
            "llm_provider": "LLM_PROVIDER",
            "llm_model": "LLM_MODEL",
            "llm_api_key": "LLM_API_KEY",
            "search_provider": "SEARCH_PROVIDER",
            "search_api_key": "SEARCH_API_KEY",
            "data_dir": "DATA_DIR",
            "request_delay_seconds": "REQUEST_DELAY_SECONDS",
            "sources_path": "SOURCES_PATH",
        }
        values = {field: env[var] for field, var in keys.items() if env.get(var)}
        return cls.model_validate(values)
