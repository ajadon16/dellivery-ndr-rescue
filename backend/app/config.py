from __future__ import annotations

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict

INSECURE_SECRET_DEFAULTS = {"", "dev-insecure-change-me", "change-me-in-production"}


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

    # Security / Auth / RBAC
    auth_enabled: bool = False  # Set true in production; tests & local demo can opt in explicitly
    ops_api_key: str = ""
    admin_api_key: str = ""
    cors_origins: str = "http://localhost:3000,http://localhost:5173"
    enable_eval_endpoints: bool = False
    mask_address_in_api: bool = True

    # Database & Redis
    database_url: str = "postgresql+psycopg://postgres:postgres@localhost:5432/dellivery_ndr"
    redis_url: str = "redis://localhost:6379/0"

    # TMS Sandbox API
    tms_base_url: str = "https://d2fx6o52qv8n2b.cloudfront.net"
    tms_api_key: str = ""
    tms_rate_limit_per_minute: int = 25
    tms_max_retries: int = 4
    tms_timeout_seconds: float = 15.0
    pincode_cache_ttl_hours: int = 24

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
    def cors_origin_list(self) -> list[str]:
        origins = [o.strip() for o in (self.cors_origins or "").split(",") if o.strip()]
        return [o for o in origins if o != "*"] or ["http://localhost:3000"]

    # Optional Outbound Voice Provider (Twilio) — core platform works without credentials
    voice_provider: str = "none"
    twilio_account_sid: str = ""
    twilio_auth_token: str = ""
    twilio_from_number: str = ""
    voice_webhook_base_url: str = ""
    voice_after_minutes: int = 45

    @property
    def voice_configured(self) -> bool:
        return (
            self.voice_provider.lower() == "twilio"
            and bool(self.twilio_account_sid and self.twilio_auth_token and self.twilio_from_number)
        )

    @property
    def tms_configured(self) -> bool:
        return bool(self.tms_api_key and self.tms_api_key != "your-tms-bearer-token-here")

    @property
    def llm_configured(self) -> bool:
        return self.llm_provider.lower() not in ("", "none", "disabled") and bool(
            self.llm_api_key
        )

    def validate_production_safety(self) -> None:
        if self.app_env.lower() == "production":
            if self.secret_key.strip() in INSECURE_SECRET_DEFAULTS or len(self.secret_key.strip()) < 24:
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production with default or short SECRET_KEY (min 24 chars)."
                )
            if not self.auth_enabled:
                raise RuntimeError("Refusing to start in APP_ENV=production with AUTH_ENABLED=false.")
            if not self.ops_api_key or not self.admin_api_key:
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production without OPS_API_KEY and ADMIN_API_KEY set."
                )
            if self.ops_api_key.strip() == self.admin_api_key.strip():
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production with identical OPS_API_KEY and ADMIN_API_KEY."
                )
            raw_origins = [o.strip() for o in (self.cors_origins or "").split(",") if o.strip()]
            if not raw_origins or any(o == "*" for o in raw_origins):
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production with wildcard or empty CORS_ORIGINS."
                )
            if not self.database_url.startswith("postgresql"):
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production without a PostgreSQL DATABASE_URL."
                )
            if not (self.redis_url or "").strip():
                raise RuntimeError(
                    "Refusing to start in APP_ENV=production without REDIS_URL configured."
                )


@lru_cache
def get_settings() -> Settings:
    return Settings()
