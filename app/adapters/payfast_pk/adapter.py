"""Plug-and-play PayFast Pakistan (gopayfast.com / apps.net.pk) adapter skeleton.

IMPORTANT: No PayFast Pakistan API routes, field names, or webhook signature
schemes are fabricated here. Every operational method fails explicitly with
ProviderNotConfiguredError until official PayFast Pakistan Raast P2M
documentation and sandbox credentials are verified.
"""

from app.adapters.base import (
    NormalizedPaymentEvent,
    PaymentStatusLookup,
    ProviderAdapter,
    ProviderNotConfiguredError,
    ProviderPaymentStatusResult,
    QRCreateRequest,
    QRCreateResult,
    WebhookVerificationResult,
)
from app.core.config import Settings
from app.db.models.merchant import ProviderMode


class PayFastPakistanAdapter(ProviderAdapter):
    """Skeleton adapter for PayFast Pakistan awaiting verified Raast P2M docs."""

    def __init__(self, settings: Settings) -> None:
        self._settings = settings

    @property
    def provider_key(self) -> str:
        return "payfast_pk"

    @property
    def provider_mode(self) -> ProviderMode:
        if self._settings.payfast_pk_env.strip().lower() == "live":
            return ProviderMode.LIVE
        return ProviderMode.SANDBOX

    def validate_configuration(self) -> list[str]:
        """Validate PayFast Pakistan environment variables without guessing endpoints."""
        issues: list[str] = []
        base_url = self._settings.payfast_pk_base_url.strip()
        if "payfast.co.za" in base_url.lower():
            issues.append(
                "PAYFAST_PK_BASE_URL points to PayFast South Africa (payfast.co.za / ZAR), "
                "which is an unrelated company. Use PayFast Pakistan (gopayfast.com / apps.net.pk)."
            )

        required_fields = (
            ("PAYFAST_PK_BASE_URL", self._settings.payfast_pk_base_url),
            ("PAYFAST_PK_MERCHANT_ID", self._settings.payfast_pk_merchant_id),
            ("PAYFAST_PK_SECURED_KEY", self._settings.payfast_pk_secured_key),
            ("PAYFAST_PK_WEBHOOK_SECRET", self._settings.payfast_pk_webhook_secret),
        )
        missing = [name for name, val in required_fields if not val.strip()]
        if missing:
            issues.append(f"Missing PayFast Pakistan configuration: {', '.join(missing)}.")
        return issues

    def _raise_unverified(self, operation: str) -> None:
        issues = self.validate_configuration()
        if issues:
            raise ProviderNotConfiguredError(" ".join(issues))
        raise ProviderNotConfiguredError(
            f"PayFast Pakistan '{operation}' is blocked until official Raast P2M "
            "API routes, request/response fields, and webhook signature specification "
            "are verified from PayFast Pakistan documentation."
        )

    def create_dynamic_qr(self, request: QRCreateRequest) -> QRCreateResult:
        self._raise_unverified("create_dynamic_qr")
        raise AssertionError("unreachable")

    def verify_webhook(
        self, headers: dict[str, str], raw_body: bytes
    ) -> WebhookVerificationResult:
        self._raise_unverified("verify_webhook")
        raise AssertionError("unreachable")

    def normalize_event(
        self, headers: dict[str, str], raw_body: bytes
    ) -> NormalizedPaymentEvent:
        self._raise_unverified("normalize_event")
        raise AssertionError("unreachable")

    def get_payment_status(
        self, lookup: PaymentStatusLookup
    ) -> ProviderPaymentStatusResult:
        self._raise_unverified("get_payment_status")
        raise AssertionError("unreachable")
