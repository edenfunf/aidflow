"""Public Disaster Portal API — everything under /v1/public is reachable
without logging in. Only privacy-transformed data leaves here; every route is
rate limited per client address (reads generously, writes tightly), and the
request guard in ``app.core.http_edge`` has already refused oversized bodies
and uploads without a token before anything here runs."""
from __future__ import annotations

import re
import uuid
from datetime import datetime, timedelta, timezone

from fastapi import (
    APIRouter,
    Body,
    Depends,
    File,
    Form,
    Header,
    HTTPException,
    Path,
    Query,
    Request,
    Response,
    UploadFile,
    status,
)
from fastapi.exceptions import RequestValidationError
from fastapi.responses import FileResponse
from pydantic import BaseModel, Field
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.connectors import ardswc, mailer
from app.core.config import settings
from app.core.http_edge import MAX_COMMUNITY_PHOTOS
from app.db.database import get_db
from app.db.models import IncidentCase, Platform, Report, ReportPhoto
from app.domain.case_states import CaseStatus, OPEN_STATUSES, public_label
from app.domain.categories import category_label
from app.schemas.base import RequestModel
from app.schemas.case import CommunitySubmitResponse, PublicCaseDetail, PublicCaseListResponse
from app.schemas.feature import LayerResponse, LayerStatusResponse, MapFeatureCollection
from app.schemas.platform import PublicPlatformDetail, PublicPlatformList
from app.schemas.report import (
    NearbyRequest,
    NearbyResponse,
    PhotoItem,
    PublicReportListResponse,
    ReportCreate,
    ReportCreateResponse,
)
from app.schemas.situation import SituationResponse
from app.services import (
    case_service,
    cluster_service,
    media_service,
    notification_service,
    official_data_service,
    platform_service,
    presenters,
    privacy_service,
    report_service,
    situation_service,
)
from app.services.case_service import CaseActionError
from app.services.report_service import InvalidCategoryError, PlatformNotAcceptingError
from app.utils import publiccache, ratelimit
from app.utils.geo import county_boundary


async def _throttle_reads(request: Request) -> None:
    """Every anonymous GET is rate limited per client address. The limits are
    generous on purpose — an office shares one public address — and exist to
    stop a single source from looping the expensive queries. Writes keep their
    own, tighter limits in the handlers."""
    if request.method not in ("GET", "HEAD"):
        return
    path = request.url.path
    if path.startswith(("/v1/public/media/", "/v1/public/radar/")):
        ratelimit.enforce(request, "media", settings.RATE_LIMIT_MEDIA_PER_MINUTE)
    elif "/layers/" in path:
        # one official-data layer: the existing, tighter limit (it can reach a government API)
        ratelimit.enforce(request, "layer", settings.RATE_LIMIT_LAYERS_PER_MINUTE)
    else:
        ratelimit.enforce(request, "public_get", settings.RATE_LIMIT_PUBLIC_GET_PER_MINUTE)


router = APIRouter(prefix="/v1/public", tags=["public"], dependencies=[Depends(_throttle_reads)])

_MAX_PHOTOS_PER_REPORT = 5
# free-text filters are compared with stored keys / names: none is longer than this
_FILTER = 60
_JSON = "application/json"
# what an anonymous caller is told about a layer that has no data; the real
# reason (missing credential, upstream error) is for the console only
_PUBLIC_LAYER_DETAIL = {
    "disabled": "此圖層尚未啟用",
    "unavailable": "資料來源暫時無法取得",
    "unsupported": "不是官方資料圖層",
    "not_enabled": "此平台未啟用該圖層",
}


def _platform(db: Session, slug: str) -> Platform:
    platform = platform_service.get_by_slug(db, slug, published_only=True)
    if platform is None:
        raise HTTPException(status_code=status.HTTP_404_NOT_FOUND, detail="Platform not found")
    return platform


def _media_error(exc: Exception) -> HTTPException:
    if isinstance(exc, media_service.MediaTooLargeError):
        return HTTPException(status_code=413, detail=f"照片需小於 {settings.MEDIA_MAX_BYTES // (1024 * 1024)} MB")
    if isinstance(exc, media_service.MediaBusyError):
        return HTTPException(status_code=503, detail="目前上傳的照片較多，請稍候再試一次", headers={"Retry-After": "10"})
    return HTTPException(status_code=415, detail="僅接受 JPEG / PNG / WebP 照片")


_MEDIA_ERRORS = (media_service.MediaTooLargeError, media_service.UnsupportedMediaError, media_service.MediaBusyError)


def _clean_text(value: str | None) -> str | None:
    """Form fields arrive as raw bytes: a NUL cannot be stored and is refused."""
    if value is None:
        return None
    if "\x00" in value:
        raise HTTPException(status_code=422, detail="輸入內容包含無法處理的字元")
    return value.strip() or None


def _public_layer_view(item: dict) -> dict:
    """The console keeps the full reason; the public only learns the state."""
    if item.get("status") == "ok" and item.get("detail") == ardswc.ALERTS_UNAVAILABLE:
        return item  # a fixed text the reader must see: no alert data is not "no alert"
    return {**item, "detail": _PUBLIC_LAYER_DETAIL.get(str(item.get("status")))}


@router.get("/platforms", response_model=PublicPlatformList, summary="List published platforms")
def list_platforms(db: Session = Depends(get_db)) -> dict:
    rows, total = platform_service.list_platforms(db, status="published", limit=100)
    return {"items": [platform_service.public_config(p) for p in rows], "total": total}


@router.get("/platforms/{slug}", response_model=PublicPlatformDetail, summary="Public platform configuration")
def get_platform(slug: str, db: Session = Depends(get_db)) -> dict:
    platform = _platform(db, slug)
    return {**platform_service.public_config(platform), "county_boundary": county_boundary(platform.county)}


@router.get("/platforms/{slug}/situation", response_model=SituationResponse, summary="Live situation picture")
def get_situation(slug: str, db: Session = Depends(get_db)) -> Response:
    platform = _platform(db, slug)
    body = publiccache.get_or_build(
        ("situation", platform.id),
        lambda: SituationResponse(**situation_service.situation(db, platform)).model_dump_json(by_alias=True).encode("utf-8"),
    )
    return Response(content=body, media_type=_JSON)


@router.get("/platforms/{slug}/map", response_model=MapFeatureCollection,
            summary="Live cases / clusters / reports (de-identified; closed cases removed)")
def get_map(
    slug: str,
    since_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    include_reports: bool = Query(default=True),
    db: Session = Depends(get_db),
) -> Response:
    platform = _platform(db, slug)

    def build() -> bytes:
        since = datetime.now(timezone.utc) - timedelta(hours=since_hours) if since_hours else None
        return MapFeatureCollection(**situation_service.map_collection(
            db, platform, public=True, since=since, include_reports=include_reports
        )).model_dump_json(by_alias=True).encode("utf-8")

    body = publiccache.get_or_build(("map", platform.id, since_hours, include_reports), build)
    return Response(content=body, media_type=_JSON)


@router.get("/platforms/{slug}/cases", response_model=PublicCaseListResponse, summary="Public case list")
def list_cases(
    slug: str,
    phase: str | None = Query(default=None, max_length=_FILTER, description="pending | active | community | done | open"),
    status_filter: str | None = Query(default=None, alias="status", max_length=_FILTER),
    category: str | None = Query(default=None, max_length=_FILTER),
    town: str | None = Query(default=None, max_length=_FILTER),
    severity: str | None = Query(default=None, max_length=_FILTER),
    since_hours: int | None = Query(default=None, ge=1, le=24 * 30),
    sort: str = Query(default="created_desc", max_length=_FILTER),
    limit: int = Query(default=50, ge=1, le=200),
    offset: int = Query(default=0, ge=0, le=1_000_000),
    db: Session = Depends(get_db),
) -> PublicCaseListResponse:
    platform = _platform(db, slug)
    since = datetime.now(timezone.utc) - timedelta(hours=since_hours) if since_hours else None
    rows, total = case_service.list_cases(
        db, platform.id, statuses=[status_filter] if status_filter else None, phase=phase, category=category,
        town=town, severity=severity, since=since, public_only=True, sort=sort, limit=limit, offset=offset,
    )
    return PublicCaseListResponse(items=[presenters.public_case(c) for c in rows], total=total)


@router.get("/platforms/{slug}/cases/{case_id}", response_model=PublicCaseDetail, summary="Public case detail + timeline")
def get_case(slug: str, case_id: uuid.UUID, db: Session = Depends(get_db)) -> PublicCaseDetail:
    platform = _platform(db, slug)
    case = case_service.get_case(db, case_id)
    if case and case.platform_id == platform.id and case.merged_into_id:
        case = case_service.get_case(db, case.merged_into_id)
    if case is None or case.platform_id != platform.id or case.status in ("dismissed", "merged"):
        raise HTTPException(status_code=404, detail="Case not found")
    events = case_service.timeline(db, case.id, public_only=True)
    reports = case_service.reports_of(db, case.id)
    photos = media_service.photos_for_case(db, case.id, public_only=True)
    return PublicCaseDetail(
        case=presenters.public_case(case),
        timeline=[presenters.public_timeline_item(e) for e in events],
        reports=[privacy_service.public_report_properties(r) for r in reports if r.status != "rejected"],
        photos=[PhotoItem(**media_service.to_item(p)) for p in photos],
        progress=presenters.progress(case, events),
        can_assist=case.status == CaseStatus.community_open.value,
    )


@router.post(
    "/platforms/{slug}/cases/{case_id}/community-report",
    response_model=CommunitySubmitResponse,
    status_code=status.HTTP_201_CREATED,
    summary="民眾回報已協助處理完成（上傳處理完成照片；免登入）",
)
def community_report(
    slug: str,
    case_id: uuid.UUID,
    request: Request,
    before: UploadFile = File(..., description="處理前照片"),
    files: list[UploadFile] = File(..., description="處理後照片，1–2 張"),
    note: str | None = Form(default=None, max_length=500),
    helper_name: str = Form(..., max_length=60),
    helper_contact: str = Form(..., max_length=30),
    db: Session = Depends(get_db),
) -> CommunitySubmitResponse:
    # already counted by the request guard, before the upload was read
    ratelimit.enforce(request, "community", settings.RATE_LIMIT_REPORTS_PER_MINUTE)
    note, helper_name = _clean_text(note), _clean_text(helper_name)
    phone = re.sub(r"[ ()-]", "", _clean_text(helper_contact) or "")
    if not helper_name or not re.fullmatch(r"(?:0|\+886)[0-9]{8,9}", phone):
        raise HTTPException(status_code=422, detail="請填寫協助者姓名和有效的聯絡電話")
    platform = _platform(db, slug)
    case = case_service.get_case(db, case_id)
    if case is None or case.platform_id != platform.id:
        raise HTTPException(status_code=404, detail="Case not found")
    closed = HTTPException(status_code=409, detail="此案件目前不開放民眾回報處理（可能已有人回報或已結案）")
    if case.status != CaseStatus.community_open.value:
        raise closed
    photos = [f for f in files if f is not None]
    if not photos:
        raise HTTPException(status_code=422, detail="請至少上傳 1 張處理完成照片")
    if len(photos) + 1 > MAX_COMMUNITY_PHOTOS:
        raise HTTPException(status_code=422, detail=f"最多上傳 {MAX_COMMUNITY_PHOTOS - 1} 張處理後照片")
    platform_id = platform.id
    # Validate every photo before anything is stored. Decoding is slow: the
    # database connection goes back to the pool first (rollback), so a burst of
    # uploads cannot use the pool up, and no row is locked meanwhile.
    db.rollback()
    try:
        blobs = media_service.prepare_uploads([before, *photos])
        if any(blob[0] == blobs[0][0] for blob in blobs[1:]):
            raise HTTPException(status_code=422, detail="處理前後請分別提供不同的照片")
    except _MEDIA_ERRORS as exc:
        raise _media_error(exc)
    platform = _platform(db, slug)  # still published
    # Two people pressing 送出 together both passed the check above. Take the
    # row lock, look again, and only then change the status: the second one
    # waits here and is told the case is no longer open.
    case = db.scalar(
        select(IncidentCase).where(IncidentCase.id == case_id).with_for_update()
        .execution_options(populate_existing=True)  # re-read the row, not the copy loaded above
    )
    if case is None or platform.id != platform_id or case.platform_id != platform_id:
        raise HTTPException(status_code=404, detail="Case not found")
    if case.status != CaseStatus.community_open.value:
        db.rollback()
        raise closed
    previous = case.status
    paths = []
    ids = []
    try:
        for i, blob in enumerate(blobs):
            photo = media_service.save_photo(
                db, platform_id=platform_id, photo=blob, case=case, commit=False, public=False,
                kind="before" if i == 0 else "after", source="citizen",
                caption="民眾協助處理前" if i == 0 else "民眾協助處理後",
            )
            paths.append(media_service.path_for(photo))
            ids.append(str(photo.id))
        case_service.community_submit(db, case, note=note, helper_name=helper_name,
                                      helper_contact=phone, evidence_ids=ids)
        db.commit()
    except Exception:
        db.rollback()
        media_service.remove_files(paths)
        raise
    db.refresh(case)
    case_service.after_commit(db, platform, case, previous_status=previous)
    return CommunitySubmitResponse(case=presenters.public_case(case), photos=len(blobs),
                                   message="已收到協助紀錄，由承辦人員審核聯絡資料及處理前後照片。")


@router.get("/platforms/{slug}/reports", response_model=PublicReportListResponse, summary="Recent reports (de-identified)")
def list_reports(
    slug: str,
    limit: int = Query(default=50, ge=1, le=200),
    category: str | None = Query(default=None, max_length=_FILTER),
    town: str | None = Query(default=None, max_length=_FILTER),
    db: Session = Depends(get_db),
) -> Response:
    platform = _platform(db, slug)

    def build() -> bytes:
        rows, total = report_service.list_reports(
            db, platform.id, category=category, town=town, limit=limit, public_only=True,
        )
        items = [privacy_service.public_report_properties(r) for r in rows]
        return PublicReportListResponse(items=items, total=total).model_dump_json(by_alias=True).encode("utf-8")

    # the list every open page polls; filtered variants are not cached (their
    # key would be caller-chosen text)
    body = build() if category or town else publiccache.get_or_build(("reports", platform.id, limit), build)
    return Response(content=body, media_type=_JSON)


@router.post("/platforms/{slug}/nearby", response_model=NearbyResponse, summary="以概略位置查詢鄰近相似災情")
def nearby(slug: str, payload: NearbyRequest, request: Request, db: Session = Depends(get_db)) -> dict:
    # POST keeps a citizen's position out of URLs and request logs.
    ratelimit.enforce(request, "public_get", settings.RATE_LIMIT_PUBLIC_GET_PER_MINUTE)
    platform = _platform(db, slug)
    items = []
    clusters = cluster_service.suggested_clusters(db, platform.id, payload.lat, payload.lon, payload.category)
    case_ids = [c.case_id for c in clusters if c.case_id]
    statuses = dict(db.execute(select(IncidentCase.id, IncidentCase.status).where(
        IncidentCase.platform_id == platform.id, IncidentCase.id.in_(case_ids),
        IncidentCase.status.in_([s.value for s in OPEN_STATUSES]), IncidentCase.merged_into_id.is_(None),
    )).all()) if case_ids else {}
    photos = media_service.nearby_photo_urls(db, platform.id, [c.id for c in clusters])
    for cluster in clusters:
        if cluster.case_id and cluster.case_id not in statuses:
            continue
        items.append({
            "cluster_id": cluster.id, "case_id": cluster.case_id,
            "category_label": category_label(cluster.category),
            "town": privacy_service.public_town(cluster.town),
            "status_label": public_label(statuses[cluster.case_id]) if cluster.case_id else "已受理",
            "last_reported_at": cluster.last_reported_at,
            "photos": photos.get(cluster.id, []),
        })
    return {"items": items, "radius_m": cluster_service.SUGGESTION_RADIUS_M}


@router.post(
    "/platforms/{slug}/reports",
    response_model=ReportCreateResponse,
    status_code=status.HTTP_201_CREATED,
    summary="Submit a disaster report",
)
def submit_report(
    slug: str,
    payload: ReportCreate,
    request: Request,
    x_client_key: str | None = Header(default=None, alias="X-Client-Key", max_length=128),
    db: Session = Depends(get_db),
) -> ReportCreateResponse:
    ratelimit.enforce(request, "reports", settings.RATE_LIMIT_REPORTS_PER_MINUTE)
    platform = _platform(db, slug)
    # optional ceiling for one platform across all sources (off unless configured)
    if not ratelimit.check_key("reports_platform", str(platform.id), settings.RATE_LIMIT_REPORTS_PLATFORM_PER_MINUTE):
        raise HTTPException(status_code=429, detail="目前通報量過大，請稍候一分鐘再試；危及生命請撥打 119",
                            headers={"Retry-After": "60"})
    device = privacy_service.reporter_key(None, payload.client_key or x_client_key)
    if device:
        key = f"{platform.id}:{device}"
        spot = privacy_service.public_coords(payload.lat, payload.lon)
        if not (ratelimit.check_key("report_device", key, 5)
                and ratelimit.check_key("report_repeat", f"{key}:{payload.category}:{spot}", 2)):
            raise HTTPException(status_code=429, detail="這台裝置已多次通報，請稍候一分鐘再試。危及生命請撥 119。",
                                headers={"Retry-After": "60"})
    try:
        report, cluster, case = report_service.create_report(
            db, platform, payload, client_key=payload.client_key or x_client_key, source="web"
        )
    except cluster_service.StaleMatchError as exc:
        db.rollback()
        raise HTTPException(status_code=409, detail=exc.message)
    except PlatformNotAcceptingError:
        raise HTTPException(status_code=400, detail="此平台已封存，不再接受通報")
    except InvalidCategoryError as exc:
        raise HTTPException(status_code=422, detail={"message": exc.message, "allowed": exc.allowed})
    policy = cluster_service.policy_for(platform)
    case_id = case.id if case else report.case_id
    case_number = case.case_number if case else None
    if case is None and report.case_id:
        existing = case_service.get_case(db, report.case_id)
        case_number = existing.case_number if existing else None
    msg = "通報成功、系統已受理並將由專人檢視。"
    if payload.confirmed_cluster_id:
        msg += "已加入您確認的鄰近通報。"
    elif report.case_id and not case:
        msg += "已併入現有案件。"
    elif cluster is None:
        msg += "未提供位置，將另行確認。"
    # what the reporter is told: no promise of an e-mail this installation cannot send
    by_email = bool(report.notify_opt_in and mailer.is_configured())
    if by_email:
        msg += "處理進度會寄到您留下的 Email。"
    return ReportCreateResponse(
        report_id=report.id, status=report.status, cluster_id=report.cluster_id, case_id=case_id,
        case_number=case_number, case_created=case is not None,
        unique_reporters=cluster.unique_reporter_count if cluster else 0,
        required_unique_reporters=policy.required_unique_reporters, notify_opt_in=by_email, message=msg,
        upload_token=report_service.upload_token(report.id),
    )


def _report_accepting_photos(db: Session, report_id: uuid.UUID, *, lock: bool = False) -> Report:
    """The report, or the HTTP error that says why it takes no (more) photos."""
    query = select(Report).where(Report.id == report_id)
    if lock:
        query = query.with_for_update().execution_options(populate_existing=True)
    report = db.scalar(query)
    if report is None:
        raise HTTPException(status_code=404, detail="Report not found")
    platform = db.get(Platform, report.platform_id)
    if platform is None or platform.status != "published":
        raise HTTPException(status_code=404, detail="Report not found")
    if datetime.now(timezone.utc) - report.created_at > timedelta(hours=24):
        raise HTTPException(status_code=400, detail="此通報已超過可補照片的時間")
    n = db.scalar(select(func.count()).select_from(ReportPhoto).where(ReportPhoto.report_id == report.id)) or 0
    if int(n) >= _MAX_PHOTOS_PER_REPORT:
        raise HTTPException(status_code=400, detail="每筆通報最多 5 張照片")
    return report


@router.post(
    "/reports/{report_id}/photos",
    response_model=PhotoItem,
    status_code=status.HTTP_201_CREATED,
    summary="Attach a scene photo to a freshly submitted report",
)
def upload_report_photo(
    report_id: uuid.UUID,
    request: Request,
    file: UploadFile = File(...),
    caption: str | None = Form(default=None, max_length=media_service.MAX_CAPTION_LENGTH),
    x_upload_token: str | None = Header(
        default=None, alias="X-Upload-Token", max_length=128,
        description="送出通報時回傳的 upload_token；沒有或不符時回應 404",
    ),
    db: Session = Depends(get_db),
) -> PhotoItem:
    # Both checks already ran in the request guard, before the upload was read
    # (FastAPI parses the body ahead of this function); they are repeated here
    # so the route stays protected whatever sits in front of it.
    if not report_service.upload_token_matches(report_id, x_upload_token):
        raise HTTPException(status_code=404, detail="Report not found")
    ratelimit.enforce(request, "uploads", settings.RATE_LIMIT_UPLOADS_PER_MINUTE)
    caption = _clean_text(caption)
    # First look, without a lock: a photo that will be refused anyway is not decoded.
    _report_accepting_photos(db, report_id)
    # Decode with nothing held: the connection goes back to the pool (rollback),
    # and no row lock is taken yet — a burst of uploads waits for the decoder,
    # never for (or with) the database.
    db.rollback()
    try:
        prepared = media_service.prepare_upload(file)
    except _MEDIA_ERRORS as exc:
        raise _media_error(exc)
    # Row lock: this second look, the photo count and the insert in save_photo
    # form one step. Without it parallel uploads each saw "fewer than 5" and all
    # saved. save_photo commits, which releases the lock.
    report = _report_accepting_photos(db, report_id, lock=True)
    photo = media_service.save_photo(db, platform_id=report.platform_id, photo=prepared, report=report,
                                     kind="scene", source="citizen", caption=caption)
    return PhotoItem(**media_service.to_item(photo))


class UnsubscribeRequest(RequestModel):
    token: str = Field(..., min_length=10, max_length=100)


class UnsubscribeResponse(BaseModel):
    ok: bool
    message: str


@router.post("/unsubscribe", response_model=UnsubscribeResponse, summary="取消案件進度通知（信件中的連結）")
def unsubscribe(
    request: Request,
    payload: UnsubscribeRequest | None = Body(default=None),
    token: str | None = Query(default=None, min_length=10, max_length=100,
                              description="舊版用法；新版請以 JSON 本文 {\"token\": …} 傳送，權杖就不會留在網址與存取紀錄裡"),
    db: Session = Depends(get_db),
) -> dict:
    ratelimit.enforce(request, "unsubscribe", settings.RATE_LIMIT_REPORTS_PER_MINUTE)
    # the body wins; the query form stays for pages already loaded in a browser
    value = payload.token if payload is not None else token
    if value is None:
        raise RequestValidationError([{"type": "missing", "loc": ("query", "token"), "msg": "Field required"}])
    report = notification_service.unsubscribe(db, value)
    if report is None:
        raise HTTPException(status_code=404, detail="連結無效或已取消")
    return {"ok": True, "message": "已取消此通報的進度通知。"}


@router.get("/media/{photo_id}", summary="Serve a public photo", include_in_schema=True)
def get_media(photo_id: uuid.UUID, db: Session = Depends(get_db)) -> FileResponse:
    photo = media_service.get_photo(db, photo_id)
    # not served once its report is rejected, its case dismissed or its platform unpublished
    if photo is None or not media_service.is_publicly_visible(db, photo):
        raise HTTPException(status_code=404, detail="Not found")
    # inside the media store and an existing regular file, or it is not served
    path = media_service.file_for(photo)
    if path is None:
        raise HTTPException(status_code=404, detail="Not found")
    return FileResponse(path, media_type=photo.content_type, headers={
        # short: a photo that is taken down disappears from browser caches within minutes
        "Cache-Control": "public, max-age=300",
        # a public image, meant to be shown by the portal on another origin
        "Cross-Origin-Resource-Policy": "cross-origin",
    })


@router.get("/platforms/{slug}/layers", response_model=LayerStatusResponse, summary="Layer availability")
def layer_statuses(slug: str, db: Session = Depends(get_db)) -> LayerStatusResponse:
    items = official_data_service.layer_statuses(_platform(db, slug))
    return LayerStatusResponse(items=[_public_layer_view(i) for i in items])


@router.get("/platforms/{slug}/layers/{layer}", response_model=LayerResponse, summary="Official data layer (normalised GeoFeatures)")
def get_layer(slug: str, layer: str = Path(..., max_length=_FILTER), db: Session = Depends(get_db)) -> LayerResponse:
    # no "refresh" here on purpose: forcing an upstream fetch is a console action
    # (platforms.py), otherwise anyone could loop us into hammering CWA / 水保署.
    # block=False: an anonymous request never waits on a government API.
    platform = _platform(db, slug)
    return LayerResponse(**_public_layer_view(official_data_service.get_layer(platform, layer, block=False)))


@router.get("/radar/{stamp}.{ext}", summary="Cached radar composite frame (proxied from CWA)", include_in_schema=True)
def radar_frame(stamp: str = Path(..., max_length=20), ext: str = Path(..., max_length=5)) -> Response:
    from app.connectors import cwa

    got = cwa.radar_frame_bytes(stamp)
    if got is None:
        raise HTTPException(status_code=404, detail="frame not cached")
    data, media = got
    # frames are immutable once observed
    return Response(content=data, media_type=media, headers={
        "Cache-Control": "public, max-age=86400, immutable",
        "Cross-Origin-Resource-Policy": "cross-origin",
    })
