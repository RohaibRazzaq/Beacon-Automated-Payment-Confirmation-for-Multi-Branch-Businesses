"""Provider-neutral adapter contracts and normalized DTOs."""

from abc import ABC, abstractmethod
from dataclasses import dataclass
from datetime import datetime
from enum import StrEnum
from typing import Any

from app.db.models.merchant import ProviderMode


class ProviderNotConfiguredError(RuntimeError):
    """Raised when a requested provider adapter is unconfigured or unverified."""


class QRCreateOutcome(StrEnum):
    """Normalized outcomes from a provider dynamic-QR creation request."""

    CREATED = "created"
    REJECTED = "rejected"
    AMBIGUOUS = "ambiguous"


@dataclass(frozen=True)
class QRCreateRequest:
    """Normalized inputs for generating a dynamic QR for a branch sale."""

    sale_reference: str
    idempotency_key: str
    amount_minor: int
    currency: str
    merchant_ref: str | None
    branch_code: str
    branch_name: str
    expiry_minutes: int


@dataclass(frozen=True)
class QRCreateResult:
    """Normalized result returned by a provider adapter after QR creation."""

    outcome: QRCreateOutcome
    provider_qr_id: str | None
    qr_payload: str | None
    expires_at: datetime | None
    raw_response: dict[str, Any]
    error_message: str | None = None


@dataclass(frozen=True)
class WebhookVerificationResult:
    """Result of authenticating an incoming provider webhook."""

    valid: bool
    reason: str | None
    event_id: str | None
    timestamp: datetime | None


class NormalizedEventStatus(StrEnum):
    """Provider-neutral payment event status."""

    PENDING = "pending"
    PAID = "paid"
    FAILED = "failed"
    EXPIRED = "expired"
    UNKNOWN = "unknown"


@dataclass(frozen=True)
class NormalizedPaymentEvent:
    """Provider-neutral representation of a parsed webhook event."""

    provider_key: str
    provider_event_id: str
    provider_payment_id: str | None
    sale_reference: str | None
    event_type: str
    status: NormalizedEventStatus
    amount_minor: int | None
    currency: str | None
    occurred_at: datetime | None
    raw_payload: dict[str, Any]


@dataclass(frozen=True)
class PaymentStatusLookup:
    """Lookup keys for querying a provider payment-status endpoint."""

    sale_reference: str
    provider_qr_id: str | None = None
    provider_payment_id: str | None = None
    merchant_ref: str | None = None


@dataclass(frozen=True)
class ProviderPaymentStatusResult:
    """Normalized response from a provider payment-status API lookup."""

    found: bool
    status: NormalizedEventStatus
    provider_payment_id: str | None
    amount_minor: int | None
    currency: str | None
    paid_at: datetime | None
    raw_response: dict[str, Any]
    error_message: str | None = None


class ProviderAdapter(ABC):
    """Common interface all payment provider adapters must implement."""

    @property
    @abstractmethod
    def provider_key(self) -> str:
        """Stable identifier for this provider adapter."""

    @property
    @abstractmethod
    def provider_mode(self) -> ProviderMode:
        """Execution mode (simulated, sandbox, or live)."""

    @abstractmethod
    def create_dynamic_qr(self, request: QRCreateRequest) -> QRCreateResult:
        """Request a dynamic QR code for a branch sale."""

    @abstractmethod
    def verify_webhook(
        self, headers: dict[str, str], raw_body: bytes
    ) -> WebhookVerificationResult:
        """Verify authenticity and replay window of an incoming webhook."""

    @abstractmethod
    def normalize_event(
        self, headers: dict[str, str], raw_body: bytes
    ) -> NormalizedPaymentEvent:
        """Parse raw webhook payload into a provider-neutral event."""

    @abstractmethod
    def get_payment_status(
        self, lookup: PaymentStatusLookup
    ) -> ProviderPaymentStatusResult:
        """Check current authoritative status from the provider."""
