"""Shared connector plumbing.

A connector does exactly two things: fetch an official source (thin, optional,
credential-aware) and *normalise* its native records into ``GeoFeature``
dicts. Mapping is pure and deterministic so it is tested offline against
representative payloads; fetching is isolated so an upstream outage degrades
to a clear "unavailable" status instead of a broken map.
"""
from __future__ import annotations

import ipaddress
import logging
import ssl
from collections.abc import Iterable
from typing import Any

import httpx

from app.core.config import settings
from app.utils.logsafe import log_safe


class ConnectorError(Exception):
    """A live call failed (network, HTTP error, unexpected payload).

    ``reason`` is wording chosen in this code base for a status page or the
    notification log. It never carries the text of an exception or of an
    upstream response body — that goes to the server log only."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


class ConnectorDisabled(Exception):
    """The connector needs a credential / URL that is not configured."""

    def __init__(self, reason: str) -> None:
        super().__init__(reason)
        self.reason = reason


logger = logging.getLogger("aidflow.connectors")


# ── TLS ───────────────────────────────────────────────────────────────────
def _tls_context() -> ssl.SSLContext:
    """The one TLS configuration for every outbound call: the interpreter's
    default verification, unchanged — certificate chain against the system
    trust store (CERT_REQUIRED), host name check, TLS 1.2 or newer.

    Nothing is relaxed. Some government certificates lack a Subject Key
    Identifier; Python 3.11 (pinned in the Dockerfile) does not set
    ``VERIFY_X509_STRICT``, so they verify. If the base image ever moves to
    Python 3.13 or newer — where the strict profile is part of the default —
    test every government connector before deploying, and relax per host, not
    globally, if one of them needs it."""
    ctx = ssl.create_default_context()
    ctx.minimum_version = ssl.TLSVersion.TLSv1_2
    return ctx


TLS_CONTEXT = _tls_context()


# ── outbound request policy ───────────────────────────────────────────────
# Connecting to a healthy source takes well under a second; a source that does
# not even accept the connection is not worth waiting a whole read timeout for.
CONNECT_TIMEOUT_SECONDS = 10.0
# The largest body any source sends today is about 2 MiB (measured 2026-11-30:
# 水利署 station list 2.1 MiB decoded, 農村水保署 stream shapefile 2.0 MiB zipped).
DEFAULT_MAX_BYTES = 50 * 1024 * 1024
MAX_REDIRECTS = 3
_REDIRECT_STATUS = frozenset({301, 302, 303, 307, 308})
_LOOPBACK_NAMES = frozenset({"localhost"})
USER_AGENT = "AidFlow/1.0 (+disaster platform; open data client)"

# Tests install an ``httpx.MockTransport`` here; ``None`` is the real network.
_transport: httpx.BaseTransport | None = None


def request_timeout(read_seconds: float | None = None) -> httpx.Timeout:
    read = float(read_seconds or settings.OFFICIAL_DATA_TIMEOUT_SECONDS)
    return httpx.Timeout(read, connect=min(read, CONNECT_TIMEOUT_SECONDS))


def _is_loopback(host: str) -> bool:
    if host in _LOOPBACK_NAMES:
        return True
    try:
        return ipaddress.ip_address(host).is_loopback
    except ValueError:
        return False


def checked_url(url: str | httpx.URL, *, allowed_hosts: Iterable[str] | None = None) -> httpx.URL:
    """The only door a URL goes through before this service connects to it.

    * ``https`` only. Plain ``http`` is accepted for a loopback address while
      ENVIRONMENT is development / test (a local mock), never otherwise — a
      credential or a citizen's report must not leave in clear text because a
      setting was typed with the wrong scheme.
    * a host, and no ``user:password@`` part.
    * when ``allowed_hosts`` is given (a URL that came out of upstream *data*
      rather than out of our configuration), the host must be one of them.
    """
    try:
        parsed = httpx.URL(str(url))
    except (httpx.InvalidURL, TypeError, ValueError) as exc:
        raise ConnectorError("上游網址格式不正確") from exc
    host = (parsed.host or "").lower()
    if not host or parsed.userinfo:
        raise ConnectorError("上游網址格式不正確")
    if parsed.scheme != "https" and not (
        parsed.scheme == "http" and settings.is_development and _is_loopback(host)
    ):
        logger.warning("refused a non-https upstream URL (host %s)", log_safe(host))
        raise ConnectorError("上游網址必須使用 https")
    if allowed_hosts is not None and host not in {h.lower() for h in allowed_hosts}:
        logger.warning("refused an upstream URL whose host is not on the allow-list: %s", log_safe(host))
        raise ConnectorError("上游提供的網址不在允許的主機清單內")
    return parsed


def _extra_redirect_hosts() -> set[str]:
    """Hosts a redirect of an open-data GET may lead to besides the one that was
    asked: CWA's file API answers with a redirect to its own open-data bucket
    (CWA_RADAR_IMAGE_HOSTS), and whatever the operator lists."""
    listed = f"{settings.CWA_RADAR_IMAGE_HOSTS},{settings.OUTBOUND_REDIRECT_HOSTS}"
    return {h.strip().lower() for h in listed.split(",") if h.strip()}


def _read_bounded(resp: httpx.Response, limit: int) -> bytes:
    """Read a streamed body, decoded, and stop as soon as it exceeds ``limit``:
    a misbehaving or compromised source cannot make this process hold an
    arbitrarily large (or endlessly inflating gzip) answer in memory."""
    declared = resp.headers.get("content-length", "")
    if declared.isdigit() and int(declared) > limit:
        raise ConnectorError("上游回應超過大小上限")
    chunks: list[bytes] = []
    total = 0
    for chunk in resp.iter_bytes():
        total += len(chunk)
        if total > limit:
            raise ConnectorError("上游回應超過大小上限")
        chunks.append(chunk)
    return b"".join(chunks)


_FRAMING_HEADERS = frozenset({b"content-encoding", b"content-length", b"transfer-encoding"})


def _buffered(resp: httpx.Response, body: bytes) -> httpx.Response:
    """A plain in-memory response for the caller. The body is already decoded,
    so the framing headers of the wire response must not be carried over."""
    # raw bytes: some sources send a file name in UTF-8 (Content-Disposition),
    # which cannot be re-encoded as ASCII text
    headers = [(k, v) for k, v in resp.headers.raw if k.lower() not in _FRAMING_HEADERS]
    return httpx.Response(resp.status_code, headers=headers, content=body, request=resp.request)


def send(
    method: str,
    url: str,
    *,
    params: dict | None = None,
    headers: dict[str, str] | None = None,
    json: Any = None,
    data: dict | None = None,
    timeout: httpx.Timeout | float | None = None,
    max_bytes: int | None = None,
    follow_redirects: bool = False,
) -> httpx.Response:
    """Every outbound HTTP call of this service goes through here.

    * the URL passes ``checked_url`` (https);
    * TLS uses ``TLS_CONTEXT`` (default verification);
    * the client and the response are closed by context managers;
    * the body is read with a ceiling (``max_bytes``, default 50 MiB);
    * redirects are not followed unless asked (``follow_redirects`` — GET of
      public open data only), then at most ``MAX_REDIRECTS``, each hop https
      and on the *same host* as the request or a host the operator listed in
      OUTBOUND_REDIRECT_HOSTS. Request headers are not repeated on a redirect.

    Raises ``httpx.HTTPError`` for transport failures (callers word those) and
    ``ConnectorError`` for a URL, redirect or size this policy refuses. Any
    status code is returned as it is.
    """
    target = checked_url(url)
    origin_host = target.host.lower()
    limit = max_bytes or DEFAULT_MAX_BYTES
    if not isinstance(timeout, httpx.Timeout):
        timeout = request_timeout(timeout)
    with httpx.Client(
        verify=TLS_CONTEXT, transport=_transport, timeout=timeout, follow_redirects=False,
        headers={"User-Agent": USER_AGENT},
    ) as client:
        for _hop in range(MAX_REDIRECTS + 1):
            with client.stream(method, target, params=params, headers=headers, json=json, data=data) as resp:
                location = resp.headers.get("location")
                if not (follow_redirects and resp.status_code in _REDIRECT_STATUS and location):
                    return _buffered(resp, _read_bounded(resp, limit))
            try:
                nxt = target.join(location)
            except (httpx.InvalidURL, ValueError) as exc:
                raise ConnectorError("上游轉址位置格式不正確") from exc
            target = checked_url(nxt)
            if target.host.lower() != origin_host and target.host.lower() not in _extra_redirect_hosts():
                logger.warning("refused an upstream redirect from %s to another host: %s",
                               log_safe(origin_host), log_safe(target.host))
                raise ConnectorError("上游轉址至其他主機，已拒絕")
            # a redirect is followed as a plain GET of the new location
            method, params, headers, json, data = "GET", None, None, None, None
    raise ConnectorError("上游轉址次數過多")


def failure_reason(exc: httpx.HTTPError, url: str) -> str:
    """What a status page may say about a failed call. The exception class and
    text go to the log only — they describe our HTTP client, not the source."""
    try:
        host = httpx.URL(url).host
    except (httpx.InvalidURL, TypeError, ValueError):
        host = "?"
    logger.warning("upstream request failed: %s (%s)", log_safe(host), exc.__class__.__name__)
    return "連線逾時" if isinstance(exc, httpx.TimeoutException) else "連線失敗"


def http_get(url: str, *, params: dict | None = None, timeout: float | None = None,
             max_bytes: int | None = None) -> httpx.Response:
    """GET an open-data source: https, same-host redirects, bounded body."""
    try:
        resp = send("GET", url, params=params, timeout=timeout, max_bytes=max_bytes, follow_redirects=True)
    except httpx.HTTPError as exc:
        raise ConnectorError(failure_reason(exc, url)) from exc
    if resp.status_code >= 400:
        raise ConnectorError(f"上游回應 HTTP {resp.status_code}")
    if resp.status_code >= 300:
        raise ConnectorError("上游回應了無法跟隨的轉址")
    return resp


def http_get_json(url: str, *, params: dict | None = None, timeout: float | None = None,
                  max_bytes: int | None = None) -> Any:
    resp = http_get(url, params=params, timeout=timeout, max_bytes=max_bytes)
    try:
        return resp.json()
    except ValueError as exc:
        raise ConnectorError("上游回應不是有效的 JSON") from exc


def read_zip_member(archive: Any, info: Any, limit: int) -> bytes:
    """Read one member of an open ``zipfile.ZipFile`` without trusting the size
    its directory declares: stop at ``limit`` decompressed bytes."""
    with archive.open(info) as member:
        data = member.read(limit + 1)
    if len(data) > limit:
        raise ConnectorError("壓縮檔內容超過大小上限")
    return data


def check_zip(archive: Any, *, max_members: int, max_total_bytes: int) -> list:
    """Refuse an archive that declares more members or more decompressed bytes
    than the source has ever published (a zip bomb), before reading any."""
    infos = archive.infolist()
    if len(infos) > max_members:
        raise ConnectorError("壓縮檔內的檔案數量超過上限")
    if sum(max(0, i.file_size) for i in infos) > max_total_bytes:
        raise ConnectorError("壓縮檔解壓後的大小超過上限")
    return infos


class NotedFeatures(list):
    """Features plus a remark for the reader: the layer is usable, but a part
    of it could not be fetched. It becomes the layer's ``detail``."""

    def __init__(self, features: Iterable[dict], note: str | None = None) -> None:
        super().__init__(features)
        self.note = note


def to_float(value: Any) -> float | None:
    if value is None:
        return None
    try:
        f = float(str(value).strip())
    except (TypeError, ValueError):
        return None
    if f != f:  # NaN
        return None
    return f


def valid_point(lat: float | None, lon: float | None) -> bool:
    return (
        lat is not None and lon is not None
        and 21.5 <= lat <= 26.5 and 118.0 <= lon <= 122.5
    )


def feature(
    *,
    id: str,
    source: str,
    layer: str,
    lat: float,
    lon: float,
    properties: dict,
) -> dict:
    return {
        "id": id,
        "source": source,
        "layer": layer,
        "type": "Point",
        "coordinates": [round(lon, 6), round(lat, 6)],
        "properties": properties,
    }


def polygon_feature(*, id: str, source: str, layer: str, rings: list, properties: dict) -> dict:
    return {
        "id": id,
        "source": source,
        "layer": layer,
        "type": "Polygon",
        "coordinates": rings,
        "properties": properties,
    }


def norm_admin(text: str | None) -> str:
    return (text or "").replace("臺", "台").strip()


def matches_county(text: str | None, county: str | None) -> bool:
    """True when no county filter is given, or ``text`` mentions the county."""
    if not county:
        return True
    return norm_admin(county) in norm_admin(text)
