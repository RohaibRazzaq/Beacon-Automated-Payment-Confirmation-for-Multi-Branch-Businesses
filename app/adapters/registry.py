"""Provider adapter registry resolving configured adapters by key."""

from app.adapters.base import ProviderAdapter, ProviderNotConfiguredError
from app.adapters.mock.adapter import MockProviderAdapter
from app.core.config import Settings, get_settings


def get_provider_adapter(
    provider_key: str, settings: Settings | None = None
) -> ProviderAdapter:
    """Resolve an active provider adapter or fail explicitly if unverified/unconfigured."""
    resolved = settings or get_settings()
    key = provider_key.strip().lower()

    if key == "mock":
        return MockProviderAdapter(webhook_secret=resolved.mock_webhook_secret)
    if key == "payfast_pk":
        raise ProviderNotConfiguredError(
            "PayFast Pakistan adapter is not active yet: official Raast P2M API "
            "documentation and sandbox credentials are pending."
        )
    if key == "safepay":
        raise ProviderNotConfiguredError(
            "Safepay sandbox adapter is not wired yet: scheduled for Day 3 after "
            "sandbox Raast enablement verification."
        )
    raise ProviderNotConfiguredError(f"Unknown payment provider '{provider_key}'.")
