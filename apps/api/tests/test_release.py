"""Release gates exercised without external services or real credentials."""
from uuid import uuid4

import pytest
from sqlalchemy import event, text

from app.core.config import Settings
from app.db.database import SessionLocal, engine
from tests.test_change_requests import intake, make_case
from tests.test_report_pipeline import _png_bytes


@pytest.mark.parametrize("override", [
    {"ENVIRONMENT": "test"}, {"DEMO_MODE": True}, {"RATE_LIMIT_ENABLED": False},
    {"AUTH_REQUIRED": False}, {"AUTH_FORCE_PASSWORD_CHANGE": False},
    {"RATE_LIMIT_UPLOADS_PER_MINUTE": 0}, {"AUTH_TOKEN_HOURS": 0}, {"AUTH_IDLE_MINUTES": 0},
    {"CORS_ORIGINS": "https://other.example"}, {"CORS_ORIGINS": "*"},
    {"API_PUBLIC_BASE_URL": "https://name:secret@api.example"},
    {"API_PUBLIC_BASE_URL": "https://127.0.0.1"}, {"API_PUBLIC_BASE_URL": "https://api.-example"},
    {"WEB_PUBLIC_BASE_URL": "http://site.example"}, {"REPORTER_HASH_SALT": "short"},
])
def test_public_config(override):
    settings = Settings(_env_file=None, DATABASE_URL="postgresql+psycopg://localhost/contract",
                        PUBLIC_DEPLOYMENT=True, ENVIRONMENT="production",
                        AUTH_REQUIRED=True, AUTH_FORCE_PASSWORD_CHANGE=True, DEMO_MODE=False,
                        AUTH_SECRET=uuid4().hex, DATA_ENCRYPTION_KEY=uuid4().hex,
                        REPORTER_HASH_SALT=uuid4().hex, RATE_LIMIT_ENABLED=True,
                        WEB_PUBLIC_BASE_URL="https://site.example", API_PUBLIC_BASE_URL="https://api.example",
                        CORS_ORIGINS="https://site.example")
    assert not settings.startup_problems()
    problems = settings.model_copy(update=override).startup_problems()
    assert problems and "name:secret" not in str(problems)


def test_pending_migration_is_not_ready(client, monkeypatch):
    from app.routers import health
    monkeypatch.setattr(health, "_migration_heads", lambda: {"pending"})
    result = client.get("/v1/ready")
    assert result.status_code == 503 and result.headers["Retry-After"] == "10"
    assert "pending" not in result.text
    assert client.get("/v1/health").status_code == 200


def test_public_contract(client):
    paths = client.get("/openapi.json").json()["paths"]
    assert paths["/v1/auth/login"]["post"]["security"] == []
    for path, methods in paths.items():
        if not path.startswith(("/v1/public/", "/v1/auth/")):
            continue
        for op in methods.values():
            for code, response in op["responses"].items():
                if not code.startswith("2"):
                    continue
                content = response.get("content", {})
                if "application/json" in content:
                    assert "$ref" in content["application/json"]["schema"], path
                else:
                    assert "image/png" in content, path
    assert paths["/v1/public/platforms/{slug}/nearby"]["post"]["security"] == []
    assert "security" not in paths["/v1/platforms"]["get"]
    for path, name in [("/v1/public/reports/{report_id}/photos", "x-upload-token"),
                       ("/v1/line/webhook", "x-line-signature")]:
        op = paths[path]["post"]
        assert op["security"] == []
        assert any(p["required"] and p["name"].lower() == name for p in op["parameters"])


def test_hidden_reports_do_not_displace_visible_rows_or_inflate_totals(client, platform):
    slug = platform["slug"]
    base = f"/v1/public/platforms/{slug}"
    visible = intake(client, slug, 23.94).json()
    case_id = make_case(client, slug, 23.96)
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"}).status_code == 200
    rejected = intake(client, slug, 23.98).json()
    with SessionLocal() as db:
        db.execute(text("UPDATE reports SET status='rejected' WHERE id=:id"), {"id": rejected["report_id"]})
        db.commit()
    page = client.get(base + "/reports?category=flooding&limit=1").json()
    assert page["total"] == len(page["items"]) == 1
    assert visible["report_id"] in str(page["items"])
    summary = client.get(base + "/situation").json()
    assert summary["reports_total"] == summary["reports_last_hour"] == summary["reports_last_24h"] == 3
    assert sum(hour["reports"] for hour in summary["trend"]) == 3
    assert client.post(base + "/reports", json={"category": "flooding", "unknown": True}).status_code == 422


def test_nearby_photos_are_bounded_per_group_in_one_query(client, platform):
    slug = platform["slug"]
    expected = {}
    for lat in (23.96, 23.964):
        report = intake(client, slug, lat).json()
        urls = []
        for _ in range(4):
            result = client.post(f"/v1/public/reports/{report['report_id']}/photos",
                                 headers={"X-Upload-Token": report["upload_token"]},
                                 files={"file": ("scene.png", _png_bytes(), "image/png")})
            assert result.status_code == 201
            urls.append(result.json()["url"])
        expected[report["cluster_id"]] = urls[:3][::-1]
        with SessionLocal() as db:
            db.execute(text("UPDATE report_photos SET public=false WHERE id=:id"),
                       {"id": urls[-1].split("/")[-1]})
            db.commit()

    queries = []

    def capture(conn, cursor, statement, parameters, context, executemany):
        if "report_photos" in statement:
            queries.append(statement)

    event.listen(engine, "before_cursor_execute", capture)
    try:
        nearby = client.post(f"/v1/public/platforms/{slug}/nearby",
                             json={"lat": 23.962, "lon": 120.961, "category": "flooding"})
    finally:
        event.remove(engine, "before_cursor_execute", capture)
    assert len(expected) == 2
    assert len(queries) == 1
    assert {row["cluster_id"]: row["photos"] for row in nearby.json()["items"]} == expected
