"""Access control, authentication, privacy and configuration safety — needs a
live database.

Tests share the developer database, so every row they create carries the
``test-`` / 測試平台 markers that conftest removes at the end of the session.
"""
from __future__ import annotations

import io
import os
import secrets
import smtplib
import struct
# starts this project's own main.py with fixed arguments (boot test)
import subprocess  # nosec B404
import sys
import threading
import uuid
import zlib
from datetime import datetime, timedelta, timezone
from pathlib import Path

import pytest
from sqlalchemy import delete, func, select, text

from app.core.config import Settings, settings
from app.db import crypto
from app.db.database import SessionLocal, engine
from app.db.models import EventOutbox, IncidentCase, NotificationLog, Platform, Report, ReportPhoto, User
from app.services import (
    auth_service,
    case_service,
    media_service,
    notification_service,
    platform_service,
    privacy_service,
)
from app.services.case_service import CaseActionError
from app.services.demo_seed_service import DEMO_MARKER as BUILT_IN_DEMO_MARK
from app.utils import pii_audit
from tests import throwaway

# generated per run: no literal here reads as a credential
PASSWORD = throwaway.strong()
NEW_PASSWORD = throwaway.strong()
# deliberately unusable as passwords (too short for any policy)
WEAK_INITIAL = throwaway.too_short()
WEAK_BOOT = throwaway.too_short()
# risky numbers for settings whose names merely contain "TOKEN" / "PASSWORD"
TEN_YEARS_IN_HOURS = 24 * 365 * 10
FOUR_CHARACTERS = 4
API_DIR = Path(__file__).resolve().parents[1]


# ── helpers ───────────────────────────────────────────────────────────────
def _make_user(role: str, *, must_change: bool = False) -> User:
    with SessionLocal() as db:
        return auth_service.create_user(db, username=f"test-{role}-{uuid.uuid4().hex[:8]}", display_name=f"測試{role}",
                                        role=role, password=PASSWORD, actor="pytest", must_change_password=must_change)


def _login(client, username: str, password: str = PASSWORD):
    return client.post("/v1/auth/login", json={"username": username, "password": password})


def _headers(client, user: User, password: str = PASSWORD) -> dict:
    resp = _login(client, user.username, password)
    assert resp.status_code == 200, resp.text
    return {"Authorization": f"Bearer {resp.json()['token']}"}


def _events(event_type: str, **payload_equals) -> list[EventOutbox]:
    with SessionLocal() as db:
        q = select(EventOutbox).where(EventOutbox.event_type == event_type)
        for key, value in payload_equals.items():
            q = q.where(EventOutbox.payload[key].astext == str(value))
        return list(db.scalars(q.order_by(EventOutbox.created_at.asc())).all())


def _png() -> bytes:
    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)
    return (b"\x89PNG\r\n\x1a\n" + chunk(b"IHDR", struct.pack(">IIBBBBB", 1, 1, 8, 2, 0, 0, 0))
            + chunk(b"IDAT", zlib.compress(b"\x00\x00\xff\x00")) + chunk(b"IEND", b""))


def _report(client, slug: str, **over) -> dict:
    body = {"category": "flooding", "lat": 24.05, "lon": 121.15, "description": "積水", "reporter_role": "citizen",
            "client_key": f"k-{uuid.uuid4().hex}", **over}
    resp = client.post(f"/v1/public/platforms/{slug}/reports", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _case(client, slug: str, lat: float, lon: float, **over) -> str:
    _report(client, slug, lat=lat, lon=lon, **over)
    second = _report(client, slug, lat=lat, lon=lon)
    assert second["case_created"], second
    return second["case_id"]


def _new_platform(client, **over) -> dict:
    body = {"name": f"測試平台-{os.urandom(3).hex()}", "hazards": ["flood"], "county": "南投縣", "towns": ["埔里鎮"],
            "publish": True, **over}
    resp = client.post("/v1/platforms", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _exists(platform_id: str) -> bool:
    with SessionLocal() as db:
        return db.get(Platform, uuid.UUID(platform_id)) is not None


class _Inline:
    """Stand-in for threading.Thread: run the notification worker inline."""

    def __init__(self, target=None, args=(), **_):
        self.target, self.args = target, args

    def start(self):
        self.target(*self.args)


@pytest.fixture()
def auth_on(monkeypatch):
    monkeypatch.setattr(settings, "AUTH_REQUIRED", True)
    yield


@pytest.fixture(autouse=True)
def _clean_guards():
    auth_service._shadow.clear()
    pii_audit.reset()
    notification_service.reset_mail_caps()
    yield
    auth_service._shadow.clear()


# ══ login: no account enumeration ══
def test_unknown_and_deactivated_names_lock_exactly_like_a_real_account(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 3)
    real = _make_user("officer")
    inactive = _make_user("officer")
    with SessionLocal() as db:
        db.get(User, inactive.id).active = False
        db.commit()
    unknown = f"test-nobody-{uuid.uuid4().hex[:8]}"

    def run(name: str) -> list[tuple]:
        seen = []
        for _ in range(5):
            r = _login(client, name, "wrong-" + secrets.token_urlsafe(6))
            detail = r.json()["detail"]
            seen.append((r.status_code, detail if isinstance(detail, str) else detail["message"],
                         isinstance(detail, dict) and "locked_until" in detail))
        return seen

    expected = [(401, "帳號或密碼錯誤", False)] * 2 + [(401, "登入失敗次數過多，帳號暫時鎖定", True)] + \
               [(401, "帳號暫時鎖定，請稍後再試", True)] * 2
    assert run(real.username) == expected
    assert run(unknown) == expected            # used to stay 「帳號或密碼錯誤」 forever
    assert run(inactive.username) == expected  # used to lock, but skip the password check
    # the deactivated account itself is not marked locked (an administrator re-activating it finds it usable)
    with SessionLocal() as db:
        row = db.get(User, inactive.id)
        assert row.locked_until is None and row.failed_attempts == 0
    # lock times of a real and an unknown name are the same distance away
    a = _login(client, real.username, "x").json()["detail"]["locked_until"]
    b = _login(client, unknown, "x").json()["detail"]["locked_until"]
    assert abs((datetime.fromisoformat(a) - datetime.fromisoformat(b)).total_seconds()) < 30


def test_every_login_branch_costs_one_password_verification(client, auth_on, monkeypatch):
    """Timing: unknown, deactivated, locked and wrong-password answers all run
    Argon2 exactly once (the locked and deactivated branches used to skip it)."""
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 1)
    calls: list[int] = []
    original = auth_service.verify_password
    monkeypatch.setattr(auth_service, "verify_password", lambda h, p: calls.append(1) or original(h, p))
    real, inactive = _make_user("officer"), _make_user("officer")
    with SessionLocal() as db:
        db.get(User, inactive.id).active = False
        db.commit()
    for name in (real.username,            # wrong password → locks (limit 1)
                 real.username,            # locked
                 inactive.username,        # deactivated
                 inactive.username,        # deactivated + shadow-locked
                 f"test-nobody-{uuid.uuid4().hex[:8]}"):
        calls.clear()
        assert _login(client, name, "wrong-password-x").status_code == 401
        assert len(calls) == 1, name


def test_failed_login_audit_does_not_keep_what_was_typed_as_username(client, auth_on):
    typed = "Hunter2-" + secrets.token_urlsafe(9)  # a password typed into the username box
    assert _login(client, typed, "whatever-1").status_code == 401
    assert _login(client, typed.upper(), "whatever-2").status_code == 401
    with SessionLocal() as db:
        rows = db.scalars(select(EventOutbox).where(EventOutbox.event_type == "auth.login_failed")
                          .order_by(EventOutbox.created_at.desc()).limit(20)).all()
    mine = [e.payload for e in rows if e.payload.get("attempt_ref") == auth_service._name_fingerprint(typed.lower())]
    assert len(mine) == 2  # same name → same reference, so repeated attempts can still be recognised
    for payload in mine:
        assert typed.lower() not in str(payload).lower()
        assert payload["attempted_username"].startswith(typed.lower()[:2] + "***")
        assert payload["reason"] == "unknown_user"


# ══ forced password change is enforced by the server ══
def test_account_that_must_change_password_can_do_nothing_else(client, platform, auth_on, monkeypatch):
    # the flag on the account is binding whatever the global switch says
    monkeypatch.setattr(settings, "AUTH_FORCE_PASSWORD_CHANGE", False)
    user = _make_user("supervisor", must_change=True)
    login = _login(client, user.username)
    assert login.status_code == 200 and login.json()["user"]["must_change_password"] is True
    h = {"Authorization": f"Bearer {login.json()['token']}"}
    for method, path in (("get", "/v1/platforms"), ("get", f"/v1/platforms/{platform['id']}/reports"),
                         ("get", "/v1/users"), ("get", "/v1/admin/audit"), ("get", "/v1/overview"),
                         ("post", "/v1/platforms"), ("delete", f"/v1/platforms/{platform['id']}"),
                         ("get", f"/v1/platforms/{platform['id']}/line")):
        resp = getattr(client, method)(path, headers=h)
        assert resp.status_code == 403, (method, path, resp.status_code)
        assert resp.json()["detail"] == {"message": "請先變更密碼後再繼續使用", "code": "password_change_required"}
    assert _exists(platform["id"])
    # health treats it as anonymous: no operational detail
    assert client.get("/v1/health", headers=h).json() == {"status": "ok", "service": "aidflow-api"}
    # what stays reachable: own profile, change password, sign out
    assert client.get("/v1/auth/me", headers=h).json()["must_change_password"] is True
    changed = client.post("/v1/auth/password", headers=h, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert changed.status_code == 200, changed.text
    h2 = {"Authorization": f"Bearer {changed.json()['token']}"}
    assert client.get("/v1/auth/me", headers=h2).json()["must_change_password"] is False
    assert client.get("/v1/platforms", headers=h2).status_code == 200
    assert client.post("/v1/auth/logout", headers=h2).json() == {"ok": True}


def test_password_reset_by_an_administrator_sets_the_flag_only_when_the_switch_is_on(client, auth_on, monkeypatch):
    admin, target = _make_user("admin"), _make_user("officer")
    ha = _headers(client, admin)
    monkeypatch.setattr(settings, "AUTH_FORCE_PASSWORD_CHANGE", False)
    r = client.patch(f"/v1/users/{target.id}", headers=ha, json={"password": NEW_PASSWORD})
    assert r.status_code == 200 and r.json()["must_change_password"] is False
    assert client.get("/v1/platforms", headers=_headers(client, target, NEW_PASSWORD)).status_code == 200
    monkeypatch.setattr(settings, "AUTH_FORCE_PASSWORD_CHANGE", True)
    r = client.patch(f"/v1/users/{target.id}", headers=ha, json={"password": PASSWORD})
    assert r.status_code == 200 and r.json()["must_change_password"] is True
    assert client.get("/v1/platforms", headers=_headers(client, target)).status_code == 403


# ══ bootstrap administrator ══
def test_bootstrap_admin_needs_a_policy_password_and_must_change_it(monkeypatch, caplog):
    """Runs on a connection whose outer transaction is rolled back, so the
    (temporarily emptied) users table is never changed for anyone else."""
    from sqlalchemy.orm import Session

    monkeypatch.setattr(settings, "AUTH_FORCE_PASSWORD_CHANGE", False)
    with engine.connect() as conn:
        outer = conn.begin()
        try:
            db = Session(bind=conn, join_transaction_mode="create_savepoint")
            db.execute(delete(User))
            db.flush()
            weak = "admin"
            monkeypatch.setattr(settings, "INITIAL_ADMIN_PASSWORD", weak)
            with caplog.at_level("ERROR", logger="aidflow.auth"):
                assert auth_service.bootstrap_admin(db) is None
            assert db.scalar(select(func.count()).select_from(User)) == 0
            assert "INITIAL_ADMIN_PASSWORD" in caplog.text and f"（{weak}）" not in caplog.text
            monkeypatch.setattr(settings, "INITIAL_ADMIN_PASSWORD", PASSWORD)
            created = auth_service.bootstrap_admin(db)
            assert created is not None and created.role == "admin" and created.must_change_password is True
            assert auth_service.bootstrap_admin(db) is None  # only when there is no account at all
            db.close()
        finally:
            outer.rollback()


# ══ change-password endpoint: throttled and counted ══
def test_wrong_current_password_counts_locks_and_ends_the_session(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 3)
    user = _make_user("officer")
    h = _headers(client, user)
    for _ in range(2):
        r = client.post("/v1/auth/password", headers=h, json={"current_password": throwaway.wrong(), "new_password": NEW_PASSWORD})
        assert r.status_code == 422 and r.json()["detail"] == "目前密碼不正確"
    third = client.post("/v1/auth/password", headers=h, json={"current_password": throwaway.wrong(), "new_password": NEW_PASSWORD})
    assert third.status_code == 429 and "locked_until" in third.json()["detail"]
    # the session that was guessing is over, and the account is locked for login too
    assert client.get("/v1/auth/me", headers=h).status_code == 401
    assert "locked_until" in _login(client, user.username).json()["detail"]
    assert _events("auth.password_change_failed", user_id=user.id) and _events("auth.account_locked", user_id=user.id)
    with SessionLocal() as db:  # the password was never changed
        assert auth_service.verify_password(db.get(User, user.id).password_hash, PASSWORD)


def test_change_password_is_rate_limited_per_address(client, auth_on, monkeypatch):
    user = _make_user("officer")
    h = _headers(client, user)
    monkeypatch.setattr(settings, "RATE_LIMIT_ENABLED", True)
    monkeypatch.setattr(settings, "RATE_LIMIT_LOGIN_PER_MINUTE", 2)
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 50)
    codes = [client.post("/v1/auth/password", headers=h,
                         json={"current_password": throwaway.wrong(), "new_password": NEW_PASSWORD}).status_code
             for _ in range(4)]
    assert codes == [422, 422, 429, 429]


def test_successful_password_change_clears_the_failure_count(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_MAX_FAILED_ATTEMPTS", 3)
    user = _make_user("officer")
    h = _headers(client, user)
    client.post("/v1/auth/password", headers=h, json={"current_password": throwaway.wrong(), "new_password": NEW_PASSWORD})
    ok = client.post("/v1/auth/password", headers=h, json={"current_password": PASSWORD, "new_password": NEW_PASSWORD})
    assert ok.status_code == 200
    with SessionLocal() as db:
        assert db.get(User, user.id).failed_attempts == 0


# ══ server-side idle timeout ══
def _set_last_seen(user_id, minutes_ago: float) -> None:
    with SessionLocal() as db:
        db.get(User, user_id).last_seen_at = datetime.now(timezone.utc) - timedelta(minutes=minutes_ago)
        db.commit()


def test_idle_account_loses_its_tokens_on_the_server(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_IDLE_MINUTES", 30)
    user = _make_user("officer")
    h = _headers(client, user)
    assert client.get("/v1/auth/me", headers=h).status_code == 200
    with SessionLocal() as db:
        seen = db.get(User, user.id).last_seen_at
    assert seen is not None and (datetime.now(timezone.utc) - seen).total_seconds() < 60

    # activity keeps the session: 29 minutes ago is fine, and the request refreshes the stamp
    _set_last_seen(user.id, 29)
    assert client.get("/v1/auth/me", headers=h).status_code == 200
    with SessionLocal() as db:
        assert (datetime.now(timezone.utc) - db.get(User, user.id).last_seen_at).total_seconds() < 60

    # nothing for 31 minutes: the token is dead although its 12-hour expiry is far away
    _set_last_seen(user.id, 31)
    assert client.get("/v1/auth/me", headers=h).status_code == 401
    assert client.get("/v1/platforms", headers=h).status_code == 401
    assert _events("auth.session_expired", user_id=user.id)
    # … and stays dead after the person signs in again (a copied token does not come back)
    fresh = _headers(client, user)
    assert client.get("/v1/auth/me", headers=fresh).status_code == 200
    assert client.get("/v1/auth/me", headers=h).status_code == 401


def test_login_after_an_idle_period_revokes_the_idle_sessions(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_IDLE_MINUTES", 30)
    user = _make_user("officer")
    old = _headers(client, user)
    _set_last_seen(user.id, 45)          # the old token was never presented again …
    new = _headers(client, user)         # … before the person logged in anew
    assert client.get("/v1/auth/me", headers=new).status_code == 200
    assert client.get("/v1/auth/me", headers=old).status_code == 401


def test_idle_timeout_can_be_switched_off(client, auth_on, monkeypatch):
    monkeypatch.setattr(settings, "AUTH_IDLE_MINUTES", 0)
    user = _make_user("officer")
    h = _headers(client, user)
    _set_last_seen(user.id, 600)
    assert client.get("/v1/auth/me", headers=h).status_code == 200


# ══ account management is attributable ══
def test_account_changes_are_audited_with_the_actor_and_pii_reach(client, auth_on):
    admin = _make_user("admin")
    ha = _headers(client, admin)
    name = f"test-new-{uuid.uuid4().hex[:8]}"
    created = client.post("/v1/users", headers=ha, json={"username": name, "display_name": "新承辦", "role": "officer",
                                                         "password": PASSWORD})
    assert created.status_code == 201, created.text
    uid = created.json()["id"]
    ev = _events("user.created", user_id=uid)[-1].payload
    assert ev["by"] == admin.display_name and ev["by_user_id"] == str(admin.id) and ev["by_username"] == admin.username
    assert ev["by_role"] == "admin" and ev["role"] == "officer" and ev["pii_access"] is True

    assert client.patch(f"/v1/users/{uid}", headers=ha, json={"role": "admin"}).status_code == 200
    assert client.patch(f"/v1/users/{uid}", headers=ha, json={"password": NEW_PASSWORD}).status_code == 200
    updates = [e.payload for e in _events("user.updated", user_id=uid)]
    role_change = next(u for u in updates if "role" in u["changes"])
    assert role_change["changes"]["previous_role"] == "officer" and role_change["changes"]["role"] == "admin"
    assert role_change["by_user_id"] == str(admin.id) and role_change["pii_access"] is False
    reset = next(u for u in updates if u["changes"].get("password_reset"))
    assert reset["by_username"] == admin.username and NEW_PASSWORD not in str(reset)


def test_own_password_cannot_be_reset_through_account_management(client, auth_on):
    """PATCH /v1/users/{self} skipped the current-password check of
    POST /v1/auth/password: a borrowed session could take the account over."""
    admin = _make_user("admin")
    ha = _headers(client, admin)
    r = client.patch(f"/v1/users/{admin.id}", headers=ha, json={"password": NEW_PASSWORD})
    assert r.status_code == 422 and "帳號設定" in r.json()["detail"]
    assert client.get("/v1/auth/me", headers=ha).status_code == 200  # nothing changed, session intact
    assert _login(client, admin.username, NEW_PASSWORD).status_code == 401
    # the display name of one's own account can still be edited there
    assert client.patch(f"/v1/users/{admin.id}", headers=ha, json={"display_name": "測試管理者"}).status_code == 200


# ══ configuration safety ══
_GOOD = {
    "DATABASE_URL": throwaway.database_url(),
    "AUTH_SECRET": throwaway.hex_text(48),
    "DATA_ENCRYPTION_KEY": throwaway.hex_text(44),
    "REPORTER_HASH_SALT": throwaway.hex_text(24),
    "CORS_ORIGINS": "https://aidflow.tw",
    "WEB_PUBLIC_BASE_URL": "https://aidflow.tw",
    "API_PUBLIC_BASE_URL": "https://api.aidflow.tw",
    "TRUST_FORWARDED_FOR": True,
}


def _settings(**over) -> Settings:
    """Settings built from the given values only: neither the test process'
    environment (AUTH_REQUIRED=false, DEMO_MODE=true, …) nor an .env file."""
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.upper() in Settings.model_fields}
    try:
        return Settings(_env_file=None, **{**_GOOD, **over})
    finally:
        os.environ.update(saved)


def test_unset_environment_means_production():
    s = _settings(**dict.fromkeys(("AUTH_SECRET", "DATA_ENCRYPTION_KEY", "REPORTER_HASH_SALT"), str()))
    assert s.ENVIRONMENT == "production" and s.is_development is False
    problems = s.startup_problems()
    assert any("AUTH_SECRET" in p for p in problems) and any("DATA_ENCRYPTION_KEY" in p for p in problems)
    assert any("REPORTER_HASH_SALT" in p for p in problems)
    for value in ("", "prod", "staging", "Production "):
        assert _settings(ENVIRONMENT=value).is_development is False
    for value in ("development", "test", "local", " Development"):
        assert _settings(ENVIRONMENT=value).is_development is True


def test_legal_but_weak_production_settings_boot_with_warnings_only():
    """Legal settings that weaken a deployment only warn; tuned rate limits do not even do that."""
    s = _settings(ENVIRONMENT="production", DEMO_MODE=True, RATE_LIMIT_REPORTS_PER_MINUTE=25,
                  RATE_LIMIT_LOGIN_PER_MINUTE=12, RATE_LIMIT_LAYERS_PER_MINUTE=120)
    assert s.startup_problems() == []
    notes = s.startup_warnings()
    assert len(notes) == 1 and "DEMO_MODE" in notes[0]
    assert _settings(ENVIRONMENT="production").startup_warnings() == []
    assert _settings(ENVIRONMENT="development", DEMO_MODE=True, RATE_LIMIT_ENABLED=False).startup_warnings() == []


@pytest.mark.parametrize("over, expected", [
    ({"RATE_LIMIT_ENABLED": False}, "RATE_LIMIT_ENABLED"),
    ({"RATE_LIMIT_LOGIN_PER_MINUTE": 0}, "RATE_LIMIT_LOGIN_PER_MINUTE"),
    ({"TRUST_FORWARDED_FOR": False}, "TRUST_FORWARDED_FOR"),
    ({"CORS_ORIGINS": "https://aidflow.tw,http://localhost:3000"}, "http://localhost:3000"),
    ({"WEB_PUBLIC_BASE_URL": "http://localhost:3000"}, "WEB_PUBLIC_BASE_URL"),
    ({"API_PUBLIC_BASE_URL": "http://localhost:8000"}, "API_PUBLIC_BASE_URL"),
    ({"DATA_ENCRYPTION_KEY": throwaway.hex_text(1)}, "DATA_ENCRYPTION_KEY"),
    ({"REPORTER_HASH_SALT": throwaway.hex_text(1)}, "REPORTER_HASH_SALT"),
    ({"DATA_ENCRYPTION_KEY": _GOOD["AUTH_SECRET"]}, "相同的值"),
    ({"REPORTER_HASH_SALT": _GOOD["AUTH_SECRET"]}, "相同的值"),
    ({"AUTH_TOKEN_HOURS": TEN_YEARS_IN_HOURS}, "AUTH_TOKEN_HOURS"),
    ({"AUTH_IDLE_MINUTES": 0}, "AUTH_IDLE_MINUTES"),
    ({"AUTH_MAX_FAILED_ATTEMPTS": 100000}, "AUTH_MAX_FAILED_ATTEMPTS"),
    ({"AUTH_MAX_FAILED_ATTEMPTS": 0}, "AUTH_MAX_FAILED_ATTEMPTS"),
    ({"AUTH_LOCK_MINUTES": 0}, "AUTH_LOCK_MINUTES"),
    ({"AUTH_MIN_PASSWORD_LENGTH": FOUR_CHARACTERS}, "AUTH_MIN_PASSWORD_LENGTH"),
    ({"INITIAL_ADMIN_PASSWORD": WEAK_INITIAL}, "INITIAL_ADMIN_PASSWORD"),
    ({"SMTP_HOST": "smtp.example.org", "SMTP_STARTTLS": False, "SMTP_FROM": "x <a@example.org>"}, "SMTP_STARTTLS"),
    ({"SMTP_HOST": "smtp.example.org"}, "SMTP_FROM"),
    ({"RESEND_API_KEY": throwaway.opaque("resend")}, "SMTP_FROM"),
    ({"RESEND_API_KEY": throwaway.opaque("resend"), "SMTP_HOST": "smtp.example.org"}, "SMTP 設定不會使用"),
    ({"DEMO_MODE": True}, "DEMO_MODE"),
])
def test_risky_production_settings_are_warned_about_but_never_refused(over, expected):
    s = _settings(ENVIRONMENT="production", **over)
    assert s.startup_problems() == []  # a warning, not a boot failure
    notes = s.startup_warnings()
    assert any(expected in n for n in notes), notes
    # a note never repeats a secret value
    assert _GOOD["AUTH_SECRET"] not in "".join(notes) and WEAK_INITIAL not in "".join(notes)


def test_wildcard_cors_entry_is_refused_outside_development():
    assert any("CORS_ORIGINS" in p for p in _settings(ENVIRONMENT="production", CORS_ORIGINS="https://aidflow.tw,*").startup_problems())
    assert _settings(ENVIRONMENT="production", AUTH_REQUIRED=False).startup_problems()


def _boot(env: dict) -> subprocess.CompletedProcess:
    """Import main.py in a fresh interpreter (no database is contacted at import)."""
    clean = {k: v for k, v in os.environ.items() if k in ("PATH", "HOME", "LANG", "LC_ALL", "VIRTUAL_ENV", "SYSTEMROOT", "WINDIR")}
    # run from an empty directory: no .env file may supply what the test leaves out
    # fixed argument list, no shell, nothing from a request
    return subprocess.run([sys.executable, "-c", "import main"], cwd=env["MEDIA_ROOT"], capture_output=True, text=True, encoding="utf-8",  # nosec B603
                          timeout=120, env={**clean, "PYTHONDONTWRITEBYTECODE": "1", "PYTHONIOENCODING": "utf-8", "PYTHONPATH": str(API_DIR), **env})


def test_boot_fails_closed_without_environment_and_starts_with_legal_production_settings(tmp_path):
    base = {"DATABASE_URL": _GOOD["DATABASE_URL"], "MEDIA_ROOT": str(tmp_path)}
    # nothing but a database URL: used to come up in development mode, without login secrets
    bare = _boot(base)
    assert bare.returncode != 0 and "不安全的部署設定" in bare.stderr and "ENVIRONMENT=production" in bare.stderr
    secrets_ = {k: str(v) for k, v in _GOOD.items() if k in ("AUTH_SECRET", "DATA_ENCRYPTION_KEY", "REPORTER_HASH_SALT")}
    short_key = throwaway.hex_text(9)
    # a complete configuration with deliberately weak-but-legal values: starts, and says so
    prod = _boot({**base, **secrets_, "ENVIRONMENT": "production", "DEMO_MODE": "true", "TRUST_FORWARDED_FOR": "true",
                  "CORS_ORIGINS": "https://aidflow.tw", "RATE_LIMIT_REPORTS_PER_MINUTE": "25",
                  "DATA_ENCRYPTION_KEY": short_key, "INITIAL_ADMIN_PASSWORD": WEAK_BOOT})
    assert prod.returncode == 0, prod.stderr
    assert "部署設定提醒" in prod.stderr and "DEMO_MODE" in prod.stderr and "DATA_ENCRYPTION_KEY" in prod.stderr
    assert short_key not in prod.stderr


# ══ demo mode can no longer destroy real data ══
def test_prune_never_removes_a_platform_with_real_reports_or_a_line_binding(client, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", 0)  # nothing is pruned while the scene is set up
    real = _new_platform(client)
    _report(client, real["slug"])                      # a citizen's report (source "web")
    bound = _new_platform(client)                      # no reports, but a LINE group is bound to it
    assert client.put(f"/v1/platforms/{bound['id']}/line", json={"group_id": "C0000" + uuid.uuid4().hex[:28]}).status_code == 200
    demo_only = _new_platform(client)                  # only demonstration data
    assert client.post(f"/v1/platforms/{demo_only['id']}/demo").json()["seeded"] is True
    empty = _new_platform(client)
    # an agency photo on a demo case: its file must go with the platform
    with SessionLocal() as db:
        case = db.scalar(select(IncidentCase).where(IncidentCase.platform_id == uuid.UUID(demo_only["id"])).limit(1))
        photo = media_service.save_photo(db, platform_id=case.platform_id, photo=media_service.prepare(_png()), case=case, kind="after",
                                         source="agency")
        path = media_service.path_for(photo)
    assert path.is_file()

    monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", 1)
    newest = _new_platform(client)                     # creating one prunes the older generated ones
    assert _exists(real["id"]) and _exists(bound["id"]) and _exists(newest["id"])
    assert not _exists(demo_only["id"]) and not _exists(empty["id"])
    assert not path.exists()
    ev = _events("platform.deleted", platform_id=demo_only["id"])[-1].payload
    assert ev["reason"] == "demo_prune" and ev["by"] == platform_service.PRUNE_ACTOR and ev["reports"] > 0 and ev["photos"] == 1

    # the on-demand prune, asked to keep nothing, leaves them alone as well
    out = client.post("/v1/platforms/prune", params={"keep": 0})
    assert out.status_code == 200 and newest["slug"] in out.json()["removed"]
    assert real["slug"] not in out.json()["removed"] and bound["slug"] not in out.json()["removed"]
    assert _exists(real["id"]) and _exists(bound["id"]) and not _exists(newest["id"])
    assert _events("platform.deleted", platform_id=newest["id"])[-1].payload["by"] == "開發模式"
    assert client.post("/v1/platforms/prune", params={"keep": -1}).status_code == 422
    with SessionLocal() as db:  # the real report is still there
        assert db.scalar(select(func.count()).select_from(Report).where(Report.platform_id == uuid.UUID(real["id"]))) == 1
    client.delete(f"/v1/platforms/{bound['id']}/line")


def test_demo_keep_generated_zero_keeps_everything(client, monkeypatch):
    """The setting is documented as 0 = keep all; it used to delete every
    generated platform."""
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    for value in (0, -1):
        monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", value)
        first, second, third = _new_platform(client), _new_platform(client), _new_platform(client)
        assert _exists(first["id"]) and _exists(second["id"]) and _exists(third["id"])
        with SessionLocal() as db:
            assert platform_service.prune_generated(db) == []
    monkeypatch.setattr(settings, "DEMO_MODE", False)
    with SessionLocal() as db:
        assert platform_service.prune_generated(db, keep=0) == []


def test_starting_the_service_deletes_nothing(client, monkeypatch):
    import asyncio

    import main

    monkeypatch.setattr(settings, "DEMO_MODE", True)
    monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", 0)
    a, b = _new_platform(client), _new_platform(client)
    monkeypatch.setattr(settings, "DEMO_KEEP_GENERATED", 1)

    async def start_and_stop():
        async with main.lifespan(main.app):
            pass

    asyncio.run(start_and_stop())
    assert _exists(a["id"]) and _exists(b["id"])  # the lifespan hook used to keep only the newest


def test_demo_data_never_replaces_real_reports(client, platform, monkeypatch):
    monkeypatch.setattr(settings, "DEMO_MODE", True)
    pid = platform["id"]
    assert client.post(f"/v1/platforms/{pid}/demo").json()["seeded"] is True
    # demo data only: replacing is allowed, and recorded with the actor
    assert client.post(f"/v1/platforms/{pid}/demo", params={"replace": "true"}).status_code == 200
    replaced = _events("platform.demo_replaced", platform_id=pid)[-1].payload
    assert replaced["by"] == "開發模式" and replaced["removed"]["reports"] > 0
    real = _report(client, platform["slug"], description="真實通報")
    refused = client.post(f"/v1/platforms/{pid}/demo", params={"replace": "true"})
    assert refused.status_code == 409 and "非示範通報" in refused.json()["detail"]
    with SessionLocal() as db:
        assert db.get(Report, uuid.UUID(real["report_id"])) is not None
    # loading the story a second time without replacing is a conflict, not a server error
    assert client.post(f"/v1/platforms/{pid}/demo").status_code == 409


def test_forced_reseed_of_the_demo_platform_keeps_a_visitors_report(client, monkeypatch):
    from app.services import demo_seed_service

    monkeypatch.setattr(settings, "DEMO_MODE", True)
    # the test's own demo platform, apart from a developer's live one (same marker as test_demo_seed.py;
    # conftest removes it)
    monkeypatch.setattr(demo_seed_service, "DEMO_MARKER", BUILT_IN_DEMO_MARK + "-test")
    monkeypatch.setattr(demo_seed_service, "DEMO_SLUG", demo_seed_service.DEMO_SLUG + "-test")
    first = client.post("/v1/demo/nantou", params={"force": "true"}).json()
    assert first["seeded"] is True
    again = client.post("/v1/demo/nantou", params={"force": "true"})          # demo data only: re-seeding works …
    assert again.status_code == 200 and again.json()["seeded"] is True
    assert _events("platform.deleted", platform_id=first["platform_id"])[-1].payload["reason"] == "demo_reseed"
    slug, pid = again.json()["slug"], again.json()["platform_id"]
    visitor = _report(client, slug, lat=23.97, lon=120.97, description="訪客送出的通報")
    refused = client.post("/v1/demo/nantou", params={"force": "true"})         # … until someone real used it
    assert refused.status_code == 409 and "非示範通報" in refused.json()["detail"]
    assert _exists(pid)
    with SessionLocal() as db:
        assert db.get(Report, uuid.UUID(visitor["report_id"])) is not None
        # clean up through the audited path so the next run can seed again
        db.execute(delete(Report).where(Report.id == uuid.UUID(visitor["report_id"])))
        db.commit()


# ══ platform configuration is an allow-list ══
@pytest.mark.parametrize("configuration", [
    {"demo_key": BUILT_IN_DEMO_MARK},
    {"demo": True},
    {"hazard_labels": ["<b>x</b>"]},
    {"custom_hazards": ["x"]},
    {"cluster_policy": {"required_unique_reporters": -5}},
    {"line_bind_code": "AAAAAA"},
    {"line_users": [{"id": "U" + "0" * 32}]},
    {"line_group_id": "C" + "0" * 32},
    {"map": "not-a-map"},
    {"map": {"center": [124.0, 500.0], "zoom": 10}},
    {"map": {"center": [23.9, 120.9], "zoom": 40}},
    {"map": {"center": [23.9, 120.9], "zoom": 10, "style": "x"}},
    {"contacts": [{"name": "消防", "phone": "119"}] * 11},
    {"contacts": [{"name": "<script>", "phone": "119"}]},
    {"contacts": [{"name": "消防", "phone": "javascript:alert(1)"}]},
    {"contacts": [{"name": "消防", "phone": "119", "url": "https://x"}]},
    {"case_prefix": "TOO-LONG-PREFIX"},
    {"case_prefix": "A B"},
    {"note": "n" * 501},
    {"anything_else": 1},
])
def test_platform_configuration_refuses_unknown_and_malformed_keys(client, platform, configuration):
    before = client.get(f"/v1/platforms/{platform['id']}").json()["configuration"]
    assert client.patch(f"/v1/platforms/{platform['id']}", json={"configuration": configuration}).status_code == 422
    assert client.post("/v1/platforms", json={"name": "bad", "hazards": ["flood"], "configuration": configuration}).status_code == 422
    assert client.get(f"/v1/platforms/{platform['id']}").json()["configuration"] == before
    # the platform is still deletable (demo_key would have made it "built-in")
    public = client.get(f"/v1/public/platforms/{platform['slug']}").json()
    assert "<" not in str(public["hazard_labels"]) and isinstance(public["map"], dict)


def test_platform_configuration_accepts_the_editable_keys(client, platform):
    ok = client.patch(f"/v1/platforms/{platform['id']}", json={"configuration": {
        "map": {"center": [23.97, 120.97], "zoom": 12}, "case_prefix": "ab1",
        "contacts": [{"name": "縣府災害應變中心", "phone": "(049) 222-2106#12"}], "note": "內部備註"}})
    assert ok.status_code == 200, ok.text
    cfg = ok.json()["configuration"]
    assert cfg["map"] == {"center": [23.97, 120.97], "zoom": 12} and cfg["case_prefix"] == "ab1" and cfg["note"] == "內部備註"
    public = client.get(f"/v1/public/platforms/{platform['slug']}").json()
    assert public["contacts"] == [{"name": "縣府災害應變中心", "phone": "(049) 222-2106#12"}]
    assert public["map"]["zoom"] == 12 and "note" not in public
    # server-managed keys were not touched by the edit
    assert cfg["cluster_policy"] and cfg["hazard_labels"]
    ev = _events("platform.configured", platform_id=platform["id"])[-1].payload
    assert ev["by"] == "開發模式" and set(ev["changed"]) == {"configuration.map", "configuration.case_prefix",
                                                          "configuration.contacts", "configuration.note"}


def test_platform_list_inputs_are_bounded(client, platform):
    base = {"name": "bad", "hazards": ["flood"]}
    assert client.post("/v1/platforms", json={**base, "towns": ["埔里鎮"] * 101}).status_code == 422
    assert client.post("/v1/platforms", json={**base, "modules": ["m"] * 101}).status_code == 422
    assert client.post("/v1/platforms", json={**base, "layers": ["x" * 61]}).status_code == 422
    assert client.post("/v1/platforms", json={**base, "hazards": ["flood"] * 101}).status_code == 422
    assert client.post("/v1/platforms/preview", json={"name": "x", "towns": ["t" * 21]}).status_code == 422
    assert client.post(f"/v1/platforms/{platform['id']}/status", json={"status": "s" * 21}).status_code == 422


# ══ audit trail ══
def test_platform_status_changes_name_the_actor(client, platform):
    assert client.post(f"/v1/platforms/{platform['id']}/status", json={"status": "draft"}).status_code == 200
    ev = _events("platform.draft", platform_id=platform["id"])[-1].payload
    assert ev["by"] == "開發模式" and ev["from_status"] == "published" and ev["name"] == platform["name"]
    renamed = client.patch(f"/v1/platforms/{platform['id']}", json={"name": platform["name"] + "改"})
    assert renamed.status_code == 200
    ev = _events("platform.configured", platform_id=platform["id"])[-1].payload
    assert ev["changed"] == ["name"] and ev["previous_name"] == platform["name"] and ev["by"] == "開發模式"
    unknown = client.post(f"/v1/platforms/{platform['id']}/status", json={"status": "<script>"})
    assert unknown.status_code == 422 and "<script>" not in unknown.text


def test_rejecting_a_report_takes_the_reason_in_the_body_and_records_who(client, platform):
    rep = _report(client, platform["slug"], reporter_name="王小明", reporter_contact="0912000999",
                  address="南投縣埔里鎮中山路一段 100 號")
    r = client.post(f"/v1/reports/{rep['report_id']}/reject", json={"note": "重複通報"})
    assert r.status_code == 200 and r.json()["status"] == "rejected"
    # the answer confirms the action and carries no personal data (it was not a logged PII view)
    assert r.json()["reporter_contact"] is None and r.json()["reporter_name"] is None and "100" not in (r.json()["address"] or "")
    ev = _events("report.rejected", report_id=rep["report_id"])[-1].payload
    assert ev["note"] == "重複通報" and ev["by"] == "開發模式"
    assert not _events("pii.viewed", report_id=rep["report_id"])
    # the old query form still works for console pages already open in a browser; the body wins
    other = _report(client, platform["slug"], lat=24.2, lon=121.3)
    both = client.post(f"/v1/reports/{other['report_id']}/reject", params={"note": "網址"}, json={"note": "本文"})
    assert both.status_code == 200 and _events("report.rejected", report_id=other["report_id"])[-1].payload["note"] == "本文"
    third = _report(client, platform["slug"], lat=24.3, lon=121.4)
    assert client.post(f"/v1/reports/{third['report_id']}/reject", params={"note": "舊版"}).status_code == 200
    assert _events("report.rejected", report_id=third["report_id"])[-1].payload["note"] == "舊版"
    assert client.post(f"/v1/reports/{third['report_id']}/reject", json={"note": "n" * 501}).status_code == 422


def test_agency_photo_upload_records_the_officer(client, platform, auth_on):
    case_id = _case(client, platform["slug"], 24.11, 121.21)
    officer = _make_user("officer")
    up = client.post(f"/v1/cases/{case_id}/photos", headers=_headers(client, officer),
                     files={"file": ("a.png", io.BytesIO(_png()), "image/png")}, data={"kind": "after"})
    assert up.status_code == 201, up.text
    assert _events("photo.uploaded", photo_id=up.json()["id"])[-1].payload["by"] == officer.display_name


def test_pii_views_cover_addresses_carry_the_ip_and_are_not_logged_on_every_refresh(client, platform, auth_on):
    slug = platform["slug"]
    # no name, phone or e-mail — only a full street address
    case_id = _case(client, slug, 24.120245, 121.220184, address="南投縣埔里鎮中山路一段 100 號 3 樓")
    officer, admin = _make_user("officer"), _make_user("admin")
    ho, ha = _headers(client, officer), _headers(client, admin)
    for _ in range(4):  # the console refreshes an open case every 15 seconds
        view = client.get(f"/v1/cases/{case_id}", headers=ho).json()
        assert view["pii_visible"] and any("100 號" in (r["address"] or "") for r in view["reports"])
    events = _events("pii.viewed", case_id=case_id)
    assert len(events) == 1 and events[0].payload["username"] == officer.display_name
    assert events[0].payload["ip"] == "testclient" and events[0].payload["reports"] == 1
    # a later look (past the window) is recorded again
    pii_audit.reset()
    client.get(f"/v1/cases/{case_id}", headers=ho)
    assert len(_events("pii.viewed", case_id=case_id)) == 2
    # the administrator has no view_pii: masked address, nothing logged
    admin_view = client.get(f"/v1/cases/{case_id}", headers=ha).json()
    assert view["case"]["lat"] == pytest.approx(24.120245)
    for row in [admin_view["case"], *admin_view["reports"]]:
        assert (row["lat"], row["lon"]) == (24.12, 121.22)
    assert not admin_view["pii_visible"] and all("100" not in (r["address"] or "") for r in admin_view["reports"])
    assert len(_events("pii.viewed", case_id=case_id)) == 2
    # single report: same rule
    rid = view["reports"][0]["id"]
    for _ in range(3):
        assert client.get(f"/v1/reports/{rid}", headers=ho).status_code == 200
    assert len(_events("pii.viewed", report_id=rid)) == 1


# ══ console views for roles without view_pii ══
def test_console_map_and_lists_do_not_hand_out_addresses_or_contact_details(client, platform, auth_on):
    slug = platform["slug"]
    _report(client, slug, lat=24.130245, lon=121.230184, address="南投縣埔里鎮中山路一段 100 號",
            description="屋主：陳美麗 電話 0912-345-678 住中山路一段100號3樓", reporter_contact="0912345678")
    admin, officer = _make_user("admin"), _make_user("officer")
    ha, ho = _headers(client, admin), _headers(client, officer)
    for h in (ha, ho):  # the map is not a logged personal-data view for anyone
        body = client.get(f"/v1/platforms/{platform['id']}/map", headers=h)
        feat = next(f for f in body.json()["features"] if f["properties"]["layer"] == "citizen_reports")
        props = feat["properties"]
        assert "address" not in props and props["location_label"] == "南投縣埔里鎮中山路一段一帶"
        expected = [121.23, 24.13] if h == ha else [121.230184, 24.130245]
        assert feat["geometry"]["coordinates"] == expected
        for leaked in ("100 號", "100號", "0912-345-678", "0912345678", "陳美麗"):
            assert leaked not in body.text
        listed = client.get(f"/v1/platforms/{platform['id']}/reports", headers=h)
        for leaked in ("100 號", "100號", "0912-345-678", "0912345678", "陳美麗"):
            assert leaked not in listed.text
    assert not _events("pii.viewed", platform_id=platform["id"])
    # the audited detail view still shows an officer everything
    rid = client.get(f"/v1/platforms/{platform['id']}/reports", headers=ho).json()["items"][0]["id"]
    full = client.get(f"/v1/reports/{rid}", headers=ho).json()["report"]
    assert "0912-345-678" in full["description"] and full["address"].endswith("100 號") and full["reporter_contact"] == "0912345678"
    masked = client.get(f"/v1/reports/{rid}", headers=ha).json()["report"]
    assert "0912-345-678" not in str(masked) and "0912345678" not in str(masked) and "100" not in masked["address"]
    assert "陳美麗" not in str(masked) and masked["pii_hidden"] is True


# ══ citizen free text on public pages ══
@pytest.mark.parametrize("raw, gone", [
    ("請打 (049)222-2106", "222"),
    ("電話０９１２３４５６７８", "１２３"),
    ("0 9 1 2 3 4 5 6 7 8", "3 4 5"),
    ("+886 912-345-678", "912"),
    ("LINE ID: wang_123", "wang_123"),
    ("line：abc.def", "abc.def"),
    ("我叫王小明", "王小明"),
    ("聯絡人：李大同", "李大同"),
    ("屋主：陳美麗", "陳美麗"),
    ("身分證 a123456789", "a123456789"),
    ("ＡＢＣ＠ｅｘ．ｃｏｍ", "ｅｘ"),
    ("住中正路123號3樓", "123"),
    ("埔里鎮中山路三段一二三號之5 二樓", "一二三"),
])
def test_redaction_catches_the_measured_gaps(raw, gone):
    out = privacy_service.redact_text(raw)
    assert gone not in out and "[已遮蔽]" in out


@pytest.mark.parametrize("text_", [
    "國道6號東行 3號橋 斷了", "水深約 100 公分，2 台車受困！（急）", "2026/11/30 14:30 淹水 50 公分",
    "座標 23.9712345, 120.9612345", "案號 NT-20261130-0001", "台14線 80K 坍方", "撥 119 或 1999", "住戶受困，本人在現場",
])
def test_redaction_leaves_ordinary_incident_text_alone(text_):
    assert privacy_service.redact_text(text_) == text_


def test_address_mask_handles_chinese_numerals_neighbourhoods_and_stray_contact_details():
    mask = privacy_service.mask_address
    assert mask("中正路一二三號") == "中正路一帶"
    assert mask("大同村5鄰仁和路100號") == "大同村仁和路一帶"
    assert mask("１２３號") is None
    assert mask("王小明 0912345678 中正路") == "王小明 [已遮蔽] 中正路"
    assert "a123456789" not in mask("仁愛鄉 a123456789")
    assert mask("埔里鎮中山路三段") == "埔里鎮中山路三段"


def test_town_is_a_township_of_the_county_never_free_text(client, platform):
    slug = platform["slug"]
    leak = "王小明0912345678"
    made = _report(client, slug, lat=24.0235, lon=121.1572, town=leak)
    kept = _report(client, slug, lat=24.4, lon=121.4, town="埔里鎮")   # a real township is taken as given
    with SessionLocal() as db:
        assert db.get(Report, uuid.UUID(made["report_id"])).town == "仁愛鄉"  # nearest township instead
        assert db.get(Report, uuid.UUID(kept["report_id"])).town == "埔里鎮"
    _report(client, slug, lat=24.0235, lon=121.1572, town=leak)          # second reporter → a case, titled by town
    for path in ("reports", "map", "cases", "situation"):
        assert "王小明" not in client.get(f"/v1/public/platforms/{slug}/{path}").text
    cases = client.get(f"/v1/public/platforms/{slug}/cases").json()["items"]
    assert cases and all(c["town"] == "仁愛鄉" and c["title"].startswith("仁愛鄉") for c in cases)


def test_citizen_photo_caption_is_redacted_agency_caption_is_not(client, platform):
    rep = _report(client, platform["slug"], lat=24.14, lon=121.24)
    up = client.post(f"/v1/public/reports/{rep['report_id']}/photos", headers={"X-Upload-Token": rep["upload_token"]},
                     files={"file": ("a.png", io.BytesIO(_png()), "image/png")},
                     data={"caption": "找王先生 0912-345-678 中山路100號"})
    assert up.status_code == 201, up.text
    assert up.json()["caption"] == "找王先生 [已遮蔽] 中山路[已遮蔽]"
    with SessionLocal() as db:
        assert "0912" not in db.get(ReportPhoto, uuid.UUID(up.json()["id"])).caption
    case_id = _case(client, platform["slug"], 24.15, 121.25)
    agency = client.post(f"/v1/cases/{case_id}/photos", files={"file": ("a.png", io.BytesIO(_png()), "image/png")},
                         data={"caption": "搶修專線 049-2222106"})
    assert agency.status_code == 201 and agency.json()["caption"] == "搶修專線 049-2222106"


# ══ what is stored about a reporter ══
def test_raw_payload_keeps_neither_the_device_key_nor_the_address(client, platform):
    key = "device-key-" + uuid.uuid4().hex
    made = _report(client, platform["slug"], client_key=key, address="南投縣埔里鎮中山路一段 100 號",
                   reporter_name="王小明", reporter_contact="0912000111", reporter_email="w@example.com")
    with SessionLocal() as db:
        row = db.execute(text("SELECT raw_payload::text, reporter_key, address FROM reports WHERE id = :id"),
                         {"id": made["report_id"]}).one()
    raw, reporter_key, address = row
    assert key not in raw and "client_key" not in raw and "address" not in raw and "100 號" not in raw
    assert "王小明" not in raw and "0912000111" not in raw and "w@example.com" not in raw
    assert reporter_key and key not in reporter_key           # the salted hash is what identifies the reporter
    assert address.endswith("100 號")                          # the address has its own column
    # the same device is still recognised as one reporter
    again = _report(client, platform["slug"], client_key=key, reporter_contact="0912000111")
    assert again["unique_reporters"] == 1


def test_a_value_that_looks_like_ciphertext_is_still_encrypted(client, platform, auth_on, caplog):
    typed = crypto.PREFIX + "QUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFBQUFB"
    made = _report(client, platform["slug"], lat=24.16, lon=121.26, reporter_name=typed,
                   reporter_contact=crypto.PREFIX + "0912000222")
    with SessionLocal() as db:
        stored = db.execute(text("SELECT reporter_name, reporter_contact FROM reports WHERE id = :id"),
                            {"id": made["report_id"]}).one()
    assert all(v.startswith(crypto.PREFIX) for v in stored)
    assert stored[0] != typed and "0912000222" not in stored[1]      # used to be written as typed
    officer = _make_user("officer")
    with caplog.at_level("WARNING", logger="aidflow.crypto"):
        seen = client.get(f"/v1/reports/{made['report_id']}", headers=_headers(client, officer)).json()["report"]
    assert seen["reporter_name"] == typed and seen["reporter_contact"] == crypto.PREFIX + "0912000222"
    assert "cannot decrypt" not in caplog.text                        # no false key-loss alarm in the log
    # the migration helper stays idempotent for rows that really are ciphertext
    assert crypto.encrypt(stored[0]) == stored[0] and crypto.seal(stored[0]) != stored[0]
    assert crypto.decrypt(crypto.seal(typed)) == typed


# ══ e-mail notifications ══
def test_refused_recipient_does_not_put_the_address_in_the_notification_log(client, platform, monkeypatch):
    address = f"wang.{uuid.uuid4().hex[:6]}@example.com"

    class Refusing:
        def __init__(self, *a, **k): pass
        def __enter__(self): return self
        def __exit__(self, *a): return False
        def starttls(self, **k): pass
        def login(self, *a): pass
        def send_message(self, msg):
            raise smtplib.SMTPRecipientsRefused({address: (550, b"5.1.1 <" + address.encode() + b"> User unknown")})

    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.invalid")
    monkeypatch.setattr(smtplib, "SMTP", Refusing)
    monkeypatch.setattr(threading, "Thread", _Inline)
    from app.connectors import mailer
    from app.connectors.base import ConnectorError

    with pytest.raises(ConnectorError) as err:
        mailer.send(address, "s", "b")
    assert "@" not in err.value.reason and "550" in err.value.reason

    slug = platform["slug"]
    _report(client, slug, lat=24.17, lon=121.27)
    _report(client, slug, lat=24.17, lon=121.27, reporter_email=address, notify_opt_in=True)  # case created → mail
    logs = client.get(f"/v1/platforms/{platform['id']}/notifications").json()["items"]
    failed = [n for n in logs if n["channel"] == "email" and n["status"] == "failed"]
    assert failed and all("@" not in (n["detail"] or "") and address not in str(n) for n in failed)
    assert "550" in failed[0]["detail"] and failed[0]["recipient"].startswith("w***@")

    class Rude(Refusing):
        def send_message(self, msg):
            raise smtplib.SMTPDataError(554, b"rejected for " + address.encode())

    monkeypatch.setattr(smtplib, "SMTP", Rude)
    with pytest.raises(ConnectorError) as err:
        mailer.send(address, "s", "b")
    assert "@" not in err.value.reason and "554" in err.value.reason
    # belt and braces: whatever text reaches the log has addresses removed
    assert "@" not in notification_service._safe_detail(f"boom {address} boom")


def test_progress_mail_to_one_address_is_capped_and_not_repeated_per_case(client, platform, monkeypatch):
    sent: list[str] = []
    from app.connectors import mailer

    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.invalid")
    monkeypatch.setattr(mailer, "send", lambda to, subject, body: sent.append(to))
    monkeypatch.setattr(threading, "Thread", _Inline)
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS_PER_HOUR", 3)
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS_PER_DAY", 30)
    victim = f"victim.{uuid.uuid4().hex[:6]}@example.org"
    slug = platform["slug"]

    # one existing case; the same address "subscribes" to it over and over
    _case(client, slug, 24.18, 121.28)
    for _ in range(6):
        _report(client, slug, lat=24.18, lon=121.28, reporter_email=victim, notify_opt_in=True)
    assert sent.count(victim) == 1                     # the join is announced once, not six times

    # spread over many spots instead: the per-address ceiling holds
    for i in range(6):
        lat = 24.30 + i * 0.02
        _case(client, slug, lat, 121.30)
        _report(client, slug, lat=lat, lon=121.30, reporter_email=victim, notify_opt_in=True)
    assert sent.count(victim) == 3
    with SessionLocal() as db:
        skipped = db.scalars(select(NotificationLog).where(
            NotificationLog.platform_id == uuid.UUID(platform["id"]), NotificationLog.channel == "email",
            NotificationLog.status == "skipped")).all()
    assert len(skipped) == 4 and all("上限" in (n.detail or "") and victim not in (n.detail or "") for n in skipped)
    # other addresses are not affected by one address reaching its ceiling
    other = f"other.{uuid.uuid4().hex[:6]}@example.org"
    _report(client, slug, lat=24.18, lon=121.28, reporter_email=other, notify_opt_in=True)
    assert sent.count(other) == 1
    # the daily ceiling counts as well
    notification_service.reset_mail_caps()
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS_PER_HOUR", 0)
    monkeypatch.setattr(settings, "EMAIL_MAX_PER_ADDRESS_PER_DAY", 2)
    assert [notification_service._mail_allowed(victim, now=t) for t in (0.0, 4000.0, 8000.0, 90000.0)] == [True, True, False, True]


# ══ concurrent case decisions ══
def _load(db, case_id: str):
    case = db.get(IncidentCase, uuid.UUID(case_id))
    return case, db.get(Platform, case.platform_id)


def test_a_second_decision_waits_for_the_first_and_then_sees_it(client, platform):
    case_id = _case(client, platform["slug"], 24.19, 121.29)
    first = SessionLocal()
    case_a, platform_a = _load(first, case_id)
    case_service.lock_case(first, case_a)
    case_service.review(first, platform_a, case_a, "community", actor_name="甲")   # decided, not yet committed
    outcome: dict = {}

    def second():
        with SessionLocal() as db:
            case_b, platform_b = _load(db, case_id)     # still reads 待審核 — the stale view the race needs
            outcome["before_lock"] = case_b.status
            case_service.lock_case(db, case_b)          # must wait here
            outcome["after_lock"] = case_b.status
            try:
                case_service.review(db, platform_b, case_b, "dismiss", actor_name="乙")
                db.commit()
                outcome["result"] = "decided"
            except CaseActionError:
                db.rollback()
                outcome["result"] = "refused"

    worker = threading.Thread(target=second)
    worker.start()
    worker.join(1.0)
    assert worker.is_alive() and "after_lock" not in outcome   # blocked on the row lock
    first.commit()
    first.close()
    worker.join(15)
    assert not worker.is_alive()
    assert outcome == {"before_lock": "pending_review", "after_lock": "community_open", "result": "refused"}
    detail = client.get(f"/v1/cases/{case_id}").json()
    assert detail["case"]["status"] == "community_open"
    assert sum(1 for e in detail["events"] if e["event_type"] == "status_changed") == 1


def test_simultaneous_reviews_produce_exactly_one_decision(client, platform):
    for round_ in range(3):
        case_id = _case(client, platform["slug"], 24.50 + round_ * 0.02, 121.50)
        gate = threading.Barrier(4)
        codes: list[int] = []

        def press(body):
            gate.wait(5)
            codes.append(client.post(f"/v1/cases/{case_id}/review", json=body).status_code)

        bodies = [{"decision": "dismiss"}, {"decision": "community"},
                  {"decision": "emic", "emic_case_no": "EMIC-RACE-1"}, {"decision": "community"}]
        threads = [threading.Thread(target=press, args=(b,)) for b in bodies]
        [t.start() for t in threads]
        [t.join(30) for t in threads]
        assert sorted(codes) == [200, 409, 409, 409], codes
        events = client.get(f"/v1/cases/{case_id}").json()["events"]
        assert sum(1 for e in events if e["event_type"] == "status_changed") == 1


def test_automatic_emic_filing_holds_no_database_lock_and_cannot_run_twice(client, platform, monkeypatch):
    from app.connectors import emic

    case_id = _case(client, platform["slug"], 24.21, 121.31)
    seen: dict = {"calls": 0}

    def submit(payload):
        seen["calls"] += 1
        with SessionLocal() as other:  # another request can take the case and the intake lock right now
            other.execute(text("SET LOCAL lock_timeout = '2s'"))
            other.execute(select(IncidentCase.id).where(IncidentCase.id == uuid.UUID(case_id)).with_for_update(nowait=True))
            seen["intake_free"] = other.scalar(text("SELECT pg_try_advisory_xact_lock(hashtextextended(:k, 0))"),
                                               {"k": f"aidflow:intake:{platform['id']}"})
            other.rollback()
        # a second officer pressing a button while the filing is in flight is told to wait
        seen["second"] = client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"}).status_code
        return {"case_no": "EMIC-AUTO-1", "status": "受理"}

    monkeypatch.setattr(emic, "mode", lambda: "api")
    monkeypatch.setattr(emic, "submit", submit)
    done = client.post(f"/v1/cases/{case_id}/review", json={"decision": "emic"})
    assert done.status_code == 200, done.text
    assert done.json()["case"]["status"] == "reported_emic" and done.json()["case"]["emic_case_no"] == "EMIC-AUTO-1"
    assert seen == {"calls": 1, "intake_free": True, "second": 409}
    # afterwards the guard is released: the case can be worked on normally
    assert client.post(f"/v1/cases/{case_id}/reopen", json={"reason": "測試"}).status_code == 200
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "dismiss"}).status_code == 200
    assert seen["calls"] == 1


def test_rejecting_reports_and_new_reports_keep_the_spot_count_right(client, platform):
    slug = platform["slug"]
    first = _report(client, slug, lat=24.22, lon=121.32)
    errors: list = []

    def reject():
        r = client.post(f"/v1/reports/{first['report_id']}/reject", json={"note": "誤報"})
        errors.append(r.status_code)

    def join():
        r = client.post(f"/v1/public/platforms/{slug}/reports", json={
            "category": "flooding", "lat": 24.22, "lon": 121.32, "client_key": f"k-{uuid.uuid4().hex}"})
        errors.append(r.status_code)

    threads = [threading.Thread(target=reject)] + [threading.Thread(target=join) for _ in range(3)]
    [t.start() for t in threads]
    [t.join(30) for t in threads]
    assert sorted(errors) == [200, 201, 201, 201]
    with SessionLocal() as db:
        live = db.scalar(select(func.count()).select_from(Report).where(
            Report.platform_id == uuid.UUID(platform["id"]), Report.status != "rejected"))
        clusters = db.execute(text("SELECT report_count FROM report_clusters WHERE platform_id = :p"),
                              {"p": platform["id"]}).scalars().all()
    assert live == 3 and sum(clusters) == 3

def test_private_evidence_only_visible_to_case_handlers(client, platform, auth_on, helper_submission):
    slug = platform["slug"]
    case_id = _case(client, slug, 24.13456, 121.23184)
    ho = _headers(client, _make_user("officer"))
    ha = _headers(client, _make_user("admin"))
    base = f"/v1/cases/{case_id}"
    assert client.post(base + "/review", headers=ho, json={"decision": "community"}).status_code == 200
    from tests.test_report_pipeline import _png_bytes

    after = [("files", ("after.png", _png_bytes(), "image/png"))]
    response = client.post(f"/v1/public/platforms/{slug}/cases/{case_id}/community-report", **helper_submission(after))
    assert response.status_code == 201, response.text
    full = client.get(base, headers=ho).json()
    masked = client.get(base, headers=ha).json()
    assert len(full["photos"]) == 2 and not masked["photos"]
    assert not any(e.get("helper_contact") or e.get("evidence_ids") for e in masked["events"])
    for photo in full["photos"]:
        url = f"/v1/photos/{photo['id']}/file"
        assert client.get(url, headers=ha).status_code == 403
        assert client.get(url, headers=ho).status_code == 200
