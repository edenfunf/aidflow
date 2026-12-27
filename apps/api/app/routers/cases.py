"""Government console — review gate, case queue and handling (login required)."""
from __future__ import annotations

import uuid
from datetime import datetime, timedelta, timezone
from typing import Literal

from fastapi import APIRouter, Body, Depends, File, Form, HTTPException, Query, Request, UploadFile, status
from pydantic import Field
from fastapi.responses import FileResponse
from sqlalchemy.orm import Session

from app.connectors import emic
from app.core.config import settings
from app.core.security import Principal, client_ip, require
from app.db.database import get_db
from app.domain.case_states import InvalidTransitionError
from app.domain.emic import FIELD_MAP, STATUS_SUGGESTIONS
from app.domain.permissions import Perm
from app.schemas.case import (
    CaseActionResponse,
    CaseDetailResponse,
    CaseEventItem,
    CaseItem,
    CaseListResponse,
    CommunityConfirmRequest,
    EmicInfo,
    EmicUpdateRequest,
    MergeRequest,
    NearbyCase,
    ReopenRequest,
    ReviewRequest,
    TransitionRequest,
    UpdateRequest,
)
from app.schemas.base import RequestModel
from app.schemas.report import LocateRequest, PhotoItem, ReportInternal
from app.services import (
    case_service,
    cluster_service,
    media_service,
    outbox_service,
    platform_service,
    presenters,
    report_service,
)
from app.services.case_service import CaseActionError
from app.domain.categories import are_similar
from app.utils import pii_audit

router = APIRouter(prefix="/v1", tags=["cases"])


@router.get("/platforms/{platform_id}/cases", response_model=CaseListResponse, summary="Case queue")
def list_cases(
    platform_id: uuid.UUID,
    phase: str | None = Query(default=None, description="pending | active | community | queued | done | open | all"),
    status_filter: str | None = Query(default=None, alias="status", description="comma separated statuses"),
    track: str | None = Query(default=None, description="emic | community"),
    category: str | None = None,
    town: str | None = None,
    severity: str | None = None,
    since_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    sort: str = Query(default="severity_desc", description="severity_desc | created_desc | created_asc | reports_desc | updated_desc"),
    limit: int = Query(default=100, ge=1, le=500),
    offset: int = Query(default=0, ge=0),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.view_console)),
) -> CaseListResponse:
    if platform_service.get_platform(db, platform_id) is None:
        raise HTTPException(status_code=404, detail="Platform not found")
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours) if since_hours else None
    rows, total = case_service.list_cases(
        db, platform_id, statuses=[s for s in status_filter.split(",") if s] if status_filter else None,
        phase=phase, track=track, category=category, town=town, severity=severity, since=since, sort=sort,
        limit=limit, offset=offset,
    )
    return CaseListResponse(items=[CaseItem(**presenters.case_item(c, precise=principal.can(Perm.view_pii))) for c in rows], total=total, limit=limit, offset=offset)


def _transition_targets(case) -> list[str]:
    """What /transition and /emic can move the case to: 已上報 EMIC is reached through
    the review gate (EMIC case number) and 待審核 through /reopen (reason)."""
    return [s for s in presenters.case_item(case)["next_statuses"] if s not in ("reported_emic", "pending_review")]


def _photo_item(db: Session, photo) -> PhotoItem:
    """Staff view of a photo: says whether the anonymous URL currently serves
    it, and carries the login-protected URL to use when it does not."""
    return PhotoItem(**media_service.to_item(photo, visible=media_service.is_publicly_visible(db, photo)))


def _require_case(db: Session, case_id: uuid.UUID):
    case = case_service.get_case(db, case_id)
    if case is None:
        raise HTTPException(status_code=404, detail="Case not found")
    return case


def _detail(db: Session, case, principal: Principal, request: Request | None = None) -> CaseDetailResponse:
    events = case_service.timeline(db, case.id, public_only=False)
    reports = case_service.reports_of(db, case.id)
    show_pii = principal.can(Perm.view_pii)
    if show_pii and (any(presenters.has_pii(r) for r in reports) or any(e.helper_contact for e in events)):
        # 個資查閱留存紀錄（含完整地址；同一人持續開著同一案件時每 10 分鐘記一筆）
        if pii_audit.should_record(principal, "case", case.id):
            outbox_service.enqueue_event(db, event_type="pii.viewed", aggregate_id=case.id, payload={
                "platform_id": str(case.platform_id), "case_id": str(case.id), "case_number": case.case_number,
                "user_id": str(principal.user_id) if principal.user_id else None, "username": principal.actor_name,
                "reports": sum(1 for r in reports if presenters.has_pii(r)),
                "ip": client_ip(request) if request is not None else None,
            })
            db.commit()
    return CaseDetailResponse(
        case=CaseItem(**presenters.case_item(case, precise=show_pii)),
        reports=[ReportInternal(**presenters.report_internal(r, include_pii=show_pii)) for r in reports],
        events=[CaseEventItem(**presenters.event_item(e, include_pii=show_pii)) for e in events],
        photos=[_photo_item(db, p) for p in media_service.photos_for_case(db, case.id, public_only=False)
                if show_pii or p.public],
        nearby=[NearbyCase(id=c.id, case_number=c.case_number, title=c.title, category=c.category, severity=c.severity,
                           status=c.status, distance_m=round(d),
                           similar=are_similar(case.category, c.category),
                           minutes_apart=round(abs((case.created_at - c.created_at).total_seconds()) / 60)) for c, d in (case_service.nearby_cases(db, case) if show_pii else [])],
        reporter_roles=cluster_service.cluster_reporter_breakdown(db, case.cluster_id) if case.cluster_id else {},
        emic=EmicInfo(mode=emic.mode(), field_map=[{"key": k, "label": l, "source": s} for k, l, s in FIELD_MAP],
                      status_suggestions=list(STATUS_SUGGESTIONS)),
        pii_visible=show_pii,
    )


@router.get("/cases/{case_id}", response_model=CaseDetailResponse, summary="Case detail (internal)")
def get_case(case_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
             principal: Principal = Depends(require(Perm.view_console))) -> CaseDetailResponse:
    return _detail(db, _require_case(db, case_id), principal, request)


def _respond(db: Session, platform, case, previous: str, ev=None, result: dict | None = None) -> CaseActionResponse:
    db.commit()
    db.refresh(case)
    case_service.after_commit(db, platform, case, previous_status=previous)
    return CaseActionResponse(case=CaseItem(**presenters.case_item(case)),
                              event=CaseEventItem(**presenters.event_item(ev)) if ev is not None else None,
                              result=result)


@router.post("/cases/{case_id}/merge", response_model=CaseActionResponse, summary="併入鄰近主案")
def merge_case(case_id: uuid.UUID, payload: MergeRequest, db: Session = Depends(get_db),
               principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    source = _require_case(db, case_id)
    target = _require_case(db, payload.target_id)
    platform = platform_service.require_platform(db, source.platform_id)
    try:
        with case_service.review_guard(source.id), case_service.review_guard(target.id):
            ev = case_service.merge_cases(db, platform, source, target, actor_name=principal.actor_name)
            db.commit()
    except CaseActionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    case_service.after_commit(db, platform, target, previous_status="merged")
    return CaseActionResponse(case=CaseItem(**presenters.case_item(target)),
                              event=CaseEventItem(**presenters.event_item(ev)))


@router.post("/cases/{case_id}/review", response_model=CaseActionResponse,
             summary="審核點：上報 EMIC／民間可處理／不成案")
def review(case_id: uuid.UUID, payload: ReviewRequest, db: Session = Depends(get_db),
           principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    platform = platform_service.require_platform(db, case.platform_id)
    actor = principal.actor_name
    submission: dict | None = None
    try:
        with case_service.review_guard(case.id):
            # an automatic EMIC filing is an outbound call: it happens before
            # any lock is taken, the decision itself under the lock
            submission = (case_service.submit_to_emic(db, platform, case, emic_case_no=payload.emic_case_no)
                          if payload.decision == "emic" else None)
            case_service.lock_case(db, case)
            previous = case.status
            result = case_service.review(db, platform, case, payload.decision, actor_name=actor,
                                         note=payload.note, emic_case_no=payload.emic_case_no,
                                         emic_status=payload.emic_status, assigned_unit=payload.assigned_unit,
                                         emic_submission=submission)
            return _respond(db, platform, case, previous, result=result)
    except CaseActionError as exc:
        db.rollback()
        detail = exc.message
        if submission is not None:
            # the case is in EMIC by now, but not in this system: leave a trace
            # and tell the officer what to do about it
            detail = case_service.record_orphan_submission(db, case, submission, reason=exc.message, actor_name=actor)
        raise HTTPException(status_code=409, detail=detail)


@router.post("/cases/{case_id}/emic", response_model=CaseActionResponse,
             summary="登錄 EMIC 案號／處理狀態，並可改為處理中或結案")
def update_emic(case_id: uuid.UUID, payload: EmicUpdateRequest, db: Session = Depends(get_db),
                principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    platform = platform_service.require_platform(db, case.platform_id)
    try:
        # not while another officer is reviewing the case (see review_guard)
        with case_service.review_guard(case.id):
            case_service.lock_case(db, case)
            previous = case.status
            ev = case_service.update_emic(db, case, actor_name=principal.actor_name, emic_case_no=payload.emic_case_no,
                                          emic_status=payload.emic_status, assigned_unit=payload.assigned_unit,
                                          note=payload.note, to_status=payload.status)
            return _respond(db, platform, case, previous, ev)
    except CaseActionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    except InvalidTransitionError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail={"message": exc.message, "allowed": _transition_targets(case)})


@router.post("/cases/{case_id}/community/confirm", response_model=CaseActionResponse,
             summary="確認民眾處理完成（通過＝結案並自地圖撤除；不通過＝重新開放）")
def community_confirm(case_id: uuid.UUID, payload: CommunityConfirmRequest, db: Session = Depends(get_db),
                      principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    platform = platform_service.require_platform(db, case.platform_id)
    case_service.lock_case(db, case)
    previous = case.status
    try:
        ev = case_service.community_confirm(db, case, approve=payload.approve, actor_name=principal.actor_name,
                                            note=payload.note)
    except CaseActionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    return _respond(db, platform, case, previous, ev)


@router.post("/cases/{case_id}/reopen", response_model=CaseActionResponse,
             summary="退回審核：回到待審核，重新選擇上報 EMIC／民間處理／不成案")
def reopen(case_id: uuid.UUID, payload: ReopenRequest, db: Session = Depends(get_db),
           principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    platform = platform_service.require_platform(db, case.platform_id)
    try:
        with case_service.review_guard(case.id):
            case_service.lock_case(db, case)
            previous = case.status
            ev = case_service.reopen_review(db, case, reason=payload.reason, actor_name=principal.actor_name)
            return _respond(db, platform, case, previous, ev)
    except CaseActionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)


@router.post("/cases/{case_id}/transition", response_model=CaseActionResponse, summary="Move the case along the state machine")
def transition(case_id: uuid.UUID, payload: TransitionRequest, db: Session = Depends(get_db),
               principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    platform = platform_service.require_platform(db, case.platform_id)
    if payload.status == "community_submitted":
        raise HTTPException(status_code=400, detail="民眾協助須提交聯絡資料與處理前後照片")
    if payload.status in ("reported_emic", "pending_review"):
        # 上報 EMIC 走審核點（需 EMIC 案號）；退回審核走 /reopen（需原因）
        raise HTTPException(status_code=400, detail={
            "message": "上報 EMIC 請先退回審核再選擇上報" if payload.status == "reported_emic" else "退回審核請使用退回功能並填寫原因",
            "allowed": _transition_targets(case),
        })
    try:
        # a case at the review gate may be on its way to EMIC right now (the
        # filing is an outbound call made without a lock): not underneath it
        with case_service.review_guard(case.id):
            case_service.lock_case(db, case)
            previous = case.status
            if previous in ("community_open", "community_submitted") and payload.status == "closed":
                raise CaseActionError("請先審核聯絡資料及處理前後照片，再使用確認功能結案")
            ev = case_service.transition(db, case, payload.status, actor_role="operator",
                                         actor_name=principal.actor_name, note=payload.note, public=payload.public)
            return _respond(db, platform, case, previous, ev)
    except CaseActionError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    except InvalidTransitionError as exc:
        db.rollback()
        raise HTTPException(status_code=400, detail={"message": exc.message, "allowed": _transition_targets(case)})


@router.post("/cases/{case_id}/updates", response_model=CaseActionResponse, summary="Add a progress note (public or internal)")
def add_update(case_id: uuid.UUID, payload: UpdateRequest, db: Session = Depends(get_db),
               principal: Principal = Depends(require(Perm.review_cases))) -> CaseActionResponse:
    case = _require_case(db, case_id)
    case_service.lock_case(db, case)
    if case.merged_into_id:
        raise HTTPException(status_code=409, detail="此案已併案，請更新主案")
    ev = case_service.add_update(db, case, note=payload.note, public=payload.public, actor_name=principal.actor_name)
    db.commit()
    db.refresh(case)
    return CaseActionResponse(case=CaseItem(**presenters.case_item(case)), event=CaseEventItem(**presenters.event_item(ev)))


@router.post("/cases/{case_id}/photos", response_model=PhotoItem, status_code=status.HTTP_201_CREATED,
             summary="Agency photo (before / scene / after)")
def upload_case_photo(
    case_id: uuid.UUID,
    file: UploadFile = File(...),
    kind: Literal["scene", "before", "after"] = Form(default="after"),
    caption: str | None = Form(default=None, max_length=media_service.MAX_CAPTION_LENGTH),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.review_cases)),
) -> PhotoItem:
    case = _require_case(db, case_id)
    if caption is not None and "\x00" in caption:
        raise HTTPException(status_code=422, detail="輸入內容包含無法處理的字元")
    actor = principal.actor_name
    # decoding is slow: the database connection goes back to the pool meanwhile
    db.rollback()
    try:
        prepared = media_service.prepare_upload(file)
    except media_service.MediaTooLargeError:
        raise HTTPException(status_code=413, detail=f"照片需小於 {settings.MEDIA_MAX_BYTES // (1024 * 1024)} MB")
    except media_service.MediaBusyError:
        raise HTTPException(status_code=503, detail="目前上傳的照片較多，請稍候再試一次", headers={"Retry-After": "10"})
    except media_service.UnsupportedMediaError:
        raise HTTPException(status_code=415, detail="僅接受 JPEG / PNG / WebP 照片")
    case = _require_case(db, case_id)
    case_service.lock_case(db, case)
    if case.merged_into_id:
        raise HTTPException(status_code=409, detail="此案已併案，請更新主案")
    photo = media_service.save_photo(db, platform_id=case.platform_id, photo=prepared, case=case, kind=kind,
                                     source="agency", caption=caption, actor=actor)
    return _photo_item(db, photo)


# ── photos (staff) ────────────────────────────────────────────────────────
def _require_photo(db: Session, photo_id: uuid.UUID):
    photo = media_service.get_photo(db, photo_id)
    if photo is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    return photo


@router.get("/photos/{photo_id}/file", summary="照片檔案（需登入；公開網址已不提供的照片由此讀取）", tags=["photos"])
def get_photo_file(photo_id: uuid.UUID, db: Session = Depends(get_db),
                   principal: Principal = Depends(require(Perm.view_console))) -> FileResponse:
    """The anonymous URL stops serving a photo once its report is rejected, its
    case dismissed or its platform unpublished. Staff still need to see it:
    the console fetches this route with the bearer token."""
    photo = _require_photo(db, photo_id)
    if not photo.public and not principal.can(Perm.view_pii):
        raise HTTPException(status_code=403, detail="僅限有權限的承辦人員查閱")
    path = media_service.file_for(photo)
    if path is None:
        raise HTTPException(status_code=404, detail="Photo not found")
    return FileResponse(path, media_type=photo.content_type, headers={"Cache-Control": "private, no-store"})


@router.delete("/photos/{photo_id}", status_code=status.HTTP_204_NO_CONTENT,
               summary="移除照片（永久刪除檔案與紀錄）", tags=["photos"])
def delete_photo(photo_id: uuid.UUID, db: Session = Depends(get_db),
                 principal: Principal = Depends(require(Perm.review_cases))) -> None:
    media_service.delete_photo(db, _require_photo(db, photo_id), actor=principal.actor_name)


# ── reports (internal) ────────────────────────────────────────────────────
@router.get("/reports/{report_id}", summary="Report detail (internal; PII for view_pii roles)", tags=["reports"])
def get_report(report_id: uuid.UUID, request: Request, db: Session = Depends(get_db),
               principal: Principal = Depends(require(Perm.view_console))) -> dict:
    report = report_service.get_report(db, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    show_pii = principal.can(Perm.view_pii)
    if show_pii and presenters.has_pii(report) and pii_audit.should_record(principal, "report", report.id):
        outbox_service.enqueue_event(db, event_type="pii.viewed", aggregate_id=report.id, payload={
            "platform_id": str(report.platform_id), "report_id": str(report.id),
            "user_id": str(principal.user_id) if principal.user_id else None, "username": principal.actor_name,
            "ip": client_ip(request),
        })
        db.commit()
    return {
        "report": ReportInternal(**presenters.report_internal(report, include_pii=show_pii)),
        "photos": [_photo_item(db, p) for p in media_service.photos_for_report(db, report.id)],
    }


@router.post("/reports/{report_id}/locate", response_model=ReportInternal,
             summary="替沒有定位的通報補上位置，並歸到災點", tags=["reports"])
def locate_report(report_id: uuid.UUID, payload: LocateRequest, db: Session = Depends(get_db),
                  principal: Principal = Depends(require(Perm.review_cases))) -> ReportInternal:
    report = report_service.get_report(db, report_id)
    platform = platform_service.get_platform(db, report.platform_id) if report else None
    if report is None or platform is None:
        raise HTTPException(status_code=404, detail="Report not found")
    try:
        report, _ = report_service.locate_report(db, platform, report, lat=payload.lat, lon=payload.lon,
                                                 actor=principal.actor_name)
    except report_service.AlreadyLocatedError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    return ReportInternal(**presenters.report_internal(report, include_pii=False))


class RejectRequest(RequestModel):
    note: str | None = Field(default=None, max_length=500, description="排除原因（內部紀錄）")


@router.post("/reports/{report_id}/reject", response_model=ReportInternal, summary="Mark a report as not credible", tags=["reports"])
def reject_report(
    report_id: uuid.UUID,
    payload: RejectRequest | None = Body(default=None),
    note: str | None = Query(default=None, max_length=500, deprecated=True,
                             description="舊版用法；請改以 JSON 本文 {\"note\": …} 傳送，原因就不會留在網址與存取紀錄裡"),
    db: Session = Depends(get_db),
    principal: Principal = Depends(require(Perm.review_cases)),
) -> ReportInternal:
    report = report_service.get_report(db, report_id)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    # the body wins; the query form stays for console pages already loaded in a browser
    reason = payload.note if payload is not None and payload.note is not None else note
    if reason is not None and "\x00" in reason:
        raise HTTPException(status_code=422, detail="輸入內容包含無法處理的字元")
    report = report_service.reject_report(db, report, note=reason, actor=principal.actor_name)
    # the answer confirms the action; contact details are read through the
    # audited detail endpoints only
    return ReportInternal(**presenters.report_internal(report, include_pii=False))
