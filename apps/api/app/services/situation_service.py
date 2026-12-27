"""Situational read-models (modules: incident_statistics, trend_visualization,
incident_map). Everything is computed from the live tables; the public
variants go through the privacy transformation.
"""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from statistics import median

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.db.models import CaseEvent, IncidentCase, Platform, Report, ReportCluster
from app.domain.case_states import (
    COMMUNITY_STATUSES,
    DONE_STATUSES,
    EMIC_STATUSES,
    PENDING_STATUSES,
    CaseStatus,
    phase_of,
    public_label,
)

_SEVERITY_LABELS = {"critical": "極高", "high": "高", "medium": "中", "low": "低"}
_SEVERITY_ORDER = ["critical", "high", "medium", "low"]
_CLOSED = (CaseStatus.closed.value, CaseStatus.dismissed.value, CaseStatus.merged.value)
from app.domain.categories import REPORTER_ROLES, category_label, layer_for
from app.services import privacy_service


def _now() -> datetime:
    return datetime.now(timezone.utc)


def _count(db: Session, model, *where) -> int:
    return int(db.scalar(select(func.count()).select_from(model).where(*where)) or 0)


def _group(db: Session, column, *where) -> dict[str, int]:
    rows = db.execute(select(column, func.count()).where(*where).group_by(column)).all()
    return {str(k): int(n) for k, n in rows if k is not None}


def _ordered(counts: dict[str, int], labeler, order: list[str] | None = None) -> list[dict]:
    keys = list(counts.keys())
    if order:
        keys.sort(key=lambda k: order.index(k) if k in order else len(order))
    else:
        keys.sort(key=lambda k: -counts[k])
    return [{"key": k, "label": labeler(k), "count": counts[k]} for k in keys]


def trend_buckets(db: Session, platform_id: uuid.UUID, *, hours: int = 24) -> list[dict]:
    now = _now().replace(minute=0, second=0, microsecond=0) + timedelta(hours=1)
    start = now - timedelta(hours=hours)
    buckets = {start + timedelta(hours=i): {"reports": 0, "cases_created": 0, "cases_resolved": 0} for i in range(hours)}

    # PostgreSQL returns one row per populated hour, even during a surge.
    for field, column, filters in (
        ("reports", Report.created_at, (Report.platform_id == platform_id, Report.status != "rejected")),
        ("cases_created", IncidentCase.created_at,
         (IncidentCase.platform_id == platform_id, IncidentCase.merged_into_id.is_(None))),
        ("cases_resolved", IncidentCase.closed_at,
         (IncidentCase.platform_id == platform_id, IncidentCase.merged_into_id.is_(None))),
    ):
        hour = func.date_trunc("hour", column, "UTC")
        grouped = select(hour, func.count()).where(*filters, column >= start, column < now).group_by(hour)
        for ts, count in db.execute(grouped):
            buckets[ts][field] = count
    return [{"start": k.isoformat(), **v} for k, v in sorted(buckets.items())]


def trend_direction(buckets: list[dict]) -> str:
    if len(buckets) < 6:
        return "steady"
    recent = sum(b["reports"] for b in buckets[-3:])
    previous = sum(b["reports"] for b in buckets[-6:-3])
    if recent >= previous * 1.3 and recent - previous >= 2:
        return "rising"
    if previous >= recent * 1.3 and previous - recent >= 2:
        return "falling"
    return "steady"


def situation(db: Session, platform: Platform) -> dict:
    pid = platform.id
    now = _now()
    status_counts = _group(db, IncidentCase.status, IncidentCase.platform_id == pid, IncidentCase.merged_into_id.is_(None))
    pending = sum(status_counts.get(s.value, 0) for s in PENDING_STATUSES)
    active = sum(status_counts.get(s.value, 0) for s in EMIC_STATUSES)
    community = sum(status_counts.get(s.value, 0) for s in COMMUNITY_STATUSES)
    done = sum(status_counts.get(s.value, 0) for s in DONE_STATUSES)
    dismissed = status_counts.get(CaseStatus.dismissed.value, 0)
    total = sum(status_counts.values())
    high_risk = _count(
        db, IncidentCase, IncidentCase.platform_id == pid, IncidentCase.severity.in_(("high", "critical")),
        IncidentCase.status.not_in(_CLOSED),
    )
    open_cases = total - done - dismissed
    cat_counts = _group(db, IncidentCase.category, IncidentCase.platform_id == pid,
                        IncidentCase.status.not_in(("dismissed", "merged")))
    town_counts = _group(db, IncidentCase.town, IncidentCase.platform_id == pid,
                         IncidentCase.status.not_in(("dismissed", "merged")))
    sev_counts = _group(db, IncidentCase.severity, IncidentCase.platform_id == pid,
                        IncidentCase.status.not_in(_CLOSED))
    last_report, total_reports, hourly, daily = db.execute(
        select(
            func.max(Report.created_at), func.count(),
            func.count().filter(Report.created_at >= now - timedelta(hours=1)),
            func.count().filter(Report.created_at >= now - timedelta(hours=24)),
        ).where(Report.platform_id == pid, Report.status != "rejected")
    ).one()
    last_event = db.scalar(select(func.max(CaseEvent.created_at)).where(CaseEvent.platform_id == pid))
    buckets = trend_buckets(db, pid)
    return {
        "platform_id": str(pid),
        "slug": platform.slug,
        "name": platform.name,
        "generated_at": now.isoformat(),
        "last_report_at": last_report.isoformat() if last_report else None,
        "last_update_at": max(t for t in (last_report, last_event) if t).isoformat() if (last_report or last_event) else None,
        "cases_total": total - dismissed,
        "cases_open": open_cases,
        "cases_pending": pending,
        "cases_active": active,
        "cases_community": community,
        "cases_community_submitted": status_counts.get(CaseStatus.community_submitted.value, 0),
        "cases_done": done,
        "cases_high_risk": high_risk,
        "reports_total": total_reports,
        "reports_last_hour": hourly,
        "reports_last_24h": daily,
        "clusters_open": _count(db, ReportCluster, ReportCluster.platform_id == pid, ReportCluster.status == "open"),
        "trend_direction": trend_direction(buckets),
        "by_category": _ordered(cat_counts, category_label),
        "by_town": _ordered(town_counts, lambda k: k),
        "by_status": _ordered(status_counts, public_label, [s.value for s in CaseStatus]),
        "by_severity": _severity_tiers(sev_counts),
        "trend": buckets,
    }


def _severity_tiers(counts: dict[str, int]) -> list[dict]:
    """All four tiers, always in order — a tier with no open cases shows 0."""
    return [{"key": k, "label": _SEVERITY_LABELS[k], "count": counts.get(k, 0)} for k in _SEVERITY_ORDER]


def console_overview(db: Session, platform: Platform) -> dict:
    base = situation(db, platform)
    pid = platform.id
    now = _now()
    review_minutes = []
    close_minutes = []
    rows = db.execute(
        select(IncidentCase.created_at, IncidentCase.reviewed_at, IncidentCase.closed_at)
        .where(IncidentCase.platform_id == pid, IncidentCase.merged_into_id.is_(None))
    ).all()
    for created, reviewed, closed in rows:
        if created and reviewed:
            review_minutes.append(max(0.0, (reviewed - created).total_seconds() / 60))
        if created and closed:
            close_minutes.append(max(0.0, (closed - created).total_seconds() / 60))
    role_counts = _group(db, Report.reporter_role, Report.platform_id == pid)
    role_labels = dict(REPORTER_ROLES)
    # severity tiers of what still waits for review (審核點 sorted by severity)
    pending_sev = _group(db, IncidentCase.severity, IncidentCase.platform_id == pid,
                         IncidentCase.status == CaseStatus.pending_review.value)
    return {
        **base,
        "cases_new_last_hour": _count(db, IncidentCase, IncidentCase.platform_id == pid,
                                      IncidentCase.merged_into_id.is_(None), IncidentCase.created_at >= now - timedelta(hours=1)),
        "reports_unclustered": _count(db, Report, Report.platform_id == pid, Report.cluster_id.is_(None),
                                      Report.status != "rejected"),
        "reports_rejected": _count(db, Report, Report.platform_id == pid, Report.status == "rejected"),
        "reports_subscribed": _count(db, Report, Report.platform_id == pid, Report.notify_opt_in.is_(True)),
        "median_review_minutes": round(median(review_minutes), 1) if review_minutes else None,
        "median_close_minutes": round(median(close_minutes), 1) if close_minutes else None,
        "pending_by_severity": _severity_tiers(pending_sev),
        "by_severity": _severity_tiers(_group(
            db, IncidentCase.severity, IncidentCase.platform_id == pid,
            IncidentCase.status.not_in(("dismissed", "merged")),
        )),
        "by_reporter_role": _ordered(role_counts, lambda k: role_labels.get(k, k)),
    }


def global_overview(db: Session) -> dict:
    now = _now()
    return {
        "platforms_total": _count(db, Platform),
        "platforms_published": _count(db, Platform, Platform.status == "published"),
        "cases_open": _count(db, IncidentCase, IncidentCase.status.not_in(_CLOSED)),
        "cases_pending_review": _count(db, IncidentCase, IncidentCase.status == CaseStatus.pending_review.value),
        "cases_active": _count(db, IncidentCase, IncidentCase.status.in_([s.value for s in EMIC_STATUSES])),
        "cases_community": _count(db, IncidentCase, IncidentCase.status.in_([s.value for s in COMMUNITY_STATUSES])),
        "reports_last_24h": _count(db, Report, Report.created_at >= now - timedelta(hours=24)),
    }


# ── map feature collection for the internal layers ────────────────────────
def case_feature(case: IncidentCase, *, public: bool) -> dict:
    lat, lon = (privacy_service.public_coords(case.lat, case.lon) if public else (case.lat, case.lon))
    return {
        "type": "Feature",
        "id": f"case:{case.id}",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "layer": "incident_cases",
            "category_layer": layer_for(case.category),
            "case_id": str(case.id),
            "case_number": case.case_number,
            # stored values of cases created before township / address input was
            # tightened may hold free text: the public map redacts on the way out
            "title": privacy_service.public_text(case.title) if public else case.title,
            "category": case.category,
            "category_label": category_label(case.category),
            "severity": case.severity,
            "status": case.status,
            "status_label": public_label(case.status),
            "phase": phase_of(case.status),
            "track": case.track,
            "emic_status": privacy_service.public_text(case.emic_status) if public else case.emic_status,
            "town": privacy_service.public_town(case.town) if public else case.town,
            "location_label": privacy_service.public_address(case.location_label) if public else case.location_label,
            "report_count": case.report_count,
            "unique_reporter_count": case.unique_reporter_count,
            "assigned_unit": privacy_service.public_text(case.assigned_unit) if public else case.assigned_unit,
            "created_at": case.created_at.isoformat() if case.created_at else None,
            "updated_at": case.updated_at.isoformat() if case.updated_at else None,
        },
    }


def cluster_feature(cluster: ReportCluster, *, public: bool) -> dict:
    lat, lon = (privacy_service.public_coords(cluster.centroid_lat, cluster.centroid_lon) if public
                else (cluster.centroid_lat, cluster.centroid_lon))
    return {
        "type": "Feature",
        "id": f"cluster:{cluster.id}",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {
            "layer": "report_clusters",
            "category_layer": layer_for(cluster.category),
            "cluster_id": str(cluster.id),
            "category": cluster.category,
            "category_label": category_label(cluster.category),
            "severity": cluster.severity,
            "status": cluster.status,
            "town": privacy_service.public_town(cluster.town) if public else cluster.town,
            "report_count": cluster.report_count,
            "unique_reporter_count": cluster.unique_reporter_count,
            "case_id": str(cluster.case_id) if cluster.case_id else None,
            "first_reported_at": cluster.first_reported_at.isoformat() if cluster.first_reported_at else None,
            "last_reported_at": cluster.last_reported_at.isoformat() if cluster.last_reported_at else None,
        },
    }


def report_feature(report: Report, *, public: bool) -> dict:
    if public:
        props = privacy_service.public_report_properties(report)
        lat, lon = props.pop("lat"), props.pop("lon")
    else:
        # Console map: exact coordinates (operations need them), but no street
        # address and no unredacted free text — this endpoint is open to every
        # console role and is not a logged personal-data view. The full address
        # and description are on the report / case detail, which is.
        lat, lon = report.lat, report.lon
        props = {
            "report_id": str(report.id), "category": report.category, "severity": report.triage_severity,
            "status": report.status, "town": report.town,
            "location_label": privacy_service.mask_address(report.address),
            "description": privacy_service.redact_text(report.description), "reporter_role": report.reporter_role,
            "photo_count": report.photo_count, "case_id": str(report.case_id) if report.case_id else None,
            "cluster_id": str(report.cluster_id) if report.cluster_id else None,
            "created_at": report.created_at.isoformat() if report.created_at else None,
        }
    return {
        "type": "Feature",
        "id": f"report:{report.id}",
        "geometry": {"type": "Point", "coordinates": [lon, lat]},
        "properties": {"layer": "citizen_reports", "category_layer": layer_for(report.category),
                       "category_label": category_label(report.category), **props},
    }


def map_collection(
    db: Session,
    platform: Platform,
    *,
    public: bool,
    since: datetime | None = None,
    include_reports: bool = True,
    precise: bool = True,
) -> dict:
    """The situation map. The public variant shows only what is still live:
    closed and dismissed cases — and the reports that formed them — are
    removed from the map (已結案災情自地圖撤除)."""
    pid = platform.id
    feats: list[dict] = []
    cq = select(IncidentCase).where(IncidentCase.platform_id == pid, IncidentCase.merged_into_id.is_(None))
    if public:
        cq = cq.where(IncidentCase.status.not_in(_CLOSED))
    if since is not None:
        cq = cq.where(IncidentCase.created_at >= since)
    for case in db.scalars(cq.order_by(IncidentCase.created_at.desc()).limit(2000)).all():
        feats.append(case_feature(case, public=public or not precise))
    clq = select(ReportCluster).where(ReportCluster.platform_id == pid, ReportCluster.status == "open")
    if since is not None:
        clq = clq.where(ReportCluster.last_reported_at >= since)
    for cluster in db.scalars(clq.order_by(ReportCluster.last_reported_at.desc()).limit(2000)).all():
        feats.append(cluster_feature(cluster, public=public or not precise))
    if include_reports:
        rq = select(Report).where(Report.platform_id == pid, Report.lat.is_not(None))
        if public:
            from app.services.report_service import public_report_filter
            rq = rq.where(public_report_filter(pid))
        else:
            rq = rq.where(Report.status != "rejected")
        if since is not None:
            rq = rq.where(Report.created_at >= since)
        for report in db.scalars(rq.order_by(Report.created_at.desc()).limit(5000)).all():
            feats.append(report_feature(report, public=public or not precise))
    return {"type": "FeatureCollection", "features": feats, "generated_at": _now().isoformat()}
