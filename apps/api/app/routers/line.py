"""LINE Messaging API webhook — only used to bind a county group to a
platform (「綁定 <代碼>」). Requests must carry a valid X-Line-Signature."""
from __future__ import annotations

import json

from fastapi import APIRouter, Depends, Header, HTTPException, Request
from fastapi.concurrency import run_in_threadpool
from pydantic import BaseModel
from sqlalchemy.orm import Session

from app.connectors import line
from app.db.database import get_db
from app.services import line_service

router = APIRouter(prefix="/v1/line", tags=["line"])


class WebhookResponse(BaseModel):
    handled: int


@router.post("/webhook", response_model=WebhookResponse, summary="LINE webhook（群組加入與綁定）")
async def webhook(request: Request, x_line_signature: str | None = Header(default=None),
                  db: Session = Depends(get_db)) -> dict:
    if not line.webhook_enabled():
        # which setting is missing is not the caller's business
        raise HTTPException(status_code=503, detail="webhook unavailable")
    if not x_line_signature or len(x_line_signature) > 128:
        # no (plausible) signature: refuse before reading the body at all
        raise HTTPException(status_code=401, detail="invalid signature")
    # the request guard caps this body (MAX_BODY_BYTES) before it is buffered
    body = await request.body()
    if not line.verify_signature(body, x_line_signature):
        raise HTTPException(status_code=401, detail="invalid signature")
    try:
        payload = json.loads(body.decode("utf-8") or "{}")
    except (ValueError, RecursionError):  # not JSON, or nested deeper than the parser goes
        raise HTTPException(status_code=400, detail="invalid body")
    if not isinstance(payload, dict):
        raise HTTPException(status_code=400, detail="invalid body")
    # database work and the reply to LINE are blocking: keep them off the event loop
    return {"handled": await run_in_threadpool(line_service.handle_webhook, db, payload)}
