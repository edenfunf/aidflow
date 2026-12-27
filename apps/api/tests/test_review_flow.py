"""審核點 → 上報 EMIC／民間可處理／不成案, public progress, map removal,
LINE / e-mail notifications (needs a live database)."""
from __future__ import annotations

import io
import json
import struct
import uuid
import zlib

import httpx
from sqlalchemy import select

from app.core.config import settings
from app.db.database import SessionLocal
from app.db.models import NotificationLog, Report
from tests import throwaway


def _png() -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x00\xff\x00")) + chunk(b"IEND", b""))


def _case(client, slug, lat, lon, category="flooding", **extra) -> str:
    body = {"category": category, "lat": lat, "lon": lon, "description": "積水", "reporter_role": "citizen"}
    client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": f"k-{uuid.uuid4().hex}", **extra})
    second = client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": f"k-{uuid.uuid4().hex}"}).json()
    assert second["case_created"], second
    return second["case_id"]


def _on_map(client, slug, case_id) -> bool:
    feats = client.get(f"/v1/public/platforms/{slug}/map").json()["features"]
    return any(f["id"] == f"case:{case_id}" for f in feats)


def test_emic_track_manual_entry_to_closed_and_off_the_map(client, platform):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.0001, 121.1001, category="road_collapse")
    assert _on_map(client, slug, case_id)

    # manual mode: choosing EMIC without the EMIC case number does not count as reported
    early = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"})
    assert early.status_code == 409 and "EMIC 案號" in early.json()["detail"]
    assert client.get(f"/v1/cases/{case_id}").json()["case"]["status"] == "pending_review"

    r = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-TEST-0000"})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["case"]["status"] == "reported_emic" and body["case"]["track"] == "emic"
    assert body["case"]["emic_case_no"] == "EMIC-TEST-0000" and body["case"]["emic_channel"] == "manual"
    assert body["result"]["mode"] == "manual"
    assert body["case"]["reviewed_at"] and body["case"]["reviewed_by"] == "開發模式"
    # reviewing twice is refused
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 409

    upd = client.post(f"/v1/cases/{case_id}/emic", json={
        "emic_case_no": "EMIC-TEST-0001", "emic_status": "已派員處理", "assigned_unit": "公路局埔里工務段",
        "note": "單線通行 洽 0912-111-222", "status": "emic_processing"})
    assert upd.status_code == 200, upd.text
    c = upd.json()["case"]
    assert c["status"] == "emic_processing" and c["emic_case_no"] == "EMIC-TEST-0001" and c["emic_status"] == "已派員處理"

    public = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert public["case"]["emic_status"] == "已派員處理" and public["case"]["assigned_unit"] == "公路局埔里工務段"
    assert "EMIC-TEST-0001" not in str(public)  # the EMIC case number stays internal
    labels = [t["label"] for t in public["timeline"]]
    assert labels[:2] == ["民眾回報", "民眾回報"]
    assert labels.index("成案") < labels.index("已上報 EMIC") < labels.index("處理中")
    assert "EMIC 資訊更新" in labels
    notes = " ".join(t["note"] or "" for t in public["timeline"])
    assert "0912-111-222" not in notes and "[已遮蔽]" in notes
    assert [p["key"] for p in public["progress"]] == ["pending_review", "reported_emic", "emic_processing", "closed"]
    assert public["can_assist"] is False

    # the EMIC case number can be corrected but not emptied: without it the case would
    # no longer count as 已上報 EMIC
    wiped = client.post(f"/v1/cases/{case_id}/emic", json={"emic_case_no": "  ", "emic_status": "不該寫入"})
    assert wiped.status_code == 409 and "不可清空 EMIC 案號" in wiped.json()["detail"]
    kept = client.get(f"/v1/cases/{case_id}").json()["case"]
    assert kept["emic_case_no"] == "EMIC-TEST-0001" and kept["emic_status"] == "已派員處理"
    # the other fields may still be emptied, and leaving the number out changes nothing
    blanked = client.post(f"/v1/cases/{case_id}/emic", json={"assigned_unit": ""}).json()["case"]
    assert blanked["assigned_unit"] is None and blanked["emic_case_no"] == "EMIC-TEST-0001"

    done = client.post(f"/v1/cases/{case_id}/transition", json={"status": "closed"})
    assert done.status_code == 200 and done.json()["case"]["closed_at"]
    assert not _on_map(client, slug, case_id), "closed cases are removed from the public map"
    # still reachable by link (a subscriber's e-mail), and listed under 已結案
    assert client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").status_code == 200
    closed = client.get(f"/v1/public/platforms/{slug}/cases", params={"phase": "done"}).json()["items"]
    assert any(x["id"] == case_id for x in closed)
    # the reports that formed it leave the public map too
    feats = client.get(f"/v1/public/platforms/{slug}/map").json()["features"]
    assert not any(f["properties"].get("case_id") == case_id for f in feats)


def test_emic_api_mode_submits_mapped_fields(client, platform, monkeypatch, upstream):
    credential = throwaway.opaque("emic")
    monkeypatch.setattr(settings, "EMIC_SUBMIT_URL", "https://emic.example.invalid/submit")
    monkeypatch.setattr(settings, "EMIC_API_TOKEN", credential)
    seen = upstream(lambda request: httpx.Response(200, json={"case_no": "EMIC-API-9", "status": "已受理"}))
    case_id = _case(client, platform["slug"], 24.0101, 121.1101, category="landslide")
    body = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"}).json()
    assert body["result"]["submitted"] is True
    assert body["case"]["emic_channel"] == "api" and body["case"]["emic_case_no"] == "EMIC-API-9"
    assert len(seen) == 1 and seen[0].method == "POST" and str(seen[0].url) == "https://emic.example.invalid/submit"
    assert seen[0].headers["Authorization"] == f"Bearer {credential}"
    sent = json.loads(seen[0].content)
    assert sent["source_system"] == "AidFlow" and sent["county"] == "南投縣"
    assert sent["reporter_count"] == 2


def test_emic_api_failure_falls_back_to_manual(client, platform, monkeypatch, upstream):
    monkeypatch.setattr(settings, "EMIC_SUBMIT_URL", "https://emic.example.invalid/submit")
    upstream(lambda request: httpx.Response(503, text="down for maintenance: db01.internal refused"))
    case_id = _case(client, platform["slug"], 24.0201, 121.1201)
    failed = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"})
    assert failed.status_code == 409 and "EMIC 案號" in failed.json()["detail"]
    # the status code is shown; what the endpoint wrote in its answer is not
    assert "HTTP 503" in failed.json()["detail"] and "db01" not in failed.text and "maintenance" not in failed.text
    assert client.get(f"/v1/cases/{case_id}").json()["case"]["status"] == "pending_review"
    # filed by hand in EMIC, then the number completes the report
    body = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-HAND-1"}).json()
    assert body["case"]["status"] == "reported_emic" and body["case"]["emic_channel"] == "manual"
    assert body["result"]["submitted"] is False


def test_community_track_citizen_submits_officer_confirms(client, platform, helper_submission):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.0301, 121.1301, category="flooding")
    r = client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).json()
    assert r["case"]["status"] == "community_open" and r["case"]["track"] == "community"
    detail = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert detail["can_assist"] is True and detail["case"]["phase"] == "community"

    url = f"/v1/public/platforms/{slug}/cases/{case_id}/community-report"
    # a photo is required
    assert client.post(url, data={"note": "清好了"}).status_code == 422
    assert client.post(url, **helper_submission([("files", ("x.txt", b"no", "text/plain"))])).status_code == 415
    def form():
        return helper_submission([("files", ("done.png", _png(), "image/png"))])
    body = form()
    body["data"]["note"] = "已清除排水孔，聯絡 0912-000-000"
    ok = client.post(url, **body)
    assert ok.status_code == 201, ok.text
    assert ok.json()["case"]["status"] == "community_submitted" and ok.json()["photos"] == 2
    assert client.post(url, **form()).status_code == 409
    assert client.post(f"/v1/cases/{case_id}/transition", json={"status": "closed"}).status_code == 409

    public = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert not public["photos"]
    assert all(v not in str(public) for v in ["0912-000-000", "熱心鄰居", "0912345000"])
    private = client.get(f"/v1/cases/{case_id}").json()
    assert {p["kind"] for p in private["photos"]} == {"before", "after"}
    assert any(e["helper_contact"] == "0912345000" for e in private["events"])

    # the officer sends it back once …
    back = client.post(f"/v1/cases/{case_id}/community/confirm", json={"approve": False, "note": "照片看不出已清除"}).json()
    assert back["case"]["status"] == "community_open"
    assert client.post(url, **form()).status_code == 201
    # … then accepts: closed and off the map
    closed = client.post(f"/v1/cases/{case_id}/community/confirm", json={"approve": True}).json()
    assert closed["case"]["status"] == "closed" and closed["case"]["track"] == "community"
    assert not _on_map(client, slug, case_id)
    assert client.post(f"/v1/cases/{case_id}/community/confirm", json={"approve": True}).status_code == 409


def test_community_case_can_be_escalated_and_pending_can_be_dismissed(client, platform):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.0401, 121.1401)
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"})
    # escalation goes back through the review gate (退回 → 上報 EMIC with the case number)
    assert client.post(f"/v1/cases/{case_id}/transition", json={"status": "reported_emic"}).status_code == 400
    back = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "超出民眾可處理範圍"})
    assert back.status_code == 200 and back.json()["case"]["status"] == "pending_review"
    esc = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-ESC-1"})
    assert esc.status_code == 200 and esc.json()["case"]["track"] == "emic"

    other = _case(client, slug, 24.0501, 121.1501)
    gone = client.post(f"/v1/cases/{other}/review", json={"decision": "dismiss", "note": "重複通報"}).json()
    assert gone["case"]["status"] == "dismissed"
    assert client.get(f"/v1/public/platforms/{slug}/cases/{other}").status_code == 404
    assert not _on_map(client, slug, other)

    # the state machine still refuses shortcuts
    third = _case(client, slug, 24.0601, 121.1601)
    bad = client.post(f"/v1/cases/{third}/transition", json={"status": "closed"})
    assert bad.status_code == 400 and "community_open" in bad.json()["detail"]["allowed"]
    # 「allowed」 only lists what /transition itself accepts (上報 EMIC goes through the review gate)
    assert sorted(bad.json()["detail"]["allowed"]) == ["community_open", "dismissed"]
    assert client.post(f"/v1/cases/{third}/emic", json={"emic_status": "處理中"}).status_code == 409


def test_manual_promotion_goes_to_review(client, platform):
    slug = platform["slug"]
    one = client.post(f"/v1/public/platforms/{slug}/reports", json={
        "category": "trapped_person", "lat": 24.0701, "lon": 121.1701, "client_key": "solo"}).json()
    assert one["case_created"] is False
    case = client.post(f"/v1/platforms/{platform['id']}/clusters/{one['cluster_id']}/promote").json()
    assert case["status"] == "pending_review"
    events = client.get(f"/v1/cases/{case['id']}").json()["events"]
    assert any(e["event_type"] == "case.created" and "人工成案" in (e["note"] or "") for e in events)


def test_notifications_are_logged_and_subscribers_can_unsubscribe(client, platform):
    slug = platform["slug"]
    body = {"category": "flooding", "lat": 24.0801, "lon": 121.1801, "reporter_role": "citizen"}
    first = client.post(f"/v1/public/platforms/{slug}/reports", json={
        **body, "client_key": "n1", "reporter_email": "Sub@Example.com", "notify_opt_in": True}).json()
    # no SMTP: the wish is kept, but no e-mail is promised and the form does not offer one
    assert first["notify_opt_in"] is False and "Email" not in first["message"]
    assert client.get(f"/v1/public/platforms/{slug}").json()["email_notifications"] is False
    with SessionLocal() as db:
        assert db.get(Report, uuid.UUID(first["report_id"])).notify_opt_in is True
    second = client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": "n2"}).json()
    case_id = second["case_id"]
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"})

    logs = client.get(f"/v1/platforms/{platform['id']}/notifications").json()["items"]
    kinds = {(n["channel"], n["kind"], n["status"]) for n in logs}
    # no LINE group bound → staff pushes are skipped; no SMTP → e-mails simulated, never sent
    assert ("line", "new_report", "skipped") in kinds
    assert ("line", "review_needed", "skipped") in kinds
    progress = [n for n in logs if n["channel"] == "email" and n["kind"] == "case_progress"]
    assert progress and all(n["status"] == "simulated" for n in progress)
    assert all(n["recipient"] == "s***@example.com" for n in progress)
    assert len(progress) == 2  # 審核中, then 開放民眾協助

    with SessionLocal() as db:
        token = db.scalar(select(Report.notify_token).where(Report.id == uuid.UUID(first["report_id"])))
    assert token
    assert client.post("/v1/public/unsubscribe", params={"token": token}).status_code == 200
    assert client.post("/v1/public/unsubscribe", params={"token": throwaway.hex_text(20)}).status_code == 404
    client.post(f"/v1/cases/{case_id}/transition", json={"status": "closed"})
    with SessionLocal() as db:
        n = db.scalars(select(NotificationLog).where(NotificationLog.case_id == uuid.UUID(case_id),
                                                     NotificationLog.channel == "email")).all()
    assert len(n) == 2, "no e-mail after unsubscribing"


def test_progress_mail_is_confirmed_only_when_it_can_be_sent(client, platform, monkeypatch):
    from app.connectors import mailer

    monkeypatch.setattr(mailer, "is_configured", lambda: True)
    slug = platform["slug"]
    assert client.get(f"/v1/public/platforms/{slug}").json()["email_notifications"] is True
    body = {"category": "flooding", "lat": 24.0821, "lon": 121.1821, "reporter_role": "citizen"}
    asked = client.post(f"/v1/public/platforms/{slug}/reports", json={
        **body, "client_key": "pm1", "reporter_email": "asked@example.com", "notify_opt_in": True}).json()
    assert asked["case_created"] is False  # one reporter: no case yet, so nothing is mailed
    assert asked["notify_opt_in"] is True and "Email" in asked["message"]
    not_asked = client.post(f"/v1/public/platforms/{slug}/reports", json={
        **body, "lat": 24.0921, "client_key": "pm2", "reporter_email": "quiet@example.com"}).json()
    assert not_asked["notify_opt_in"] is False and "Email" not in not_asked["message"]


def test_the_reopen_email_does_not_read_like_a_new_case(client, platform, monkeypatch):
    """退回審核 still e-mails the subscribers (public-line behaviour), but a reporter
    who was just told 已結案 is not told the report 已成案 again."""
    from app.services import notification_service

    mails: list[dict] = []
    real = notification_service._deliver
    monkeypatch.setattr(notification_service, "_deliver",
                        lambda job: (mails.append(job) if job["channel"] == "email" else None) or real(job))
    slug = platform["slug"]
    body = {"category": "flooding", "lat": 24.0851, "lon": 121.1851, "reporter_role": "citizen"}
    client.post(f"/v1/public/platforms/{slug}/reports", json={
        **body, "client_key": "ro1", "reporter_email": "again@example.com", "notify_opt_in": True})
    case_id = client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": "ro2"}).json()["case_id"]
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-REOPEN"})
    client.post(f"/v1/cases/{case_id}/updates", json={"note": "鄰里已清除積水", "public": True})
    client.post(f"/v1/cases/{case_id}/transition", json={"status": "closed"})
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "積水未退 0912-555-666"}).status_code == 200

    assert [m["kind"] for m in mails] == ["case_progress"] * 4
    created, _, closed, reopened = (m["text"] for m in mails)
    # reaching the review gate for the first time keeps the original wording
    assert "您的通報已成案" in created and "退回" not in created
    assert "已處理完成並結案" in closed and "最新進度：鄰里已清除積水" in closed
    assert "退回重新審核" in reopened and "目前狀態：審核中" in reopened
    assert "已成案" not in reopened and "最新進度" not in reopened
    assert "積水未退" not in reopened and "0912-555-666" not in reopened  # the reason stays internal


def test_reopen_review_lets_the_officer_choose_again(client, platform):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.0801, 121.1801, category="road_collapse")
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-RE-1"})
    client.post(f"/v1/cases/{case_id}/emic", json={"status": "emic_processing"})

    # a reason is required: missing / empty fails validation, blank is refused by the service
    assert client.post(f"/v1/cases/{case_id}/reopen").status_code == 422
    assert client.post(f"/v1/cases/{case_id}/reopen", json={}).status_code == 422
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": ""}).status_code == 422
    blank = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": " \u3000\n "})
    assert blank.status_code == 409 and "退回原因" in blank.json()["detail"]
    assert client.get(f"/v1/cases/{case_id}").json()["case"]["status"] == "emic_processing"
    assert client.post(f"/v1/cases/{case_id}/transition", json={"status": "pending_review"}).status_code == 400
    back = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "審核選錯，應由民眾協助 0912-333-444"})
    assert back.status_code == 200, back.text
    c = back.json()["case"]
    assert c["status"] == "pending_review" and c["track"] is None and c["reviewed_at"] is None
    internal = client.get(f"/v1/cases/{case_id}").json()
    assert any("退回審核原因" in (e["note"] or "") and not e["public"] for e in internal["events"])
    public = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert "退回審核原因" not in str(public) and "0912-333-444" not in str(public)

    # choose again: community, then dismissed, then reopened once more
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).json()["case"]["track"] == "community"
    client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "重複通報"})
    gone = client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"}).json()["case"]
    assert gone["status"] == "dismissed" and not _on_map(client, slug, case_id)
    again = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "誤判不成案"}).json()["case"]
    assert again["status"] == "pending_review" and _on_map(client, slug, case_id)

    # a case still waiting for review has nothing to send back
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "x"}).status_code == 409


def test_a_closed_case_can_be_reopened_with_a_reason(client, platform):
    """Closed too early: 退回審核 also works on a closed case.
    It is back on the public map, the closing stamps are cleared, the EMIC case
    number survives, and /transition still cannot be used as a back door."""
    slug = platform["slug"]
    case_id = _case(client, slug, 24.0811, 121.1811, category="road_collapse")
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-CL-1"})
    closed = client.post(f"/v1/cases/{case_id}/emic", json={"status": "closed", "emic_status": "已處理完成"}).json()["case"]
    assert closed["status"] == "closed" and closed["closed_at"] and not _on_map(client, slug, case_id)
    steps = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()["progress"]
    assert [(p["key"], p["reached"]) for p in steps][-1] == ("closed", True) and steps[-1]["at"] and steps[-1]["current"]

    pending = client.post(f"/v1/cases/{case_id}/transition", json={"status": "pending_review"})
    assert pending.status_code == 400 and pending.json()["detail"]["allowed"] == []  # nothing /transition can do here
    assert client.post(f"/v1/cases/{case_id}/transition", json={"status": "reported_emic"}).status_code == 400
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "   "}).status_code == 409
    assert client.get(f"/v1/cases/{case_id}").json()["case"]["status"] == "closed"

    back = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "現場尚未處理完，結案過早"})
    assert back.status_code == 200, back.text
    c = back.json()["case"]
    assert c["status"] == "pending_review" and c["track"] is None
    assert c["closed_at"] is None and c["reviewed_at"] is None and c["emic_reported_at"] is None
    assert c["emic_case_no"] == "EMIC-CL-1"
    assert c["emic_status"] is None, "「已處理完成」 described the round that was undone"
    assert _on_map(client, slug, case_id)
    public = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert "案件退回重新審核" in [e["note"] for e in public["timeline"]]
    assert "結案過早" not in str(public)
    # the progress bar starts over: 已結案 is no longer reached and its old time is gone
    # (the closing itself stays in the timeline)
    steps = {p["key"]: p for p in public["progress"]}
    assert list(steps) == ["pending_review", "closed"]
    assert steps["pending_review"]["reached"] and steps["pending_review"]["current"]
    assert steps["closed"] == {**steps["closed"], "reached": False, "current": False, "at": None}
    assert "已結案" in [e["label"] for e in public["timeline"]]
    # and it can be decided again; only the new round shows on the bar
    again = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "EMIC-CL-2"}).json()["case"]
    assert again["status"] == "reported_emic" and again["emic_case_no"] == "EMIC-CL-2"
    steps = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()["progress"]
    assert [(p["key"], p["reached"], bool(p["at"])) for p in steps] == [
        ("pending_review", True, True), ("reported_emic", True, True),
        ("emic_processing", False, False), ("closed", False, False)]
    assert [p["key"] for p in steps if p["current"]] == ["reported_emic"]
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "改由民眾處理"}).status_code == 200
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).json()["case"]["status"] == "community_open"


def test_a_wrong_decision_can_be_undone_from_every_reviewed_status(client, platform):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.4001, 121.4001)
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "尚未審核"}).status_code == 409  # nothing to undo yet

    # dismissed by mistake → back to review, public again
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"})
    assert client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").status_code == 404
    back = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "點錯"})
    assert back.status_code == 200 and back.json()["case"]["status"] == "pending_review"
    assert back.json()["case"]["reviewed_at"] is None
    assert client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").status_code == 200

    # community by mistake → undo → EMIC, the EMIC number survives a later undo
    client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"})
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "應上報"}).json()["case"]["status"] == "pending_review"
    # 上報 EMIC only counts once the EMIC case number is filled in
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"}).status_code == 409
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic", "emic_case_no": "E-1"}).json()["case"]["status"] == "reported_emic"
    client.post(f"/v1/cases/{case_id}/emic", json={"status": "emic_processing"})
    closed = client.post(f"/v1/cases/{case_id}/emic", json={"status": "closed"}).json()["case"]
    assert closed["status"] == "closed" and not _on_map(client, slug, case_id)

    # closed too early → reopened, back on the map, and a new report at the spot joins the same case
    again = client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "結案過早"}).json()["case"]
    assert again["status"] == "pending_review" and again["emic_case_no"] == "E-1" and again["closed_at"] is None
    assert _on_map(client, slug, case_id)
    more = client.post(f"/v1/public/platforms/{slug}/reports", json={
        "category": "flooding", "lat": 24.4001, "lon": 121.4001, "client_key": f"k-{uuid.uuid4().hex}"}).json()
    assert more["case_id"] == case_id
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).json()["case"]["status"] == "community_open"
    # the public timeline says the case went back to review; the reason stays internal
    public = client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()
    assert [e["note"] for e in public["timeline"]].count("案件退回重新審核") == 3
    assert "點錯" not in str(public) and "結案過早" not in str(public)
    internal = [e for e in client.get(f"/v1/cases/{case_id}").json()["events"] if not e["public"]]
    assert any(e["note"] == "退回審核原因：點錯" for e in internal)
