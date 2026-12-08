"""Centralised application settings loaded from environment variables / .env."""

from __future__ import annotations

import json
from functools import lru_cache
from pathlib import Path
from typing import Annotated, Literal

from pydantic import Field, SecretStr, field_validator
from pydantic_settings import BaseSettings, NoDecode, SettingsConfigDict

DEFAULT_CITY_IDS = (1, 2, 3, 4, 5, 6, 7)
LLMRole = Literal["fast", "main", "validator", "judge"]
ProviderKind = Literal["ollama", "openai"]
ROLES: tuple[LLMRole, ...] = ("fast", "main", "validator", "judge")


class Settings(BaseSettings):
    model_config = SettingsConfigDict(env_file=".env", env_file_encoding="utf-8", extra="ignore")

    app_env: Literal["development", "production", "test"] = "development"
    service_name: str = "dogma-agents"
    log_level: str = "INFO"

    # Storage
    database_url: str = "postgresql+asyncpg://dogma:dogma@localhost:5432/dogma"
    redis_url: str = "redis://localhost:6379/0"

    # Auth
    jwt_secret: SecretStr = SecretStr("change-me-in-production-please-32b")
    jwt_ttl_minutes: int = Field(default=60, ge=5, le=24 * 60)

    # LLM providers
    ollama_base_url: str = "http://localhost:11434"
    openai_base_url: str = ""
    openai_api_key: SecretStr = SecretStr("")
    llm_timeout_seconds: float = Field(default=180.0, gt=0)
    llm_max_concurrency: int = Field(default=2, ge=1, le=64)
    llm_temperature: float = Field(default=0.0, ge=0, le=2)
    llm_num_ctx: int = Field(default=8192, ge=1024, le=262_144)
    llm_keep_alive: str = "30m"

    llm_fast_provider: ProviderKind = "ollama"
    llm_fast_model: str = "qwen3.5:2b"
    llm_main_provider: ProviderKind = "ollama"
    llm_main_model: str = "qwen3.5:9b"
    llm_validator_provider: ProviderKind = "ollama"
    llm_validator_model: str = "gemma4:e4b-it-qat"
    llm_judge_provider: ProviderKind = "ollama"
    llm_judge_model: str = "gemma4:e4b-it-qat"
    embedding_provider: ProviderKind = "ollama"
    embedding_model: str = "bge-m3"
    embedding_dimensions: int = 1024
    # USD per 1M tokens: {"gpt-4o-mini": {"input": 0.15, "output": 0.6}}; local models cost 0.
    llm_pricing: Annotated[dict[str, dict[str, float]], NoDecode] = Field(default_factory=dict)

    # Orchestration
    worker_concurrency: int = Field(default=2, ge=1, le=64)
    worker_poll_interval_seconds: float = Field(default=2.0, gt=0)
    lease_seconds: int = Field(default=60, ge=10)
    run_max_attempts: int = Field(default=3, ge=1, le=10)
    run_timeout_seconds: int = Field(default=600, ge=10)
    node_timeout_seconds: int = Field(default=180, ge=5)
    node_max_attempts: int = Field(default=2, ge=1, le=5)
    max_revisions: int = Field(default=2, ge=0, le=5)
    analyst_max_steps: int = Field(default=4, ge=1, le=10)
    worker_metrics_port: int = 9101

    # Memory
    short_term_window: int = Field(default=12, ge=2, le=100)
    short_term_ttl_seconds: int = Field(default=24 * 3600, ge=60)
    memory_min_confidence: float = Field(default=0.6, ge=0, le=1)
    memory_top_k: int = Field(default=5, ge=1, le=50)
    episode_retention_days: int = Field(default=180, ge=1)
    tool_cache_ttl_seconds: int = Field(default=3600, ge=0)
    workspace_dir: Path = Path(__file__).resolve().parents[2] / "agent_workspace"

    # Sandbox
    sandbox_url: str = "http://localhost:8088"
    sandbox_timeout_seconds: float = Field(default=10.0, gt=0)

    # Observability
    otel_enabled: bool = False
    otel_exporter_otlp_endpoint: str = "http://localhost:4318"
    otel_capture_content: bool = True  # prompts/answers in spans (truncated)
    alert_webhook_token: SecretStr = SecretStr("change-me-alert-token")

    # Parser / catalog sync
    parser_base_url: str = "https://service.dogma.ru/api/layouts-filter/v4"
    parser_site_url: str = "https://dogma.ru"
    parser_timeout: float = Field(default=30.0, gt=0)
    parser_concurrency: int = Field(default=3, ge=1, le=10)
    parser_max_retries: int = Field(default=5, ge=0, le=10)
    parser_rate_limit_backoff: float = Field(default=5.0, ge=0)
    parser_backoff_base: float = Field(default=0.5, ge=0)
    parser_request_delay: float = Field(default=0.3, ge=0)
    parser_page_size: int = Field(default=100, ge=1, le=500)
    parser_city_ids: Annotated[tuple[int, ...], NoDecode] = DEFAULT_CITY_IDS
    parser_user_agent: str = "DogmaAgents/1.0 (university project; catalog sync; low request rate)"
    sync_interval_minutes: int = Field(default=360, ge=5)
    sync_max_pages: int | None = Field(default=None, ge=1)
    sync_metrics_port: int = 9102

    # Mortgage defaults (used only when neither the user nor memory provides a value)
    mortgage_default_rate_percent: float = Field(default=18.0, ge=0, le=100)
    mortgage_default_years: int = Field(default=20, ge=1, le=40)
    mortgage_default_down_payment_percent: float = Field(default=20.0, ge=0, lt=100)

    # Search
    default_search_limit: int = Field(default=5, ge=1, le=10)
    max_search_limit: int = Field(default=10, ge=1, le=50)

    # CORS for the SPA dev server
    cors_origins: Annotated[tuple[str, ...], NoDecode] = ("http://localhost:5173",)

    @field_validator("parser_city_ids", mode="before")
    @classmethod
    def _parse_city_ids(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(int(part.strip()) for part in value.split(",") if part.strip())
        return value

    @field_validator("cors_origins", mode="before")
    @classmethod
    def _parse_origins(cls, value: object) -> object:
        if isinstance(value, str):
            return tuple(part.strip() for part in value.split(",") if part.strip())
        return value

    @field_validator("llm_pricing", mode="before")
    @classmethod
    def _parse_pricing(cls, value: object) -> object:
        if isinstance(value, str):
            return json.loads(value) if value.strip() else {}
        return value

    @field_validator("sync_max_pages", mode="before")
    @classmethod
    def _empty_is_none(cls, value: object) -> object:
        return None if value == "" else value

    def role_provider(self, role: LLMRole) -> ProviderKind:
        provider: ProviderKind = getattr(self, f"llm_{role}_provider")
        return provider

    def role_model(self, role: LLMRole) -> str:
        model: str = getattr(self, f"llm_{role}_model")
        return model

    @property
    def sync_database_url(self) -> str:
        """libpq URL for psycopg (LangGraph checkpointer)."""
        return self.database_url.replace("postgresql+asyncpg://", "postgresql://", 1)


@lru_cache
def get_settings() -> Settings:
    return Settings()
