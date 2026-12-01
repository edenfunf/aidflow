"""LINE binding code: short-lived, used up by a group binding, never a way to
take a binding over, throttled, and replay-proof — needs a live database; LINE
itself is never contacted."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid
from datetime import datetime, timedelta, timezone

import pytest
from sqlalchemy import select

from app.connectors import line
from app.core.config import Settings, settings
from app.db.database import SessionLocal
from app.db.models import EventOutbox, Platform, User
from app.services import auth_service, line_service
from tests import throwaway

SECRET = throwaway.opaque("line-channel")
PASSWORD = throwaway.strong()


def _group_id() -> str:
    return "C0000" + uuid.uuid4().hex[:28]  # the 0000 prefix marks test rows (conftest removes them)


def _user_id() -> str:
    return "U0000" + uuid.uuid4().hex[:28]


def _post(client, events: list[dict]) -> int:
    # LINE stamps every event with its time and a unique id
    events = [{"timestamp": int(time.time() * 1000), "webhookEventId": "01TEST" + uuid.uuid4().hex, **ev} for ev in events]
    raw = json.dumps({"events": events}).encode("utf-8")
    sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    resp = client.post("/v1/line/webhook", content=raw, headers={"X-Line-Signature": sig, "Content-Type": "application/json"})
    assert resp.status_code == 200, resp.text
    return resp.json()["handled"]


def _group_says(client, group: str, text_: str, **extra) -> int:
    return _post(client, [{"type": "message", "source": {"type": "group", "groupId": group}, "replyToken": "r",
                           "message": {"type": "text", "text": text_}, **extra}])


def _user_says(client, user: str, text_: str, **extra) -> int:
    return _post(client, [{"type": "message", "source": {"type": "user", "userId": user}, "replyToken": "r",
                           "message": {"type": "text", "text": text_}, **extra}])


def _status(client, platform: dict) -> dict:
    return client.get(f"/v1/platforms/{platform['id']}/line").json()


def _config(platform: dict) -> dict:
    with SessionLocal() as db:
        return dict(db.get(Platform, uuid.UUID(platform["id"])).configuration or {})


def _set_config(platform: dict, **values) -> None:
    with SessionLocal() as db:
        row = db.get(Platform, uuid.UUID(platform["id"]))
        line_service._set_config(row, **values)
        db.commit()


@pytest.fixture(autouse=True)
def _line(monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", SECRET)
    monkeypatch.setattr(settings, "LINE_BIND_MAX_FAILED_ATTEMPTS", 5)
    monkeypatch.setattr(settings, "LINE_WEBHOOK_MAX_AGE_MINUTES", 10)
    line_service.reset_guards()
    yield
    line_service.reset_guards()


@pytest.fixture()
def replies(monkeypatch):
    """What the bot would have answered (a LINE token is "configured", nothing is sent)."""
    said: list[str] = []
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    monkeypatch.setattr(line, "reply_text", lambda token, text_: said.append(text_))
    monkeypatch.setattr(line, "bot_info", lambda **_: {"ok": True})
    monkeypatch.setattr(line, "display_name", lambda user_id: "測試人員")
    return said


def test_code_expires_and_the_settings_page_then_shows_a_new_one(client, platform, monkeypatch):
    assert Settings.model_fields["LINE_BIND_CODE_MINUTES"].default == 30
    monkeypatch.setattr(settings, "LINE_BIND_CODE_MINUTES", 30)
    st = _status(client, platform)
    code = st["bind_code"]
    expires = datetime.fromisoformat(st["bind_code_expires_at"])
    assert st["bind_code_minutes"] == 30
    assert timedelta(minutes=29) < expires - datetime.now(timezone.utc) <= timedelta(minutes=30)
    assert _status(client, platform)["bind_code"] == code            # stable while valid (the page polls)

    _set_config(platform, line_bind_code_expires_at=(datetime.now(timezone.utc) - timedelta(seconds=1)).isoformat())
    group, user = _group_id(), _user_id()
    assert _group_says(client, group, f"綁定 {code}") == 0             # expired: neither a group …
    assert _user_says(client, user, f"綁定 {code}") == 0               # … nor a person can use it
    st2 = _status(client, platform)
    assert st2["bound"] is False and st2["bind_code"] != code and len(st2["bind_code"]) == 6
    assert _group_says(client, group, f"綁定 {st2['bind_code']}") == 1
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_code_issued_before_codes_expired_is_not_honoured(client, platform):
    """Codes stored by an earlier version have no expiry (and were readable by
    every console account): they stop working with this release."""
    _set_config(platform, line_bind_code="LEGACY", line_bind_code_expires_at=None)
    assert _group_says(client, _group_id(), "綁定 LEGACY") == 0
    assert _user_says(client, _user_id(), "LEGACY") == 0
    st = _status(client, platform)
    assert st["bound"] is False and st["bind_code"] != "LEGACY" and st["bind_code_expires_at"]


def test_group_binding_uses_the_code_up(client, platform):
    code = _status(client, platform)["bind_code"]
    group = _group_id()
    assert _group_says(client, group, f"綁定 {code}") == 1
    assert "line_bind_code" not in _config(platform)                  # gone the moment it was used in a group chat
    # anyone who read it in the group's history gets nowhere
    assert _user_says(client, _user_id(), f"綁定 {code}") == 0
    assert _group_says(client, _group_id(), f"綁定 {code}") == 0
    st = _status(client, platform)
    assert st["group_bound"] is True and st["users"] == [] and st["bind_code"] != code
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_a_code_cannot_take_an_existing_binding_over(client, platform, replies):
    county = _group_id()
    assert _group_says(client, county, f"綁定 {_status(client, platform)['bind_code']}") == 1
    fresh = _status(client, platform)["bind_code"]
    intruder = _group_id()
    assert _group_says(client, intruder, f"綁定 {fresh}") == 0         # used to replace the county's group silently
    st = _status(client, platform)
    assert st["group_bound"] is True and st["group_id_masked"].startswith(county[:8])
    assert st["bind_code"] == fresh                                    # a refused attempt does not burn the code
    assert "已綁定另一個群組" in replies[-1] and "解除" in replies[-1]

    # the other direction: a group that serves one platform is not moved to another by a code
    other = client.post("/v1/platforms", json={"name": f"測試平台-{secrets.token_hex(3)}", "hazards": ["flood"],
                                               "county": "南投縣", "publish": True}).json()
    assert _group_says(client, county, f"綁定 {_status(client, other)['bind_code']}") == 0
    assert _status(client, other)["bound"] is False and _status(client, platform)["group_bound"] is True
    assert "本群組已綁定其他災害平台" in replies[-1]

    # the settings page (a signed-in manage_line holder) can still replace the group deliberately
    assert client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": intruder}).json()["group_id_masked"].startswith(intruder[:8])
    # … and after unbinding, the chat works again
    client.delete(f"/v1/platforms/{platform['id']}/line")
    assert _group_says(client, county, f"綁定 {_status(client, platform)['bind_code']}") == 1
    client.delete(f"/v1/platforms/{platform['id']}/line")
    # the same group repeating its own valid code is not an error
    again = _status(client, platform)["bind_code"]
    assert _group_says(client, county, f"綁定 {again}") == 1 and _group_says(client, county, f"綁定 {_status(client, platform)['bind_code']}") == 1
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_several_officers_subscribe_with_the_code_on_the_page(client, platform):
    code = _status(client, platform)["bind_code"]
    officers = [_user_id() for _ in range(4)]
    assert [_user_says(client, u, f"綁定 {code}") for u in officers] == [1, 1, 1, 1]
    st = _status(client, platform)
    assert len(st["users"]) == 4 and st["bind_code"] == code           # individual subscriptions do not use it up
    events = []
    with SessionLocal() as db:
        events = db.scalars(select(EventOutbox).where(EventOutbox.event_type == "line.user_bound",
                                                      EventOutbox.payload["platform_id"].astext == platform["id"])).all()
    assert len(events) == 4
    for u in officers:
        assert _user_says(client, u, "取消綁定") == 1
    assert _status(client, platform)["users"] == []


def test_wrong_codes_are_throttled_per_sender(client, platform, replies):
    code = _status(client, platform)["bind_code"]
    guesser, bystander = _user_id(), _user_id()
    for i in range(settings.LINE_BIND_MAX_FAILED_ATTEMPTS):
        assert _user_says(client, guesser, f"綁定 WRONG{i}") == 0
    assert replies.count(line_service._WRONG_CODE) == settings.LINE_BIND_MAX_FAILED_ATTEMPTS - 1
    assert replies[-1] == line_service._TOO_MANY                       # told once …
    n = len(replies)
    assert _user_says(client, guesser, "綁定 WRONG9") == 0
    assert _user_says(client, guesser, f"綁定 {code}") == 0             # … then even the right code is ignored
    assert len(replies) == n and _status(client, platform)["users"] == []
    assert _user_says(client, bystander, f"綁定 {code}") == 1           # other people are not affected
    assert _user_says(client, bystander, "取消綁定") == 1

    # a bare 6-character message in a 1:1 chat is a guess too (the code alone is accepted there)
    line_service.reset_guards()
    chatty = _user_id()
    for word in ("thanks", "please", "abc123", "zzzzzz", "qwerty", "000000", "111111"):
        _user_says(client, chatty, word)
    assert _user_says(client, chatty, code) == 0
    # a group: ordinary 6-letter chatter is not counted, 「綁定 …」 with a wrong code is
    line_service.reset_guards()
    group = _group_id()
    for word in ("thanks", "please", "abc123", "zzzzzz", "qwerty", "monday", "friday"):
        assert _group_says(client, group, word) == 0
    assert _group_says(client, group, f"綁定 {code}") == 1
    client.delete(f"/v1/platforms/{platform['id']}/line")
    line_service.reset_guards()
    group = _group_id()
    for i in range(settings.LINE_BIND_MAX_FAILED_ATTEMPTS):
        _group_says(client, group, f"綁定 WRONG{i}")
    assert _group_says(client, group, f"綁定 {_status(client, platform)['bind_code']}") == 0
    assert _status(client, platform)["bound"] is False


def test_old_or_repeated_webhook_events_are_not_processed(client, platform):
    now_ms = int(time.time() * 1000)
    code = _status(client, platform)["bind_code"]
    group = _group_id()
    stale = now_ms - (settings.LINE_WEBHOOK_MAX_AGE_MINUTES * 60 + 30) * 1000
    assert _group_says(client, group, f"綁定 {code}", timestamp=stale, webhookEventId="01TESTSTALE" + uuid.uuid4().hex) == 0
    assert _status(client, platform)["bound"] is False
    assert _group_says(client, group, f"綁定 {code}", timestamp=now_ms + 3_600_000) == 0   # a clock an hour ahead is not LINE

    event_id = "01TEST" + uuid.uuid4().hex
    event = {"type": "message", "source": {"type": "group", "groupId": group}, "replyToken": "r",
             "message": {"type": "text", "text": f"綁定 {code}"}, "timestamp": now_ms, "webhookEventId": event_id}
    assert _post(client, [event]) == 1
    # the administrator unbinds; the captured request is sent again (signature still valid)
    client.delete(f"/v1/platforms/{platform['id']}/line")
    _set_config(platform, line_bind_code=code,
                line_bind_code_expires_at=(datetime.now(timezone.utc) + timedelta(minutes=5)).isoformat())
    assert _post(client, [event]) == 0
    assert _status(client, platform)["bound"] is False
    # a replayed "leave" cannot knock a live binding off either
    assert _post(client, [{**event, "webhookEventId": "01TEST" + uuid.uuid4().hex}]) == 1
    leave = {"type": "leave", "source": {"type": "group", "groupId": group}, "timestamp": stale,
             "webhookEventId": "01TEST" + uuid.uuid4().hex}
    assert _post(client, [leave]) == 0 and _status(client, platform)["group_bound"] is True
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_malformed_event_lists_are_ignored_not_fatal(client, platform):
    for body in ({"events": "nope"}, {"events": [1, "x", None, []]}, {"events": [{"type": "message", "source": "x"}]},
                 {"events": [{"type": "message", "source": {"type": "user", "userId": _user_id()}, "message": "text"}]},
                 {"events": [{"type": "message", "source": {"type": "group", "groupId": _group_id()}, "message": None}]},
                 {"events": [{"type": "message", "source": {"type": "group", "groupId": 5}, "message": {"type": "text", "text": "綁定 AAAAAA"}}]},
                 {"events": [{"type": "message", "source": {"type": "group", "groupId": _group_id()}, "message": {"type": "text", "text": 123456}}]},
                 {"events": [{"type": "message", "source": {"type": "user", "userId": _user_id()}, "message": {"type": "text", "text": ["綁定"]}}]},
                 {"events": [{"type": "message", "source": {"type": "user", "userId": _user_id()}, "replyToken": 7,
                              "message": {"type": "text", "text": "綁定 AAAAAA"}, "timestamp": "yesterday", "webhookEventId": 5}]}):
        raw = json.dumps(body).encode()
        sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
        resp = client.post("/v1/line/webhook", content=raw, headers={"X-Line-Signature": sig})
        assert resp.status_code == 200 and resp.json() == {"handled": 0}, (body, resp.text)


def test_signed_body_the_parser_cannot_read_is_a_client_error(client, platform):
    for raw in (b"[" * 20000, b'{"events":' + b"[" * 20000, b"{", b"\xff\xfe", b"[]", b"1" * 5000):
        sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
        resp = client.post("/v1/line/webhook", content=raw, headers={"X-Line-Signature": sig})
        assert resp.status_code == 400 and resp.json()["detail"] == "invalid body", (raw[:20], resp.status_code, resp.text)


def test_regenerating_the_code_is_audited_and_readers_do_not_cause_one(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)

    def make(role):
        with SessionLocal() as db:
            return auth_service.create_user(db, username=f"test-{role}-{uuid.uuid4().hex[:8]}", display_name=f"測試{role}",
                                            role=role, password=PASSWORD, actor="pytest", must_change_password=False)

    def headers(user: User) -> dict:
        token = client.post("/v1/auth/login", json={"username": user.username, "password": PASSWORD}).json()["token"]
        return {"Authorization": f"Bearer {token}"}

    officer, supervisor = make("officer"), make("supervisor")
    # an officer (no manage_line) sees no code — and looking does not make the server issue one
    seen = client.get(f"/v1/platforms/{platform['id']}/line", headers=headers(officer)).json()
    assert seen["bind_code"] is None and seen["bind_code_expires_at"] is None
    assert "line_bind_code" not in _config(platform)
    hs = headers(supervisor)
    first = client.get(f"/v1/platforms/{platform['id']}/line", headers=hs).json()["bind_code"]
    new = client.post(f"/v1/platforms/{platform['id']}/line/code", headers=hs).json()["bind_code"]
    assert first and new and new != first
    with SessionLocal() as db:
        events = db.scalars(select(EventOutbox).where(EventOutbox.event_type == "line.code_regenerated",
                                                      EventOutbox.payload["platform_id"].astext == platform["id"])).all()
    assert len(events) == 1 and events[0].payload["by"] == supervisor.display_name
    assert new not in str(events[0].payload)                         # the code itself is not written to the audit log
    assert client.post(f"/v1/platforms/{platform['id']}/line/code", headers=headers(officer)).status_code == 403


def test_join_message_names_both_roles_that_can_bind(client, replies):
    group = _group_id()
    assert _post(client, [{"type": "join", "source": {"type": "group", "groupId": group}, "replyToken": "r"}]) == 1
    assert "系統管理者或業務主管" in replies[-1] and "綁定" in replies[-1]


def test_group_removal_of_the_bot_is_audited(client, platform):
    group = _group_id()
    assert _group_says(client, group, f"綁定 {_status(client, platform)['bind_code']}") == 1
    assert _post(client, [{"type": "leave", "source": {"type": "group", "groupId": group}}]) == 1
    assert _status(client, platform)["bound"] is False
    with SessionLocal() as db:
        events = db.scalars(select(EventOutbox).where(EventOutbox.event_type == "line.group_unbound",
                                                      EventOutbox.payload["platform_id"].astext == platform["id"])).all()
    assert events and events[-1].payload["by"] == "LINE 群組移除機器人"


def _signed_post(client, raw: bytes):
    sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    return client.post("/v1/line/webhook", content=raw, headers={"X-Line-Signature": sig})


def test_odd_timestamps_and_ids_are_ignored_not_fatal(client, platform):
    """A correctly signed body with an infinite timestamp or a lone surrogate in
    an id used to be a 500; a timestamp that is not a number skipped the age check."""
    code = _status(client, platform)["bind_code"]
    group, now_ms = _group_id(), int(time.time() * 1000)
    bind = {"type": "message", "source": {"type": "group", "groupId": group}, "replyToken": "r",
            "message": {"type": "text", "text": f"綁定 {code}"}}
    good = {"timestamp": now_ms, "webhookEventId": "01TEST" + uuid.uuid4().hex}
    bodies = [json.dumps({"events": [{**bind, **extra}]}).encode() for extra in (
        {}, {"timestamp": now_ms}, {"webhookEventId": good["webhookEventId"]},
        {**good, "timestamp": str(now_ms)}, {**good, "timestamp": None}, {**good, "timestamp": True},
        {**good, "timestamp": float("inf")}, {**good, "timestamp": float("nan")}, {**good, "timestamp": 10 ** 400},
        {**good, "webhookEventId": ""}, {**good, "webhookEventId": 7})]
    bodies.append(b'{"events":[{"type":"join","timestamp":1e999,"webhookEventId":"x"}]}')
    for etype in ("join", "leave", "message"):
        for bad_id in ("C\\ud800", "C" + "0" * 31, "c" + "0" * 32, group + "\\n", "C" * 5000):
            bodies.append(('{"events":[{"type":"%s","source":{"type":"group","groupId":"%s"},"timestamp":%d,"webhookEventId":"%s",'
                           '"message":{"type":"text","text":"綁定 %s"}}]}' % (etype, bad_id, now_ms, uuid.uuid4().hex, code)).encode())
            bodies.append(('{"events":[{"type":"%s","source":{"type":"user","userId":"%s"},"timestamp":%d,"webhookEventId":"%s",'
                           '"message":{"type":"text","text":"綁定 %s"}}]}' % (etype, bad_id, now_ms, uuid.uuid4().hex, code)).encode())
    for raw in bodies:
        resp = _signed_post(client, raw)
        assert resp.status_code == 200 and resp.json() == {"handled": 0}, (raw[:200], resp.text)
    assert _status(client, platform)["bound"] is False


def test_an_event_that_failed_is_processed_when_line_delivers_it_again(client, platform, monkeypatch):
    code = _status(client, platform)["bind_code"]
    event = {"type": "message", "source": {"type": "group", "groupId": _group_id()}, "replyToken": "r",
             "message": {"type": "text", "text": f"綁定 {code}"}, "timestamp": int(time.time() * 1000),
             "webhookEventId": "01TEST" + uuid.uuid4().hex}
    raw = json.dumps({"events": [event]}).encode()

    def broken(*_a, **_k):
        raise RuntimeError("the database went away")

    with monkeypatch.context() as patch:
        patch.setattr(line_service, "bind_group", broken)
        assert _signed_post(client, raw).status_code == 500
    assert _signed_post(client, raw).json() == {"handled": 1}          # used to be taken for a replay
    assert _signed_post(client, raw).json() == {"handled": 0}
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_moving_a_group_between_platforms_keeps_both_settings_documents(client, platform):
    group = _group_id()
    client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": group})
    other = client.post("/v1/platforms", json={"name": f"測試平台-{secrets.token_hex(3)}", "hazards": ["flood"],
                                               "county": "南投縣", "publish": True}).json()
    client.patch(f"/v1/platforms/{platform['id']}", json={"configuration": {"note": "kept"}})
    client.put(f"/v1/platforms/{other['id']}/line", json={"group_id": group})
    assert _status(client, other)["group_bound"] is True and _status(client, platform)["group_bound"] is False
    assert _config(platform)["note"] == "kept"
    client.delete(f"/v1/platforms/{other['id']}/line")
