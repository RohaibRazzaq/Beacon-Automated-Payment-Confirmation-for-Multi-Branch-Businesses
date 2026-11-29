"""Pure sale lifecycle state machine and payment transition rules."""

from dataclasses import dataclass

from app.adapters.base import (
    NormalizedEventStatus,
    NormalizedPaymentEvent,
    QRCreateOutcome,
    QRCreateResult,
)
from app.db.models.sale import SaleStatus


class SaleTransitionError(ValueError):
    """Raised when an invalid or conflicting sale state transition is attempted."""


ALLOWED_TRANSITIONS: dict[SaleStatus, set[SaleStatus]] = {
    SaleStatus.CREATING: {
        SaleStatus.PENDING,
        SaleStatus.CREATION_FAILED,
        SaleStatus.REVIEW_REQUIRED,
    },
    SaleStatus.PENDING: {
        SaleStatus.PAID,
        SaleStatus.EXPIRED,
        SaleStatus.REVIEW_REQUIRED,
    },
    SaleStatus.EXPIRED: {
        SaleStatus.REVIEW_REQUIRED,
    },
    SaleStatus.REVIEW_REQUIRED: {
        SaleStatus.PAID,
        SaleStatus.EXPIRED,
        SaleStatus.PENDING,
        SaleStatus.CREATION_FAILED,
    },
    SaleStatus.PAID: set(),
    SaleStatus.CREATION_FAILED: set(),
}


@dataclass(frozen=True)
class LifecycleDecision:
    """Decision returned by evaluating a QR creation result or payment event."""

    next_status: SaleStatus
    should_update: bool
    is_idempotent_noop: bool
    reason: str | None = None


def can_transition(current: SaleStatus, target: SaleStatus) -> bool:
    """Return True when moving from current status to target status is permitted."""
    return target in ALLOWED_TRANSITIONS.get(current, set())


def require_transition(current: SaleStatus, target: SaleStatus) -> None:
    """Ensure a state transition is allowed or raise SaleTransitionError."""
    if not can_transition(current, target):
        raise SaleTransitionError(
            f"Invalid sale transition from '{current.value}' to '{target.value}'."
        )


def apply_creation_result(
    current_status: SaleStatus, result: QRCreateResult
) -> LifecycleDecision:
    """Map a provider dynamic-QR creation outcome to the next sale status."""
    if current_status != SaleStatus.CREATING:
        raise SaleTransitionError(
            f"Cannot apply QR creation result when sale is in '{current_status.value}'."
        )

    if result.outcome == QRCreateOutcome.CREATED:
        require_transition(current_status, SaleStatus.PENDING)
        return LifecycleDecision(
            next_status=SaleStatus.PENDING,
            should_update=True,
            is_idempotent_noop=False,
        )
    if result.outcome == QRCreateOutcome.REJECTED:
        require_transition(current_status, SaleStatus.CREATION_FAILED)
        return LifecycleDecision(
            next_status=SaleStatus.CREATION_FAILED,
            should_update=True,
            is_idempotent_noop=False,
            reason=result.error_message or "Provider rejected QR creation.",
        )
    require_transition(current_status, SaleStatus.REVIEW_REQUIRED)
    return LifecycleDecision(
        next_status=SaleStatus.REVIEW_REQUIRED,
        should_update=True,
        is_idempotent_noop=False,
        reason=result.error_message or "Ambiguous QR creation response from provider.",
    )


def apply_creation_reconciliation(
    *,
    current_status: SaleStatus,
    existing_provider_qr_id: str | None,
    result: QRCreateResult,
) -> LifecycleDecision:
    """Resolve an ambiguous QR creation only when no QR identifier exists yet."""
    if current_status not in (SaleStatus.CREATING, SaleStatus.REVIEW_REQUIRED):
        raise SaleTransitionError(
            f"Cannot apply creation reconciliation while sale is in '{current_status.value}'."
        )
    if existing_provider_qr_id is not None:
        raise SaleTransitionError(
            "Cannot apply creation reconciliation when sale already has a provider QR ID."
        )

    if result.outcome == QRCreateOutcome.CREATED:
        require_transition(current_status, SaleStatus.PENDING)
        return LifecycleDecision(
            next_status=SaleStatus.PENDING,
            should_update=True,
            is_idempotent_noop=False,
        )
    if result.outcome == QRCreateOutcome.REJECTED:
        require_transition(current_status, SaleStatus.CREATION_FAILED)
        return LifecycleDecision(
            next_status=SaleStatus.CREATION_FAILED,
            should_update=True,
            is_idempotent_noop=False,
            reason=result.error_message or "Provider rejected QR creation.",
        )

    return LifecycleDecision(
        next_status=SaleStatus.REVIEW_REQUIRED,
        should_update=(current_status != SaleStatus.REVIEW_REQUIRED),
        is_idempotent_noop=(current_status == SaleStatus.REVIEW_REQUIRED),
        reason=result.error_message or "Ambiguous QR creation response from provider.",
    )


def evaluate_payment_event(
    current_status: SaleStatus,
    expected_amount_minor: int,
    expected_currency: str,
    existing_provider_payment_id: str | None,
    event: NormalizedPaymentEvent,
) -> LifecycleDecision:
    """Evaluate a normalized provider event against a sale's invariants."""
    if current_status == SaleStatus.PAID:
        if event.status == NormalizedEventStatus.PAID:
            if (
                event.provider_payment_id
                and existing_provider_payment_id
                and event.provider_payment_id == existing_provider_payment_id
            ):
                return LifecycleDecision(
                    next_status=SaleStatus.PAID,
                    should_update=False,
                    is_idempotent_noop=True,
                    reason="Duplicate confirmation for already paid sale.",
                )
            raise SaleTransitionError(
                "Conflicting provider payment ID for an already paid sale."
            )
        return LifecycleDecision(
            next_status=SaleStatus.PAID,
            should_update=False,
            is_idempotent_noop=True,
            reason=f"Ignored '{event.status.value}' event for already paid sale.",
        )

    if event.status == NormalizedEventStatus.PAID:
        mismatch_reasons: list[str] = []
        if not event.provider_payment_id:
            mismatch_reasons.append("Missing provider_payment_id.")
        if event.currency != expected_currency:
            mismatch_reasons.append(
                f"Currency mismatch: expected {expected_currency}, got {event.currency}."
            )
        if event.amount_minor != expected_amount_minor:
            mismatch_reasons.append(
                f"Amount mismatch: expected {expected_amount_minor}, got {event.amount_minor}."
            )

        if mismatch_reasons:
            reason = " ".join(mismatch_reasons)
            if current_status == SaleStatus.REVIEW_REQUIRED:
                return LifecycleDecision(
                    next_status=SaleStatus.REVIEW_REQUIRED,
                    should_update=False,
                    is_idempotent_noop=True,
                    reason=reason,
                )
            if can_transition(current_status, SaleStatus.REVIEW_REQUIRED):
                return LifecycleDecision(
                    next_status=SaleStatus.REVIEW_REQUIRED,
                    should_update=True,
                    is_idempotent_noop=False,
                    reason=reason,
                )
            raise SaleTransitionError(
                f"Cannot flag '{current_status.value}' sale for review: {reason}"
            )

        if current_status == SaleStatus.EXPIRED:
            require_transition(current_status, SaleStatus.REVIEW_REQUIRED)
            return LifecycleDecision(
                next_status=SaleStatus.REVIEW_REQUIRED,
                should_update=True,
                is_idempotent_noop=False,
                reason="Late payment confirmation received after local QR expiry.",
            )

        if current_status == SaleStatus.PENDING:
            require_transition(current_status, SaleStatus.PAID)
            return LifecycleDecision(
                next_status=SaleStatus.PAID,
                should_update=True,
                is_idempotent_noop=False,
            )

        if current_status == SaleStatus.REVIEW_REQUIRED:
            return LifecycleDecision(
                next_status=SaleStatus.REVIEW_REQUIRED,
                should_update=False,
                is_idempotent_noop=True,
                reason="Sale already awaiting review.",
            )

        if can_transition(current_status, SaleStatus.REVIEW_REQUIRED):
            require_transition(current_status, SaleStatus.REVIEW_REQUIRED)
            return LifecycleDecision(
                next_status=SaleStatus.REVIEW_REQUIRED,
                should_update=True,
                is_idempotent_noop=False,
                reason=(
                    f"Payment confirmation received while sale was '{current_status.value}'."
                ),
            )

        raise SaleTransitionError(
            f"Cannot apply paid event while sale is in '{current_status.value}'."
        )

    if (
        event.status == NormalizedEventStatus.EXPIRED
        and current_status == SaleStatus.PENDING
    ):
        require_transition(current_status, SaleStatus.EXPIRED)
        return LifecycleDecision(
            next_status=SaleStatus.EXPIRED,
            should_update=True,
            is_idempotent_noop=False,
        )

    return LifecycleDecision(
        next_status=current_status,
        should_update=False,
        is_idempotent_noop=True,
        reason=f"No transition for '{event.status.value}' from '{current_status.value}'.",
    )
