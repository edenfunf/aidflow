"""Outbound notifications (LINE BOT 群組通知、進度通知).

Two audiences:

  staff     — the county LINE group bound to the platform receives a push when
              a new incident spot is reported, when a case needs review, and
              when a citizen reports a small case as handled.
  reporters — citizens who ticked 「接收案件進度」 and left an e-mail get a
              message each time their case changes status.

Rules: call these only *after* the business transaction has committed; they
never raise. Every attempt is written to ``notification_logs`` (recipient
masked). Unconfigured channels are logged as ``simulated`` — nothing is sent
and nothing pretends it was. Real sends run on a short-lived worker thread so a
slow mail server cannot hold up the citizen's request.
"""
from __future__ import annotations

import hashlib
import logging
import threading
import time
import uuid
from collections import deque

from sqlalchemy import select
from sqlalchemy.orm import Session

from app.connectors import line, mailer
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.db.database import SessionLocal
from app.db.models import IncidentCase, NotificationLog, Platform, Report, ReportCluster
from app.domain.case_states import public_label
from app.domain.categories import category_label
from app.utils.logsafe import error_trace, log_safe

logger = logging.getLogger("aidflow.notify")

_SEVERITY = {"critical": "極高", "high": "高", "medium": "中", "low": "低"}
# statuses a subscribed reporter hears about
_REPORTER_MILESTONES = {"pending_review", "reported_emic", "emic_processing", "community_open",
                        "community_submitted", "closed", "dismissed"}


def mask_email(addr: str | None) -> str | None:
    if not addr or "@" not in addr:
        return None
    local, domain = addr.split("@", 1)
    return f"{local[:1]}***@{domain}"


def _web() -> str:
    return settings.WEB_PUBLIC_BASE_URL.rstrip("/")


def _safe_detail(detail: str | None) -> str | None:
    """The log is readable by every console role and its recipient column is
    masked on purpose — so no e-mail address may come in through the free-text
    reason either (a mail server's refusal can quote the address)."""
    from app.services.privacy_service import redact_emails

    return redact_emails(detail or "")[:500] or None


def _log(job: dict, status: str, detail: str | None) -> None:
    try:
        with SessionLocal() as s:
            s.add(NotificationLog(
                platform_id=job.get("platform_id"), case_id=job.get("case_id"), report_id=job.get("report_id"),
                channel=job["channel"], kind=job["kind"], recipient=job.get("masked"), status=status,
                detail=_safe_detail(detail),
            ))
            s.commit()
    except Exception as exc:  # noqa: BLE001
        # Deliberately broad: writing the delivery record must never break the
        # request (or the worker thread) that triggered the notification.
        logger.error("could not write a notification log row (%s / %s): %s",
                     log_safe(job.get("channel")), log_safe(job.get("kind")), error_trace(exc))


def _send(job: dict) -> tuple[str, str | None]:
    """→ (status, detail). Never raises; the outcome is logged."""
    try:
        if job["channel"] == "line":
            ref = line.push_text(job["to"], job["text"])
            status, detail = "sent", f"LINE request id {ref}" if ref else None
        else:
            mailer.send(job["to"], job["subject"], job["text"])
            status, detail = "sent", None
    except ConnectorError as exc:
        # ``reason`` is wording written in the connectors, not exception text
        status, detail = "failed", exc.reason
    except Exception as exc:  # noqa: BLE001
        # Deliberately broad: this runs on a worker thread after the citizen's
        # request was answered, and one failed delivery must not stop the others.
        # Class, file and line are recorded, never the exception's text: it can
        # quote the recipient's address, which belongs neither in the server log
        # nor in the notification log every console role can read.
        logger.warning("notification send failed (%s): %s", log_safe(job.get("kind")), error_trace(exc, text=False))
        status, detail = "failed", "未預期的錯誤，已記錄於系統紀錄"
    detail = _safe_detail(detail)
    _log(job, status, detail)
    return status, detail


# ── per-address cap for reporter e-mail ───────────────────────────────────
# The address on a report is whatever was typed; nothing proves the reporter
# owns it. Without a ceiling, submitting reports with somebody else's address
# makes this system mail that person at the rate reports can be filed. So each
# address gets at most EMAIL_MAX_PER_ADDRESS_PER_HOUR / _PER_DAY progress
# mails; the rest is logged as skipped. Keyed by a hash (no address is kept in
# memory longer than the send), in process, reset by a restart.
_mail_lock = threading.Lock()
_mail_sent: dict[str, deque[float]] = {}


def _mail_allowed(address: str, now: float | None = None) -> bool:
    per_hour, per_day = settings.EMAIL_MAX_PER_ADDRESS_PER_HOUR, settings.EMAIL_MAX_PER_ADDRESS_PER_DAY
    if per_hour <= 0 and per_day <= 0:
        return True
    key = hashlib.sha256(address.strip().lower().encode("utf-8")).hexdigest()
    now = time.monotonic() if now is None else now
    with _mail_lock:
        sent = _mail_sent.setdefault(key, deque())
        while sent and now - sent[0] >= 86400:
            sent.popleft()
        last_hour = sum(1 for t in sent if now - t < 3600)
        if (per_hour > 0 and last_hour >= per_hour) or (per_day > 0 and len(sent) >= per_day):
            return False
        sent.append(now)
        if len(_mail_sent) > 20_000:
            for k in [k for k, v in _mail_sent.items() if not v or now - v[-1] >= 86400]:
                _mail_sent.pop(k, None)
        return True


def reset_mail_caps() -> None:
    with _mail_lock:
        _mail_sent.clear()


def _deliver(job: dict) -> str:
    configured = line.is_configured() if job["channel"] == "line" else mailer.is_configured()
    if not job.get("to"):
        _log(job, "skipped", job.get("skip_reason") or "沒有收件對象")
        return "skipped"
    if job["channel"] == "email" and not _mail_allowed(job["to"]):
        _log(job, "skipped", "此收件位址的通知信已達上限（每小時／每日），本次未寄出")
        return "skipped"
    if not configured:
        why = "LINE_CHANNEL_ACCESS_TOKEN 未設定" if job["channel"] == "line" else "未設定寄信方式（RESEND_API_KEY 或 SMTP_HOST）"
        _log(job, "simulated", f"{why}；未實際送出")
        return "simulated"
    threading.Thread(target=_send, args=(job,), daemon=True, name=f"notify-{job['kind']}").start()
    return "queued"


# ── staff (LINE group + individuals) ──────────────────────────────────────
def _staff_job(platform: Platform, kind: str, text: str, to: str | None, masked: str | None, *, case_id=None, report_id=None) -> dict:
    return {"channel": "line", "kind": kind, "to": to, "masked": masked, "text": text, "platform_id": platform.id,
            "case_id": case_id, "report_id": report_id, "skip_reason": "此平台尚未綁定 LINE 群組或個人"}


def _staff(platform: Platform, kind: str, text: str, *, case_id=None, report_id=None) -> str:
    from app.services import line_service

    targets = line_service.recipients(platform) or [(None, None)]
    results = [_deliver(_staff_job(platform, kind, text, to, masked, case_id=case_id, report_id=report_id))
               for to, masked in targets]
    return results[0]


# ── new-report push throttle ──────────────────────────────────────────────
# Anyone can submit reports, and every report at a new spot (or without a
# location) pushes a LINE message to the whole group — a message per member
# against a monthly quota. A flood of junk reports would silence the channel
# for the rest of the month. So per platform: at most LINE_NEW_REPORT_PUSH_LIMIT
# single pushes per window; beyond that one digest (「另有 n 筆」) per half
# window, and the rest is only logged. Review requests are never throttled.
_throttle_lock = threading.Lock()
_throttle: dict[uuid.UUID, dict] = {}


def _new_report_gate(platform_id: uuid.UUID, now: float | None = None) -> tuple[str, int]:
    """→ ("push", 0) | ("digest", how many were held back since the last one) | ("skip", 0)."""
    limit = settings.LINE_NEW_REPORT_PUSH_LIMIT
    window = float(settings.LINE_NEW_REPORT_PUSH_WINDOW_SECONDS)
    if limit <= 0 or window <= 0:
        return "push", 0
    now = time.monotonic() if now is None else now
    with _throttle_lock:
        state = _throttle.setdefault(platform_id, {"sent": deque(), "held": 0, "digest_at": None})
        sent: deque[float] = state["sent"]
        while sent and now - sent[0] >= window:
            sent.popleft()
        if len(sent) < limit:
            sent.append(now)
            if not state["held"]:
                state["digest_at"] = None
            return "push", 0
        state["held"] += 1
        last = state["digest_at"]
        if last is None or now - last >= window / 2:
            held, state["held"], state["digest_at"] = state["held"], 0, now
            return "digest", held
        return "skip", 0


def reset_throttle() -> None:
    with _throttle_lock:
        _throttle.clear()


def staff_new_report(platform: Platform, report: Report, cluster: ReportCluster | None) -> str:
    """A report that opened a new spot (or carries no location) — the group
    should know something new came in. Reports joining an existing spot do not
    push again; the review message covers them."""
    where = report.town or "位置未提供"
    lines = [
        f"【新災情通報】{platform.name}",
        f"{category_label(report.category)}｜{where}｜嚴重度 {_SEVERITY.get(report.triage_severity, report.triage_severity)}",
    ]
    if report.description:
        from app.services.privacy_service import redact_text

        lines.append(f"描述：{(redact_text(report.description) or '')[:80]}")
    if cluster is not None:
        lines.append(f"同地點目前 {cluster.unique_reporter_count} 位回報者")
    if cluster is None:
        lines.append("此通報沒有定位，不會自動成案，請至「最新通報」查看。")
    lines.append(f"請至政府管理後台查看：{_web()}/console/platforms/{platform.id}?tab=reports&report={report.id}")
    action, held = _new_report_gate(platform.id)
    if action == "push":
        return _staff(platform, "new_report", "\n".join(lines), report_id=report.id)
    minutes = max(settings.LINE_NEW_REPORT_PUSH_WINDOW_SECONDS // 60, 1)
    if action == "digest":
        digest = (
            f"【新災情通報】{platform.name}\n"
            f"短時間內通報量大（{minutes} 分鐘內已逐筆通知 {settings.LINE_NEW_REPORT_PUSH_LIMIT} 則），"
            f"另有 {held} 筆新通報未逐筆通知。\n"
            f"請至政府管理後台「最新通報」查看：{_web()}/console/platforms/{platform.id}?tab=reports"
        )
        return _staff(platform, "new_report", digest, report_id=report.id)
    _log(_staff_job(platform, "new_report", "", None, None, report_id=report.id), "skipped",
         f"新通報推播已達上限（每 {minutes} 分鐘 {settings.LINE_NEW_REPORT_PUSH_LIMIT} 則），此筆未逐筆通知")
    return "skipped"


def staff_review_needed(platform: Platform, case: IncidentCase) -> str:
    text = (
        f"【待審核】{platform.name}\n"
        f"{case.case_number}｜{case.title}｜嚴重度 {_SEVERITY.get(case.severity, case.severity)}\n"
        f"{case.unique_reporter_count} 位民眾回報，請判斷：上報 EMIC／民間可處理／不成案\n"
        f"審核：{_web()}/console/platforms/{platform.id}/cases/{case.id}"
    )
    return _staff(platform, "review_needed", text, case_id=case.id)


def staff_community_submitted(platform: Platform, case: IncidentCase) -> str:
    text = (
        f"【民眾回報已處理】{platform.name}\n"
        f"{case.case_number}｜{case.title}\n"
        f"民眾已上傳處理完成照片，請確認後結案。\n"
        f"確認：{_web()}/console/platforms/{platform.id}/cases/{case.id}"
    )
    return _staff(platform, "community_submitted", text, case_id=case.id)


def staff_test(platform: Platform, actor: str) -> dict:
    """The administrator pressed 「發送測試訊息」: send it *now* and report what
    LINE actually answered, so a wrong key or a bot that was removed from the
    group shows up on the settings page instead of in a log nobody reads."""
    from app.services import line_service

    text = f"【測試訊息】{platform.name}\nLINE 通知設定完成（由 {actor} 發送）。"
    targets = line_service.recipients(platform)
    if not targets:
        _log(_staff_job(platform, "test", text, None, None), "skipped", "此平台尚未綁定 LINE 群組或個人")
        return {"result": "skipped", "detail": "此平台尚未綁定 LINE 群組或個人"}
    jobs = [_staff_job(platform, "test", text, to, masked) for to, masked in targets]
    if not line.is_configured():
        for job in jobs:
            _log(job, "simulated", "LINE_CHANNEL_ACCESS_TOKEN 未設定；未實際送出")
        return {"result": "simulated", "detail": "尚未設定 LINE 金鑰，沒有實際送出"}
    outcomes = [(job["masked"], *_send(job)) for job in jobs]
    failed = [f"{who}：{detail or '原因不明'}" for who, status, detail in outcomes if status != "sent"]
    if failed:
        return {"result": "failed", "detail": "；".join(failed), "sent": len(jobs) - len(failed), "total": len(jobs)}
    return {"result": "sent", "detail": outcomes[0][2], "sent": len(jobs), "total": len(jobs)}


# ── reporters (e-mail) ────────────────────────────────────────────────────
def _reporter_message(platform: Platform, case: IncidentCase, report: Report, *,
                      reopened: bool = False, merged: bool = False) -> tuple[str, str]:
    """``reopened``: the case was sent back to the review gate (退回審核), so the
    reporter — who may just have been told it was closed — is not told it is new."""
    from app.services.privacy_service import public_text

    label = public_label(case.status)
    subject = f"【{platform.name}】您通報的災情：{label}"
    detail = "此案件已由承辦人員退回重新審核，處理方式確認後會再通知您。" if reopened else {
        "pending_review": "您的通報已成案，承辦人員正在審核處理方式。",
        "reported_emic": "承辦人員已將此災情上報內政部消防署 EMIC 系統，由權責單位處理。",
        "emic_processing": "權責單位正在處理此災情。" + (f"（EMIC 狀態：{public_text(case.emic_status)}）" if case.emic_status else ""),
        "community_open": "此災情已開放民眾協助。請在案件頁提供聯絡資料及處理前後照片，由承辦人員審核。",
        "community_submitted": "已有民眾回報處理完成，等待承辦人員確認。",
        "closed": "此災情已處理完成並結案，感謝您的通報。",
        "dismissed": "此通報經承辦人員審核，判定為不需處理的通報。",
    }.get(case.status, label)
    lines = [
        "您好：",
        "",
        f"您於 {report.created_at:%Y/%m/%d %H:%M} 通報的「{category_label(report.category)}」（案號 {case.case_number}）",
        f"目前狀態：{label}",
        detail,
    ]
    if merged:
        lines.insert(3, f"相近通報已併案，後續進度統一以主案 {case.case_number} 通知。")
    if case.public_summary and not reopened:  # the summary still describes the round that was undone
        lines.append(f"最新進度：{public_text(case.public_summary)}")
    if case.status != "dismissed":
        lines += ["", f"查看處理進度：{_web()}/p/{platform.slug}/cases/{case.id}"]
    lines += [
        "",
        "—",
        "本信件由系統自動發送，請勿直接回覆。危及生命請撥打 119。",
        f"不想再收到此案件通知：{_web()}/unsubscribe?token={report.notify_token}",
    ]
    return subject, "\n".join(lines)


def notify_reporter(platform: Platform, case: IncidentCase, report: Report, db: Session | None = None) -> str:
    """One subscriber — e.g. a report that just joined an existing case.

    With ``db``: when an earlier report of the same case already subscribed
    this address, the join is not announced again (that address heard about
    the case when it subscribed, and hears every status change once) — filing
    the same case over and over with one address sends one mail, not many."""
    email = (report.reporter_email or "").strip().lower()
    if not report.notify_opt_in or not email:
        return "skipped"
    if db is not None:
        others = db.scalars(select(Report).where(
            Report.case_id == case.id, Report.id != report.id, Report.notify_opt_in.is_(True),
            Report.status != "rejected")).all()
        if any((o.reporter_email or "").strip().lower() == email for o in others):
            return "skipped"
    subject, body = _reporter_message(platform, case, report)
    return _deliver({"channel": "email", "kind": "case_progress", "to": email, "masked": mask_email(email),
                     "subject": subject, "text": body, "platform_id": platform.id, "case_id": case.id,
                     "report_id": report.id})


def notify_reporters(db: Session, platform: Platform, case: IncidentCase, *, reopened: bool = False, merged: bool = False) -> int:
    """E-mail every subscribed reporter of ``case`` about its current status.
    Returns how many were attempted."""
    if case.status not in _REPORTER_MILESTONES:
        return 0
    reports = db.scalars(
        select(Report).where(Report.case_id == case.id, Report.notify_opt_in.is_(True), Report.status != "rejected")
    ).all()
    seen: set[str] = set()
    n = 0
    for r in reports:
        email = (r.reporter_email or "").strip().lower()
        if not email or email in seen:
            continue
        seen.add(email)
        subject, body = _reporter_message(platform, case, r, reopened=reopened, merged=merged)
        _deliver({"channel": "email", "kind": "case_progress", "to": email, "masked": mask_email(email),
                  "subject": subject, "text": body, "platform_id": platform.id, "case_id": case.id,
                  "report_id": r.id})
        n += 1
    return n


def unsubscribe(db: Session, token: str) -> Report | None:
    if not token:
        return None
    report = db.scalar(select(Report).where(Report.notify_token == token))
    if report is None:
        return None
    report.notify_opt_in = False
    # After a merge a single recipient may have subscribed through several
    # reports. An unsubscribe link is scoped to this address and this case.
    if report.case_id and report.reporter_email:
        email = report.reporter_email.strip().lower()
        others = db.scalars(select(Report).where(
            Report.case_id == report.case_id, Report.notify_opt_in.is_(True)
        ))
        for other in others:
            if (other.reporter_email or "").strip().lower() == email:
                other.notify_opt_in = False
    db.commit()
    return report


def recent_logs(db: Session, platform_id: uuid.UUID, limit: int = 50) -> list[NotificationLog]:
    return list(db.scalars(
        select(NotificationLog).where(NotificationLog.platform_id == platform_id)
        .order_by(NotificationLog.created_at.desc()).limit(limit)
    ).all())
