"""LINE group binding (LINE 群組綁定設定).

How a county connects its notification group to a platform:

  1. 系統管理者 or 業務主管 opens the platform's LINE settings and reads the
     6-character binding code shown there.
  2. Someone invites the LINE bot into the county's notification group.
  3. In the group, send 「綁定 ABC123」. The webhook (signature-verified)
     binds that group to the platform and replies with a confirmation.

A group id can also be entered by hand on the settings page. Only one group
per platform. Through the chat, a code never takes a binding over: a platform
that already notifies another group (or a group that already serves another
platform) must be unbound on the settings page first.

Individuals can receive the same notifications: add the bot as a friend and
send the same 「綁定 ABC123」 in the 1:1 chat. Any number of people (up to
MAX_USERS) may subscribe alongside the group; 「取消綁定」 or blocking the bot
unsubscribes, and the administrator can remove a person from the settings page.

The code is a short-lived enrolment secret, not a password:
  - it expires LINE_BIND_CODE_MINUTES after it was issued (the settings page
    then shows a fresh one);
  - binding a group uses it up — the code typed into a group chat stays in
    that chat's history, so it is replaced at once;
  - several individuals may use the same code while it is valid (the
    supervisor reads it out to the officers on duty);
  - a LINE user or group that sends LINE_BIND_MAX_FAILED_ATTEMPTS wrong codes
    within an hour is ignored for the rest of that hour;
  - webhook events older than LINE_WEBHOOK_MAX_AGE_MINUTES, or seen before,
    are not processed (a captured signed request cannot be replayed later).
"""
from __future__ import annotations

import hashlib
import hmac
import logging
import re
import secrets
import string
import threading
import time
from collections import OrderedDict
from datetime import datetime, timedelta, timezone

from sqlalchemy import select
from sqlalchemy.orm import Session
from sqlalchemy.orm.attributes import flag_modified

from app.connectors import line
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.core.errors import DomainError
from app.utils.logsafe import log_safe
from app.db.models import LineGroup, Platform
from app.services import outbox_service

logger = logging.getLogger("aidflow.line")

_CODE_ALPHABET = string.ascii_uppercase.replace("O", "").replace("I", "") + "23456789"
_BIND_RE = re.compile(r"^\s*(綁定)?\s*([A-Za-z0-9]{6})\s*$")
_HINT = "要在這裡接收新災情通知，請輸入後台「LINE 通知」頁面上的 6 碼綁定代碼。\n不想再收到時輸入「取消綁定」。"
_WRONG_CODE = "綁定代碼不正確或已過期，請確認後台「LINE 通知」頁面目前顯示的代碼。"
_TOO_MANY = "綁定代碼輸入錯誤次數過多，請一小時後再試，或洽系統管理者／業務主管。"
_UNBIND_RE = re.compile(r"^\s*(取消|解除)綁定\s*$")
_GROUP_ID_RE = re.compile(r"[CR][0-9a-f]{32}")
_USER_ID_RE = re.compile(r"U[0-9a-f]{32}")
MAX_USERS = 30


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _lock_platform(db: Session, platform: Platform) -> None:
    """Row lock + fresh read for the rest of this transaction. The LINE settings
    live in one JSON document that is rewritten as a whole, so two people
    binding at the same moment each wrote back the list without the other.
    FOR NO KEY UPDATE: enough to keep other writers of the row out, and it does
    not hold up the foreign-key check of a citizen's report being stored."""
    db.refresh(platform, with_for_update={"key_share": True})


def _set_config(platform: Platform, **values) -> None:
    cfg = dict(platform.configuration or {})
    for k, v in values.items():
        if v is None:
            cfg.pop(k, None)
        else:
            cfg[k] = v
    platform.configuration = cfg
    flag_modified(platform, "configuration")


def _code_lifetime() -> timedelta:
    return timedelta(minutes=min(max(settings.LINE_BIND_CODE_MINUTES, 1), 24 * 60))


def _parse_time(value) -> datetime | None:
    try:
        at = datetime.fromisoformat(str(value))
    except (TypeError, ValueError):
        return None
    return at if at.tzinfo else at.replace(tzinfo=timezone.utc)


def _current_code(platform: Platform, now: datetime | None = None) -> tuple[str | None, datetime | None]:
    """The stored code while it is still valid → (code, expires_at). A code
    without an expiry was issued before codes expired: it is not honoured."""
    cfg = platform.configuration or {}
    code, expires = cfg.get("line_bind_code"), _parse_time(cfg.get("line_bind_code_expires_at"))
    if not code or expires is None or expires <= (now or _now()):
        return None, None
    return str(code), expires


def _issue_code(platform: Platform) -> tuple[str, datetime]:
    code = "".join(secrets.choice(_CODE_ALPHABET) for _ in range(6))
    expires = _now() + _code_lifetime()
    _set_config(platform, line_bind_code=code, line_bind_code_expires_at=expires.isoformat())
    return code, expires


def bind_code(db: Session, platform: Platform, *, regenerate: bool = False, actor: str | None = None) -> str:
    """The valid code, issuing a new one when there is none (never issued,
    expired, used up by a group binding) or when ``regenerate`` asks for it."""
    code, _ = _current_code(platform)
    if code and not regenerate:
        return code
    _lock_platform(db, platform)
    code, _ = _current_code(platform)
    if code and not regenerate:  # somebody else issued one while we waited for the lock
        return code
    code, expires = _issue_code(platform)
    if regenerate:
        outbox_service.enqueue_event(db, event_type="line.code_regenerated", aggregate_id=platform.id,
                                     payload={"platform_id": str(platform.id), "by": actor,
                                              "expires_at": expires.isoformat()})
    db.commit()
    return code


def _user_key(user_id: str) -> str:
    """Opaque handle for the settings page — the raw LINE user id stays server-side."""
    return hashlib.sha256(user_id.encode()).hexdigest()[:16]


def users(platform: Platform) -> list[dict]:
    return [u for u in (platform.configuration or {}).get("line_users") or [] if isinstance(u, dict) and u.get("id")]


def recipients(platform: Platform) -> list[tuple[str, str]]:
    """Everyone a staff notification goes to → [(LINE id, masked label)]."""
    out: list[tuple[str, str]] = []
    group_id = (platform.configuration or {}).get("line_group_id")
    if group_id:
        out.append((group_id, f"群組 {group_id[:8]}…"))
    out += [(u["id"], f"個人 {u.get('name') or u['id'][:8] + '…'}") for u in users(platform)]
    return out


def status(db: Session, platform: Platform, *, with_code: bool = True) -> dict:
    """``with_code`` False (a role that may not bind): no code is shown, and
    none is issued on that reader's behalf."""
    cfg = platform.configuration or {}
    group_id = cfg.get("line_group_id")
    people = users(platform)
    bot = line.bot_info() or {}
    code = expires = None
    if with_code:
        code = bind_code(db, platform)
        _, expires = _current_code(platform)
    return {
        "token_configured": line.is_configured(),
        # None = no key to check; False = LINE rejected the key
        "token_valid": bot.get("ok") if bot else None,
        "token_error": bot.get("error"),
        "bot_name": bot.get("name"),
        "bot_basic_id": bot.get("basic_id"),
        "bot_picture_url": bot.get("picture_url"),
        "quota_limit": bot.get("quota_limit"),
        "quota_used": bot.get("quota_used"),
        "webhook_enabled": line.webhook_enabled(),
        # anyone at all receiving notifications
        "bound": bool(group_id or people),
        "group_bound": bool(group_id),
        "users": [{"key": _user_key(u["id"]), "name": u.get("name"), "bound_at": u.get("bound_at")} for u in people],
        "group_id_masked": f"{group_id[:8]}…" if group_id else None,
        "bound_at": cfg.get("line_bound_at"),
        "bind_code": code,
        "bind_code_expires_at": expires.isoformat() if expires else None,
        "bind_code_minutes": int(_code_lifetime().total_seconds() // 60),
        "webhook_path": "/v1/line/webhook",
    }


class LineBindingError(DomainError, ValueError):
    """The id cannot be bound. Also a ValueError, which is what callers of
    ``bind_group`` / ``bind_user`` have always caught."""


class GroupBindingConflict(LineBindingError):
    """Binding through the chat would take an existing binding over.
    ``side`` says which one is already taken: "platform" or "group"."""

    def __init__(self, side: str) -> None:
        super().__init__("已有其他綁定，請先解除原本的綁定")
        self.side = side


def bind_group(db: Session, platform: Platform, group_id: str, *, actor: str, replace: bool = True) -> None:
    """``replace`` True is the settings page (a signed-in manage_line holder
    decides): the previous group of the platform, or the previous platform of
    the group, is detached. ``replace`` False is the chat: anything already
    bound stays bound and GroupBindingConflict says which side is taken; a
    successful binding there uses the code up."""
    group_id = group_id.strip()
    if not _GROUP_ID_RE.fullmatch(group_id):
        raise LineBindingError("LINE 群組 ID 格式不正確（應為 C 開頭、33 碼）")
    # the platform this group serves now (if any) is written to as well: both rows
    # are locked, always in the same order, before anything is read for good
    row = db.scalar(select(LineGroup).where(LineGroup.group_id == group_id))
    previous = db.get(Platform, row.platform_id) if row is not None and row.platform_id else None
    for target in sorted({p.id: p for p in (platform, previous) if p is not None}.values(), key=lambda p: p.id):
        _lock_platform(db, target)
    row = db.scalar(select(LineGroup).where(LineGroup.group_id == group_id).execution_options(populate_existing=True))
    if not replace:
        current = (platform.configuration or {}).get("line_group_id")
        if current and current != group_id:
            db.rollback()
            raise GroupBindingConflict("platform")
        if row is not None and row.platform_id and row.platform_id != platform.id:
            db.rollback()
            raise GroupBindingConflict("group")
    if row is None:
        row = LineGroup(group_id=group_id)
        db.add(row)
    # a group notifies one platform; a platform notifies one group
    for other in db.scalars(select(LineGroup).where(LineGroup.platform_id == platform.id,
                                                    LineGroup.group_id != group_id)).all():
        other.platform_id = None
        other.status = "joined"
    if row.platform_id and row.platform_id != platform.id:
        previous = db.get(Platform, row.platform_id)
        if previous is not None:
            _lock_platform(db, previous)  # already held, unless the group was moved in that instant
            if (previous.configuration or {}).get("line_group_id") == group_id:
                _set_config(previous, line_group_id=None, line_bound_at=None)
    row.platform_id = platform.id
    row.status = "bound"
    row.bound_at = _now()
    _set_config(platform, line_group_id=group_id, line_bound_at=row.bound_at.isoformat())
    if not replace:
        # bound through the chat: the code that was just typed there is now in
        # that chat's history for every member, past and future — it stops
        # working here (the settings page shows a new one)
        _set_config(platform, line_bind_code=None, line_bind_code_expires_at=None)
    outbox_service.enqueue_event(db, event_type="line.group_bound", aggregate_id=platform.id,
                                 payload={"platform_id": str(platform.id), "group": group_id[:8], "by": actor})
    db.commit()


def unbind(db: Session, platform: Platform, *, actor: str) -> None:
    _lock_platform(db, platform)
    group_id = (platform.configuration or {}).get("line_group_id")
    if group_id:
        row = db.scalar(select(LineGroup).where(LineGroup.group_id == group_id))
        if row is not None:
            row.platform_id = None
            row.status = "joined"
    _set_config(platform, line_group_id=None, line_bound_at=None)
    outbox_service.enqueue_event(db, event_type="line.group_unbound", aggregate_id=platform.id,
                                 payload={"platform_id": str(platform.id), "by": actor})
    db.commit()


def bind_user(db: Session, platform: Platform, user_id: str, *, actor: str) -> bool:
    """Subscribe one person. False when the platform already has MAX_USERS."""
    if not _USER_ID_RE.fullmatch(user_id):
        raise LineBindingError("LINE 使用者 ID 格式不正確")
    # first look without a lock: LINE is asked for the name (an outbound call of
    # up to seconds) only when the person is new, and before any row is locked
    if any(u["id"] == user_id for u in users(platform)):
        return True
    if len(users(platform)) >= MAX_USERS:
        return False
    db.rollback()
    name = line.display_name(user_id)
    _lock_platform(db, platform)
    people = users(platform)
    if any(u["id"] == user_id for u in people):
        db.rollback()  # somebody else added this person meanwhile; releases the row
        return True
    if len(people) >= MAX_USERS:
        db.rollback()
        return False
    people.append({"id": user_id, "name": name, "bound_at": _now().isoformat()})
    _set_config(platform, line_users=people)
    outbox_service.enqueue_event(db, event_type="line.user_bound", aggregate_id=platform.id,
                                 payload={"platform_id": str(platform.id), "user": _user_key(user_id), "by": actor})
    db.commit()
    return True


def unbind_user(db: Session, platform: Platform, key: str, *, actor: str) -> bool:
    """Remove one person by settings-page key (or raw id). False if not found."""
    _lock_platform(db, platform)
    people = users(platform)
    kept = [u for u in people if key not in (u["id"], _user_key(u["id"]))]
    if len(kept) == len(people):
        db.rollback()  # nothing changed; releases the row
        return False
    _set_config(platform, line_users=kept or None)
    outbox_service.enqueue_event(db, event_type="line.user_unbound", aggregate_id=platform.id,
                                 payload={"platform_id": str(platform.id), "by": actor})
    db.commit()
    return True


def _unbind_user_everywhere(db: Session, user_id: str, *, actor: str) -> list[str]:
    names = []
    for p in db.scalars(select(Platform)).all():
        if any(u["id"] == user_id for u in users(p)) and unbind_user(db, p, user_id, actor=actor):
            names.append(p.name)
    return names


def _platform_for_code(db: Session, code: str) -> Platform | None:
    now = _now()
    found = None
    for p in db.scalars(select(Platform)).all():
        current, _ = _current_code(p, now)
        # compare every candidate, in constant time each
        if current and hmac.compare_digest(current.encode("utf-8"), code.encode("utf-8")) and found is None:
            found = p
    return found


# ── wrong-code throttle and replay guard (in memory, one API instance) ────
_ATTEMPT_WINDOW_SECONDS = 3600.0


class _WrongCodes:
    """Wrong codes per LINE user / group id over the last hour."""

    def __init__(self, capacity: int = 10_000) -> None:
        self._capacity = capacity
        self._hits: OrderedDict[str, list[float]] = OrderedDict()
        self._warned: dict[str, float] = {}
        self._lock = threading.Lock()

    def _recent(self, source_id: str, now: float) -> list[float]:
        hits = [t for t in self._hits.get(source_id, []) if now - t < _ATTEMPT_WINDOW_SECONDS]
        if hits:
            self._hits[source_id] = hits
        else:
            self._hits.pop(source_id, None)
            self._warned.pop(source_id, None)
        return hits

    def blocked(self, source_id: str) -> bool:
        with self._lock:
            return len(self._recent(source_id, time.monotonic())) >= max(settings.LINE_BIND_MAX_FAILED_ATTEMPTS, 1)

    def add(self, source_id: str) -> str:
        """Count one wrong code → "more" (attempts remain), "last" (this one
        reached the limit: say so once) or "silent" (already told)."""
        now = time.monotonic()
        with self._lock:
            hits = self._recent(source_id, now)
            hits.append(now)
            self._hits[source_id] = hits
            self._hits.move_to_end(source_id)
            while len(self._hits) > self._capacity:
                gone, _ = self._hits.popitem(last=False)
                self._warned.pop(gone, None)
            if len(hits) < max(settings.LINE_BIND_MAX_FAILED_ATTEMPTS, 1):
                return "more"
            if source_id in self._warned:
                return "silent"
            self._warned[source_id] = now
            return "last"

    def clear(self) -> None:
        with self._lock:
            self._hits.clear()
            self._warned.clear()


_wrong_codes = _WrongCodes()


def _blocked(source_id: str) -> bool:
    """True when this LINE user / group already used up its wrong codes."""
    return _wrong_codes.blocked(source_id)


def _wrong_code(source_id: str, token: str | None, *, message: str = _WRONG_CODE) -> None:
    """Count a wrong code. The sender is answered while attempts remain, told
    once that the limit is reached, and then not answered at all."""
    outcome = _wrong_codes.add(source_id)
    if outcome == "more":
        _reply(token, message)
    elif outcome == "last":
        logger.warning("LINE bind code: too many wrong attempts from %s…", log_safe(source_id, 8))
        _reply(token, _TOO_MANY)


_seen_events: OrderedDict[str, float] = OrderedDict()
_seen_lock = threading.Lock()


def _is_replay(ev: dict) -> bool:
    """LINE stamps every event with its time (ms) and a unique id. An event
    that is too old, or whose id was already processed, is a redelivery or a
    replayed capture: it is skipped."""
    max_age = settings.LINE_WEBHOOK_MAX_AGE_MINUTES
    if max_age <= 0:
        return False
    window = max_age * 60.0
    sent_at = _event_time(ev)
    event_id = _event_id(ev)
    if sent_at is None or event_id is None:
        # LINE always sends both: without them the event's age and identity
        # cannot be checked, so it is not processed
        logger.warning("LINE webhook event ignored: no usable timestamp or event id")
        return True
    age = time.time() - sent_at
    if age > window or age < -300:
        # visible to the operator: a server clock that is off by minutes
        # would make every event look stale
        logger.warning("LINE webhook event ignored: its timestamp is %d s from the server clock", int(age))
        return True
    now = time.monotonic()
    with _seen_lock:
        while _seen_events and (len(_seen_events) > 20_000 or now - next(iter(_seen_events.values())) > window + 300):
            _seen_events.popitem(last=False)
        if event_id in _seen_events:
            return True
        _seen_events[event_id] = now
    return False


def _event_time(ev: dict) -> float | None:
    """The event's time in seconds, or None when it is missing or not a number
    a clock can show (JSON numbers include 1e999, which is read as infinity)."""
    stamp = ev.get("timestamp")
    if isinstance(stamp, bool) or not isinstance(stamp, (int, float)) or not abs(stamp) < 1e15:
        return None
    return stamp / 1000.0


def _event_id(ev: dict) -> str | None:
    value = ev.get("webhookEventId")
    return value[:64] if isinstance(value, str) and value else None


def _forget_event(ev: dict) -> None:
    """Processing failed: LINE will deliver the event again, and that delivery
    must not be mistaken for a replay."""
    event_id = _event_id(ev)
    if event_id is not None:
        with _seen_lock:
            _seen_events.pop(event_id, None)


def reset_guards() -> None:
    """Forget throttle and replay state (tests)."""
    _wrong_codes.clear()
    with _seen_lock:
        _seen_events.clear()


def _handle_user_event(db: Session, ev: dict, user_id: str) -> bool:
    etype, token = ev.get("type"), ev.get("replyToken")
    if etype == "follow":
        _reply(token, "AidFlow 災情通報機器人。\n要在這裡接收新災情通知，請輸入後台「LINE 通知」頁面上的「綁定 代碼」。")
        return True
    if etype == "unfollow":  # blocked the bot: pushes would fail from now on
        _unbind_user_everywhere(db, user_id, actor="LINE 封鎖")
        return True
    if etype != "message" or (ev.get("message") or {}).get("type") != "text":
        return False
    text = ev["message"].get("text")
    if not isinstance(text, str):
        return False
    if _UNBIND_RE.match(text):
        names = _unbind_user_everywhere(db, user_id, actor="LINE 個人取消")
        _reply(token, f"已取消「{'、'.join(names)}」的通知。" if names else "您目前沒有綁定任何通知。")
        return True
    m = _BIND_RE.match(text)
    if not m:
        _reply(token, _HINT)  # a 1:1 chat should never look dead
        return False
    if _blocked(user_id):
        return False  # used up its attempts: no lookup, no answer
    platform = _platform_for_code(db, m.group(2).upper())
    if platform is None:
        # counted either way (the code alone is accepted here, so a bare
        # 6-character message is a guess too); only 「綁定 …」 is called wrong
        _wrong_code(user_id, token, message=_WRONG_CODE if m.group(1) else _HINT)
        return False
    try:
        added = bind_user(db, platform, user_id, actor="LINE 個人綁定")
    except ValueError:
        return False
    if not added:
        _reply(token, f"「{platform.name}」的個人通知名額已滿，請洽系統管理者或業務主管。")
        return False
    _reply(token, f"已綁定「{platform.name}」。之後有新災情通報時，會在這裡通知您。\n不想再收到時輸入「取消綁定」。")
    return True


def _reply(token: str | None, text: str) -> None:
    if not token or not line.is_configured():
        return
    try:
        line.reply_text(token, text)
    except ConnectorError as exc:
        # a failed reply must not break the webhook — LINE retries delivery
        logger.info("LINE reply skipped: %s", log_safe(exc.reason))


def _handle_group_text(db: Session, ev: dict, group_id: str) -> bool:
    text = ev["message"].get("text")
    m = _BIND_RE.match(text) if isinstance(text, str) else None
    if not m:
        return False
    token = ev.get("replyToken")
    if _blocked(group_id):
        return False
    platform = _platform_for_code(db, m.group(2).upper())
    if platform is None:
        # a bare 6-letter word in a group chat is just chat: it is neither
        # answered nor counted; only 「綁定 XXXXXX」 is an attempt
        if m.group(1):
            _wrong_code(group_id, token)
        return False
    try:
        bind_group(db, platform, group_id, actor="LINE 群組綁定", replace=False)
    except GroupBindingConflict as exc:
        _reply(token, (
            f"「{platform.name}」已綁定另一個群組。" if exc.side == "platform" else "本群組已綁定其他災害平台。"
        ) + "請系統管理者或業務主管先在政府管理後台「LINE 通知」頁面解除原本的綁定，再重新輸入新的綁定代碼。")
        return False
    except ValueError:
        _reply(token, "此聊天室無法綁定，請在 LINE 群組中操作。")
        return False
    _reply(token, f"已綁定「{platform.name}」。之後有新災情通報時，會通知本群組。")
    return True


def handle_webhook(db: Session, body: dict) -> int:
    """Process verified webhook events. Returns how many were handled."""
    handled = 0
    events = body.get("events")
    for ev in events if isinstance(events, list) else []:
        if not isinstance(ev, dict) or _is_replay(ev):
            continue
        done = False
        try:
            handled += _handle_event(db, ev)
            done = True
        finally:
            if not done:
                _forget_event(ev)
    return handled


def _handle_event(db: Session, ev: dict) -> int:
    source = ev.get("source") if isinstance(ev.get("source"), dict) else {}
    group_id = source.get("groupId") or source.get("roomId")
    if not group_id:
        user_id = source.get("userId")
        # ids are checked before anything is looked up or stored with them
        if source.get("type") != "user" or not isinstance(user_id, str) or not _USER_ID_RE.fullmatch(user_id):
            return 0
        if ev.get("type") == "message" and not isinstance(ev.get("message"), dict):
            return 0
        return int(_handle_user_event(db, ev, user_id))
    if not isinstance(group_id, str) or not _GROUP_ID_RE.fullmatch(group_id):
        return 0
    etype = ev.get("type")
    if etype == "join":
        row = db.scalar(select(LineGroup).where(LineGroup.group_id == group_id))
        if row is None:
            db.add(LineGroup(group_id=group_id, status="joined"))
        elif row.status == "left":
            row.status = "joined"
        db.commit()
        _reply(ev.get("replyToken"),
               "AidFlow 災情通報機器人已加入。\n請系統管理者或業務主管在政府管理後台「LINE 通知」頁面取得綁定代碼，"
               "並在此群組輸入「綁定 代碼」。")
        return 1
    if etype == "leave":
        row = db.scalar(select(LineGroup).where(LineGroup.group_id == group_id))
        if row is not None:
            if row.platform_id:
                p = db.get(Platform, row.platform_id)
                if p is not None:
                    _lock_platform(db, p)
                    if (p.configuration or {}).get("line_group_id") == group_id:
                        _set_config(p, line_group_id=None, line_bound_at=None)
                        outbox_service.enqueue_event(
                            db, event_type="line.group_unbound", aggregate_id=p.id,
                            payload={"platform_id": str(p.id), "by": "LINE 群組移除機器人"})
            row.platform_id = None
            row.status = "left"
            db.commit()
        return 1
    if etype == "message" and isinstance(ev.get("message"), dict) and ev["message"].get("type") == "text":
        return int(_handle_group_text(db, ev, group_id))
    return 0
