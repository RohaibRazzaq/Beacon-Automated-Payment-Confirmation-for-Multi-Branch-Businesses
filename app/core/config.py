"""Application settings loaded from environment configuration."""

from functools import lru_cache
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for Beacon."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_env: str = "development"
    app_timezone: str = "Asia/Karachi"

    database_url: str = (
        "postgresql+psycopg://beacon:beacon_dev_password@127.0.0.1:5432/beacon"
    )
    test_database_url: str = (
        "postgresql+psycopg://beacon:beacon_dev_password@127.0.0.1:5432/beacon_test"
    )

    session_secret: str = "dev-local-session-secret-change-me"
    session_ttl_hours: int = 12
    cookie_secure: bool = False

    default_provider_key: str = "mock"
    mock_webhook_secret: str = "beacon-local-mock-webhook-secret"
    sale_default_expiry_minutes: int = 15

    # PayFast Pakistan (gopayfast.com / apps.net.pk) placeholders.
    # Unverified until official Raast P2M docs & sandbox credentials are received.
    payfast_pk_env: str = "sandbox"
    payfast_pk_base_url: str = ""
    payfast_pk_merchant_id: str = ""
    payfast_pk_secured_key: str = ""
    payfast_pk_webhook_secret: str = ""
    payfast_pk_callback_url: str = ""

    # Safepay Raast fallback placeholders.
    safepay_env: str = "sandbox"
    safepay_base_url: str = "https://dev.api.getsafepay.com/raastwire"
    safepay_aggregator_id: str = ""
    safepay_aggregator_secret_key: str = ""
    safepay_webhook_secret: str = ""

    def payfast_pk_configured(self) -> bool:
        """Return True only when required PayFast Pakistan credentials are present."""
        return all(
            bool(val.strip())
            for val in (
                self.payfast_pk_base_url,
                self.payfast_pk_merchant_id,
                self.payfast_pk_secured_key,
            )
        )


@lru_cache
def get_settings() -> Settings:
    """Return cached application settings."""
    return Settings()
