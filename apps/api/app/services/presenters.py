"""ORM → API dict presenters shared by the console and public routers. The
public presenters are the only path to the public API and apply the privacy
rules; the internal ones add operator-only fields, and personal data only for
roles holding ``view_pii``."""
from __future__ import annotations

from app.db.models import CaseEvent, IncidentCase, Report
from app.domain.case_states import PROGRESS_PATHS, CaseStatus, next_statuses, phase_of, public_label, track_of
from app.domain.categories import category_label
from app.services import privacy_service

_EVENT_LABELS = {
    "merged": "案件併案",
    "report.received": "民眾回報",
    "threshold_reached": "達到多人回報門檻",
    "case.created": "成案",
    "status_changed": "狀態更新",
    "public_update": "處理進度",
    "internal_note": "內部備註",
    "emic_updated": "EMIC 資訊更新",
    "emic_submitted": "已上報 EMIC",
    "emic_submit_failed": "EMIC 自動上報失敗",
}

TRACK_LABELS = {"emic": "上報 EMIC", "community": "民間可處理"}


def event_label(ev: CaseEvent) -> str:
    if ev.event_type == "status_changed" and ev.to_status:
        return public_label(ev.to_status)
    return _EVENT_LABELS.get(ev.event_type, ev.event_type)


def case_item(case: IncidentCase, *, precise: bool = True) -> dict:
    item = {
        "id": case.id,
        "platform_id": case.platform_id,
        "cluster_id": case.cluster_id,
        "merged_into_id": case.merged_into_id,
        "case_number": case.case_number,
        "title": case.title,
        "category": case.category,
        "category_label": category_label(case.category),
        "severity": case.severity,
        "status": case.status,
        "status_label": public_label(case.status),
        "phase": phase_of(case.status),
        "track": case.track,
        "track_label": TRACK_LABELS.get(case.track or ""),
        "lat": case.lat,
        "lon": case.lon,
        "town": case.town,
        "location_label": case.location_label,
        "report_count": case.report_count,
        "unique_reporter_count": case.unique_reporter_count,
        "assigned_unit": case.assigned_unit,
        "public_summary": case.public_summary,
        "reviewed_by": case.reviewed_by,
        "reviewed_at": case.reviewed_at,
        "emic_case_no": case.emic_case_no,
        "emic_status": case.emic_status,
        "emic_channel": case.emic_channel,
        "emic_reported_at": case.emic_reported_at,
        "emic_synced_at": case.emic_synced_at,
        "community_submitted_at": case.community_submitted_at,
        "threshold_reached_at": case.threshold_reached_at,
        "resolved_at": case.resolved_at,
        "closed_at": case.closed_at,
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "next_statuses": next_statuses(case.status),
    }
    if not precise:
        item.update(public_case(case))
    return item


def public_case(case: IncidentCase) -> dict:
    lat, lon = privacy_service.public_coords(case.lat, case.lon)
    return {
        "id": case.id,
        "case_number": case.case_number,
        "title": privacy_service.public_text(case.title),
        "category": case.category,
        "category_label": category_label(case.category),
        "severity": case.severity,
        "status": case.status,
        "status_label": public_label(case.status),
        "phase": phase_of(case.status),
        "track": case.track,
        "track_label": TRACK_LABELS.get(case.track or ""),
        "lat": lat,
        "lon": lon,
        "town": privacy_service.public_town(case.town),
        "location_label": privacy_service.public_address(case.location_label),
        "report_count": case.report_count,
        "unique_reporter_count": case.unique_reporter_count,
        "assigned_unit": privacy_service.public_text(case.assigned_unit),
        # the EMIC status text is public progress; the EMIC case number is not
        "emic_status": privacy_service.public_text(case.emic_status),
        "public_summary": privacy_service.public_text(case.public_summary),
        "created_at": case.created_at,
        "updated_at": case.updated_at,
        "reviewed_at": case.reviewed_at,
        "closed_at": case.closed_at,
    }


def event_item(ev: CaseEvent, *, include_pii: bool = False) -> dict:
    internal = (ev.payload or {}).get("internal_note")
    return {
        "id": ev.id,
        "event_type": ev.event_type,
        "label": event_label(ev),
        "from_status": ev.from_status,
        "to_status": ev.to_status,
        "to_status_label": public_label(ev.to_status) if ev.to_status else None,
        "helper_name": ev.helper_name if include_pii else None,
        "helper_contact": ev.helper_contact if include_pii else None,
        "evidence_ids": (ev.payload or {}).get("evidence_ids", []) if include_pii else [],
        "actor_role": ev.actor_role,
        "actor_name": ev.actor_name,
        "note": (internal or ev.note) if include_pii else privacy_service.public_text(internal or ev.note),
        "public": ev.public,
        "created_at": ev.created_at,
    }


def public_timeline_item(ev: CaseEvent) -> dict:
    return {
        "event_type": ev.event_type,
        "label": event_label(ev),
        "note": privacy_service.public_text(ev.note),
        "to_status": ev.to_status,
        "at": ev.created_at,
    }


def progress(case: IncidentCase, events: list[CaseEvent]) -> list[dict]:
    """Progress along the case's own track, derived from real events (first
    time each status was reached in the current round).

    退回審核 starts a new round: what the case reached before it — 已結案 with its
    old closing time, say — no longer counts, and a step ahead of where the case
    stands now is never shown as reached. The console case page mirrors this."""
    reached_at: dict[str, object] = {}
    for ev in events:
        if not ev.to_status:
            continue
        if ev.to_status == CaseStatus.pending_review.value and ev.from_status:
            reached_at = {}  # sent back to the review gate
        reached_at.setdefault(ev.to_status, ev.created_at)
    track = case.track or track_of(case.status)
    if case.status == CaseStatus.dismissed.value:
        path = (CaseStatus.pending_review, CaseStatus.dismissed)
    else:
        path = PROGRESS_PATHS.get(track, PROGRESS_PATHS[None])
    order = [s.value for s in path]
    current_idx = order.index(case.status) if case.status in order else None
    out = []
    for i, key in enumerate(order):
        reached = i <= current_idx if current_idx is not None else key in reached_at
        out.append({
            "key": key,
            "label": public_label(key),
            "reached": reached,
            "current": current_idx == i,
            "at": reached_at.get(key) if reached else None,
        })
    return out


def report_internal(report: Report, *, include_pii: bool) -> dict:
    """``include_pii`` False (lists, and roles without view_pii): no contact
    details, the address masked to road level, and the free-text description
    with phone numbers / e-mails / IDs / house numbers redacted — whatever a
    reporter typed into it is personal data like the contact fields."""
    lat, lon = (report.lat, report.lon) if include_pii else privacy_service.public_coords(report.lat, report.lon)
    return {
        "id": report.id,
        "platform_id": report.platform_id,
        "category": report.category,
        "description": report.description if include_pii else privacy_service.public_text(report.description),
        "severity": report.severity,
        "triage_severity": report.triage_severity,
        "lat": lat,
        "lon": lon,
        "town": report.town if include_pii else privacy_service.public_town(report.town),
        "address": report.address if include_pii else privacy_service.public_address(report.address),
        "reporter_role": report.reporter_role,
        "reporter_name": report.reporter_name if include_pii else None,
        "reporter_contact": report.reporter_contact if include_pii else None,
        "reporter_email": report.reporter_email if include_pii else None,
        "pii_hidden": not include_pii and bool(report.reporter_name or report.reporter_contact or report.reporter_email),
        "notify_opt_in": report.notify_opt_in,
        "has_identity": report.reporter_key is not None,
        "status": report.status,
        "cluster_id": report.cluster_id,
        "case_id": report.case_id,
        "photo_count": report.photo_count,
        "source": report.source,
        "created_at": report.created_at,
        "updated_at": report.updated_at,
    }


def has_pii(report: Report) -> bool:
    """Anything ``report_internal(include_pii=True)`` shows that the masked view
    does not: contact details, a full street address, or a description with
    parts the masked view redacts."""
    if report.reporter_name or report.reporter_contact or report.reporter_email or report.address:
        return True
    return privacy_service.would_redact(report.description)
