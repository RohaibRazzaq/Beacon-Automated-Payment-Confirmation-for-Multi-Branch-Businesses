"""Thread-safe in-process SSE event broker and sale state serializer."""

import asyncio
from datetime import timezone
import threading
from typing import Any
import uuid

from app.core.time import format_pkt, format_pkr_minor
from app.db.models.sale import Sale, SaleStatus

_STATUS_LABELS: dict[str, str] = {
    SaleStatus.CREATING.value: "Creating QR",
    SaleStatus.PENDING.value: "Waiting for Payment",
    SaleStatus.PAID.value: "Paid",
    SaleStatus.EXPIRED.value: "Expired",
    SaleStatus.CREATION_FAILED.value: "Creation Failed",
    SaleStatus.REVIEW_REQUIRED.value: "Needs Review",
}

_TERMINAL_STATUSES = {
    SaleStatus.PAID.value,
    SaleStatus.CREATION_FAILED.value,
}


def serialize_sale_state(sale: Sale) -> dict[str, Any]:
    """Serialize a Sale ORM object for JSON status endpoints and SSE frames."""
    branch_name = sale.branch.name if sale.branch is not None else ""
    branch_code = sale.branch.code if sale.branch is not None else ""
    cashier_name = sale.cashier.full_name if sale.cashier is not None else ""
    cashier_username = sale.cashier.username if sale.cashier is not None else ""
    expires_iso = (
        sale.expires_at.astimezone(timezone.utc).isoformat()
        if sale.expires_at is not None
        else None
    )
    paid_iso = (
        sale.paid_at.astimezone(timezone.utc).isoformat()
        if sale.paid_at is not None
        else None
    )
    return {
        "id": str(sale.id),
        "reference": sale.reference,
        "branch_id": str(sale.branch_id),
        "branch_name": branch_name,
        "branch_code": branch_code,
        "cashier_id": str(sale.cashier_id),
        "cashier_name": cashier_name,
        "cashier_username": cashier_username,
        "amount_minor": sale.amount_minor,
        "amount_formatted": format_pkr_minor(sale.amount_minor),
        "currency": sale.currency,
        "status": sale.status,
        "status_label": _STATUS_LABELS.get(sale.status, sale.status.replace("_", " ").title()),
        "provider_key": sale.provider_key,
        "provider_mode": sale.provider_mode,
        "provider_qr_id": sale.provider_qr_id,
        "provider_payment_id": sale.provider_payment_id,
        "qr_payload": sale.qr_payload,
        "failure_reason": sale.failure_reason,
        "review_reason": sale.review_reason,
        "expires_at_iso": expires_iso,
        "expires_at_pkt": format_pkt(sale.expires_at),
        "paid_at_iso": paid_iso,
        "paid_at_pkt": format_pkt(sale.paid_at),
        "created_at_pkt": format_pkt(sale.created_at),
        "is_terminal": sale.status in _TERMINAL_STATUSES,
    }


def _safe_put(queue: asyncio.Queue[dict[str, Any]], payload: dict[str, Any]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    queue.put_nowait(payload)


SubscriberHandle = tuple[asyncio.AbstractEventLoop, asyncio.Queue[dict[str, Any]]]


class SaleEventBroker:
    """In-process pub/sub keyed by sale UUID for pushing live SSE updates."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._subscribers: dict[uuid.UUID, set[SubscriberHandle]] = {}

    def subscribe(self, sale_id: uuid.UUID) -> SubscriberHandle:
        """Register an async queue bound to the caller's running event loop."""
        loop = asyncio.get_running_loop()
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=32)
        handle: SubscriberHandle = (loop, queue)
        with self._lock:
            self._subscribers.setdefault(sale_id, set()).add(handle)
        return handle

    def unsubscribe(self, sale_id: uuid.UUID, handle: SubscriberHandle) -> None:
        """Remove a subscriber handle cleanly."""
        with self._lock:
            subs = self._subscribers.get(sale_id)
            if subs is not None:
                subs.discard(handle)
                if not subs:
                    self._subscribers.pop(sale_id, None)

    def publish(self, sale_id: uuid.UUID, payload: dict[str, Any]) -> None:
        """Deliver a serialized sale update exclusively to subscribers for sale_id."""
        with self._lock:
            targets = list(self._subscribers.get(sale_id, ()))
        for loop, queue in targets:
            if loop.is_closed():
                continue
            try:
                loop.call_soon_threadsafe(_safe_put, queue, payload)
            except RuntimeError:
                continue


sale_event_broker = SaleEventBroker()
