"""Test configuration.

Integration tests need a live PostgreSQL (DATABASE_URL). Unit tests for the
domain rules, clustering geometry, privacy transforms and connector
normalisers run without a database.

The suite runs with AUTH_REQUIRED=false (an unauthenticated request acts as a
開發模式 principal) and rate limiting off; test_auth.py switches login back on
to exercise the real gate.
"""
from __future__ import annotations

import os
import tempfile

# The application treats an unset ENVIRONMENT as production (fail closed); the
# suite relies on the development-only 開發模式 principal, so say so explicitly.
if os.environ.get("ENVIRONMENT", "").strip().lower() not in ("development", "test", "local"):
    os.environ["ENVIRONMENT"] = "test"
os.environ.setdefault("MEDIA_ROOT", os.path.join(tempfile.gettempdir(), "aidflow-test-media"))
os.environ.setdefault("DEMO_MODE", "true")
os.environ["PUBLIC_DEPLOYMENT"] = "false"
os.environ["AUTH_REQUIRED"] = "false"
os.environ["RATE_LIMIT_ENABLED"] = "false"
# tests are offline and never bootstrap an administrator: every upstream
# credential and endpoint is cleared, even when the developer shell (or .env)
# has real ones exported
for _unset in (
    "INITIAL_ADMIN_PASSWORD", "CWA_API_KEY", "NCDR_CAP_FEED_URL", "TDX_CLIENT_ID", "TDX_CLIENT_SECRET",
    "LINE_CHANNEL_ACCESS_TOKEN", "LINE_CHANNEL_SECRET", "SMTP_HOST", "RESEND_API_KEY", "EMIC_SUBMIT_URL",
):
    os.environ[_unset] = str()

import httpx  # noqa: E402
import pytest  # noqa: E402
from sqlalchemy.exc import SQLAlchemyError  # noqa: E402

TEST_USER_PREFIX = "test-"


@pytest.fixture(scope="session")
def client():
    from fastapi.testclient import TestClient

    from main import app

    with TestClient(app) as c:
        yield c


@pytest.fixture(scope="session", autouse=True)
def purge_test_data():
    """Tests share the developer database: remove everything they created
    so the home page / console never fill up with 測試平台-xxxx rows."""
    from datetime import datetime, timezone

    started = datetime.now(timezone.utc)
    yield
    try:
        from sqlalchemy import and_, or_, select

        from app.db.database import SessionLocal
        from app.db.models import LineGroup, Platform, User
        from app.services.demo_seed_service import DEMO_MARKER

        with SessionLocal() as db:
            rows = db.scalars(
                select(Platform).where(
                    or_(
                        Platform.name.like("測試平台-%"),
                        Platform.name.like("測試-%"),
                        Platform.name.in_(("bad", "草稿平台")),
                        # ordinary-looking names used by tests: only the rows of this run.
                        # (Demo-mode housekeeping no longer removes a platform that holds a
                        # non-demo report, so these would otherwise pile up.)
                        and_(Platform.name.in_(("森林火災應變", "複合災害")), Platform.created_at >= started),
                        Platform.configuration.op("@>")({"demo_key": DEMO_MARKER + "-test"}),
                    )
                )
            ).all()
            for p in rows:
                db.delete(p)
            for u in db.scalars(select(User).where(User.username.like(f"{TEST_USER_PREFIX}%"))).all():
                db.delete(u)
            for g in db.scalars(select(LineGroup).where(LineGroup.group_id.like("C0000%"))).all():
                db.delete(g)
            db.commit()
    except SQLAlchemyError as exc:
        # unit-only runs have no database: there is nothing to clean up then
        print(f"test clean-up skipped: {type(exc).__name__}")


def _no_network(request: httpx.Request) -> httpx.Response:
    raise httpx.ConnectError("outbound network is disabled in tests", request=request)


@pytest.fixture()
def upstream(monkeypatch):
    """Stand-in for the outside world. ``upstream(handler)`` routes every
    outbound request of the connectors to ``handler(request) -> httpx.Response``
    and returns the list the requests are recorded in."""
    from app.connectors import base

    def install(handler):
        seen: list[httpx.Request] = []

        def record(request: httpx.Request) -> httpx.Response:
            seen.append(request)
            return handler(request)

        monkeypatch.setattr(base, "_transport", httpx.MockTransport(record))
        return seen

    return install


BRIEF_NAME = "南投縣仁愛鄉豪雨土石流"


@pytest.fixture()
def platform(client) -> dict:
    """A fresh published Nantou heavy-rain / landslide / flood platform."""
    body = {
        "name": f"測試平台-{os.urandom(3).hex()}",
        "hazards": ["heavy_rain", "landslide", "flood"],
        "county": "南投縣",
        "towns": ["仁愛鄉"],
        "publish": True,
    }
    resp = client.post("/v1/platforms", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


@pytest.fixture(autouse=True)
def stub_network(monkeypatch):
    """Tests never hit the Nantou CKAN: fire stations come from the documented
    sample payload."""
    if os.environ.get("ALLOW_NETWORK_TESTS"):
        yield
        return
    from app.connectors import base, nantou_open_data

    # every outbound call of the connectors goes through base.send: without a
    # transport of its own, a test gets a refused connection, not the Internet
    monkeypatch.setattr(base, "_transport", httpx.MockTransport(_no_network))

    monkeypatch.setattr(
        nantou_open_data, "fetch_fire_stations",
        lambda: nantou_open_data.map_fire_stations(nantou_open_data.SAMPLE_FIRE_STATIONS),
    )
    yield


@pytest.fixture()
def helper_submission():
    """Build fresh multipart data for each request (also used from concurrent clients)."""
    import io
    from PIL import Image

    def build(after, *, before=None):
        if before is None:
            out = io.BytesIO()
            Image.new("RGB", (12, 8), "orange").save(out, "PNG")
            before = out.getvalue()
        return {
            "data": {"helper_name": "熱心鄰居", "helper_contact": "0912345000"},
            "files": [("before", ("before.png", before, "image/png")), *after],
        }
    return build
