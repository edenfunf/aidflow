"""Regression tests for the HTTP edge of the API: what an
anonymous client can reach, and what every response must carry.
"""
from __future__ import annotations

import asyncio
import io
import json
import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor

import pytest
from PIL import Image
from sqlalchemy import select

from app.connectors import line
from app.connectors.base import ConnectorError
from app.core import http_edge
from app.core.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import NotificationLog, ReportPhoto
from app.services import case_service, notification_service, official_data_service, report_service
from app.utils import publiccache, ratelimit
from tests import throwaway

ORIGIN = settings.cors_origins_list[0]  # whichever front-end origin this run allows
SECURITY_HEADERS = {
    "x-content-type-options": "nosniff",
    "x-frame-options": "DENY",
    "referrer-policy": "strict-origin-when-cross-origin",
    "cross-origin-opener-policy": "same-origin",
}


def _png(size=(8, 8)) -> bytes:
    out = io.BytesIO()
    Image.new("RGB", size, (200, 30, 30)).save(out, "PNG")
    return out.getvalue()


def _report(client, slug, **over) -> dict:
    body = {"category": "flooding", "description": "積水", "lat": 23.9712, "lon": 120.9612,
            "client_key": uuid.uuid4().hex, **over}
    resp = client.post(f"/v1/public/platforms/{slug}/reports", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _case(client, slug, lat, lon, **over) -> tuple[str, dict]:
    first = _report(client, slug, lat=lat, lon=lon, **over)
    second = _report(client, slug, lat=lat, lon=lon)
    assert second["case_created"], second
    return second["case_id"], first


def _upload(client, report: dict, image: bytes | None = None, **kw):
    return client.post(f"/v1/public/reports/{report['report_id']}/photos",
                       files={"file": ("a.png", io.BytesIO(image or _png()), "image/png")},
                       headers={"X-Upload-Token": report["upload_token"]}, **kw)


def _assert_hardened(resp, *, cache="no-store") -> None:
    for name, value in SECURITY_HEADERS.items():
        assert resp.headers.get(name) == value, (name, resp.status_code, dict(resp.headers))
    assert "default-src 'none'" in resp.headers["content-security-policy"]
    assert "frame-ancestors 'none'" in resp.headers["content-security-policy"]
    assert resp.headers.get("permissions-policy")
    assert resp.headers.get("cross-origin-resource-policy") in ("same-origin", "cross-origin")
    assert resp.headers.get("cache-control") == cache
    assert "server" not in resp.headers


@pytest.fixture()
def boom_route():
    """A route that fails in a way no handler knows about."""
    from main import app

    def boom():
        raise RuntimeError("secret internal detail /app/services/x.py line 42")

    app.add_api_route("/v1/zz-test-boom", boom, methods=["GET", "POST"])
    yield "/v1/zz-test-boom"
    app.router.routes[:] = [r for r in app.router.routes if getattr(r, "path", None) != "/v1/zz-test-boom"]


@pytest.fixture()
def limits_on(monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    ratelimit._limiters.clear()
    yield
    ratelimit._limiters.clear()


# ── every response carries the security headers ─────────────────────────
def test_security_headers_on_every_kind_of_response(client, platform, boom_route):
    slug = platform["slug"]
    responses = {
        "200 root": client.get("/"),
        "200 health": client.get("/v1/health"),
        "200 public": client.get(f"/v1/public/platforms/{slug}"),
        "404 unknown path": client.get("/zz-not-here"),
        "404 unknown platform": client.get("/v1/public/platforms/zz-no-such"),
        "404 media": client.get(f"/v1/public/media/{uuid.uuid4()}"),
        "405": client.delete("/v1/health"),
        "422 path": client.get("/v1/public/media/not-a-uuid"),
        "422 body": client.post("/v1/auth/login", json={}),
        "400 nul": client.get(f"/v1/public/platforms/{slug}/cases?town=%00"),
        "413": client.post("/v1/auth/login", content=b"x" * (settings.MAX_PUBLIC_BODY_BYTES + 1)),
        "500": client.get(boom_route),
        "preflight ok": client.options("/v1/auth/login", headers={
            "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
            "Access-Control-Request-Headers": "authorization,content-type"}),
        "preflight refused": client.options("/v1/auth/login", headers={
            "Origin": "https://evil.example", "Access-Control-Request-Method": "POST"}),
    }
    expected = {"200 root": 200, "200 health": 200, "200 public": 200, "404 unknown path": 404,
                "404 unknown platform": 404, "404 media": 404, "405": 405, "422 path": 422, "422 body": 422,
                "400 nul": 400, "413": 413, "500": 500, "preflight ok": 200, "preflight refused": 400}
    for label, resp in responses.items():
        assert resp.status_code == expected[label], (label, resp.status_code, resp.text)
        _assert_hardened(resp)


def test_hsts_follows_the_deployment(client, monkeypatch):
    # development over plain http: no HSTS; behind the TLS proxy: yes
    assert "strict-transport-security" not in client.get("/v1/health").headers
    proxied = client.get("/v1/health", headers={"X-Forwarded-Proto": "https"})
    assert proxied.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains"
    # outside development it is on every response, whatever the request looks like
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    for resp in (client.get("/v1/health"), client.get("/zz-not-here"), client.delete("/v1/health"),
                 client.options("/v1/health", headers={"Origin": "https://evil.example",
                                                       "Access-Control-Request-Method": "GET"})):
        assert resp.headers["strict-transport-security"] == "max-age=31536000; includeSubDomains", resp.status_code


def test_unhandled_exception_is_a_generic_500_with_headers_and_cors(client, boom_route):
    resp = client.get(boom_route, headers={"Origin": ORIGIN})
    assert resp.status_code == 500
    assert resp.json() == {"detail": "Internal server error."}
    assert "secret" not in resp.text and "RuntimeError" not in resp.text and "Traceback" not in resp.text
    _assert_hardened(resp)
    # the web app can read the status: the CORS layer sits outside the catch-all
    assert resp.headers["access-control-allow-origin"] == ORIGIN


def test_database_errors_do_not_say_which_layer_failed(client, monkeypatch):
    from sqlalchemy.exc import OperationalError

    from app.services import platform_service

    def down(*a, **k):
        raise OperationalError("SELECT 1", {}, Exception("connection refused to db:5432"))

    monkeypatch.setattr(platform_service, "get_by_slug", down)
    resp = client.get("/v1/public/platforms/anything")
    assert resp.status_code == 500 and resp.json() == {"detail": "Internal server error."}
    assert "5432" not in resp.text and "database" not in resp.text.lower()
    _assert_hardened(resp)


def test_trailing_slash_is_404_not_a_redirect(client, platform):
    for method, path in (("GET", "/v1/health/"), ("GET", "/v1/public/platforms/"), ("GET", "/v1/platforms/"),
                         ("POST", "/v1/auth/login/"), ("POST", f"/v1/public/platforms/{platform['slug']}/reports/")):
        resp = client.request(method, path, json={} if method == "POST" else None, follow_redirects=False)
        assert resp.status_code == 404, (path, resp.status_code)
        assert "location" not in resp.headers
        _assert_hardened(resp)


def test_cache_control_defaults_to_no_store_and_public_images_opt_in(client, platform):
    for path in ("/", "/zz-not-here", "/v1/public/media/not-a-uuid", f"/v1/public/media/{uuid.uuid4()}",
                 "/v1/public/radar/000000000000.png", f"/v1/public/platforms/{platform['slug']}/situation"):
        assert client.get(path).headers["cache-control"] == "no-store", path
    report = _report(client, platform["slug"])
    photo = _upload(client, report).json()
    served = client.get(photo["url"])
    assert served.status_code == 200 and served.headers["cache-control"] == "public, max-age=300"
    # a public image may be shown by a page on another origin; JSON may not be embedded
    assert served.headers["cross-origin-resource-policy"] == "cross-origin"
    assert client.get("/v1/health").headers["cross-origin-resource-policy"] == "same-origin"
    _assert_hardened(served, cache="public, max-age=300")


# ── CORS ────────────────────────────────────────────────────────────────
def test_cors_has_no_credentials_no_wildcard_and_explicit_lists(client):
    ok = client.get("/v1/health", headers={"Origin": ORIGIN})
    assert ok.headers["access-control-allow-origin"] == ORIGIN
    assert "access-control-allow-credentials" not in ok.headers
    for origin in ("https://evil.example", "null", ORIGIN + ".evil.example"):
        resp = client.get("/v1/health", headers={"Origin": origin})
        assert "access-control-allow-origin" not in resp.headers and "access-control-allow-credentials" not in resp.headers

    preflight = client.options("/v1/public/reports/x/photos", headers={
        "Origin": ORIGIN, "Access-Control-Request-Method": "POST",
        "Access-Control-Request-Headers": "authorization, content-type, x-upload-token, x-client-key"})
    assert preflight.status_code == 200
    assert preflight.headers["access-control-allow-origin"] == ORIGIN
    assert "access-control-allow-credentials" not in preflight.headers
    methods = {m.strip() for m in preflight.headers["access-control-allow-methods"].split(",")}
    assert methods == {"GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"}
    allowed = {h.strip().lower() for h in preflight.headers["access-control-allow-headers"].split(",")}
    assert {"authorization", "content-type", "x-upload-token", "x-client-key"} <= allowed and "*" not in allowed

    # a header that is not on the list is refused, not reflected
    odd = client.options("/v1/auth/login", headers={"Origin": ORIGIN, "Access-Control-Request-Method": "POST",
                                                    "Access-Control-Request-Headers": "x-evil"})
    assert odd.status_code == 400 and "x-evil" not in odd.headers.get("access-control-allow-headers", "").lower()
    evil = client.options("/v1/auth/login", headers={"Origin": "https://evil.example",
                                                     "Access-Control-Request-Method": "POST"})
    assert evil.status_code == 400 and "access-control-allow-origin" not in evil.headers
    assert "access-control-allow-credentials" not in evil.headers


def test_wildcard_cors_origin_is_never_honoured():
    base = {"DATABASE_URL": throwaway.database_url("localhost", "x"), "AUTH_REQUIRED": True}
    for value in ("*", "https://aidflow.tw,*", "https://*.aidflow.tw"):
        prod = Settings(**base, ENVIRONMENT="production", CORS_ORIGINS=value, AUTH_SECRET=throwaway.hex_text(40),
                        DATA_ENCRYPTION_KEY=throwaway.hex_text(40), REPORTER_HASH_SALT=throwaway.hex_text(14))
        assert "*" not in "".join(prod.cors_origins_list)
        assert any("CORS_ORIGINS" in p for p in prod.startup_problems()), value
    dev = Settings(**base, ENVIRONMENT="development", CORS_ORIGINS="*")
    assert dev.cors_origins_list and all("*" not in o and o.startswith("http://") for o in dev.cors_origins_list)
    # explicit https origins boot without complaint and are passed through
    prod = Settings(**base, ENVIRONMENT="production", CORS_ORIGINS="https://aidflow.tw, https://www.aidflow.tw/",
                    AUTH_SECRET=throwaway.hex_text(40), DATA_ENCRYPTION_KEY=throwaway.hex_text(40), REPORTER_HASH_SALT=throwaway.hex_text(14))
    assert not any("CORS" in p for p in prod.startup_problems())
    assert prod.cors_origins_list == ["https://aidflow.tw", "https://www.aidflow.tw"]


def test_no_wildcard_cors_literal_in_the_application_source():
    import pathlib

    import main

    source = pathlib.Path(main.__file__).read_text(encoding="utf-8")
    assert 'allow_origins=["*"]' not in source and "allow_credentials=True" not in source
    assert 'allow_methods=["*"]' not in source and 'allow_headers=["*"]' not in source


# ── validation errors do not echo what was sent ─────────────────────────
def test_422_keeps_type_loc_msg_and_limits_but_never_the_input(client, platform):
    secret = throwaway.strong()
    too_long = client.post("/v1/auth/login", json={"username": "someone", "password": secret * 15})
    assert too_long.status_code == 422 and secret not in too_long.text
    item = too_long.json()["detail"][0]
    assert item == {"type": "string_too_long", "loc": ["body", "password"],
                    "msg": "String should have at most 200 characters", "ctx": {"max_length": 200}}

    missing = client.post("/v1/auth/login", json={"password": secret})
    assert missing.status_code == 422 and secret not in missing.text
    assert missing.json()["detail"] == [{"type": "missing", "loc": ["body", "username"], "msg": "Field required"}]

    slug = platform["slug"]
    pii = client.post(f"/v1/public/platforms/{slug}/reports", json={
        "category": "flooding", "reporter_name": "王小明", "reporter_contact": "0912345678",
        "reporter_email": "citizen@example.org", "lat": 999, "lon": 1})
    assert pii.status_code == 422
    for value in ("王小明", "0912345678", "citizen@example.org", "999"):
        assert value not in pii.text
    assert pii.json()["detail"][0]["ctx"] == {"le": 90.0} and pii.json()["detail"][0]["type"] == "less_than_equal"

    for resp in (too_long, missing, pii, client.get("/v1/public/media/not-a-uuid"),
                 client.get(f"/v1/public/platforms/{slug}/cases", params={"limit": "abc"}),
                 client.post(f"/v1/public/platforms/{slug}/reports", json={"category": "flooding", "severity": "zzz"})):
        assert resp.status_code == 422
        for err in resp.json()["detail"]:
            assert set(err) <= {"type", "loc", "msg", "ctx"} and {"type", "loc", "msg"} <= set(err)
            assert "input" not in err and "url" not in err

    category = client.post(f"/v1/public/platforms/{slug}/reports", json={"category": "zz-<script>alert(1)"})
    assert category.status_code == 422 and "zz-" not in category.text and "allowed" in category.json()["detail"]


def test_validation_context_is_filtered_to_limits():
    from fastapi.exceptions import RequestValidationError

    exc = RequestValidationError([{
        "type": "string_too_short", "loc": ("body", "password"), "msg": "too short", "input": "hunter2",
        "ctx": {"min_length": 10, "error": ValueError("hunter2"), "given": "hunter2", "pattern": "^a+$", "flag": True},
        "url": "https://errors.pydantic.dev/x",
    }])
    body = json.loads(http_edge.validation_error_response(exc).body)
    assert body == {"detail": [{"type": "string_too_short", "loc": ["body", "password"], "msg": "too short",
                                "ctx": {"min_length": 10, "pattern": "^a+$"}}]}


# ── input PostgreSQL cannot store ───────────────────────────────────────
def test_nul_bytes_are_4xx_everywhere_never_500(client, platform):
    slug, pid = platform["slug"], platform["id"]
    for path in (f"/v1/public/platforms/{slug}/cases?town=%00", f"/v1/public/platforms/{slug}/cases?category=a%00b",
                 f"/v1/public/platforms/{slug}/cases?status=%00", f"/v1/public/platforms/{slug}/cases?severity=%00",
                 f"/v1/public/platforms/{slug}/reports?category=%00", f"/v1/public/platforms/{slug}/reports?town=%00",
                 "/v1/public/platforms/%00", "/v1/public/platforms/a%00b/map", f"/v1/public/platforms/{slug}/layers/%00",
                 f"/v1/platforms/{pid}/cases?town=%00", f"/v1/platforms/{pid}/reports?category=%00"):
        resp = client.get(path)
        assert resp.status_code == 400 and resp.json() == {"detail": "Invalid parameter"}, (path, resp.text)
    assert client.post("/v1/public/unsubscribe?token=" + "%00" * 12).status_code == 400
    # a normal non-ASCII filter still works
    assert client.get(f"/v1/public/platforms/{slug}/cases", params={"town": "仁愛鄉"}).status_code == 200

    for field in ("description", "address", "town", "category", "reporter_name", "reporter_contact", "client_key",
                  "reporter_role", "reporter_email"):
        resp = client.post(f"/v1/public/platforms/{slug}/reports", json={"category": "flooding", field: "a\x00b"})
        assert resp.status_code == 422, (field, resp.status_code, resp.text)
    assert client.post("/v1/auth/login", json={"username": "a\x00b", "password": throwaway.wrong()}).status_code == 422
    assert client.post("/v1/platforms", json={"name": "bad\x00", "hazards": ["flood"]}).status_code == 422
    # other shapes a fuzzer sends
    raw = {"content-type": "application/json"}
    assert client.post(f"/v1/public/platforms/{slug}/reports", headers=raw,
                       content=b'{"category":"flooding","description":"\\ud800"}').status_code == 422
    assert client.post(f"/v1/public/platforms/{slug}/reports", headers=raw,
                       content=b'{"category":"flooding","lat":NaN,"lon":NaN}').status_code == 422
    assert client.get(f"/v1/public/platforms/{slug}/cases", params={"offset": "9" * 30}).status_code == 422
    assert client.get(f"/v1/public/platforms/{slug}/cases", params={"town": "x" * 500}).status_code == 422


def test_value_the_database_refuses_is_400_not_500(client, platform):
    # no route-level bound on this console parameter: the database rejects it
    # (bigint overflow) and that must not surface as a server error
    resp = client.get(f"/v1/platforms/{platform['id']}/audit", params={"offset": "9" * 20})
    assert resp.status_code == 400 and resp.json() == {"detail": "Invalid parameter"}
    _assert_hardened(resp)


def test_text_fields_have_upper_bounds(client, platform):
    slug = platform["slug"]
    report = _report(client, slug)
    assert _upload(client, report, data={"caption": "字" * 200}).status_code == 201
    assert _upload(client, report, data={"caption": "字" * 201}).status_code == 422
    assert _upload(client, report, data={"caption": "a\x00b"}).status_code == 422
    assert client.post(f"/v1/public/platforms/{slug}/reports", json={"category": "c" * 41}).status_code == 422
    assert client.post(f"/v1/public/platforms/{slug}/reports",
                       json={"category": "flooding", "reporter_role": "r" * 41}).status_code == 422
    case_id, _ = _case(client, slug, 24.0511, 121.1511)
    photo = {"file": ("b.png", io.BytesIO(_png()), "image/png")}
    assert client.post(f"/v1/cases/{case_id}/photos", files=photo, data={"caption": "x" * 201}).status_code == 422
    photo = {"file": ("b.png", io.BytesIO(_png()), "image/png")}
    assert client.post(f"/v1/cases/{case_id}/photos", files=photo, data={"kind": "selfie"}).status_code == 422
    assert client.post(f"/v1/reports/{report['report_id']}/reject", params={"note": "n" * 501}).status_code == 422


def test_unsubscribe_token_travels_in_the_body_and_the_query_form_still_works(client, platform):
    from app.db.models import Report

    slug = platform["slug"]

    def subscribed() -> tuple[str, str]:
        rid = _report(client, slug, reporter_email=f"{uuid.uuid4().hex[:8]}@example.org", notify_opt_in=True)["report_id"]
        with SessionLocal() as db:
            return rid, db.get(Report, uuid.UUID(rid)).notify_token

    def opted_in(rid: str) -> bool:
        with SessionLocal() as db:
            return db.get(Report, uuid.UUID(rid)).notify_opt_in

    rid, token = subscribed()
    body_form = client.post("/v1/public/unsubscribe", json={"token": token})  # nothing secret in the URL
    assert body_form.status_code == 200 and body_form.json()["ok"] is True and not opted_in(rid)
    rid, token = subscribed()
    query_form = client.post("/v1/public/unsubscribe", params={"token": token})  # pages already open in a browser
    assert query_form.status_code == 200 and not opted_in(rid)
    rid, token = subscribed()
    both = client.post("/v1/public/unsubscribe", params={"token": throwaway.hex_text(20)}, json={"token": token})
    assert both.status_code == 200 and not opted_in(rid)  # the body wins

    neither = client.post("/v1/public/unsubscribe")
    assert neither.status_code == 422
    assert neither.json()["detail"] == [{"type": "missing", "loc": ["query", "token"], "msg": "Field required"}]
    assert client.post("/v1/public/unsubscribe", json={"token": throwaway.hex_text(20)}).status_code == 404
    stub = "s" * 5  # shorter than any real link value
    assert client.post("/v1/public/unsubscribe", json={"token": stub}).status_code == 422
    assert client.post("/v1/public/unsubscribe", json={"token": "a\x00" + "b" * 20}).status_code == 422
    assert client.post("/v1/public/unsubscribe", params={"token": stub}).status_code == 422


# ── request bodies are capped before they are read ──────────────────────
def test_body_limits_by_path(monkeypatch):
    monkeypatch.setattr(settings, "MAX_BODY_BYTES", Settings.model_fields["MAX_BODY_BYTES"].default)
    monkeypatch.setattr(settings, "MAX_PUBLIC_BODY_BYTES", Settings.model_fields["MAX_PUBLIC_BODY_BYTES"].default)
    media = settings.MEDIA_MAX_BYTES
    rid = uuid.uuid4()
    assert http_edge.body_limit_for(f"/v1/public/reports/{rid}/photos")[0] == media + 64 * 1024
    assert http_edge.body_limit_for(f"/v1/cases/{rid}/photos")[0] == media + 64 * 1024
    assert http_edge.body_limit_for(f"/v1/public/platforms/s/cases/{rid}/community-report")[0] == 3 * media + 64 * 1024
    assert http_edge.body_limit_for("/v1/line/webhook")[0] == settings.MAX_BODY_BYTES == 1024 * 1024
    assert http_edge.body_limit_for("/v1/auth/login")[0] == settings.MAX_PUBLIC_BODY_BYTES == 64 * 1024
    assert http_edge.body_limit_for("/v1/public/platforms/s/reports")[0] == 64 * 1024
    assert http_edge.body_limit_for("/v1/platforms")[0] == 1024 * 1024
    assert "MB" in http_edge.body_limit_for(f"/v1/public/reports/{rid}/photos")[1]  # the wording the form shows


def _run_guard(path: str, headers: dict, chunks: list[bytes], method: str = "POST"):
    """Drive RequestGuardMiddleware directly: → (status, body, bytes the app read, receive calls)."""
    seen = {"read": 0, "receives": 0, "reached": False}
    sent: list[dict] = []

    async def app(scope, receive, send):
        seen["reached"] = True
        from fastapi import HTTPException

        try:
            while True:
                message = await receive()
                seen["read"] += len(message.get("body", b""))
                if not message.get("more_body"):
                    break
        except Exception as exc:  # what FastAPI does with a failed body read
            if exc.__class__.__name__ != "_BodyTooLarge":
                raise
            raise HTTPException(status_code=400, detail="There was an error parsing the body") from exc
        await send({"type": "http.response.start", "status": 200, "headers": []})
        await send({"type": "http.response.body", "body": b"ok"})

    queue = list(chunks)

    async def receive():
        seen["receives"] += 1
        body = queue.pop(0) if queue else b""
        return {"type": "http.request", "body": body, "more_body": bool(queue)}

    async def send(message):
        sent.append(message)

    scope = {"type": "http", "method": method, "path": path, "raw_path": path.encode(), "query_string": b"",
             "headers": [(k.lower().encode(), v.encode()) for k, v in headers.items()], "client": ("203.0.113.9", 1)}

    async def run():
        try:
            await http_edge.RequestGuardMiddleware(app)(scope, receive, send)
        except Exception as exc:  # HTTPException from the stand-in app when the guard did not answer
            sent.append({"type": "raised", "exc": exc})

    asyncio.run(run())
    start = next((m for m in sent if m["type"] == "http.response.start"), None)
    body = b"".join(m.get("body", b"") for m in sent if m["type"] == "http.response.body")
    return (start["status"] if start else None), body, seen, (dict(start["headers"]) if start else {})


def test_declared_oversize_is_413_before_a_single_byte_is_read():
    status, body, seen, headers = _run_guard("/v1/auth/login", {"Content-Length": str(5 * 1024 ** 3)}, [b"x" * 1000])
    assert status == 413 and seen == {"read": 0, "receives": 0, "reached": False}
    assert headers[b"connection"] == b"close"  # far too large to drain
    # slightly too large: answered at once as well, but the connection is kept so a browser can show the message
    status, _, seen, headers = _run_guard("/v1/auth/login", {"Content-Length": str(70 * 1024)}, [b"x"])
    assert status == 413 and seen["receives"] == 0 and b"connection" not in headers
    status, _, seen, _ = _run_guard("/v1/auth/login", {"Content-Length": "100"}, [b"x" * 100])
    assert status == 200 and seen["read"] == 100
    assert _run_guard("/v1/auth/login", {"Content-Length": "12abc"}, [])[0] == 400


def test_chunked_body_is_cut_off_at_the_limit_and_answered_413():
    limit = settings.MAX_PUBLIC_BODY_BYTES
    chunks = [b"x" * 16384] * 1000  # 16 MiB, no Content-Length
    status, body, seen, headers = _run_guard("/v1/auth/login", {"Transfer-Encoding": "chunked"}, chunks)
    # the application's own answer to the aborted read (400) is replaced by the real reason
    assert status == 413 and json.loads(body) == {"detail": "Request body too large."}
    assert seen["read"] <= limit and seen["receives"] <= limit // 16384 + 2  # stopped reading, did not drain 16 MiB
    assert headers[b"connection"] == b"close"

    photo = f"/v1/public/reports/{uuid.uuid4()}/photos"
    rid = photo.split("/")[4]
    token = {"X-Upload-Token": report_service.upload_token(uuid.UUID(rid)), "Transfer-Encoding": "chunked"}
    status, body, seen, _ = _run_guard(photo, token, [b"x" * 1024 * 1024] * 64)
    assert status == 413 and "MB" in json.loads(body)["detail"]
    assert seen["read"] <= settings.MEDIA_MAX_BYTES + 64 * 1024


def test_body_caps_over_http(client, platform):
    slug = platform["slug"]
    big = client.post("/v1/auth/login", content=b'{"username":"' + b"a" * (70 * 1024) + b'"}',
                      headers={"content-type": "application/json"})
    assert big.status_code == 413 and big.json() == {"detail": "Request body too large."}

    def stream():
        for _ in range(64):
            yield b"y" * 65536  # 4 MiB, sent chunked

    chunked = client.post(f"/v1/public/platforms/{slug}/reports", content=stream(),
                          headers={"content-type": "application/json"})
    assert chunked.status_code == 413
    webhook = client.post("/v1/line/webhook", content=b" " * (settings.MAX_BODY_BYTES + 1),
                          headers={"X-Line-Signature": "x" * 44})
    assert webhook.status_code == 413
    console = client.post("/v1/platforms", content=b"x" * (settings.MAX_BODY_BYTES + 1))
    assert console.status_code == 413
    # a normal report is nowhere near the limit
    assert _report(client, slug, description="字" * 2000)["status"]


def test_three_full_size_photos_fit_the_community_report_limit(client, platform, monkeypatch, helper_submission):
    slug = platform["slug"]
    case_id, _ = _case(client, slug, 24.0611, 121.1611)
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 200
    url = f"/v1/public/platforms/{slug}/cases/{case_id}/community-report"
    monkeypatch.setattr(settings, "MEDIA_MAX_BYTES", 300_000)
    noise = Image.effect_noise((310, 310), 80).convert("RGB")
    out = io.BytesIO()
    noise.save(out, "PNG")
    photo = out.getvalue()
    assert 200_000 < len(photo) <= 300_000
    four = [("files", (f"{i}.png", io.BytesIO(photo), "image/png")) for i in range(4)]
    assert client.post(url, files=four).status_code == 413  # more bytes than three photos can be
    small_four = helper_submission([("files", (f"{i}.png", _png(), "image/png")) for i in range(3)])
    refused = client.post(url, **small_four)
    assert refused.status_code == 422 and "2" in refused.json()["detail"]
    extra = io.BytesIO()
    noise.transpose(Image.Transpose.FLIP_TOP_BOTTOM).save(extra, "PNG")
    three = helper_submission([("files", (f"{i}.png", photo, "image/png")) for i in range(2)], before=extra.getvalue())
    ok = client.post(url, **three)
    assert ok.status_code == 201 and ok.json()["photos"] == 3


# ── photos can only be attached by whoever submitted the report ─────────
def test_upload_token_unit():
    a, b = uuid.uuid4(), uuid.uuid4()
    token = report_service.upload_token(a)
    assert token == report_service.upload_token(a) != report_service.upload_token(b)
    assert len(token) == 43 and "=" not in token
    assert report_service.upload_token_matches(a, token) and report_service.upload_token_matches(str(a), token)
    for bad in (None, "", token[:-1], token + "x", report_service.upload_token(b), "é" * 43, "x" * 500, "\x00"):
        assert not report_service.upload_token_matches(a, bad)
    assert not report_service.upload_token_matches("not-a-uuid", token)
    # not derivable from the id alone and not the signing secret itself
    assert str(a) not in token and a.hex not in token


def test_photos_need_the_reports_upload_token(client, platform):
    slug = platform["slug"]
    mine, other = _report(client, slug), _report(client, slug, lat=24.2, lon=121.2)
    assert mine["upload_token"] and mine["upload_token"] != other["upload_token"]
    url = f"/v1/public/reports/{mine['report_id']}/photos"

    def attempt(headers):
        return client.post(url, files={"file": ("a.png", io.BytesIO(_png()), "image/png")}, headers=headers)

    # the report id is public (it is in the report list) and is not enough
    listed = client.get(f"/v1/public/platforms/{slug}/reports").json()["items"]
    assert any(item["report_id"] == mine["report_id"] for item in listed)
    assert "upload_token" not in json.dumps(listed)
    for headers in ({}, {"X-Upload-Token": ""}, {"X-Upload-Token": throwaway.hex_text(43)}, {"X-Upload-Token": other["upload_token"]},
                    {"X-Upload-Token": mine["upload_token"][:-1]}):
        resp = attempt(headers)
        assert resp.status_code == 404 and resp.json() == {"detail": "Report not found"}, headers
    # an unknown report answers exactly the same: the route does not confirm that a report exists
    unknown = client.post(f"/v1/public/reports/{uuid.uuid4()}/photos",
                          files={"file": ("a.png", io.BytesIO(_png()), "image/png")})
    assert unknown.status_code == 404 and unknown.json() == {"detail": "Report not found"}
    with SessionLocal() as db:
        assert db.scalars(select(ReportPhoto).where(ReportPhoto.report_id == uuid.UUID(mine["report_id"]))).all() == []

    ok = attempt({"X-Upload-Token": mine["upload_token"]})
    assert ok.status_code == 201 and ok.json()["report_id"] == mine["report_id"]


def test_tokenless_upload_is_refused_before_the_body_is_read():
    path = f"/v1/public/reports/{uuid.uuid4()}/photos"
    status, body, seen, _ = _run_guard(path, {"Content-Length": "1000", "X-Upload-Token": throwaway.wrong()}, [b"x" * 1000])
    assert status == 404 and json.loads(body) == {"detail": "Report not found"}
    assert seen == {"read": 0, "receives": 0, "reached": False}


def test_no_photos_on_a_report_of_an_unpublished_platform(client, platform):
    report = _report(client, platform["slug"])
    assert client.post(f"/v1/platforms/{platform['id']}/status", json={"status": "draft"}).status_code == 200
    assert _upload(client, report).status_code == 404


def test_parallel_uploads_cannot_exceed_the_photo_limit(client, platform):
    report = _report(client, platform["slug"])
    with ThreadPoolExecutor(max_workers=8) as pool:
        codes = sorted(r.status_code for r in pool.map(lambda _: _upload(client, report), range(8)))
    assert codes == [201] * 5 + [400] * 3, codes
    with SessionLocal() as db:
        rows = db.scalars(select(ReportPhoto).where(ReportPhoto.report_id == uuid.UUID(report["report_id"]))).all()
        assert len(rows) == 5
    assert client.get(f"/v1/reports/{report['report_id']}").json()["report"]["photo_count"] == 5


def test_parallel_community_reports_only_one_wins(client, platform, helper_submission):
    slug = platform["slug"]
    case_id, _ = _case(client, slug, 24.0711, 121.1711)
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 200
    url = f"/v1/public/platforms/{slug}/cases/{case_id}/community-report"

    def submit(_):
        return client.post(url, **helper_submission([("files", ("done.png", _png(), "image/png"))])).status_code

    with ThreadPoolExecutor(max_workers=6) as pool:
        codes = sorted(pool.map(submit, range(6)))
    assert codes == [201] + [409] * 5, codes
    detail = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert detail["case"]["status"] == "community_submitted" and not detail["photos"]
    assert len(client.get(f"/v1/cases/{case_id}").json()["photos"]) == 2


# ── photos of rejected / dismissed / unpublished content come down ──────
def test_photo_visibility_follows_report_case_and_platform(client, platform):
    slug, pid = platform["slug"], platform["id"]
    case_id, first = _case(client, slug, 24.0811, 121.1811)
    photo = _upload(client, first).json()
    url, staff_url = photo["url"], f"/v1/photos/{photo['id']}/file"
    assert client.get(url).status_code == 200

    def staff_view() -> dict:
        items = client.get(f"/v1/cases/{case_id}").json()["photos"]
        return next(p for p in items if p["id"] == photo["id"])

    assert staff_view()["public"] is True and staff_view()["staff_url"] == staff_url

    # 1. the report is marked not credible
    assert client.post(f"/v1/reports/{first['report_id']}/reject").status_code == 200
    assert client.get(url).status_code == 404
    assert client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()["photos"] == []
    assert staff_view()["public"] is False
    staff = client.get(staff_url)  # staff still see it, through the login-protected route
    assert staff.status_code == 200 and staff.headers["content-type"] == "image/png"
    assert staff.headers["cache-control"] == "private, no-store"

    # 2. a photo on a case that is dismissed, then re-opened
    case2, first2 = _case(client, slug, 24.0911, 121.1911)
    photo2 = _upload(client, first2).json()
    assert client.get(photo2["url"]).status_code == 200
    assert client.post(f"/v1/cases/{case2}/review", json={"decision": "dismiss"}).json()["case"]["status"] == "dismissed"
    assert client.get(photo2["url"]).status_code == 404
    assert client.get(f"/v1/photos/{photo2['id']}/file").status_code == 200
    assert client.post(f"/v1/cases/{case2}/reopen", json={"reason": "誤判"}).status_code == 200
    assert client.get(photo2["url"]).status_code == 200  # back, without anyone touching the photo

    # 3. the whole platform is unpublished
    assert client.post(f"/v1/platforms/{pid}/status", json={"status": "draft"}).status_code == 200
    assert client.get(photo2["url"]).status_code == 404
    assert client.get(f"/v1/photos/{photo2['id']}/file").status_code == 200
    assert client.post(f"/v1/platforms/{pid}/status", json={"status": "published"}).status_code == 200
    assert client.get(photo2["url"]).status_code == 200


def test_staff_photo_routes_need_login_and_delete_removes_the_file(client, platform, monkeypatch):
    from pathlib import Path

    report = _report(client, platform["slug"])
    photo = _upload(client, report).json()
    with SessionLocal() as db:
        stored = Path(settings.MEDIA_ROOT) / db.get(ReportPhoto, uuid.UUID(photo["id"])).storage_key
    assert stored.is_file()

    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    assert client.get(f"/v1/photos/{photo['id']}/file").status_code == 401
    assert client.delete(f"/v1/photos/{photo['id']}").status_code == 401
    assert stored.is_file()
    monkeypatch.setattr(settings, "AUTH_REQUIRED", False)

    assert client.delete(f"/v1/photos/{photo['id']}").status_code == 204
    assert not stored.exists()
    assert client.get(photo["url"]).status_code == 404
    assert client.get(f"/v1/photos/{photo['id']}/file").status_code == 404
    assert client.delete(f"/v1/photos/{photo['id']}").status_code == 404
    assert client.get(f"/v1/reports/{report['report_id']}").json()["report"]["photo_count"] == 0

    # destroying a photo is part of the audit log, not only of the platform feed
    for params in ({"kind": "photo"}, {}):
        events = client.get("/v1/admin/audit", params=params).json()["items"]
        assert any(e["event_type"] == "photo.removed" and e["payload"]["photo_id"] == photo["id"] for e in events), params
    assert {e["event_type"] for e in client.get("/v1/admin/audit", params={"kind": "photo"}).json()["items"]} == {"photo.removed"}
    assert client.get("/v1/admin/audit", params={"kind": "photo.removed"}).json()["items"] == []


# ── public layers: no internals, no waiting on a government API ─────────
class _P:
    def __init__(self, layers, county="南投縣", hazards=("heavy_rain",)):
        self.layers = layers
        self.county = county
        self.hazards = list(hazards)


def test_public_layer_responses_do_not_carry_internal_reasons(client, platform, monkeypatch):
    official_data_service.clear_cache()
    slug, pid = platform["slug"], platform["id"]

    def timeout(county):
        raise ConnectorError("連線失敗：ReadTimeout host=10.0.0.5")

    def odd(county):
        raise KeyError("unexpected_upstream_field")

    monkeypatch.setitem(official_data_service._LAYER_FETCHERS, "shelter", [("moi_shelter_connector", timeout)])
    monkeypatch.setitem(official_data_service._LAYER_FETCHERS, "water", [("wra_connector", odd)])
    layers = set(platform["layers"])
    assert {"shelter", "water", "rainfall"} <= layers

    for layer in ("shelter", "water", "rainfall"):
        official_data_service.get_layer(_P(list(layers), platform["county"], platform["hazards"]), layer)  # warm the cache
        public = client.get(f"/v1/public/platforms/{slug}/layers/{layer}").json()
        assert public["status"] in ("unavailable", "disabled"), public
        assert public["detail"] in ("資料來源暫時無法取得", "此圖層尚未啟用")
    statuses = client.get(f"/v1/public/platforms/{slug}/layers")
    text = statuses.text + client.get(f"/v1/public/platforms/{slug}/layers/shelter").text \
        + client.get(f"/v1/public/platforms/{slug}/layers/water").text \
        + client.get(f"/v1/public/platforms/{slug}/layers/rainfall").text
    for leak in ("CWA_API_KEY", "NCDR_CAP_FEED_URL", "TDX_CLIENT_ID", "ReadTimeout", "KeyError", "10.0.0.5", "需設定",
                 "未設定", "unexpected_upstream_field"):
        assert leak not in text, leak
    assert client.get(f"/v1/public/platforms/{slug}/layers/not-a-layer").json()["detail"] == "此平台未啟用該圖層"

    # the console keeps the real reason (but never an exception class name)
    console = client.get(f"/v1/platforms/{pid}/layers/rainfall").json()
    assert "CWA_API_KEY" in console["detail"]
    console_water = client.get(f"/v1/platforms/{pid}/layers/water").json()
    assert "資料格式異常" in console_water["detail"] and "KeyError" not in console_water["detail"]
    official_data_service.clear_cache()


def test_upstream_failure_text_names_no_exception_class(upstream):
    import httpx

    from app.connectors import base

    def refuse(request):
        raise httpx.ReadTimeout("timed out", request=request)

    upstream(refuse)
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://example.invalid/x")
    assert err.value.reason == "連線逾時"

    def reset(request):
        raise httpx.ConnectError("[Errno 111] Connection refused", request=request)

    upstream(reset)
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://example.invalid/x")
    assert err.value.reason == "連線失敗"
    assert base.request_timeout(180).connect == 10 and base.request_timeout(180).read == 180


def test_public_layer_request_never_waits_for_a_slow_source(monkeypatch):
    official_data_service.clear_cache()
    monkeypatch.setattr(settings, "OFFICIAL_DATA_PUBLIC_WAIT_SECONDS", 0.2)
    release, calls = threading.Event(), []

    def slow(county):
        calls.append(1)
        release.wait(10)  # a government API that hangs
        return []

    monkeypatch.setitem(official_data_service._LAYER_FETCHERS, "shelter", [("moi_shelter_connector", slow)])
    p = _P(["shelter"])
    started = time.perf_counter()
    answers = [official_data_service.get_layer(p, "shelter", block=False) for _ in range(5)]
    elapsed = time.perf_counter() - started
    assert elapsed < 3, f"five public requests took {elapsed:.1f}s"
    assert all(a["status"] == "unavailable" and a["features"] == [] for a in answers)
    assert len(calls) == 1  # one background fetch, not one per request
    # the wait is counted from the start of the fetch: once it has been hanging
    # that long, further requests are answered immediately instead of each waiting
    assert elapsed < 0.2 * 2 + 0.3, f"later requests waited again ({elapsed:.2f}s for five)"
    release.set()
    deadline = time.time() + 5
    while time.time() < deadline:
        got = official_data_service.get_layer(p, "shelter", block=False)
        if got["status"] == "ok":
            break
        time.sleep(0.05)
    assert got["status"] == "ok" and got["cached"] is True
    official_data_service.clear_cache()


def test_failed_layer_fetches_back_off(monkeypatch):
    official_data_service.clear_cache()
    monkeypatch.setattr(settings, "OFFICIAL_DATA_STALE_SECONDS", 0)
    monkeypatch.setattr(settings, "OFFICIAL_DATA_CACHE_SECONDS", 300)

    def boom(county):
        raise ConnectorError("上游回應 HTTP 503")

    monkeypatch.setitem(official_data_service._LAYER_FETCHERS, "shelter", [("moi_shelter_connector", boom)])
    p = _P(["shelter"])
    waits = []
    for _ in range(4):
        official_data_service.get_layer(p, "shelter", force=True)
        entry = next(iter(official_data_service._cache.values()))
        waits.append(round(entry.expires_at - time.monotonic()))
    assert waits == [60, 120, 240, 300], waits
    official_data_service.clear_cache()


# ── rate limits ─────────────────────────────────────────────────────────
def test_public_reads_are_rate_limited_per_client(client, platform, limits_on, monkeypatch):
    slug = platform["slug"]
    monkeypatch.setattr(settings, "RATE_LIMIT_PUBLIC_GET_PER_MINUTE", 4)
    monkeypatch.setattr(settings, "RATE_LIMIT_LAYERS_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "RATE_LIMIT_MEDIA_PER_MINUTE", 3)
    paths = [f"/v1/public/platforms/{slug}/situation", f"/v1/public/platforms/{slug}/map",
             f"/v1/public/platforms/{slug}/cases", f"/v1/public/platforms/{slug}/reports"]
    assert [client.get(p).status_code for p in paths] == [200] * 4
    limited = client.get("/v1/public/platforms")
    assert limited.status_code == 429 and limited.headers["retry-after"] == "60"
    _assert_hardened(limited)
    # the layer status list is one of these reads (it used to have no limit at all)
    assert client.get(f"/v1/public/platforms/{slug}/layers").status_code == 429
    # a single official-data layer keeps its own, existing bucket
    codes = [client.get(f"/v1/public/platforms/{slug}/layers/not-a-layer").status_code for _ in range(3)]
    assert codes == [200, 200, 429]
    # photos and radar frames have their own, larger bucket
    codes = [client.get(f"/v1/public/media/{uuid.uuid4()}").status_code for _ in range(4)]
    assert codes == [404, 404, 404, 429]
    # health and the console are not part of the public buckets
    assert client.get("/v1/health").status_code == 200


def test_default_read_limits_are_generous():
    def default(name: str) -> int:  # the value in the code, whatever this run's environment sets
        return Settings.model_fields[name].default

    # a whole office behind one address (150 open pages at about 20 requests a minute) stays under them
    assert default("RATE_LIMIT_PUBLIC_GET_PER_MINUTE") >= 3000 and default("RATE_LIMIT_MEDIA_PER_MINUTE") >= 6000
    assert default("RATE_LIMIT_REPORTS_PLATFORM_PER_MINUTE") == 0  # opt-in only
    # the existing limits were not lowered
    assert (default("RATE_LIMIT_REPORTS_PER_MINUTE"), default("RATE_LIMIT_UPLOADS_PER_MINUTE"),
            default("RATE_LIMIT_LOGIN_PER_MINUTE"), default("RATE_LIMIT_LAYERS_PER_MINUTE")) == (10, 30, 10, 60)


def test_upload_rate_limit_applies_before_the_body_and_is_counted_once(limits_on, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_UPLOADS_PER_MINUTE", 2)
    rid = uuid.uuid4()
    path = f"/v1/public/reports/{rid}/photos"
    headers = {"Content-Length": "1000", "X-Upload-Token": report_service.upload_token(rid)}
    assert _run_guard(path, headers, [b"x" * 1000])[0] == 200
    assert _run_guard(path, headers, [b"x" * 1000])[0] == 200
    status, body, seen, response_headers = _run_guard(path, headers, [b"x" * 1000])
    assert status == 429 and seen == {"read": 0, "receives": 0, "reached": False}
    assert response_headers[b"retry-after"] == b"60"
    # requests without a valid token do not use up the address's allowance
    ratelimit._limiters.clear()
    for _ in range(5):
        assert _run_guard(path, {"Content-Length": "10", "X-Upload-Token": throwaway.wrong()}, [b"x" * 10])[0] == 404
    assert _run_guard(path, headers, [b"x" * 1000])[0] == 200


def test_upload_limit_is_not_double_counted_by_the_handler(client, platform, limits_on, monkeypatch):
    monkeypatch.setattr(settings, "RATE_LIMIT_UPLOADS_PER_MINUTE", 3)
    monkeypatch.setattr(settings, "RATE_LIMIT_REPORTS_PER_MINUTE", 50)
    report = _report(client, platform["slug"])
    codes = [_upload(client, report).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]


def test_optional_platform_wide_report_ceiling(client, platform, limits_on, monkeypatch):
    slug = platform["slug"]
    monkeypatch.setattr(settings, "RATE_LIMIT_REPORTS_PER_MINUTE", 1000)
    monkeypatch.setattr(settings, "RATE_LIMIT_REPORTS_PLATFORM_PER_MINUTE", 3)
    codes = [client.post(f"/v1/public/platforms/{slug}/reports",
                         json={"category": "flooding", "client_key": uuid.uuid4().hex}).status_code for _ in range(4)]
    assert codes == [201, 201, 201, 429]


# ── LINE ────────────────────────────────────────────────────────────────
def test_line_signature_with_non_ascii_or_garbage_is_401_not_500(client, monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", "s" * 32)
    assert line.verify_signature(b"{}", "ééé") is False
    assert line.verify_signature(b"{}", "簽章") is False
    for value in (b"\xe9\xe9\xe9", b"\xff\xfe", b"x" * 500):
        resp = client.post("/v1/line/webhook", content=b"{}", headers={b"X-Line-Signature": value})
        assert resp.status_code == 401, (value, resp.status_code, resp.text)
        _assert_hardened(resp)
    assert client.post("/v1/line/webhook", content=b"{}").status_code == 401
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", "")
    off = client.post("/v1/line/webhook", content=b"{}")
    assert off.status_code == 503 and "LINE_CHANNEL_SECRET" not in off.text


def test_parallel_line_bindings_do_not_overwrite_each_other(platform):
    from app.db.models import Platform
    from app.services import line_service

    pid = uuid.UUID(platform["id"])
    ids = ["U" + uuid.uuid4().hex for _ in range(8)]

    def bind(user_id: str) -> bool:
        with SessionLocal() as db:
            return line_service.bind_user(db, db.get(Platform, pid), user_id, actor="pytest")

    with ThreadPoolExecutor(max_workers=8) as pool:
        assert all(pool.map(bind, ids))
    with SessionLocal() as db:
        stored = {u["id"] for u in line_service.users(db.get(Platform, pid))}
    assert stored == set(ids)  # the settings document is rewritten as a whole: none may be lost


def test_new_report_pushes_are_throttled_per_platform(monkeypatch):
    notification_service.reset_throttle()
    monkeypatch.setattr(settings, "LINE_NEW_REPORT_PUSH_LIMIT", 20)
    monkeypatch.setattr(settings, "LINE_NEW_REPORT_PUSH_WINDOW_SECONDS", 600)
    a, b = uuid.uuid4(), uuid.uuid4()
    gate = notification_service._new_report_gate
    assert [gate(a, now=float(i)) for i in range(20)] == [("push", 0)] * 20
    assert gate(a, now=21.0) == ("digest", 1)  # the group is told once that more is coming in
    assert [gate(a, now=22.0 + i) for i in range(100)] == [("skip", 0)] * 100
    assert gate(a, now=21.0 + 300) == ("digest", 101)  # at most one digest per half window, with the count
    assert gate(b, now=30.0) == ("push", 0)  # another platform is unaffected
    assert gate(a, now=700.0) == ("push", 0)  # the window moved on
    monkeypatch.setattr(settings, "LINE_NEW_REPORT_PUSH_LIMIT", 0)
    assert [gate(a, now=701.0) for _ in range(50)] == [("push", 0)] * 50  # 0 = no throttle
    notification_service.reset_throttle()


def test_report_flood_cannot_exhaust_the_line_quota(client, platform, monkeypatch):
    notification_service.reset_throttle()
    monkeypatch.setattr(settings, "LINE_NEW_REPORT_PUSH_LIMIT", 5)
    slug, pid = platform["slug"], uuid.UUID(platform["id"])
    for _ in range(30):  # no location: each one used to push to the whole group
        assert client.post(f"/v1/public/platforms/{slug}/reports",
                           json={"category": "other", "client_key": uuid.uuid4().hex}).status_code == 201
    with SessionLocal() as db:
        logs = db.scalars(select(NotificationLog).where(NotificationLog.platform_id == pid,
                                                        NotificationLog.kind == "new_report")).all()
    held = [row for row in logs if row.detail and "上限" in row.detail]
    attempts = [row for row in logs if row not in held]
    assert len(attempts) == 5 + 1, [(r.status, r.detail) for r in logs]  # five single pushes and one digest
    assert len(held) == 24 and all(row.status == "skipped" for row in held)
    # a case that needs review is always announced
    case_id, _ = _case(client, slug, 24.0111, 121.0111)
    with SessionLocal() as db:
        review = db.scalars(select(NotificationLog).where(NotificationLog.case_id == uuid.UUID(case_id),
                                                          NotificationLog.kind == "review_needed")).all()
    assert len(review) == 1
    notification_service.reset_throttle()


# ── case severity and ordering ──────────────────────────────────────────
def test_anonymous_report_cannot_raise_severity_after_review(client, platform):
    slug = platform["slug"]
    case_id, _ = _case(client, slug, 24.0121, 121.0121, severity="low")
    before = client.get(f"/v1/cases/{case_id}").json()["case"]["severity"]
    # while it waits for review a more serious report still raises it
    _report(client, slug, lat=24.0121, lon=121.0121, severity="high")
    pending = client.get(f"/v1/cases/{case_id}").json()["case"]
    assert pending["status"] == "pending_review" and pending["severity"] == "high" != before
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 200
    joined = _report(client, slug, lat=24.0121, lon=121.0121, severity="critical")
    assert joined["case_id"] == case_id
    after = client.get(f"/v1/cases/{case_id}").json()
    assert after["case"]["severity"] == "high"  # the officer's decision stands
    assert after["case"]["report_count"] == 4
    with SessionLocal() as db:
        events = case_service.timeline(db, uuid.UUID(case_id), public_only=False)
    last = [e for e in events if e.event_type == "report.received"][-1]
    assert last.payload.get("reported_severity") == "critical"  # kept for the officer


def test_severity_sort_is_done_in_sql_and_matches_the_ranking(client, platform):
    slug = platform["slug"]
    wanted = ["low", "critical", "medium", "high", "critical"]
    for i, severity in enumerate(wanted):
        _case(client, slug, 24.3 + i * 0.02, 121.3, severity=severity)
    rows = client.get(f"/v1/public/platforms/{slug}/cases", params={"sort": "severity_desc", "limit": 50}).json()["items"]
    order = {"critical": 3, "high": 2, "medium": 1, "low": 0}
    ranks = [order[r["severity"]] for r in rows]
    assert len(rows) == 5 and ranks == sorted(ranks, reverse=True)
    criticals = [r for r in rows if r["severity"] == "critical"]
    assert criticals[0]["created_at"] >= criticals[1]["created_at"]  # newest first inside a level
    page = client.get(f"/v1/public/platforms/{slug}/cases", params={"sort": "severity_desc", "limit": 2, "offset": 1}).json()
    assert [r["id"] for r in page["items"]] == [r["id"] for r in rows[1:3]] and page["total"] == 5
    # one page is fetched, ranked by the database — not every case of the platform
    from sqlalchemy import event

    from app.db.database import engine

    statements: list[str] = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        statements.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        with SessionLocal() as db:
            got, total = case_service.list_cases(db, uuid.UUID(platform["id"]), sort="severity_desc", limit=2, offset=1)
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert [str(c.id) for c in got] == [r["id"] for r in rows[1:3]] and total == 5
    ranked = [s for s in statements if "ORDER BY" in s and "incident_cases" in s]
    assert len(ranked) == 1 and "CASE" in ranked[0] and "LIMIT" in ranked[0] and "OFFSET" in ranked[0]


# ── short-lived cache of the expensive public reads ─────────────────────
def test_public_cache_reuses_within_ttl_and_drops_on_any_commit(monkeypatch):
    publiccache.clear()
    monkeypatch.setattr(settings, "PUBLIC_CACHE_SECONDS", 30)
    built = []

    def build():
        built.append(1)
        return b"v%d" % len(built)

    assert publiccache.get_or_build(("t", 1), build) == b"v1"
    assert publiccache.get_or_build(("t", 1), build) == b"v1" and len(built) == 1
    assert publiccache.get_or_build(("t", 2), build) == b"v2"
    from sqlalchemy import text

    with SessionLocal() as db:
        db.execute(text("SELECT 1"))
        db.commit()  # any write made through the application invalidates
    assert publiccache.get_or_build(("t", 1), build) == b"v3"
    monkeypatch.setattr(settings, "PUBLIC_CACHE_SECONDS", 0)
    assert publiccache.get_or_build(("t", 1), build) == b"v4" and publiccache.get_or_build(("t", 1), build) == b"v5"
    publiccache.clear()


def test_situation_and_map_are_cached_but_never_stale_after_a_write(client, platform, monkeypatch):
    from app.services import situation_service

    slug = platform["slug"]
    calls = {"situation": 0, "map": 0}
    real_situation, real_map = situation_service.situation, situation_service.map_collection

    def situation(*a, **k):
        calls["situation"] += 1
        return real_situation(*a, **k)

    def map_collection(*a, **k):
        calls["map"] += 1
        return real_map(*a, **k)

    monkeypatch.setattr(situation_service, "situation", situation)
    monkeypatch.setattr(situation_service, "map_collection", map_collection)
    first = client.get(f"/v1/public/platforms/{slug}/situation")
    for _ in range(5):
        again = client.get(f"/v1/public/platforms/{slug}/situation")
        assert again.status_code == 200 and again.json() == first.json()
        assert client.get(f"/v1/public/platforms/{slug}/map").status_code == 200
    assert calls == {"situation": 1, "map": 1}
    assert first.headers["content-type"] == "application/json" and first.headers["cache-control"] == "no-store"
    report = _report(client, slug, lat=24.4, lon=121.4)
    features = client.get(f"/v1/public/platforms/{slug}/map").json()["features"]
    assert any(report["report_id"] in json.dumps(f) for f in features)  # visible at once
    assert calls["map"] == 2


# ── markup in JSON answers ──────────────────────────────────
def test_submitted_markup_never_leaves_with_literal_angle_brackets(client, platform):
    slug = platform["slug"]
    markup = "<script>alert(1);</script> & <img src=x onerror=alert(1)>"
    body = {"category": "flooding", "lat": 24.0777, "lon": 121.1777, "description": markup, "address": "<script>中正路</script>"}
    for _ in range(2):
        made = client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": uuid.uuid4().hex})
        assert made.status_code == 201
    case_id = made.json()["case_id"]
    noted = client.post(f"/v1/cases/{case_id}/updates", json={"note": markup, "public": True})
    assert noted.json()["event"]["note"] == markup
    answers = [noted,
               client.get(f"/v1/public/platforms/{slug}/map", params={"since_hours": 24}),
               client.get(f"/v1/public/platforms/{slug}/reports"), client.get(f"/v1/cases/{case_id}"),
               client.get(f"/v1/public/platforms/{slug}/cases/{case_id}"),
               client.get(f"/v1/platforms/{platform['id']}/audit"),
               client.get("/openapi.json")]
    for resp in answers:
        assert resp.headers["content-type"].startswith("application/json")
        assert not set(b"<>&") & set(resp.content), resp.url
        assert int(resp.headers["content-length"]) == len(resp.content)
    # … and every client reads exactly what was stored
    assert any(i["description"] == markup for i in answers[2].json()["items"])
    assert markup in json.dumps(answers[3].json(), ensure_ascii=False)


def test_json_escaping_also_covers_error_bodies_and_streams():
    sent: list[dict] = []

    async def collect(message):
        sent.append(message)

    async def run(app):
        sent.clear()
        await http_edge.JsonEscapeMiddleware(app)({"type": "http", "method": "GET"}, None, collect)
        return dict(sent[0]["headers"]), b"".join(m.get("body", b"") for m in sent[1:])

    async def error(scope, receive, send):
        await http_edge._send_json(send, 422, "<b>&</b>")

    headers, body = asyncio.run(run(error))
    assert body == b'{"detail":"\\u003cb\\u003e\\u0026\\u003c/b\\u003e"}' and json.loads(body) == {"detail": "<b>&</b>"}
    assert headers[b"content-length"] == str(len(body)).encode()

    async def stream(scope, receive, send):
        await send({"type": "http.response.start", "status": 200,
                    "headers": [(b"content-type", b"application/json; charset=utf-8"), (b"content-length", b"9")]})
        await send({"type": "http.response.body", "body": b'["<a', "more_body": True})
        await send({"type": "http.response.body", "body": b'>",1]'})

    headers, body = asyncio.run(run(stream))
    assert json.loads(body) == ["<a>", 1] and b"<" not in body and b"content-length" not in headers

    async def image(scope, receive, send):
        await send({"type": "http.response.start", "status": 200, "headers": [(b"content-type", b"image/png")]})
        await send({"type": "http.response.body", "body": b"<&>"})

    assert asyncio.run(run(image))[1] == b"<&>"              # only JSON is touched
