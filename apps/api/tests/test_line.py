"""LINE group binding through the signed webhook, and staff pushes to the
bound group (needs a live database; LINE itself is never contacted)."""
from __future__ import annotations

import base64
import hashlib
import hmac
import json
import secrets
import time
import uuid

from app.connectors import line
from app.core.config import settings
from tests import throwaway

# generated per run so the value is never a literal in the repository
SECRET = throwaway.opaque("line-channel")


def _signed(body: dict) -> tuple[bytes, dict]:
    # LINE stamps every event with its time and a unique id
    for ev in body.get("events", []):
        ev.setdefault("timestamp", int(time.time() * 1000))
        ev.setdefault("webhookEventId", "01TEST" + uuid.uuid4().hex)
    raw = json.dumps(body).encode("utf-8")
    sig = base64.b64encode(hmac.new(SECRET.encode(), raw, hashlib.sha256).digest()).decode()
    return raw, {"X-Line-Signature": sig, "Content-Type": "application/json"}


def _group_id() -> str:
    # a valid LINE group id shape (C + 32 hex); the 0000 prefix marks test rows
    return "C0000" + uuid.uuid4().hex[:28]


def test_signature_verification_unit(monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", SECRET)
    raw, headers = _signed({"events": []})
    assert line.verify_signature(raw, headers["X-Line-Signature"])
    assert not line.verify_signature(raw + b" ", headers["X-Line-Signature"])
    assert not line.verify_signature(raw, None)


def test_webhook_rejects_unsigned_and_unconfigured(client, monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", "")
    assert client.post("/v1/line/webhook", content=b"{}").status_code == 503
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", SECRET)
    assert client.post("/v1/line/webhook", content=b"{}", headers={"X-Line-Signature": "bogus"}).status_code == 401


def test_bind_code_in_group_binds_platform_and_staff_push_goes_there(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", SECRET)
    status = client.get(f"/v1/platforms/{platform['id']}/line").json()
    code = status["bind_code"]
    assert status["bound"] is False and len(code) == 6
    group = _group_id()

    raw, headers = _signed({"events": [{"type": "join", "source": {"type": "group", "groupId": group}, "replyToken": "r1"}]})
    assert client.post("/v1/line/webhook", content=raw, headers=headers).json() == {"handled": 1}
    raw, headers = _signed({"events": [{"type": "message", "source": {"type": "group", "groupId": group},
                                        "replyToken": "r2", "message": {"type": "text", "text": "綁定 WRONG1"}}]})
    assert client.post("/v1/line/webhook", content=raw, headers=headers).json() == {"handled": 0}
    raw, headers = _signed({"events": [{"type": "message", "source": {"type": "group", "groupId": group},
                                        "replyToken": "r3", "message": {"type": "text", "text": f"綁定 {code.lower()}"}}]})
    assert client.post("/v1/line/webhook", content=raw, headers=headers).json() == {"handled": 1}
    bound = client.get(f"/v1/platforms/{platform['id']}/line").json()
    assert bound["bound"] is True and bound["group_id_masked"].startswith(group[:8])

    # with a token configured, a new report is pushed to exactly that group
    pushed: list[tuple[str, str]] = []
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    monkeypatch.setattr(line, "push_text", lambda to, text: pushed.append((to, text)) or "req-1")
    import threading

    class _Inline:  # run the worker inline so the test sees the push
        def __init__(self, target=None, args=(), **_):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(threading, "Thread", _Inline)
    client.post(f"/v1/public/platforms/{platform['slug']}/reports", json={
        "category": "landslide", "lat": 24.2001, "lon": 121.2001, "client_key": "line-1", "description": "邊坡滑落"})
    assert pushed and pushed[0][0] == group and "新災情通報" in pushed[0][1] and "/console/platforms/" in pushed[0][1]
    logs = client.get(f"/v1/platforms/{platform['id']}/notifications").json()["items"]
    assert any(n["channel"] == "line" and n["status"] == "sent" for n in logs)

    # leaving the group unbinds it
    raw, headers = _signed({"events": [{"type": "leave", "source": {"type": "group", "groupId": group}}]})
    client.post("/v1/line/webhook", content=raw, headers=headers)
    assert client.get(f"/v1/platforms/{platform['id']}/line").json()["bound"] is False


def test_manual_bind_validates_group_id(client, platform):
    assert client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": "not-a-group-id"}).status_code == 422
    group = _group_id()
    ok = client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": group})
    assert ok.status_code == 200 and ok.json()["bound"] is True
    test = client.post(f"/v1/platforms/{platform['id']}/line/test").json()
    assert test["result"] == "simulated"  # no token in tests: logged, never sent
    assert client.delete(f"/v1/platforms/{platform['id']}/line").json()["bound"] is False


def test_status_names_the_bot_and_test_message_reports_what_line_answered(client, platform, monkeypatch):
    from app.connectors.base import ConnectorError

    # no key: nothing to check, nothing to name
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "")
    st = client.get(f"/v1/platforms/{platform['id']}/line").json()
    assert st["token_configured"] is False and st["token_valid"] is None and st["bot_name"] is None

    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    monkeypatch.setattr(line, "bot_info", lambda **_: {"ok": True, "name": "南投災情通報", "basic_id": "@nantou",
                                                        "picture_url": None, "quota_limit": 200, "quota_used": 12})
    st = client.get(f"/v1/platforms/{platform['id']}/line").json()
    assert st["token_valid"] is True and st["bot_name"] == "南投災情通報" and st["bot_basic_id"] == "@nantou"
    assert st["quota_limit"] == 200 and st["quota_used"] == 12

    monkeypatch.setattr(line, "bot_info", lambda **_: {"ok": False, "error": "LINE 回應 401：Authentication failed"})
    st = client.get(f"/v1/platforms/{platform['id']}/line").json()
    assert st["token_valid"] is False and "401" in st["token_error"]

    # unbound: the test button says so instead of pretending
    assert client.post(f"/v1/platforms/{platform['id']}/line/test").json()["result"] == "skipped"
    group = _group_id()
    client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": group})

    pushed: list[str] = []
    monkeypatch.setattr(line, "push_text", lambda to, text: pushed.append(to) or "req-9")
    ok = client.post(f"/v1/platforms/{platform['id']}/line/test").json()
    assert ok["result"] == "sent" and pushed == [group]

    def refuse(to, text):
        raise ConnectorError("LINE 推播失敗（400）：The bot is not a member of the group")

    monkeypatch.setattr(line, "push_text", refuse)
    bad = client.post(f"/v1/platforms/{platform['id']}/line/test").json()
    assert bad["result"] == "failed" and "not a member" in bad["detail"]
    logs = client.get(f"/v1/platforms/{platform['id']}/notifications").json()["items"]
    assert {n["status"] for n in logs if n["kind"] == "test"} >= {"skipped", "sent", "failed"}
    client.delete(f"/v1/platforms/{platform['id']}/line")


def test_bot_info_is_cached_and_survives_a_missing_quota(monkeypatch):
    from app.connectors.base import ConnectorError

    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "")
    assert line.bot_info(force=True) is None
    calls: list[str] = []

    def fake_get(url):
        calls.append(url)
        if url.endswith("/info"):
            return {"displayName": "Bot", "basicId": "@bot"}
        raise ConnectorError("LINE 回應 403")

    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", "tok-" + secrets.token_hex(4))
    monkeypatch.setattr(line, "_get", fake_get)
    info = line.bot_info(force=True)
    assert info["ok"] is True and info["name"] == "Bot" and info["quota_limit"] is None
    n = len(calls)
    assert line.bot_info() == info and len(calls) == n  # served from cache


def test_individuals_subscribe_in_a_one_to_one_chat_alongside_the_group(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "LINE_CHANNEL_SECRET", SECRET)
    pid = platform["id"]
    code = client.get(f"/v1/platforms/{pid}/line").json()["bind_code"]
    user, other = "U0000" + uuid.uuid4().hex[:28], "U0000" + uuid.uuid4().hex[:28]

    def say(uid, text, etype="message"):
        ev = {"type": etype, "source": {"type": "user", "userId": uid}, "replyToken": "r"}
        if etype == "message":
            ev["message"] = {"type": "text", "text": text}
        raw, headers = _signed({"events": [ev]})
        return client.post("/v1/line/webhook", content=raw, headers=headers).json()["handled"]

    assert say(user, "你好") == 0 and say(user, "綁定 WRONG1") == 0
    assert say(user, f"綁定 {code}") == 1 and say(user, f"綁定 {code}") == 1  # idempotent
    assert say(other, code.lower()) == 1  # the code alone is enough
    st = client.get(f"/v1/platforms/{pid}/line").json()
    assert st["bound"] is True and st["group_bound"] is False and len(st["users"]) == 2
    assert user not in json.dumps(st)  # the raw LINE id never reaches the page

    group = _group_id()
    client.put(f"/v1/platforms/{pid}/line", json={"group_id": group})
    # the platform detail every console role may read carries none of the LINE
    # settings: no raw ids, no group id, no bind code
    page = client.get(f"/v1/platforms/{pid}").json()
    assert not [k for k in page["configuration"] if k.startswith("line_")]
    assert page["configuration"]["cluster_policy"] and page["configuration"]["map"]
    text = json.dumps(page)
    assert user not in text and other not in text and group not in text
    # … and a platform update cannot plant recipients or replace the code
    planted = "U9999" + uuid.uuid4().hex[:28]
    # (keys outside the short list of editable ones are refused outright)
    refused = client.patch(f"/v1/platforms/{pid}", json={"configuration": {
        "line_bind_code": "AAAAAA", "line_users": [{"id": planted, "name": "x"}], "note": "kept"}})
    assert refused.status_code == 422
    edit = client.patch(f"/v1/platforms/{pid}", json={"configuration": {"note": "kept"}})
    assert edit.status_code == 200 and edit.json()["configuration"].get("note") == "kept"
    st = client.get(f"/v1/platforms/{pid}/line").json()
    assert st["bind_code"] == code and len(st["users"]) == 2 and st["group_bound"] is True
    pushed: list[str] = []
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    monkeypatch.setattr(line, "push_text", lambda to, text: pushed.append(to) or "req")
    monkeypatch.setattr(line, "bot_info", lambda **_: {"ok": True})
    import threading

    class _Inline:
        def __init__(self, target=None, args=(), **_):
            self.target, self.args = target, args

        def start(self):
            self.target(*self.args)

    monkeypatch.setattr(threading, "Thread", _Inline)
    client.post(f"/v1/public/platforms/{platform['slug']}/reports", json={
        "category": "landslide", "lat": 24.3001, "lon": 121.3001, "client_key": "line-u1", "description": "落石"})
    assert sorted(pushed) == sorted([group, user, other])
    pushed.clear()
    test = client.post(f"/v1/platforms/{pid}/line/test").json()
    assert test["result"] == "sent" and test["total"] == 3 and len(pushed) == 3

    # the person opts out; the administrator removes the other; blocking also unsubscribes
    assert say(user, "取消綁定") == 1
    st = client.get(f"/v1/platforms/{pid}/line").json()
    assert len(st["users"]) == 1
    assert client.delete(f"/v1/platforms/{pid}/line/users/nope").status_code == 404
    assert client.delete(f"/v1/platforms/{pid}/line/users/{st['users'][0]['key']}").json()["users"] == []
    say(other, f"綁定 {code}")
    assert say(other, "", etype="unfollow") == 1
    st = client.get(f"/v1/platforms/{pid}/line").json()
    assert st["users"] == [] and st["group_bound"] is True
    client.delete(f"/v1/platforms/{pid}/line")
