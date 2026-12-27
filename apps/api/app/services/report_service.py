"""Citizen report intake (modules: report_form, report_category, geo_location,
reporter_role, severity_triage, progress_subscription) and the hand-off into
the clustering engine.
"""
from __future__ import annotations

import base64
import hashlib
import hmac
import logging
import secrets
import uuid
from datetime import datetime

from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.errors import DomainError
from app.db.models import IncidentCase, Platform, Report, ReportCluster
from app.domain.categories import CATEGORIES, REPORTER_ROLE_KEYS, escalate, local_categories
from app.domain.case_states import OPEN_STATUSES
from app.schemas.report import ReportCreate
from app.services import cluster_service, notification_service, outbox_service, privacy_service
from app.utils.geo import TOWN_CENTROIDS, haversine_m, normalize_admin, outside_county
from app.utils.logsafe import error_trace

logger = logging.getLogger("aidflow.reports")


class PlatformNotAcceptingError(DomainError):
    pass


class InvalidCategoryError(DomainError):
    def __init__(self, category: str, allowed: list[str]) -> None:
        # the submitted value is not repeated in the message
        super().__init__("This category is not enabled on this platform.")
        self.category = category
        self.allowed = allowed


# ── upload token ──────────────────────────────────────────────────────────
# Report ids are public (they appear in the public report list), so the id
# alone must not be enough to attach photos to somebody else's report. The
# person who submitted the report gets a token derived from the report id and
# a server-side key; nothing is stored, and the 24-hour window for adding
# photos bounds its life.
_UPLOAD_TOKEN_LABEL = b"aidflow:report-photo-upload:v1"


def _upload_token_key() -> bytes:
    from app.services import auth_service  # local import: auth_service pulls in the user model

    # a separate key per purpose: never the token-signing secret itself
    return hmac.new(auth_service.signing_secret().encode("utf-8"), _UPLOAD_TOKEN_LABEL, hashlib.sha256).digest()


def upload_token(report_id: uuid.UUID) -> str:
    digest = hmac.new(_upload_token_key(), report_id.bytes, hashlib.sha256).digest()
    return base64.urlsafe_b64encode(digest).rstrip(b"=").decode("ascii")


def upload_token_matches(report_id: uuid.UUID | str, token: str | None) -> bool:
    """Constant-time check; any malformed id or token is simply a mismatch."""
    if not token or len(token) > 128:
        return False
    try:
        rid = report_id if isinstance(report_id, uuid.UUID) else uuid.UUID(str(report_id))
    except ValueError:
        return False
    return hmac.compare_digest(upload_token(rid).encode("ascii"), token.encode("utf-8", "replace"))


# "town": only the validated township is kept (its own column); what was typed is free text
_RAW_PAYLOAD_EXCLUDE = {"reporter_name", "reporter_contact", "reporter_email", "client_key", "address", "town"}


def allowed_categories(platform: Platform) -> list[str]:
    cats = (platform.scenario or {}).get("report_categories") or []
    keys = [c.get("key") for c in cats if isinstance(c, dict) and c.get("key") in CATEGORIES]
    return local_categories(keys or list(CATEGORIES), platform.county)


def known_town(platform: Platform, town: str | None) -> str | None:
    """The township a reporter named — only when it is one of the platform's
    county. The value is shown publicly (lists, statistics, the case title), so
    it is a choice from the official list, never free text."""
    name = normalize_admin(town or "").strip()
    if not name:
        return None
    towns = TOWN_CENTROIDS.get(normalize_admin(platform.county)) or {}
    if name in towns:
        return name
    return next((t for t in towns if normalize_admin(t) == name), None)


def nearest_town(platform: Platform, lat: float | None, lon: float | None) -> str | None:
    """Assign a township by nearest known town centre within the platform's
    county. Good enough for filters/statistics; not an authoritative geocode.
    A position outside the county has no township here: naming the nearest one
    would send the officers to a place the reporter never meant."""
    if lat is None or lon is None or outside_county(platform.county, lat, lon):
        return None
    county = normalize_admin(platform.county)
    towns = TOWN_CENTROIDS.get(county)
    if not towns:
        return None
    wanted = set(platform.towns or []) or set(towns.keys())
    best: tuple[float, str] | None = None
    for name, (tlat, tlon) in towns.items():
        if wanted and name not in wanted and len(wanted) < len(towns):
            # still consider all towns, but prefer the platform's listed ones
            pass
        d = haversine_m(lat, lon, tlat, tlon)
        if best is None or d < best[0]:
            best = (d, name)
    return best[1] if best else None


def create_report(
    db: Session,
    platform: Platform,
    payload: ReportCreate,
    *,
    client_key: str | None = None,
    source: str = "web",
    created_at: datetime | None = None,
    notify: bool = True,
) -> tuple[Report, ReportCluster | None, IncidentCase | None]:
    """Insert the report, cluster it, maybe create a case — one transaction.
    After the commit the county LINE group and subscribed reporters are told
    (``notify=False`` for bulk seeding)."""
    if platform.status == "archived":
        raise PlatformNotAcceptingError()
    allowed = allowed_categories(platform)
    if payload.category not in allowed:
        raise InvalidCategoryError(payload.category, allowed)

    role = payload.reporter_role if payload.reporter_role in REPORTER_ROLE_KEYS else "citizen"
    stated = payload.severity or CATEGORIES[payload.category].default_severity
    triaged = escalate(stated, payload.category, role)
    town = known_town(platform, payload.town) or nearest_town(platform, payload.lat, payload.lon)

    report = Report(
        platform_id=platform.id,
        category=payload.category,
        description=payload.description,
        severity=stated,
        triage_severity=triaged,
        lat=payload.lat,
        lon=payload.lon,
        town=town,
        address=payload.address,
        reporter_role=role,
        reporter_name=payload.reporter_name,
        reporter_contact=payload.reporter_contact,
        reporter_email=payload.reporter_email,
        notify_opt_in=bool(payload.notify_opt_in and payload.reporter_email),
        notify_token=secrets.token_urlsafe(24) if payload.notify_opt_in and payload.reporter_email else None,
        reporter_key=privacy_service.reporter_key(payload.reporter_contact or payload.reporter_email, client_key),
        status="received",
        source=source,
        # no personal data and no device identifier (only its salted hash is
        # kept, in reporter_key); the address lives in its own column
        raw_payload=payload.model_dump(mode="json", exclude=_RAW_PAYLOAD_EXCLUDE),
    )
    if created_at is not None:
        report.created_at = created_at
        report.updated_at = created_at
    db.add(report)
    db.flush()
    if report.created_at is None:  # server default not yet loaded
        db.refresh(report)

    outbox_service.enqueue_event(
        db,
        event_type="report.created",
        aggregate_id=report.id,
        payload={
            "platform_id": str(platform.id),
            "report_id": str(report.id),
            "category": report.category,
            "triage_severity": report.triage_severity,
            "reporter_role": report.reporter_role,
            "geolocated": report.lat is not None,
            "source": source,
        },
    )

    cluster, case = cluster_service.process_report(
        db, platform, report, confirmed_cluster_id=payload.confirmed_cluster_id
    )
    db.commit()
    db.refresh(report)
    if cluster is not None:
        db.refresh(cluster)
    if case is not None:
        db.refresh(case)
    if notify:
        _notify_after_intake(db, platform, report, cluster, case)
    return report, cluster, case


def _notify_after_intake(db: Session, platform: Platform, report: Report,
                         cluster: ReportCluster | None, case: IncidentCase | None) -> None:
    try:
        if case is not None:
            # the report tipped a spot over the threshold: review needed
            notification_service.staff_review_needed(platform, case)
            notification_service.notify_reporters(db, platform, case)
        elif cluster is None or cluster.report_count == 1:
            # a new spot (or no location at all) — the group hears about it once
            notification_service.staff_new_report(platform, report, cluster)
        elif report.case_id and report.notify_opt_in:
            existing = db.get(IncidentCase, report.case_id)
            if existing is not None:
                notification_service.notify_reporter(platform, existing, report, db)
    except Exception as exc:  # noqa: BLE001
        # Deliberately broad: the report is already stored, and a problem while
        # notifying must never make the citizen's submission look failed.
        logger.error("intake notification failed for report %s: %s", report.id, error_trace(exc))


def public_report_filter(platform_id: uuid.UUID):
    """The list count, page and map all use the same live reports."""
    visible_cases = select(IncidentCase.id).where(
        IncidentCase.platform_id == platform_id, IncidentCase.merged_into_id.is_(None),
        IncidentCase.status.in_([s.value for s in OPEN_STATUSES]),
    )
    return (Report.status != "rejected") & (Report.case_id.is_(None) | Report.case_id.in_(visible_cases))


def list_reports(
    db: Session,
    platform_id: uuid.UUID,
    *,
    category: str | None = None,
    town: str | None = None,
    status: str | None = None,
    severity: str | None = None,
    since: datetime | None = None,
    unlocated: bool = False,
    public_only: bool = False,
    limit: int = 100,
    offset: int = 0,
) -> tuple[list[Report], int]:
    filters = [Report.platform_id == platform_id]
    if public_only:
        filters.append(public_report_filter(platform_id))
    if unlocated:
        # sent without a position: never joins a spot, so it cannot become a case by itself
        filters += [Report.lat.is_(None), Report.cluster_id.is_(None), Report.case_id.is_(None),
                    Report.status != "rejected"]
    if category:
        filters.append(Report.category == category)
    if town:
        filters.append(Report.town == town)
    if status:
        filters.append(Report.status == status)
    if severity:
        filters.append(Report.triage_severity == severity)
    if since is not None:
        filters.append(Report.created_at >= since)
    total = db.scalar(select(func.count()).select_from(Report).where(*filters)) or 0
    rows = db.scalars(
        select(Report).where(*filters).order_by(Report.created_at.desc(), Report.id.desc()).limit(limit).offset(offset)
    ).all()
    return list(rows), int(total)


def get_report(db: Session, report_id: uuid.UUID) -> Report | None:
    return db.get(Report, report_id)


class AlreadyLocatedError(DomainError):
    pass


def locate_report(db: Session, platform: Platform, report: Report, *, lat: float, lon: float,
                  actor: str) -> tuple[Report, IncidentCase | None]:
    """An officer fills in where a report without a position happened. It then
    goes through the same clustering as any other report. A position the
    citizen sent, or one already filled in, is never replaced here."""
    # same order as intake: two officers locating the same report queue up here
    cluster_service.intake_lock(db, platform.id)
    db.refresh(report, with_for_update=True)
    if report.status == "rejected":
        raise AlreadyLocatedError("這筆通報已排除")
    if report.lat is not None or report.cluster_id is not None:
        raise AlreadyLocatedError("這筆通報已經有位置，請重新整理")
    report.lat, report.lon = lat, lon
    report.town = report.town or nearest_town(platform, lat, lon)
    outbox_service.enqueue_event(
        db, event_type="report.located", aggregate_id=report.id,
        payload={"platform_id": str(platform.id), "report_id": str(report.id), "actor": actor},
    )
    cluster, case = cluster_service.process_report(db, platform, report)
    db.commit()
    db.refresh(report)
    if case is not None:
        db.refresh(case)
    if report.case_id:  # a new spot needs no message: the officer is looking at it
        _notify_after_intake(db, platform, report, cluster, case)
    return report, case


def reject_report(db: Session, report: Report, *, note: str | None = None, actor: str | None = None) -> Report:
    """Operator marks a report as not credible; it is removed from the cluster
    count and recounted."""
    # same order as report intake (intake lock → rows): the recount below must
    # not interleave with a report that is joining the same spot
    cluster_service.intake_lock(db, report.platform_id)
    db.refresh(report, with_for_update=True)
    report.status = "rejected"
    db.flush()
    outbox_service.enqueue_event(
        db, event_type="report.rejected", aggregate_id=report.id,
        payload={"platform_id": str(report.platform_id), "report_id": str(report.id), "note": note, "by": actor},
    )
    if report.cluster_id:
        cluster = db.get(ReportCluster, report.cluster_id)
        platform = db.get(Platform, report.platform_id)
        if cluster is not None and platform is not None:
            cluster_service.recount(db, cluster, cluster_service.policy_for(platform))
            if cluster.case_id:
                case = db.get(IncidentCase, cluster.case_id)
                if case is not None:
                    case.report_count = cluster.report_count
                    case.unique_reporter_count = cluster.unique_reporter_count
    db.commit()
    db.refresh(report)
    return report
