"""Health check route verifying database connectivity and runtime metadata."""

from fastapi import APIRouter, Depends, HTTPException
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import get_settings
from app.db.session import get_db

router = APIRouter(tags=["health"])


@router.get("/health")
def health_check(db: Session = Depends(get_db)) -> dict[str, object]:
    """Verify PostgreSQL connectivity and report active mode configuration."""
    settings = get_settings()
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        raise HTTPException(status_code=503, detail="Database unavailable.") from exc

    return {
        "status": "ok",
        "database": "connected",
        "environment": settings.app_env,
        "timezone": settings.app_timezone,
        "payfast_pk_configured": settings.payfast_pk_configured(),
    }
