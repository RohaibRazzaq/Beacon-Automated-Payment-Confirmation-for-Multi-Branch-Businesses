"""Provider adapter registry resolving configured adapters by key."""

from sqlalchemy.orm import Session

from app.adapters.base import ProviderAdapter, ProviderNotConfiguredError
from app.adapters.mock.adapter import MockProviderAdapter
from app.adapters.payfast_pk.adapter import PayFastPakistanAdapter
from app.core.config import Settings, get_settings


def get_provider_adapter(
    provider_key: str,
    settings: Settings | None = None,
    db: Session | None = None,
) -> ProviderAdapter:
    """Resolve an active provider adapter or fail explicitly if unverified/unconfigured."""
    resolved = settings or get_settings()
    key = provider_key.strip().lower()

    if key == "mock":
        return MockProviderAdapter(
            webhook_secret=resolved.mock_webhook_secret,
            db=db,
        )
    if key == "payfast_pk":
        skeleton = PayFastPakistanAdapter(resolved)
        issues = skeleton.validate_configuration()
        if any("payfast.co.za" in msg.lower() for msg in issues):
            raise ProviderNotConfiguredError(" ".join(issues))
        raise ProviderNotConfiguredError(
            "PayFast Pakistan adapter is not active yet: official Raast P2M API "
            "documentation and sandbox credentials are pending."
        )
    if key == "safepay":
        raise ProviderNotConfiguredError(
            "Safepay sandbox adapter is not wired yet: sandbox Raast enablement "
            "verification is pending."
        )
    raise ProviderNotConfiguredError(f"Unknown payment provider '{provider_key}'.")
