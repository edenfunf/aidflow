"""Liveness and readiness checks."""
from __future__ import annotations

import logging

from fastapi import APIRouter, Depends, HTTPException, Request
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.connectors import emic, line, mailer
from app.core.config import settings
from app.core.security import Principal, get_principal
from app.db.database import get_db
from app.domain.permissions import Perm
from app.utils import ratelimit

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/v1", tags=["health"])


def _principal_or_none(request: Request, db=Depends(get_db)) -> Principal | None:
    """Health must answer anonymous monitors too, so a failed login is not an error."""
    try:
        return get_principal(request, db)
    except HTTPException:
        return None


@router.get("/health", summary="Service health check")
def health(principal: Principal | None = Depends(_principal_or_none)) -> dict:
    body: dict = {
        "status": "ok",
        "service": "aidflow-api",
    }
    # version, login mode, demo mode and which channels are wired up are
    # operational detail: signed-in staff only
    if principal is not None and principal.can(Perm.view_console):
        body.update(
            auth_required=settings.AUTH_REQUIRED,
            version=settings.APP_VERSION,
            demo_mode=settings.DEMO_MODE,
            channels={"line": line.is_configured(), "email": mailer.is_configured(), "emic": emic.mode()},
        )
    return body


@router.get("/ready", summary="Readiness check (includes the database)",
            responses={503: {"description": "資料庫無法使用"}})
def ready(request: Request, db: Session = Depends(get_db)) -> dict:
    """For monitoring: 200 only while the database answers. /v1/health stays a
    liveness check that needs nothing but the process itself, so a database
    outage does not make a platform restart the API."""
    ratelimit.enforce(request, "public_get", settings.RATE_LIMIT_PUBLIC_GET_PER_MINUTE)
    try:
        db.execute(text("SELECT 1"))
    except SQLAlchemyError as exc:
        logger.error("readiness check failed: the database does not answer (%s)", type(exc).__name__)
        # which part failed is for the log, not for an anonymous caller
        raise HTTPException(status_code=503, detail="服務暫時無法使用", headers={"Retry-After": "10"})
    return {"status": "ready", "service": "aidflow-api"}
