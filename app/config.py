from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Application settings loaded from environment variables / .env file."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    app_name: str = "Payment Reconciliation API"
    app_version: str = "0.1.0"
    environment: str = "development"
    log_level: str = "INFO"

    # Supabase Session Pooler (IPv4-compatible, port 5432)
    database_url: str = "sqlite:///./payment_recon.db"

    # HMAC-SHA256 shared secret for webhook signature verification
    webhook_secret: str = ""

    # Resend email integration (Module 6)
    resend_api_key: str = ""
    resend_from_email: str = "recon@example.com"
    resend_digest_to: str = ""
    alert_recipient_email: str = ""
    dashboard_url: str = "http://localhost:8000"

    # Default settlement SLA windows (days)
    gateway_settlement_window_days: int = 2
    cod_remittance_window_days: int = 10

    @property
    def normalized_database_url(self) -> str:
        """Normalize legacy postgres:// URLs to SQLAlchemy psycopg3 driver URL."""
        url = self.database_url.strip()
        if url.startswith("postgres://"):
            return url.replace("postgres://", "postgresql+psycopg://", 1)
        if url.startswith("postgresql://") and "+psycopg" not in url:
            return url.replace("postgresql://", "postgresql+psycopg://", 1)
        return url


@lru_cache
def get_settings() -> Settings:
    return Settings()
