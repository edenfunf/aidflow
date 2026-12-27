"""End-to-end checks for the Nantou change requests against PostgreSQL."""
from uuid import uuid4

from sqlalchemy import text

from app.core.config import settings
from app.db.database import SessionLocal
from app.services import notification_service
from tests.test_report_pipeline import _png_bytes


def intake(client, slug, lat, *, category="flooding", **extra):
    return client.post(f"/v1/public/platforms/{slug}/reports", json={
        "lat": lat, "lon": 120.961235, "category": category, "client_key": str(uuid4()), **extra,
    })


def make_case(client, slug, lat, **extra):
    first = intake(client, slug, lat, **extra).json()
    assert first["case_id"] is None
    second = intake(client, slug, lat).json()
    assert second["case_created"]
    return second["case_id"]


def test_nearby_privacy_confirmation_and_stale_match(client, platform):
    slug = platform["slug"]
    base = f"/v1/public/platforms/{slug}"
    first = intake(client, slug, 23.963214, address="埔里鎮中山路123巷28弄96號",
                   description="埔里鎮中山路123巷28弄96號 23.963214 120.961235").json()
    photo = client.post(f"/v1/public/reports/{first['report_id']}/photos",
                        headers={"X-Upload-Token": first["upload_token"]},
                        files={"file": ("a.png", _png_bytes(), "image/png")}).json()
    query = {"lat": 23.965, "lon": 120.961, "category": "flooding"}
    choices = client.post(base + "/nearby", json=query).json()["items"]
    assert len(choices) == 1 and choices[0]["photos"] == [photo["url"]]
    assert "lat" not in choices[0] and "lon" not in choices[0]
    for override in ({"category": "earthquake"}, {"lat": 23.99}):
        assert not client.post(base + "/nearby", json={**query, **override}).json()["items"]
    match = {"confirmed_cluster_id": choices[0]["cluster_id"]}
    assert intake(client, slug, 23.99, **match).status_code == 409
    assert intake(client, slug, 23.965, category="fire", **match).status_code == 409
    joined = intake(client, slug, 23.965, **match).json()
    assert joined["case_id"] and joined["cluster_id"] == first["cluster_id"]
    case_id = joined["case_id"]
    for path in ["/map", "/reports", "/cases", f"/cases/{case_id}"]:
        result = client.get(base + path)
        assert result.status_code == 200
        assert all(k not in result.text for k in ["23.963214", "120.961235", "123巷", "28弄", "96號", "門檻"])
    assert "96號" in client.get(f"/v1/cases/{case_id}").text
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"}).status_code == 200
    assert intake(client, slug, 23.965, **match).status_code == 409
    assert not client.post(base + "/nearby", json=query).json()["items"]


def test_merge_moves_reports_photos_alias_and_subscriptions(client, platform, monkeypatch):
    slug, pid = platform["slug"], platform["id"]
    sent = []
    monkeypatch.setattr(notification_service, "_deliver", lambda job: sent.append(job) or "simulated")
    a = make_case(client, slug, 23.96, reporter_email="one@example.com", notify_opt_in=True)
    b = make_case(client, slug, 23.962, reporter_email="two@example.com", notify_opt_in=True)
    intake(client, slug, 23.962, reporter_email="ONE@example.com", notify_opt_in=True)
    far = make_case(client, slug, 23.8)
    assert client.post(f"/v1/cases/{b}/photos", files={"file": ("a.png", _png_bytes(), "image/png")}).status_code == 201
    candidates = client.get(f"/v1/cases/{b}").json()["nearby"]
    assert candidates[0]["id"] == a and candidates[0]["similar"] and candidates[0]["minutes_apart"] == 0
    url = f"/v1/cases/{b}/merge"
    for invalid in (far, b):
        assert client.post(url, json={"target_id": invalid}).status_code == 409
    sent.clear()
    merged = client.post(url, json={"target_id": a})
    assert merged.status_code == 200, merged.text
    main = client.get(f"/v1/cases/{a}").json()
    assert len(main["reports"]) == 5 and main["case"]["unique_reporter_count"] == 4
    assert len(main["photos"]) == 1
    assert client.get(f"/v1/cases/{b}").json()["case"]["merged_into_id"] == a
    assert client.get(f"/v1/public/platforms/{slug}/cases/{b}").json()["case"]["id"] == a
    assert client.get(f"/v1/platforms/{pid}/cases?phase=all").json()["total"] == 2
    assert client.get(f"/v1/public/platforms/{slug}/situation").json()["cases_total"] == 2
    assert client.post(url, json={"target_id": a}).status_code == 409
    assert sorted(j["to"] for j in sent) == ["one@example.com", "two@example.com"]
    assert all("併案" in j["text"] for j in sent)
    sent.clear()
    assert client.post(f"/v1/cases/{a}/review", json={"decision": "community"}).status_code == 200
    assert sorted(j["to"] for j in sent) == ["one@example.com", "two@example.com"]
    body = next(j["text"] for j in sent if j["to"] == "one@example.com")
    token = body.split("unsubscribe?token=")[1].strip()
    assert client.post("/v1/public/unsubscribe", json={"token": token}).status_code == 200
    sent.clear()
    assert client.post(f"/v1/cases/{a}/reopen", json={"reason": "重新檢視受災範圍"}).status_code == 200
    assert [j["to"] for j in sent if j["channel"] == "email"] == ["two@example.com"]


def test_helper_evidence_required_and_encrypted(client, platform, helper_submission):
    slug = platform["slug"]
    case = make_case(client, slug, 23.96)
    base = f"/v1/cases/{case}"
    assert client.post(base + "/review", json={"decision": "community"}).status_code == 200
    for state in ["community_submitted", "closed"]:
        assert client.post(base + "/transition", json={"status": state}).status_code in (400, 409)
    url = f"/v1/public/platforms/{slug}/cases/{case}/community-report"
    after = [("files", ("after.png", _png_bytes(), "image/png"))]
    form = helper_submission(after)
    assert client.post(url, files=after, data=form["data"]).status_code == 422
    assert client.post(url, files=form["files"]).status_code == 422
    assert client.post(url, **helper_submission(after, before=_png_bytes())).status_code == 422
    assert client.post(url, **form).status_code == 201
    detail = client.get(base).json()
    with SessionLocal() as db:
        row = db.execute(text("SELECT helper_contact, helper_name, payload::text FROM case_events "
                              "WHERE case_id=:case AND to_status='community_submitted'"), {"case": case}).one()
        assert row[0].startswith("enc:v1:") and row[1].startswith("enc:v1:") and "0912345000" not in row[2]
    before = next(p for p in detail["photos"] if p["kind"] == "before")
    assert client.get(before["url"]).status_code == 404
    assert client.delete("/v1/photos/" + before["id"]).status_code == 204
    assert client.post(base + "/community/confirm", json={"approve": True}).status_code == 409


def test_device_limits_and_local_categories(client, platform, monkeypatch):
    slug = platform["slug"]
    opts = client.get(f"/v1/public/platforms/{slug}").json()["report_categories"]
    assert {"路樹倒塌", "豪雨／暴雨", "地震", "火災", "大型連環車禍"} <= {c["label"] for c in opts}
    for category in ["fallen_tree", "heavy_rain", "earthquake", "fire", "multi_vehicle_crash"]:
        assert intake(client, slug, 23.96, category=category).status_code == 201
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_REPORTS_PER_MINUTE", 1000)
    key = str(uuid4())
    for i in range(3):
        r = intake(client, slug, 23.97, client_key=key, reporter_contact=f"091200000{i}")
        assert r.status_code == (429 if i == 2 else 201)
    assert r.headers["retry-after"] == "60"


def test_officer_locates_a_report_sent_without_a_position(client, platform):
    slug, pid = platform["slug"], platform["id"]
    url = f"/v1/public/platforms/{slug}/reports"

    def lost(category="flooding"):
        return client.post(url, json={"category": category, "address": "埔里國小正門前", "client_key": str(uuid4()),
                                      "reporter_contact": "0912345000"}).json()["report_id"]

    first, second, other, rejected = lost(), lost(), lost("fire"), lost()
    photo = client.post(url, json={"category": "flooding", "client_key": str(uuid4())}).json()
    assert client.post(f"/v1/public/reports/{photo['report_id']}/photos", headers={"X-Upload-Token": photo["upload_token"]},
                       files={"file": ("a.png", _png_bytes(), "image/png")}).status_code == 201
    place = {"lat": 23.971234, "lon": 120.961234}
    for bad in ({}, {"lat": 95, "lon": 120}, {"lat": 23.9}):
        assert client.post(f"/v1/reports/{first}/locate", json=bad).status_code == 422
    assert client.post(f"/v1/reports/{uuid4()}/locate", json=place).status_code == 404
    client.post(f"/v1/reports/{rejected}/reject", json={"note": "誤報"})
    assert client.post(f"/v1/reports/{rejected}/locate", json=place).status_code == 409

    one = client.post(f"/v1/reports/{first}/locate", json=place)
    assert one.status_code == 200 and one.json()["cluster_id"] and one.json()["case_id"] is None
    assert one.json()["town"] and one.json()["reporter_contact"] is None
    # a stored position is never replaced
    assert client.post(f"/v1/reports/{first}/locate", json={"lat": 23.5, "lon": 120.9}).status_code == 409
    assert client.get(f"/v1/reports/{first}").json()["report"]["lat"] == place["lat"]
    # the usual rules apply from here: similar reports by two people make a case, another kind does not join
    assert client.post(f"/v1/reports/{other}/locate", json=place).json()["cluster_id"] != one.json()["cluster_id"]
    case_id = client.post(f"/v1/reports/{photo['report_id']}/locate", json=place).json()["case_id"]
    assert case_id
    assert client.post(f"/v1/reports/{second}/locate", json=place).json()["case_id"] == case_id
    detail = client.get(f"/v1/cases/{case_id}").json()
    assert detail["case"]["report_count"] == 3 and len(detail["photos"]) == 1
    assert client.get(f"/v1/platforms/{pid}/reports", params={"unlocated": True}).json()["total"] == 0
    assert "23.971234" not in client.get(f"/v1/public/platforms/{slug}/reports").text
    events = [e["event_type"] for e in client.get(f"/v1/platforms/{pid}/audit").json()["items"]]
    assert events.count("report.located") == 4
