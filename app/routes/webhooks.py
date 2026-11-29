"""Incoming provider webhook entrypoint."""

from fastapi import APIRouter, Depends, HTTPException, Request
from fastapi.responses import JSONResponse
from sqlalchemy.orm import Session

from app.adapters.base import ProviderNotConfiguredError
from app.db.session import get_db
from app.services.webhook_service import ingest_provider_webhook

router = APIRouter(prefix="/webhooks", tags=["webhooks"])


@router.post("/{provider_key}")
async def receive_provider_webhook(
    provider_key: str,
    request: Request,
    db: Session = Depends(get_db),
) -> JSONResponse:
    """Receive, verify, persist, and process an incoming provider webhook."""
    raw_body = await request.body()
    headers = dict(request.headers)
    try:
        result = ingest_provider_webhook(
            db,
            provider_key=provider_key,
            headers=headers,
            raw_body=raw_body,
        )
    except ProviderNotConfiguredError as exc:
        raise HTTPException(status_code=404, detail=str(exc)) from exc

    return JSONResponse(
        status_code=result.http_status,
        content={
            "outcome": result.outcome,
            "event_id": result.event_id,
            "sale_id": result.sale_id,
            "sale_status": result.sale_status,
            "detail": result.detail,
        },
    )
