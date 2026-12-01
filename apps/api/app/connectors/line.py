"""LINE Messaging API connector — staff notifications to a county LINE group.

The bot (a LINE Official Account with Messaging API enabled) is invited into
the county's notification group. The group is bound to a platform through the
webhook (「綁定 <代碼>」, see line_service). New reports are then *pushed* to
that group id.

LINE_CHANNEL_ACCESS_TOKEN authorises pushes/replies; LINE_CHANNEL_SECRET
verifies webhook signatures. When the token is unset ``is_configured()`` is
False and callers record the notification as simulated.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import threading
import time

import httpx

from app.connectors.base import ConnectorError, send
from app.core.config import settings
from app.utils.logsafe import log_safe

logger = logging.getLogger("aidflow.line")

_PUSH_URL = "https://api.line.me/v2/bot/message/push"
_REPLY_URL = "https://api.line.me/v2/bot/message/reply"
_INFO_URL = "https://api.line.me/v2/bot/info"
_QUOTA_URL = "https://api.line.me/v2/bot/message/quota"
_CONSUMPTION_URL = "https://api.line.me/v2/bot/message/quota/consumption"
_PROFILE_URL = "https://api.line.me/v2/bot/profile/"
# LINE caps a text message at 5000 characters
_MAX_TEXT = 4900
# LINE's answers are a few hundred bytes of JSON
_MAX_RESPONSE_BYTES = 256 * 1024


def is_configured() -> bool:
    return bool(settings.LINE_CHANNEL_ACCESS_TOKEN)


def webhook_enabled() -> bool:
    return bool(settings.LINE_CHANNEL_SECRET)


def verify_signature(body: bytes, signature: str | None) -> bool:
    """X-Line-Signature = base64(HMAC-SHA256(channel secret, raw body))."""
    if not settings.LINE_CHANNEL_SECRET or not signature:
        return False
    digest = hmac.new(settings.LINE_CHANNEL_SECRET.encode("utf-8"), body, hashlib.sha256).digest()
    # bytes on both sides: compare_digest raises TypeError for a non-ASCII str,
    # which used to turn a garbage header into an unhandled 500
    return hmac.compare_digest(base64.b64encode(digest), signature.strip().encode("utf-8", "replace"))


def _headers() -> dict[str, str]:
    return {"Authorization": f"Bearer {settings.LINE_CHANNEL_ACCESS_TOKEN}", "Content-Type": "application/json"}


def _transport_failure(exc: httpx.HTTPError) -> ConnectorError:
    # the exception text describes our HTTP client (addresses, socket errors):
    # it goes to the log; the notification log and the console get fixed wording
    logger.warning("LINE request failed: %s", exc.__class__.__name__)
    return ConnectorError("LINE 連線逾時" if isinstance(exc, httpx.TimeoutException) else "LINE 連線失敗")


def _post(url: str, body: dict) -> str | None:
    try:
        resp = send("POST", url, headers=_headers(), json=body, timeout=15, max_bytes=_MAX_RESPONSE_BYTES)
    except httpx.HTTPError as exc:
        raise _transport_failure(exc) from exc
    if resp.status_code >= 300:
        raise ConnectorError(f"LINE 推播失敗（{resp.status_code}）{_error_detail(resp)}")
    return resp.headers.get("x-line-request-id")


def push_text(to: str, text: str) -> str | None:
    """Push a text message to a user / group id. Returns LINE's request id;
    raises ConnectorError on failure."""
    return _post(_PUSH_URL, {"to": to, "messages": [{"type": "text", "text": text[:_MAX_TEXT]}]})


def reply_text(reply_token: str, text: str) -> str | None:
    return _post(_REPLY_URL, {"replyToken": reply_token, "messages": [{"type": "text", "text": text[:_MAX_TEXT]}]})


def display_name(user_id: str) -> str | None:
    """LINE display name of a user who has added the bot. Best effort."""
    if not is_configured():
        return None
    try:
        return _get(_PROFILE_URL + user_id).get("displayName") or None
    except ConnectorError:
        return None


# ``issued_for`` remembers which configured channel the cached answer belongs
# to, as a digest — the access token itself is not copied into the cache.
_bot_cache: dict = {"expires": 0.0, "issued_for": None, "value": None}
_bot_lock = threading.Lock()


def _fingerprint(credential: str) -> str:
    return hashlib.sha256(credential.encode("utf-8")).hexdigest()


def _get(url: str) -> dict:
    try:
        resp = send("GET", url, headers=_headers(), timeout=6, max_bytes=_MAX_RESPONSE_BYTES)
    except httpx.HTTPError as exc:
        raise _transport_failure(exc) from exc
    if resp.status_code >= 300:
        raise ConnectorError(f"LINE 回應 {resp.status_code}{_error_detail(resp)}")
    try:
        body = resp.json()
    except ValueError as exc:
        raise ConnectorError("LINE 回應格式不符") from exc
    return body if isinstance(body, dict) else {}


def bot_info(*, force: bool = False) -> dict | None:
    """Who the configured token belongs to, and how much of the monthly push
    quota is left — so the binding page can say which account to invite and
    whether the key actually works. ``None`` when no token is configured.
    Cached for a few minutes; a failure is cached briefly."""
    if not settings.LINE_CHANNEL_ACCESS_TOKEN:
        return None
    channel = _fingerprint(settings.LINE_CHANNEL_ACCESS_TOKEN)
    with _bot_lock:
        if not force and _bot_cache["issued_for"] == channel and _bot_cache["expires"] > time.monotonic():
            return _bot_cache["value"]
        try:
            info = _get(_INFO_URL)
            value: dict = {
                "ok": True,
                "name": info.get("displayName"),
                "basic_id": info.get("basicId"),
                "picture_url": info.get("pictureUrl"),
                "quota_limit": None,
                "quota_used": None,
            }
            try:  # the quota is a courtesy; the key is valid without it
                quota = _get(_QUOTA_URL)
                if quota.get("type") == "limited":
                    value["quota_limit"] = quota.get("value")
                value["quota_used"] = _get(_CONSUMPTION_URL).get("totalUsage")
            except ConnectorError as exc:
                # shown as "quota unknown" on the binding page; the key itself works
                logger.info("LINE quota lookup failed: %s", log_safe(exc.reason))
            ttl = 300.0
        except ConnectorError as exc:
            value = {"ok": False, "error": exc.reason}
            ttl = 30.0
        _bot_cache.update(expires=time.monotonic() + ttl, issued_for=channel, value=value)
        return value


# LINE's own one-line explanation ("Authentication failed…", "You have reached
# your monthly limit.") is what tells an officer why a push did not arrive, so
# that field — and only that field — is kept. Anything else an answer may hold
# (an HTML error page of a proxy in between, a stack trace) is never copied
# into the notification log or the console.
_DETAIL_MAX = 160


def _error_detail(resp: httpx.Response) -> str:
    """→ "：<LINE's message>" or "" when the answer is not LINE's error JSON."""
    try:
        body = resp.json()
    except ValueError:
        return ""
    message = body.get("message") if isinstance(body, dict) else None
    if not isinstance(message, str) or not message.strip():
        return ""
    return "：" + log_safe(message.strip(), _DETAIL_MAX)
