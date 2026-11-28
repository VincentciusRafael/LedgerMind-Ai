"""Centralized Pydantic v2 configuration loaded from .env."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path
from typing import Literal

from dotenv import load_dotenv
from pydantic import Field, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

# Ensure .env values are loaded into os.environ for any downstream SDKs.
load_dotenv(override=False)


class Settings(BaseSettings):
    """Application settings with strict validation and safe defaults."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    app_name: str = "LedgerMind AI"
    app_env: Literal["development", "testing", "production"] = "development"
    host: str = "127.0.0.1"
    port: int = 8000
    log_level: str = "INFO"

    # Database
    database_url: str = "sqlite+aiosqlite:///./data/ledgermind.db"

    # AI Runtime & LLM Provider Adapter
    llm_provider: Literal["gemini", "openai", "anthropic", "mock"] = "mock"
    llm_model_name: str = "gemini-2.5-flash"
    llm_temperature: float = Field(default=0.1, ge=0.0, le=1.0)
    gemini_api_key: str | None = None
    openai_api_key: str | None = None
    anthropic_api_key: str | None = None

    # Agent & Safety Bounds
    agent_id: str = "ledgermind-watchdog-v1"
    agent_max_steps: int = Field(default=12, ge=1, le=30)
    agent_run_timeout_sec: float = Field(default=15.0, ge=1.0, le=120.0)
    agent_max_retries: int = Field(default=2, ge=0, le=5)
    per_run_token_budget: int = Field(default=6000, ge=500, le=50000)
    categorization_confidence_threshold: float = Field(default=0.65, ge=0.0, le=1.0)

    # Audit & Trace Artifacts
    enable_file_traces: bool = True
    traces_dir: Path = Path("./traces")

    # Demo & UX Defaults
    demo_seed_on_startup: bool = True
    default_sensitivity: Literal["CONSERVATIVE", "BALANCED", "STRICT"] = "BALANCED"
    bypass_quiet_hours_in_demo: bool = True

    @model_validator(mode="after")
    def validate_provider_credentials(self) -> Settings:
        """Ensure live LLM providers have keys configured; fall back safely only in test/mock."""
        if self.llm_provider == "gemini" and not self.gemini_api_key:
            raise ValueError("GEMINI_API_KEY must be set when LLM_PROVIDER=gemini.")
        if self.llm_provider == "openai" and not self.openai_api_key:
            raise ValueError("OPENAI_API_KEY must be set when LLM_PROVIDER=openai.")
        if self.llm_provider == "anthropic" and not self.anthropic_api_key:
            raise ValueError("ANTHROPIC_API_KEY must be set when LLM_PROVIDER=anthropic.")
        return self

    @property
    def is_sqlite(self) -> bool:
        return self.database_url.startswith("sqlite")

    @property
    def secret_values(self) -> list[str]:
        """Return configured non-empty API secrets for log/audit redaction."""
        return [
            s
            for s in (self.gemini_api_key, self.openai_api_key, self.anthropic_api_key)
            if s and len(s) >= 8
        ]


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
