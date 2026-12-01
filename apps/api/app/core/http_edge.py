"""The HTTP edge of the API: what every request meets before a route runs and
what every response carries on the way out.

Everything here is plain ASGI middleware rather than ``@app.middleware`` /
dependencies, for two reasons that are easy to get wrong:

* FastAPI reads and parses a request body *before* it resolves dependencies or
  calls the handler, so a size limit or a rate limit placed there runs after
  the bytes have already been received and spooled. Only a wrapper around
  ``receive`` can refuse a body before it is read.
* A response produced outside the user middleware stack (Starlette's built-in
  500, a CORS preflight answer) never passes through ``@app.middleware``
  functions, so it would leave without the security headers.

Order, outermost first (see ``main.py``)::

    SecurityHeadersMiddleware   every response gets the headers, whoever made it
      JsonEscapeMiddleware      < > & leave as \\u escapes in every JSON body
      CORSMiddleware            preflight answers; CORS headers on everything below
        UnhandledErrorMiddleware  any uncaught exception → generic 500 JSON
          SlowRequestLogMiddleware
            RequestGuardMiddleware  NUL bytes, upload token, early rate limit, body cap
              routes
"""
from __future__ import annotations

import json
import logging
import re
import time
from collections.abc import Awaitable, Callable, MutableMapping
from typing import Any

from fastapi.exceptions import RequestValidationError
from fastapi.responses import JSONResponse
from starlette.datastructures import Headers, MutableHeaders
from starlette.requests import ClientDisconnect, Request

from app.core.config import settings
from app.utils import ratelimit
from app.utils.logsafe import error_trace, log_safe

Scope = MutableMapping[str, Any]
Message = MutableMapping[str, Any]
Receive = Callable[[], Awaitable[Message]]
Send = Callable[[Message], Awaitable[None]]
ASGIApp = Callable[[Scope, Receive, Send], Awaitable[None]]

logger = logging.getLogger("aidflow")
# uvicorn configures this logger's handler, so the line reaches the container log
_slow_logger = logging.getLogger("uvicorn.error")

GENERIC_ERROR = "Internal server error."

# The API serves JSON and stored photos only — never frame it, never run
# scripts from it, never let another origin read it without CORS.
CONTENT_SECURITY_POLICY = (
    "default-src 'none'; img-src 'self' data:; frame-ancestors 'none'; base-uri 'none'; form-action 'none'"
)
_STATIC_HEADERS: tuple[tuple[str, str], ...] = (
    ("X-Content-Type-Options", "nosniff"),
    ("Referrer-Policy", "strict-origin-when-cross-origin"),
    ("X-Frame-Options", "DENY"),
    ("Permissions-Policy", "geolocation=(), camera=(), microphone=()"),
    ("Content-Security-Policy", CONTENT_SECURITY_POLICY),
    # Site isolation. The web app reads JSON with CORS-mode fetch, which this
    # policy does not restrict; the two image routes that are meant to be
    # embedded (<img>) set their own, wider value.
    ("Cross-Origin-Resource-Policy", "same-origin"),
    ("Cross-Origin-Opener-Policy", "same-origin"),
    # Nothing the API returns may be stored by a browser or a proxy unless the
    # route says otherwise (public photos and radar frames do).
    ("Cache-Control", "no-store"),
)
HSTS = "max-age=31536000; includeSubDomains"


def _wants_hsts(scope: Scope) -> bool:
    # Outside development the service is only ever reached through the TLS
    # proxy, so the header goes on every response; browsers ignore it on plain
    # HTTP. In development it is sent for HTTPS requests only.
    if not settings.is_development or scope.get("scheme") == "https":
        return True
    return Headers(scope=scope).get("x-forwarded-proto", "").split(",")[0].strip().lower() == "https"


def _json_body(detail: Any) -> bytes:
    return json.dumps({"detail": detail}, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


async def _send_json(send: Send, status: int, detail: Any, *, close: bool = False,
                     extra: tuple[tuple[bytes, bytes], ...] = ()) -> None:
    body = _json_body(detail)
    headers = [(b"content-type", b"application/json"), (b"content-length", str(len(body)).encode("ascii")), *extra]
    if close:
        # the server stops reading the rest of the request instead of draining it
        headers.append((b"connection", b"close"))
    await send({"type": "http.response.start", "status": status, "headers": headers})
    await send({"type": "http.response.body", "body": body})


class SecurityHeadersMiddleware:
    """Outermost layer: adds the security headers to every response — route
    answers, 404 / 405 / 422, CORS preflights and error pages alike. A route
    that sets one of these headers itself keeps its own value."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def send_with_headers(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
                headers = MutableHeaders(scope=message)
                for name, value in _STATIC_HEADERS:
                    if name not in headers:
                        headers[name] = value
                if "Strict-Transport-Security" not in headers and _wants_hsts(scope):
                    headers["Strict-Transport-Security"] = HSTS
            await send(message)

        try:
            await self.app(scope, receive, send_with_headers)
        except Exception as exc:  # noqa: BLE001 — this *is* the catch-all; logged below, or re-raised
            # last resort: something failed outside UnhandledErrorMiddleware
            # (the CORS layer itself). Still no bare 500 without headers.
            if started:
                raise
            logger.error("Unhandled error in the middleware stack on %s %s: %s",
                         log_safe(scope.get("method")), log_safe(scope.get("path")), error_trace(exc))
            await _send_json(send_with_headers, 500, GENERIC_ERROR)


# RFC 8259 lets any character of a string be written as \\uXXXX, and these three
# occur nowhere else in a JSON text: every parser reads the same values.
_JSON_ESCAPES = ((b"<", b"\\u003c"), (b">", b"\\u003e"), (b"&", b"\\u0026"))


class JsonEscapeMiddleware:
    """Text somebody submitted (a report's description, a case note) comes back
    in JSON answers. They are typed application/json, nosniff and covered by
    ``default-src 'none'``, so no browser runs them; still, markup never leaves
    this server as literal angle brackets, whichever layer wrote the body."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        start: Message | None = None  # held back until the (new) body length is known
        is_json = False

        async def escaping_send(message: Message) -> None:
            nonlocal start, is_json
            if message["type"] == "http.response.start":
                is_json = Headers(scope=message).get("content-type", "").lower().startswith("application/json")
                if is_json:
                    start = message
                    return
            elif message["type"] == "http.response.body" and is_json:
                body = message.get("body") or b""
                for raw, escaped in _JSON_ESCAPES:
                    body = body.replace(raw, escaped)
                message = {**message, "body": body}
                if start is not None:
                    headers = MutableHeaders(scope=start)
                    if "content-length" in headers:
                        if message.get("more_body"):
                            del headers["content-length"]  # streamed: the total is not known yet
                        elif scope.get("method") != "HEAD":
                            headers["content-length"] = str(len(body))
                    first, start = start, None
                    await send(first)
            await send(message)

        await self.app(scope, receive, escaping_send)


class UnhandledErrorMiddleware:
    """Turns any exception no handler claimed into a generic 500 JSON answer.

    It sits inside the CORS and header layers on purpose: Starlette's own
    catch-all (and ``@app.exception_handler(Exception)``) runs outside every
    user middleware, so its response would leave without CORS headers
    and without HSTS. The traceback goes to the log,
    never into the response."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = False

        async def tracking_send(message: Message) -> None:
            nonlocal started
            if message["type"] == "http.response.start":
                started = True
            await send(message)

        try:
            await self.app(scope, receive, tracking_send)
        except ClientDisconnect:
            return  # nobody is left to answer
        except Exception as exc:  # noqa: BLE001 — the application's global error handler: log, answer 500
            logger.error("Unhandled error on %s %s: %s",
                         log_safe(scope.get("method")), log_safe(scope.get("path")), error_trace(exc))
            if started:
                raise  # headers are gone already; let the server drop the connection
            await _send_json(send, 500, GENERIC_ERROR)


class SlowRequestLogMiddleware:
    """uvicorn's access log has no duration; without this an intermittent
    slowdown leaves no trace of which endpoint stalled, or for how long."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        started = time.perf_counter()
        try:
            await self.app(scope, receive, send)
        finally:
            ms = (time.perf_counter() - started) * 1000
            if settings.SLOW_REQUEST_LOG_MS and ms >= settings.SLOW_REQUEST_LOG_MS:
                _slow_logger.warning("SLOW %.0fms %s %s", ms, log_safe(scope.get("method")), log_safe(scope.get("path")))


# ── request guard ─────────────────────────────────────────────────────────
_KIB = 1024
_MIB = 1024 * 1024
_UUID = r"[0-9a-fA-F]{8}-(?:[0-9a-fA-F]{4}-){3}[0-9a-fA-F]{12}"
_REPORT_PHOTO = re.compile(rf"^/v1/public/reports/({_UUID})/photos$")
_COMMUNITY_REPORT = re.compile(r"^/v1/public/platforms/[^/]+/cases/[^/]+/community-report$")
_CASE_PHOTO = re.compile(r"^/v1/cases/[^/]+/photos$")
_LINE_WEBHOOK = "/v1/line/webhook"
# multipart boundaries, part headers and the small text fields next to the files
_MULTIPART_SLACK = 64 * _KIB
MAX_COMMUNITY_PHOTOS = 3
# A refused body that is not much larger than the limit is read and thrown
# away (nothing is buffered) so the browser gets to show the answer; beyond
# this the connection is closed instead.
_DRAIN_FACTOR = 8
_DRAIN_MAX = 64 * _MIB


class _BodyTooLarge(Exception):
    pass


def _photo_too_large() -> str:
    # the wording the upload forms already show
    return f"照片需小於 {settings.MEDIA_MAX_BYTES // _MIB} MB"


def body_limit_for(path: str) -> tuple[int, str]:
    """→ (largest request body accepted on this path in bytes, 413 wording)."""
    if _REPORT_PHOTO.match(path) or _CASE_PHOTO.match(path):
        return settings.MEDIA_MAX_BYTES + _MULTIPART_SLACK, _photo_too_large()
    if _COMMUNITY_REPORT.match(path):
        return MAX_COMMUNITY_PHOTOS * settings.MEDIA_MAX_BYTES + _MULTIPART_SLACK, _photo_too_large()
    if path == _LINE_WEBHOOK:
        return settings.MAX_BODY_BYTES, "Request body too large."
    if path.startswith(("/v1/public/", "/v1/auth/")):
        # reachable without login and JSON only: a report or a login is a few KB
        return settings.MAX_PUBLIC_BODY_BYTES, "Request body too large."
    return settings.MAX_BODY_BYTES, "Request body too large."


class RequestGuardMiddleware:
    """Refuses what must never reach a route, before a single body byte is read.

    1. NUL bytes in the path or query string (PostgreSQL cannot store them; they
       used to surface as a 500 from the database driver).
    2. Photo uploads to a report without the report's upload token.
    3. Anonymous uploads over the per-address rate limit.
    4. Bodies larger than the path allows — by ``Content-Length`` when stated,
       and by counting the bytes actually received when it is not (chunked)."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope["type"] != "http":
            await self.app(scope, receive, send)
            return
        path: str = scope.get("path") or ""
        method: str = scope.get("method") or "GET"
        raw_path: bytes = scope.get("raw_path") or b""
        query: bytes = scope.get("query_string") or b""
        if "\x00" in path or b"%00" in raw_path or b"\x00" in raw_path or b"%00" in query or b"\x00" in query:
            await _send_json(send, 400, "Invalid parameter")
            return

        headers = Headers(scope=scope)
        limit, too_large = body_limit_for(path)
        declared: int | None = None
        raw_length = headers.get("content-length")
        if raw_length is not None:
            if not raw_length.isascii() or not raw_length.isdigit():
                await _send_json(send, 400, "Invalid Content-Length", close=True)
                return
            declared = int(raw_length)
        # whether the rest of a refused request may simply be read and dropped
        close = declared is None or declared > min(limit * _DRAIN_FACTOR, _DRAIN_MAX)
        if declared is None and "transfer-encoding" not in headers:
            close = False  # no body at all

        if method == "POST":
            photo = _REPORT_PHOTO.match(path)
            if photo is not None:
                from app.services import report_service  # local: services import the settings first

                if not report_service.upload_token_matches(photo.group(1), headers.get("x-upload-token")):
                    # same answer as for a report that does not exist
                    await _send_json(send, 404, "Report not found", close=close)
                    return
                if not await self._within_rate(scope, send, "uploads", settings.RATE_LIMIT_UPLOADS_PER_MINUTE, close):
                    return
            elif _COMMUNITY_REPORT.match(path):
                if not await self._within_rate(scope, send, "community", settings.RATE_LIMIT_REPORTS_PER_MINUTE, close):
                    return

        if declared is not None and declared > limit:
            await _send_json(send, 413, too_large, close=close)
            return

        received = 0
        exceeded = False
        answered = False
        response_started = False

        async def counting_receive() -> Message:
            nonlocal received, exceeded
            message = await receive()
            if message["type"] == "http.request":
                received += len(message.get("body") or b"")
                if received > limit:
                    exceeded = True
                    raise _BodyTooLarge()
            return message

        async def guarded_send(message: Message) -> None:
            nonlocal answered, response_started
            if exceeded and not response_started:
                # whatever the application made of the aborted read (FastAPI
                # turns it into a 400) is replaced by the real reason
                if not answered:
                    answered = True
                    await _send_json(send, 413, too_large, close=True)
                return
            if message["type"] == "http.response.start":
                response_started = True
            await send(message)

        try:
            await self.app(scope, counting_receive, guarded_send)
        except Exception:  # noqa: BLE001 — re-raised unless this guard itself cut the body off
            # the aborted read itself, or whatever the application raised in
            # reaction to it: the answer is the same
            if not exceeded or response_started:
                raise
            if not answered:
                answered = True
                await _send_json(send, 413, too_large, close=True)

    @staticmethod
    async def _within_rate(scope: Scope, send: Send, name: str, limit: int, close: bool) -> bool:
        if ratelimit.check(Request(scope), name, limit):
            ratelimit.mark_checked(scope, name)
            return True
        await _send_json(send, 429, ratelimit.TOO_MANY, close=close, extra=((b"retry-after", b"60"),))
        return False


# ── error bodies ──────────────────────────────────────────────────────────
# Limits and choices only — never the value that was submitted.
_CTX_KEYS = ("min_length", "max_length", "ge", "le", "gt", "lt", "multiple_of", "pattern", "expected")


def validation_error_response(exc: RequestValidationError) -> JSONResponse:
    """422 without the submitted values. FastAPI's default body repeats each
    rejected input (``input``) — for a login that is the password, for a report
    the reporter's name and phone number. ``type`` / ``loc`` / ``msg`` and the
    numeric limits in ``ctx`` stay: the web client builds its messages from them."""
    items: list[dict[str, Any]] = []
    for err in exc.errors():
        item: dict[str, Any] = {
            "type": str(err.get("type", "value_error")),
            "loc": [part if isinstance(part, int) else str(part)[:100] for part in err.get("loc", ())],
            "msg": str(err.get("msg", "Invalid value"))[:300],
        }
        raw_ctx = err.get("ctx")
        if isinstance(raw_ctx, dict):
            ctx = {k: raw_ctx[k] for k in _CTX_KEYS
                   if isinstance(raw_ctx.get(k), (str, int, float)) and not isinstance(raw_ctx.get(k), bool)}
            if ctx:
                item["ctx"] = ctx
        items.append(item)
    return JSONResponse(status_code=422, content={"detail": items})
