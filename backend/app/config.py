from __future__ import annotations

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    # Application
    app_env: str = "development"
    log_level: str = "INFO"
    secret_key: str = "dev-insecure-change-me"

    # Database & Redis
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/dellivery_ndr"
    redis_url: str = "redis://localhost:6379/0"

    # TMS Sandbox API
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_per_minute: int = 25
    tms_max_retries: int = 4
    tms_timeout_seconds: float = 15.0

    # Ingestion & Worker
    poll_interval_seconds: int = 60
    outreach_batch_size: int = 20
    reminder_after_minutes: int = 15
    escalate_after_minutes: int = 45
    worker_tick_seconds: int = 10

    # Customer Safety & Ops
    ops_contact_text: str = (
        "Dellivery Support at support@dellivery.example or 1800-000-0000"
    )
    timezone: str = "Asia/Kolkata"

    # Optional External LLM Adapter (app works 100% deterministically without it)
    llm_provider: str = "none"
    llm_api_key: str = ""
    llm_model: str = ""
    llm_cost_per_1k_input_inr: float = 0.0
    llm_cost_per_1k_output_inr: float = 0.0

    # Measurable Operating Cost Assumptions (INR) — 0 means unmeasured/not configured
    estimated_infra_monthly_inr: float = 0.0
    estimated_msg_cost_per_outbound_inr: float = 0.0

    @property
    def tms_configured(self) -> bool:
        return bool(self.tms_api_key and self.tms_api_key != "your-tms-bearer-token-here")

    @property
    def llm_configured(self) -> bool:
        return self.llm_provider.lower() not in ("", "none", "disabled") and bool(
            self.llm_api_key
        )


@lru_cache
def get_settings() -> Settings:
    return Settings()
