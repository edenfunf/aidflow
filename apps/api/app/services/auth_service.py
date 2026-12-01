"""Staff accounts and login (登入與帳號管理、身分驗證與授權).

- Passwords: Argon2id (argon2-cffi), never stored or logged in clear.
- Tokens: HS256 JWT carrying user id, role and the account's token_version;
  bumping token_version (password change, deactivation, role change) revokes
  every token issued before it.
- Lockout: AUTH_MAX_FAILED_ATTEMPTS consecutive failures lock the account for
  AUTH_LOCK_MINUTES. A name that does not exist (or a deactivated account) is
  counted the same way and answers with the same messages, lock notice
  included, every branch costs one Argon2 verification, and parallel attempts
  on one name are verified one after another whether or not it exists — so
  neither the response nor its timing says whether the username exists.
- Idle timeout: an account with no console request for AUTH_IDLE_MINUTES has
  its tokens revoked (server side, not only the browser timer).
- Every login, failure, lockout and account change is written to the outbox
  as an ``auth.*`` / ``user.*`` audit event.
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import secrets
import threading
import uuid
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

import jwt
from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError
from sqlalchemy import func, select, update
from sqlalchemy.exc import SQLAlchemyError
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import DomainError
from app.utils.logsafe import log_safe
from app.db.database import engine
from app.db.models import User
from app.domain.permissions import ROLE_LABELS, Perm, Role, has_perm
from app.services import outbox_service

logger = logging.getLogger("aidflow.auth")

_hasher = PasswordHasher()
_ALGO = "HS256"
# verified against when the username does not exist, so timing does not leak it
_DUMMY_HASH = _hasher.hash("aidflow-timing-equaliser")


class AuthError(DomainError):
    """Login failed. ``locked_until`` is set when the account is locked."""

    def __init__(self, message: str, *, locked_until: datetime | None = None) -> None:
        super().__init__(message)
        self.locked_until = locked_until


class AccountError(DomainError):
    """An account rule refused the change (password policy, last administrator…)."""


class AccountLockedError(AccountError):
    """Too many wrong passwords: the account is locked until ``locked_until``."""

    def __init__(self, message: str, *, locked_until: datetime | None = None) -> None:
        super().__init__(message)
        self.locked_until = locked_until


def _now() -> datetime:
    return datetime.now(timezone.utc)


def hash_password(password: str) -> str:
    return _hasher.hash(password)


def verify_password(password_hash: str, password: str) -> bool:
    try:
        return _hasher.verify(password_hash, password)
    except (VerificationError, InvalidHashError):
        return False


def validate_password(password: str) -> None:
    """Minimum length plus at least two character classes."""
    if len(password) < settings.AUTH_MIN_PASSWORD_LENGTH:
        raise AccountError(f"密碼至少需 {settings.AUTH_MIN_PASSWORD_LENGTH} 個字元")
    classes = sum([
        any(c.islower() for c in password),
        any(c.isupper() for c in password),
        any(c.isdigit() for c in password),
        any(not c.isalnum() for c in password),
    ])
    if classes < 2:
        raise AccountError("密碼需包含英文大小寫、數字或符號中至少兩種")


def _audit(db: Session, event_type: str, user: User | None, **payload) -> None:
    outbox_service.enqueue_event(
        db, event_type=event_type, aggregate_id=user.id if user else None,
        payload={"user_id": str(user.id) if user else None, "username": user.username if user else None, **payload},
    )


# ── tokens ────────────────────────────────────────────────────────────────
# development-only fallback: a configured AUTH_SECRET is required outside
# development (settings.startup_problems refuses to boot without one), so this
# random value never applies to a real deployment — it only keeps local runs
# and the test suite working without a secret in the repository.
_EPHEMERAL_SECRET = secrets.token_urlsafe(48)


def signing_secret() -> str:
    return settings.AUTH_SECRET.strip() or _EPHEMERAL_SECRET


_signing_secret = signing_secret


def issue_token(user: User) -> tuple[str, datetime]:
    exp = _now() + timedelta(hours=settings.AUTH_TOKEN_HOURS)
    token = jwt.encode(
        {"sub": str(user.id), "role": user.role, "ver": user.token_version, "exp": exp, "iat": _now()},
        _signing_secret(), algorithm=_ALGO,
    )
    return token, exp


# how often a request refreshes users.last_seen_at (one small UPDATE per user
# per minute at most, not one per request)
_TOUCH_EVERY = timedelta(seconds=60)


def _touch_last_seen(user_id: uuid.UUID, now: datetime) -> None:
    """Own short transaction: the caller's session may be in the middle of
    anything, and a failure here must never fail the request."""
    try:
        with engine.begin() as conn:
            conn.execute(
                update(User.__table__).where(User.__table__.c.id == user_id)
                # keep updated_at: this is not an account change
                .values(last_seen_at=now, updated_at=User.__table__.c.updated_at)
            )
    except SQLAlchemyError as exc:
        # the request goes on: the idle clock is simply not advanced this time
        logger.warning("could not record account activity: %s", type(exc).__name__)


def _idle_limit() -> timedelta | None:
    minutes = settings.AUTH_IDLE_MINUTES
    return timedelta(minutes=minutes) if minutes > 0 else None


def user_from_token(db: Session, token: str) -> User | None:
    try:
        claims = jwt.decode(token, _signing_secret(), algorithms=[_ALGO])
        user_id = uuid.UUID(str(claims.get("sub")))
    except (jwt.PyJWTError, ValueError):
        return None
    user = db.get(User, user_id)
    if user is None or not user.active or user.token_version != claims.get("ver"):
        return None
    idle = _idle_limit()
    if idle is not None:
        now = _now()
        seen = user.last_seen_at
        if seen is not None and now - seen > idle:
            # Nobody used this account for the whole idle window: every token
            # issued so far is revoked for good (a later login must not bring a
            # copied token back to life).
            user.token_version = (user.token_version or 0) + 1
            _audit(db, "auth.session_expired", user, reason="idle", idle_minutes=settings.AUTH_IDLE_MINUTES)
            db.commit()
            return None
        if seen is None or now - seen >= _TOUCH_EVERY:
            _touch_last_seen(user.id, now)
    return user


# ── login ─────────────────────────────────────────────────────────────────
_LOCKED_NOW = "登入失敗次數過多，帳號暫時鎖定"
_LOCKED = "帳號暫時鎖定，請稍後再試"
_BAD_CREDENTIALS = "帳號或密碼錯誤"


class _ShadowLockout:
    """Failure counting for names that have no usable account (unknown or
    deactivated), so they lock exactly like real ones: same threshold, same
    messages, same lock time. In memory and bounded; forgetting an entry only
    means that name starts counting again."""

    def __init__(self, capacity: int = 10_000) -> None:
        self._capacity = capacity
        self._entries: OrderedDict[str, tuple[int, datetime | None]] = OrderedDict()
        self._lock = threading.Lock()

    def locked_until(self, name: str, now: datetime) -> datetime | None:
        with self._lock:
            count, until = self._entries.get(name, (0, None))
            if until is not None and until <= now:
                self._entries[name] = (count, None)
                return None
            return until

    def fail(self, name: str, now: datetime) -> datetime | None:
        """Count one failure; returns the lock time when this one locks the name."""
        with self._lock:
            count, _ = self._entries.pop(name, (0, None))
            count += 1
            until = None
            if count >= settings.AUTH_MAX_FAILED_ATTEMPTS:
                count, until = 0, now + timedelta(minutes=settings.AUTH_LOCK_MINUTES)
            self._entries[name] = (count, until)
            while len(self._entries) > self._capacity:
                self._entries.popitem(last=False)
            return until

    def clear(self) -> None:
        with self._lock:
            self._entries.clear()


_shadow = _ShadowLockout()


def _name_fingerprint(name: str) -> str:
    """Keyed, so the audit log can tell that two failed attempts used the same
    name without holding the name (people type passwords into that box)."""
    key = hmac.new(signing_secret().encode("utf-8"), b"aidflow:attempted-username:v1", hashlib.sha256).digest()
    return hmac.new(key, name.encode("utf-8"), hashlib.sha256).hexdigest()[:12]


def _masked_name(name: str) -> str:
    return f"{name[:2]}***（{len(name)} 字元）"


def _fail_without_account(db: Session, name: str, password: str, *, ip: str | None, now: datetime,
                          user: User | None, reason: str) -> None:
    """Unknown name or deactivated account: one Argon2 verification like every
    other branch, then the same answers a real account would give."""
    verify_password(_DUMMY_HASH, password)
    until = _shadow.locked_until(name, now)
    if until is not None:
        _audit(db, "auth.login_blocked", user, ip=ip, reason=reason,
               **({} if user else {"attempted_username": _masked_name(name), "attempt_ref": _name_fingerprint(name)}))
        db.commit()
        raise AuthError(_LOCKED, locked_until=until)
    locked = _shadow.fail(name, now)
    _audit(db, "auth.login_failed", user, ip=ip, reason=reason,
           **({} if user else {"attempted_username": _masked_name(name), "attempt_ref": _name_fingerprint(name)}))
    db.commit()
    if locked is not None:
        raise AuthError(_LOCKED_NOW, locked_until=locked)
    raise AuthError(_BAD_CREDENTIALS)


# The row lock below makes parallel guesses for a real account queue up. An
# unknown name has no row to lock: its guesses ran side by side, and four
# requests at once told the two apart by how long they took together. So every
# name queues here first, before it touches the database (a waiting request
# holds no connection). Names share 256 locks; in process, one API instance.
_login_locks = tuple(threading.Lock() for _ in range(256))


def login(db: Session, username: str, password: str, *, ip: str | None) -> tuple[User, str, datetime]:
    name = (username or "").strip().lower()[:64]
    with _login_locks[hash(name) % len(_login_locks)]:
        return _login(db, name, password, ip=ip)


def _login(db: Session, name: str, password: str, *, ip: str | None) -> tuple[User, str, datetime]:
    # Row lock: parallel guesses for one account are verified one after another,
    # so the failure counter cannot be outrun (by another API instance either).
    user = db.scalar(select(User).where(func.lower(User.username) == name).with_for_update())
    now = _now()
    if user is None:
        _fail_without_account(db, name, password, ip=ip, now=now, user=None, reason="unknown_user")
    if not user.active:
        # never counted on the row (a deactivated account is not "locked"), but
        # answered like any other name
        _fail_without_account(db, name, password, ip=ip, now=now, user=user, reason="inactive")
    if user.locked_until and user.locked_until > now:
        verify_password(_DUMMY_HASH, password)  # same cost as the other branches
        _audit(db, "auth.login_blocked", user, ip=ip)
        db.commit()
        raise AuthError(_LOCKED, locked_until=user.locked_until)
    if not verify_password(user.password_hash, password):
        locked = _count_failure(db, user, now, ip=ip, event="auth.login_failed", reason="bad_password")
        db.commit()
        if locked:
            raise AuthError(_LOCKED_NOW, locked_until=locked)
        raise AuthError(_BAD_CREDENTIALS)
    user.failed_attempts = 0
    user.locked_until = None
    user.last_login_at = now
    idle = _idle_limit()
    if idle is not None and user.last_seen_at is not None and now - user.last_seen_at > idle:
        # sessions left idle past the limit end here, not when somebody next tries them
        user.token_version = (user.token_version or 0) + 1
    user.last_seen_at = now
    if _hasher.check_needs_rehash(user.password_hash):
        user.password_hash = hash_password(password)
    _audit(db, "auth.login", user, ip=ip, role=user.role)
    db.commit()
    db.refresh(user)
    token, exp = issue_token(user)
    return user, token, exp


def _count_failure(db: Session, user: User, now: datetime, *, ip: str | None, event: str, reason: str) -> datetime | None:
    """One more wrong password for this account. Returns the lock time when
    this failure reaches the limit. The caller commits."""
    user.failed_attempts = (user.failed_attempts or 0) + 1
    locked = None
    if user.failed_attempts >= settings.AUTH_MAX_FAILED_ATTEMPTS:
        locked = now + timedelta(minutes=settings.AUTH_LOCK_MINUTES)
        user.locked_until = locked
        user.failed_attempts = 0
        _audit(db, "auth.account_locked", user, ip=ip, minutes=settings.AUTH_LOCK_MINUTES, reason=reason)
    _audit(db, event, user, ip=ip, reason=reason)
    return locked


def logout(db: Session, user: User, *, ip: str | None) -> None:
    # the signed-out token stops working immediately (see the "ver" claim in issue_token)
    user.token_version = (user.token_version or 0) + 1
    _audit(db, "auth.logout", user, ip=ip)
    db.commit()


def change_password(db: Session, user: User, current: str, new: str, *, ip: str | None = None) -> tuple[str, datetime]:
    """The holder of a session proves they know the current password. Wrong
    guesses count toward the same lockout as login; reaching the limit locks
    the account and ends the session that was guessing."""
    db.refresh(user, with_for_update=True)
    now = _now()
    if user.locked_until and user.locked_until > now:
        verify_password(_DUMMY_HASH, current)
        raise AccountLockedError("密碼輸入錯誤次數過多，請稍後再試", locked_until=user.locked_until)
    if not verify_password(user.password_hash, current):
        locked = _count_failure(db, user, now, ip=ip, event="auth.password_change_failed", reason="bad_current_password")
        if locked:
            user.token_version = (user.token_version or 0) + 1
        db.commit()
        if locked:
            raise AccountLockedError("密碼輸入錯誤次數過多，帳號暫時鎖定並已登出", locked_until=locked)
        raise AccountError("目前密碼不正確")
    try:
        validate_password(new)
        if verify_password(user.password_hash, new):
            raise AccountError("新密碼不可與目前密碼相同")
    except AccountError:
        db.rollback()  # releases the row lock; nothing was changed
        raise
    user.password_hash = hash_password(new)
    user.token_version += 1
    user.must_change_password = False
    user.failed_attempts = 0
    user.last_seen_at = now
    _audit(db, "user.password_changed", user, by="self", ip=ip)
    db.commit()
    db.refresh(user)
    return issue_token(user)


# ── account management (admin) ────────────────────────────────────────────
def _check_role(role: str) -> None:
    if role not in {r.value for r in Role}:
        # the submitted value is not repeated in the message
        raise AccountError("未知的角色")


def list_users(db: Session) -> list[User]:
    return list(db.scalars(select(User).order_by(User.created_at.asc())).all())


def _actor_fields(actor: str | None, actor_user: User | None) -> dict:
    """Who did it, in a form that survives a later change of display name."""
    out: dict = {"by": actor}
    if actor_user is not None:
        out.update(by_user_id=str(actor_user.id), by_username=actor_user.username, by_role=actor_user.role)
    return out


def create_user(db: Session, *, username: str, display_name: str, role: str, password: str,
                actor: str | None, must_change_password: bool | None = None,
                actor_user: User | None = None) -> User:
    if must_change_password is None:
        must_change_password = settings.AUTH_FORCE_PASSWORD_CHANGE
    name = username.strip().lower()
    if not name or not all(c.isalnum() or c in "._-" for c in name):
        raise AccountError("帳號只能使用英數字與 . _ -")
    _check_role(role)
    validate_password(password)
    if db.scalar(select(User.id).where(func.lower(User.username) == name)):
        raise AccountError("此帳號已存在")
    user = User(username=name, display_name=display_name.strip() or name, role=role,
                password_hash=hash_password(password), must_change_password=must_change_password)
    db.add(user)
    db.flush()
    # 帳號管理者可藉由建立帳號取得個資查閱權限：建立者與新帳號是否可查閱個資一併留存
    _audit(db, "user.created", user, role=role, role_label=ROLE_LABELS.get(role),
           pii_access=has_perm(role, Perm.view_pii), **_actor_fields(actor, actor_user))
    db.commit()
    db.refresh(user)
    return user


def update_user(db: Session, user: User, *, actor_user: User | None, actor: str | None,
                display_name: str | None = None, role: str | None = None, active: bool | None = None,
                password: str | None = None) -> User:
    changes: dict = {}
    if password and actor_user is not None and actor_user.id == user.id:
        # resetting one's own password here would skip the current-password
        # check of POST /v1/auth/password (a borrowed session could take the account)
        raise AccountError("請至「帳號設定」以目前密碼變更自己的密碼")
    if display_name is not None and display_name.strip() and display_name.strip() != user.display_name:
        changes["previous_display_name"] = user.display_name
        user.display_name = display_name.strip()
        changes["display_name"] = user.display_name
    if role is not None and role != user.role:
        _check_role(role)
        if actor_user is not None and actor_user.id == user.id:
            raise AccountError("不可變更自己的角色")
        _ensure_admin_remains(db, user, new_role=role)
        changes["previous_role"] = user.role
        user.role = role
        user.token_version += 1
        changes["role"] = role
        changes["role_label"] = ROLE_LABELS.get(role)
    if active is not None and active != user.active:
        if actor_user is not None and actor_user.id == user.id and not active:
            raise AccountError("不可停用自己的帳號")
        if not active:
            _ensure_admin_remains(db, user, new_active=False)
        user.active = active
        user.token_version += 1
        changes["active"] = active
    if password:
        validate_password(password)
        user.password_hash = hash_password(password)
        user.token_version += 1
        user.must_change_password = settings.AUTH_FORCE_PASSWORD_CHANGE
        user.failed_attempts = 0
        user.locked_until = None
        changes["password_reset"] = True
    if changes:
        _audit(db, "user.updated", user, changes=changes, pii_access=has_perm(user.role, Perm.view_pii),
               **_actor_fields(actor, actor_user))
    db.commit()
    db.refresh(user)
    return user


def _ensure_admin_remains(db: Session, user: User, *, new_role: str | None = None, new_active: bool | None = None) -> None:
    if user.role != Role.admin.value or not user.active:
        return
    still_admin = (new_role or user.role) == Role.admin.value and (new_active if new_active is not None else user.active)
    if still_admin:
        return
    others = db.scalar(select(func.count()).select_from(User).where(
        User.role == Role.admin.value, User.active.is_(True), User.id != user.id)) or 0
    if not others:
        raise AccountError("至少需保留一位啟用中的系統管理者")


def bootstrap_admin(db: Session) -> User | None:
    """First start: create the initial administrator from the environment
    when the users table is empty.

    The password must satisfy the same policy as any other (a weak value
    creates no account — the reason is logged, never the value), and the
    account must change it at first login whatever AUTH_FORCE_PASSWORD_CHANGE
    says: the initial value sits in the host's environment variables."""
    if not settings.INITIAL_ADMIN_PASSWORD:
        return None
    if db.scalar(select(func.count()).select_from(User)):
        return None
    try:
        validate_password(settings.INITIAL_ADMIN_PASSWORD)
    except AccountError as exc:
        # the rule that failed (our own wording) — never the configured value
        logger.error("INITIAL_ADMIN_PASSWORD 不符合密碼規則：未建立初始系統管理者，請更正後重新啟動")
        logger.error("初始系統管理者未通過的規則：%s", log_safe(exc.message))
        return None
    user = User(username=settings.INITIAL_ADMIN_USERNAME.strip().lower() or "admin", display_name="系統管理者",
                role=Role.admin.value, password_hash=hash_password(settings.INITIAL_ADMIN_PASSWORD),
                must_change_password=True)
    db.add(user)
    db.flush()
    _audit(db, "user.created", user, role=user.role, by="bootstrap")
    db.commit()
    db.refresh(user)
    return user
