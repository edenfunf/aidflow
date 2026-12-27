"""E-mail connector — progress notifications to reporters who asked for them.

Two ways out, one at a time:

* RESEND_API_KEY set: one HTTPS POST to Resend's e-mail API per message (for
  hosts that block outbound SMTP);
* otherwise SMTP_HOST: an SMTP server, always over TLS.

Neither set ⇒ ``is_configured()`` is False and callers record the message as
simulated. Mail is never sent over an unencrypted connection."""
from __future__ import annotations

import logging
import smtplib
import ssl
from email.message import EmailMessage
from email.utils import formatdate, make_msgid

import httpx

from app.connectors import base
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.utils.logsafe import log_safe

logger = logging.getLogger("aidflow.mailer")

# Resend answers with a few hundred bytes of JSON
_MAX_RESPONSE_BYTES = 64 * 1024


def is_configured() -> bool:
    return bool(settings.RESEND_API_KEY or settings.SMTP_HOST)


def _tls_context() -> ssl.SSLContext:
    """Default verification (certificate chain + host name), TLS 1.2 or newer."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


_HEADER_BREAKS = ("\r", "\n", "\x00")


def _header_value(value: str, what: str) -> str:
    """A header value is one line. ``EmailMessage`` already refuses CR / LF;
    checking here first makes that an ordinary, logged delivery failure rather
    than an exception from deep inside the mail library — and keeps the rule in
    our own code, where a reviewer can see it."""
    if any(ch in value for ch in _HEADER_BREAKS):
        raise ConnectorError(f"Email 寄送失敗：{what}含不允許的換行或控制字元")
    return value


def send(to: str, subject: str, body: str) -> None:
    """Send one message through Resend when RESEND_API_KEY is set, otherwise
    through the SMTP server. Raises ``ConnectorError`` with a reason that never
    contains an address."""
    sender = _header_value(settings.SMTP_FROM, "寄件人")
    to = _header_value(to, "收件人")
    subject = _header_value(subject, "主旨")
    if settings.RESEND_API_KEY:
        _send_resend(sender, to, subject, body)
    else:
        _send_smtp(sender, to, subject, body)


# ── Resend (HTTPS) ────────────────────────────────────────────────────────
def _send_resend(sender: str, to: str, subject: str, body: str) -> None:
    """POST one message to Resend's e-mail API. The request goes through
    ``base.send``: https only, default certificate verification, no redirects,
    bounded answer. Resend's error ``message`` may quote the address, so only
    the status code and its error ``name`` reach the notification log."""
    try:
        resp = base.send(
            "POST", settings.RESEND_API_URL,
            headers={"Authorization": f"Bearer {settings.RESEND_API_KEY}"},
            json={"from": sender, "to": [to], "subject": subject, "text": body},
            timeout=float(settings.SMTP_TIMEOUT_SECONDS), max_bytes=_MAX_RESPONSE_BYTES,
        )
    except httpx.HTTPError as exc:
        logger.warning("Resend request failed: %s", exc.__class__.__name__)
        what = "連線逾時" if isinstance(exc, httpx.TimeoutException) else "無法連線"
        raise ConnectorError(f"Email 寄送失敗：寄信服務{what}（{type(exc).__name__}）") from exc
    if resp.status_code >= 300:
        raise ConnectorError(f"Email 寄送失敗：寄信服務回應 {resp.status_code}{_resend_error_name(resp)}")


def _resend_error_name(resp: httpx.Response) -> str:
    """→ "（validation_error）" from Resend's error JSON, or "" otherwise."""
    try:
        data = resp.json()
    except ValueError:
        return ""
    name = data.get("name") if isinstance(data, dict) else None
    if not isinstance(name, str) or not name.strip() or "@" in name:
        return ""
    return f"（{log_safe(name.strip(), 60)}）"


# ── SMTP ──────────────────────────────────────────────────────────────────
def _send_smtp(sender: str, to: str, subject: str, body: str) -> None:
    """The connection is always encrypted: implicit TLS on port 465, STARTTLS
    on any other port. There is no setting that turns this off — a server that
    offers neither is refused (``SMTPNotSupportedError``) and the notification
    is logged as failed. For local development without a TLS-capable server
    leave SMTP_HOST unset: messages are then recorded as simulated and nothing
    is sent."""
    msg = EmailMessage()
    msg["From"] = sender
    msg["To"] = to
    msg["Subject"] = subject
    msg["Date"] = formatdate(localtime=True)
    msg["Message-ID"] = make_msgid(domain="aidflow")
    msg.set_content(body)
    try:
        if settings.SMTP_PORT == 465:
            with smtplib.SMTP_SSL(settings.SMTP_HOST, settings.SMTP_PORT, timeout=settings.SMTP_TIMEOUT_SECONDS,
                                  context=_tls_context()) as s:
                _login_and_send(s, msg)
        else:
            with smtplib.SMTP(settings.SMTP_HOST, settings.SMTP_PORT, timeout=settings.SMTP_TIMEOUT_SECONDS) as s:
                # before EHLO-after-TLS, login or any message data
                s.starttls(context=_tls_context())
                _login_and_send(s, msg)
    except smtplib.SMTPRecipientsRefused as exc:
        # str(exc) is a dict keyed by the recipient's address — the reason is
        # stored in the notification log, which every console role can read
        codes = sorted({str(code) for code, _ in exc.recipients.values()})
        raise ConnectorError(f"Email 寄送失敗：收件位址遭郵件伺服器拒絕（{'、'.join(codes) or '無代碼'}）") from exc
    except smtplib.SMTPResponseException as exc:
        # the server's text can quote the address; the code says enough
        raise ConnectorError(f"Email 寄送失敗：郵件伺服器回應 {exc.smtp_code}（{type(exc).__name__}）") from exc
    except smtplib.SMTPException as exc:
        raise ConnectorError(f"Email 寄送失敗：{type(exc).__name__}") from exc
    except OSError as exc:
        # connection level (DNS, refused, timeout, TLS): no recipient in it
        raise ConnectorError(f"Email 寄送失敗：無法連線郵件伺服器（{type(exc).__name__}）") from exc


def _login_and_send(s: smtplib.SMTP, msg: EmailMessage) -> None:
    if settings.SMTP_USERNAME:
        s.login(settings.SMTP_USERNAME, settings.SMTP_PASSWORD)
    s.send_message(msg)
