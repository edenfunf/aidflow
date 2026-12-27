"""Image abstraction (module: photo_upload).

Bytes live in a media store (local filesystem under MEDIA_ROOT — a Docker
volume in compose; swap for object storage by replacing ``_write``/``path``);
the database keeps metadata only. No placeholders are ever generated: when a
report has no photo the UI shows an honest empty state.

Every upload is decoded and re-encoded before it is stored. The upload path is
reachable without logging in, so it is deliberately narrow:

* the real format is taken from the file's magic number — never from the
  Content-Type the client states — and only the JPEG, PNG and WebP decoders
  are ever handed the bytes (``formats=``); a file in any other format is
  rejected without being parsed;
* the declared pixel dimensions are checked against a per-format budget
  *before* any pixel is decoded (a few hundred KB of PNG can declare 170
  megapixels; 1.6 KB of WebP can declare 40);
* large JPEGs are decoded at reduced scale, and all decodes running at one
  moment share a memory budget, so parallel uploads cannot multiply the peak
  (``app.core.memory`` makes the allocator return that memory afterwards);
* only a bounded number of uploads is processed or waiting at one moment, and
  none of them holds a database connection or a row lock meanwhile: callers
  ``prepare_upload`` first and open their transaction afterwards;
* nothing but pixels is written back: EXIF / XMP (above all the GPS position
  of a citizen's phone), ICC profiles, JPEG comments and PNG text are dropped.

HEIC is not accepted because it cannot be re-encoded here (browsers convert
iPhone photos to JPEG on upload).
"""
from __future__ import annotations

import io
import logging
import os
import re
import struct
import threading
import time
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path
from typing import NamedTuple

from PIL import Image, ImageOps, UnidentifiedImageError
from sqlalchemy import func, select
from sqlalchemy.orm import Session

from app.core.config import settings
from app.core.errors import DomainError
from app.db.models import IncidentCase, Platform, Report, ReportPhoto
from app.domain.case_states import CaseStatus
from app.services import privacy_service
from app.services import outbox_service

logger = logging.getLogger("aidflow.media")

ALLOWED_TYPES: dict[str, str] = {
    "image/jpeg": "jpg",
    "image/png": "png",
    "image/webp": "webp",
}
_PIL_FORMAT = {"image/jpeg": "JPEG", "image/png": "PNG", "image/webp": "WEBP"}
# longest edge kept; phones shoot 4000+ px, the portal never needs that
MAX_EDGE_PX = 2560
# Pixel budgets, checked on the declared size before decoding. JPEG is what
# phones shoot: 48–50 MP modes (8160×6120 = 49.9 MP, 8192×6144 = 50.3 MP) must
# pass, and the decoder works at reduced scale. PNG and WebP have to be decoded
# at full size (measured: about 10 and 29 bytes of working memory per pixel
# here) and no camera produces them: PNG gets what a 6000×4000 screenshot or
# scan needs, WebP what a 12 MP picture (4032×3024) needs.
# Pillow's own limit only *warns* up to 179 MP — about 1.5 GB for one PNG.
MAX_PIXELS: dict[str, int] = {"JPEG": 64_000_000, "PNG": 24_000_000, "WEBP": 12_500_000}
# Image metadata that may survive the re-encode: palette / greyscale
# transparency is pixel data, everything else is dropped.
_KEPT_INFO = ("transparency",)
_MIB = 1024 * 1024
# Estimated working memory of one decode, per pixel that is really decoded
# (measured with the function below on Pillow 13; rounded up).
_COST_PER_PIXEL = {"JPEG": 8, "PNG": 10, "WEBP": 30}
# a progressive JPEG keeps all coefficients of the full-size image in memory
_PROGRESSIVE_COST_PER_PIXEL = 3


class _MemoryBudget:
    """Admission control for decodes: the estimated memory of everything being
    decoded at one moment stays under ``total``. Phone-sized photos run side by
    side; a few very large ones take turns. A caller that cannot be admitted
    in time gets False and tells the client to retry — it does not queue on a
    worker thread indefinitely."""

    def __init__(self, total: int) -> None:
        self.total = total
        self._used = 0
        self._cond = threading.Condition()

    def acquire(self, cost: int, timeout: float) -> bool:
        cost = min(cost, self.total)
        deadline = time.monotonic() + timeout
        with self._cond:
            while self._used + cost > self.total:
                remaining = deadline - time.monotonic()
                if remaining <= 0:
                    return False
                self._cond.wait(remaining)
            self._used += cost
            return True

    def release(self, cost: int) -> None:
        with self._cond:
            self._used -= min(cost, self.total)
            self._cond.notify_all()


# every per-format pixel budget above fits into this on its own
_DECODE_BUDGET = _MemoryBudget(400 * _MIB)
# How long an admitted upload may wait for its turn. Nothing is held while it
# waits except one worker thread and the uploaded bytes.
_DECODE_WAIT_SECONDS = 8.0
# Uploads being decoded or waiting at one moment. The web server answers every
# other request from the same pool of 40 worker threads: whatever is uploaded,
# more than half of it stays free. Beyond this the answer is 503 + Retry-After
# at once (the upload form tries again by itself).
MAX_CONCURRENT_UPLOADS = 16
# Decoding is pure CPU work: more of it side by side than the host has cores
# only slows every other request down.
_DECODERS = max(2, min(4, os.cpu_count() or 2))
_upload_slots = threading.BoundedSemaphore(MAX_CONCURRENT_UPLOADS)
_decoder_slots = threading.BoundedSemaphore(_DECODERS)
KINDS = ("scene", "before", "after")
MAX_CAPTION_LENGTH = 200
# What a decoder may raise on a damaged or hostile file. All of them mean the
# same thing to the caller: this is not an image we accept.
_DECODE_ERRORS = (
    UnidentifiedImageError, OSError, ValueError, TypeError, EOFError, SyntaxError, ArithmeticError,
    LookupError, struct.error, MemoryError, RuntimeError,
    Image.DecompressionBombError, Image.DecompressionBombWarning,
)


class UnsupportedMediaError(DomainError):
    pass


class MediaTooLargeError(DomainError):
    pass


class MediaBusyError(DomainError):
    """Too many images are being processed right now; the client may retry."""


class PreparedPhoto(NamedTuple):
    """A validated, re-encoded photo: the only thing that is ever stored."""

    data: bytes
    content_type: str


class MediaPathError(FileNotFoundError):
    """A storage key that does not name a file inside the media store."""


# A storage key is "<platform uuid>/<photo uuid>.<ext>", written by save_photo
# and by nothing else. Reading one back is still treated as untrusted input:
# two plain name segments (letters, digits, "-" and "_"; one extension), so no
# "..", no absolute path, no back-slash and no NUL can ever reach the
# filesystem, whatever a database row holds.
_KEY_DIR = re.compile(r"[A-Za-z0-9_-]{1,64}")
_KEY_FILE = re.compile(r"[A-Za-z0-9_-]{1,64}\.[A-Za-z0-9]{1,8}")


def _root() -> Path:
    """The media store, as an absolute path with symlinks resolved."""
    root = Path(settings.MEDIA_ROOT)
    root.mkdir(parents=True, exist_ok=True)
    return root.resolve()


def _store_path(key: str) -> Path:
    """Storage key → absolute path, or MediaPathError. The key must have the
    shape above *and* the resolved path must still lie inside the store (a
    symlink placed in the volume cannot lead a read or a delete outside it)."""
    directory, _, name = (key or "").partition("/")
    if not _KEY_DIR.fullmatch(directory) or not _KEY_FILE.fullmatch(name):
        raise MediaPathError("invalid storage key")
    root = _root()
    path = (root / directory / name).resolve()
    if not path.is_relative_to(root):
        raise MediaPathError("storage key resolves outside the media store")
    return path


def _sniff(data: bytes) -> str | None:
    """The content type according to the file's magic number, or None when it
    is not one of the three accepted formats. What the client declares is
    never consulted."""
    if data[:3] == b"\xff\xd8\xff":
        return "image/jpeg"
    if data[:8] == b"\x89PNG\r\n\x1a\n":
        return "image/png"
    if data[:4] == b"RIFF" and data[8:12] == b"WEBP":
        return "image/webp"
    return None


def _declared_size(data: bytes, ctype: str) -> tuple[int, int] | None:
    """Width and height as the file header states them, read without any
    decoder (PNG, WebP). None when this cheap look cannot tell; the decoder's
    own header parse is checked as well in every case."""
    try:
        if ctype == "image/png" and data[12:16] == b"IHDR":
            return struct.unpack(">II", data[16:24])
        if ctype == "image/webp":
            kind = data[12:16]
            if kind == b"VP8X":
                return (int.from_bytes(data[24:27], "little") + 1, int.from_bytes(data[27:30], "little") + 1)
            if kind == b"VP8L" and data[20] == 0x2F:
                bits = int.from_bytes(data[21:25], "little")
                return ((bits & 0x3FFF) + 1, ((bits >> 14) & 0x3FFF) + 1)
            if kind == b"VP8 " and data[23:26] == b"\x9d\x01\x2a":
                return (int.from_bytes(data[26:28], "little") & 0x3FFF, int.from_bytes(data[28:30], "little") & 0x3FFF)
    except (struct.error, IndexError):
        return None
    return None


def _decode_cost(fmt: str, img: Image.Image) -> int:
    """Estimated bytes of working memory for decoding ``img`` (header only so far)."""
    width, height = img.size
    pixels = width * height
    if fmt != "JPEG":
        return pixels * _COST_PER_PIXEL[fmt]
    # the scale draft() will pick: the largest of 8, 4, 2, 1 that keeps both edges >= MAX_EDGE_PX
    scale = next(s for s in (8, 4, 2, 1) if s <= max(min(width // MAX_EDGE_PX, height // MAX_EDGE_PX), 1))
    cost = (pixels // (scale * scale)) * _COST_PER_PIXEL[fmt]
    if img.info.get("progressive") or img.info.get("progression"):
        cost += pixels * _PROGRESSIVE_COST_PER_PIXEL
    return cost


def _reencode(data: bytes, ctype: str) -> bytes:
    fmt = _PIL_FORMAT[ctype]
    declared = _declared_size(data, ctype)
    if declared is not None and declared[0] * declared[1] > MAX_PIXELS[fmt]:
        raise UnsupportedMediaError()
    # formats=: only this one decoder may look at the bytes
    with Image.open(io.BytesIO(data), formats=[fmt]) as img:
        width, height = img.size
        if width < 1 or height < 1 or width * height > MAX_PIXELS[fmt]:
            raise UnsupportedMediaError()
        cost = _decode_cost(fmt, img)
        deadline = time.monotonic() + _DECODE_WAIT_SECONDS
        if not _decoder_slots.acquire(timeout=_DECODE_WAIT_SECONDS):
            raise MediaBusyError()
        try:
            if not _DECODE_BUDGET.acquire(cost, max(deadline - time.monotonic(), 0.0)):
                raise MediaBusyError()
            try:
                return _transcode(img, fmt)
            finally:
                _DECODE_BUDGET.release(cost)
        finally:
            _decoder_slots.release()


def _transcode(img: Image.Image, fmt: str) -> bytes:
    if max(img.size) > MAX_EDGE_PX:
        # Not loaded yet on purpose. draft() makes the JPEG decoder work at
        # 1/2, 1/4 or 1/8 scale (never below the size we keep), so a 50 MP
        # photo is not held at full size; it does nothing for PNG / WebP.
        img.draft(None, (MAX_EDGE_PX, MAX_EDGE_PX))
        img.thumbnail((MAX_EDGE_PX, MAX_EDGE_PX))
    else:
        img.load()
    # after the downscale: the rotated copy is then small
    img = ImageOps.exif_transpose(img)
    if fmt == "JPEG" and img.mode not in ("RGB", "L"):
        img = img.convert("RGB")
    elif fmt == "PNG" and img.mode not in ("1", "L", "LA", "P", "RGB", "RGBA", "I", "I;16"):
        img = img.convert("RGBA" if "A" in img.mode else "RGB")
    # allow-list, not deny-list: whatever else the decoder collected
    # (comment, ICC profile, EXIF, XMP, Photoshop blocks, DPI, text chunks)
    # stays behind
    img.info = {k: img.info[k] for k in _KEPT_INFO if k in img.info}
    out = io.BytesIO()
    opts: dict = {"quality": 88} if fmt in ("JPEG", "WEBP") else {"compress_level": 6}
    img.save(out, format=fmt, **opts)
    return out.getvalue()


def strip_metadata(data: bytes, ctype: str) -> bytes:
    """Decode → downscale → apply the EXIF orientation → re-encode without any
    metadata. Raises UnsupportedMediaError when the bytes are not a decodable
    image of the stated type or declare more pixels than the budget, and
    MediaBusyError when the decode cannot be admitted in time."""
    if ctype not in _PIL_FORMAT:
        raise UnsupportedMediaError()
    try:
        return _reencode(data, ctype)
    except _DECODE_ERRORS as exc:
        raise UnsupportedMediaError() from exc


def prepare(data: bytes, content_type: str | None = None) -> PreparedPhoto:
    """Size check, type sniffing and metadata stripping. Returns the bytes to
    store and their content type; raises MediaTooLargeError /
    UnsupportedMediaError / MediaBusyError. ``content_type`` is what the client
    declared; it is accepted for the callers' convenience and ignored."""
    if len(data) > settings.MEDIA_MAX_BYTES:
        raise MediaTooLargeError()
    ctype = _sniff(data)
    if ctype is None:
        raise UnsupportedMediaError()
    return PreparedPhoto(strip_metadata(data, ctype), ctype)


@contextmanager
def _upload_slot() -> Iterator[None]:
    if not _upload_slots.acquire(blocking=False):
        raise MediaBusyError()
    try:
        yield
    finally:
        _upload_slots.release()


def prepare_uploads(uploads) -> list[PreparedPhoto]:
    """Read and prepare the uploaded files of one request (one admission slot
    for the whole request, taken before any file is read into memory). Raises
    MediaBusyError at once when too many uploads are being processed.

    Decoding can take seconds. Callers must not hold a database connection
    meanwhile: end the transaction (``db.rollback()``) before calling this, and
    look the rows up again afterwards."""
    with _upload_slot():
        return [prepare(read_upload(upload)) for upload in uploads]


def prepare_upload(upload) -> PreparedPhoto:
    return prepare_uploads([upload])[0]


def read_upload(upload) -> bytes:
    """Read an uploaded file with a hard bound: one byte more than the limit is
    enough to know it is too large, and nothing beyond that is ever held."""
    size = getattr(upload, "size", None)
    if isinstance(size, int) and size > settings.MEDIA_MAX_BYTES:
        raise MediaTooLargeError()
    data = upload.file.read(settings.MEDIA_MAX_BYTES + 1)
    if len(data) > settings.MEDIA_MAX_BYTES:
        raise MediaTooLargeError()
    return data


def public_url(photo: ReportPhoto) -> str:
    return f"/v1/public/media/{photo.id}"


def staff_url(photo: ReportPhoto) -> str:
    """Login-protected copy of the file, for photos the public route no longer serves."""
    return f"/v1/photos/{photo.id}/file"


def save_photo(
    db: Session,
    *,
    platform_id: uuid.UUID,
    photo: PreparedPhoto,
    report: Report | None = None,
    case: IncidentCase | None = None,
    kind: str = "scene",
    source: str = "citizen",
    caption: str | None = None,
    actor: str | None = None,
    commit: bool = True,
    public: bool = True,
) -> ReportPhoto:
    """Store a photo that ``prepare`` already validated and re-encoded: nothing
    in here can refuse it any more, and no decoding happens while the caller's
    transaction is open."""
    data, ctype = photo
    if kind not in KINDS:
        kind = "scene"
    if caption is not None:
        caption = caption.replace("\x00", "").strip()[:MAX_CAPTION_LENGTH] or None
    if caption and source == "citizen":
        # shown on the public case page as soon as it is uploaded: same
        # redaction as a report's description
        caption = (privacy_service.redact_text(caption) or "")[:MAX_CAPTION_LENGTH] or None
    photo_id = uuid.uuid4()
    # both segments are generated here (two UUIDs and a fixed extension);
    # nothing the uploader sent — file name, caption, content type — is in it
    storage_key = f"{uuid.UUID(str(platform_id))}/{photo_id}.{ALLOWED_TYPES[ctype]}"
    # Create the UUID directory before resolving the path. On Windows concurrent
    # first writes can otherwise resolve a half-created directory inconsistently.
    (_root() / str(uuid.UUID(str(platform_id)))).mkdir(exist_ok=True)
    target = _store_path(storage_key)
    target.write_bytes(data)

    row = ReportPhoto(
        id=photo_id,
        report_id=report.id if report else None,
        case_id=case.id if case else (report.case_id if report else None),
        platform_id=platform_id,
        kind=kind,
        source=source,
        storage_key=storage_key,
        content_type=ctype,
        size_bytes=len(data),
        caption=caption,
        public=public,
    )
    stored = False
    try:
        db.add(row)
        if report is not None:
            report.photo_count = (report.photo_count or 0) + 1
        db.flush()
        outbox_service.enqueue_event(
            db, event_type="photo.uploaded", aggregate_id=row.id,
            payload={"platform_id": str(platform_id), "photo_id": str(row.id),
                     "report_id": str(report.id) if report else None,
                     "case_id": str(row.case_id) if row.case_id else None, "kind": kind, "source": source,
                     "by": actor},
        )
        if commit:
            db.commit()
        stored = True
    finally:
        if not stored:
            # the row did not make it: do not leave an orphan file behind
            remove_files([target])
    if commit:
        db.refresh(row)
    return row


def path_for(photo: ReportPhoto) -> Path:
    """Absolute path of the stored file. Raises MediaPathError (a
    FileNotFoundError) when the row's key is not a valid key of this store."""
    return _store_path(photo.storage_key)


def file_for(photo: ReportPhoto) -> Path | None:
    """The stored file when it exists inside the media store, else None —
    what a route serves, or answers 404 for."""
    try:
        path = path_for(photo)
    except MediaPathError:
        logger.warning("photo %s has a storage key outside the media store; not served", photo.id)
        return None
    return path if path.is_file() else None


def stored_paths(photos) -> list[Path]:
    """Files of ``photos`` for a later ``remove_files``. A row whose key is not
    a valid key of this store is skipped (and logged): nothing outside the
    store is ever deleted because of what a row says."""
    paths: list[Path] = []
    for photo in photos:
        try:
            paths.append(path_for(photo))
        except MediaPathError:
            logger.warning("photo %s has a storage key outside the media store; no file removed", photo.id)
    return paths


def remove_files(paths) -> int:
    """Delete stored files after their rows are gone. Returns how many could
    not be removed; each failure is logged so the file left on the volume can
    be found (the rows that pointed at it no longer exist)."""
    failed = 0
    for path in paths:
        try:
            path.unlink(missing_ok=True)
        except OSError as exc:
            failed += 1
            logger.warning("could not remove stored photo file %s/%s: %s",
                           path.parent.name, path.name, exc.__class__.__name__)
    return failed


def get_photo(db: Session, photo_id: uuid.UUID) -> ReportPhoto | None:
    return db.get(ReportPhoto, photo_id)


def is_publicly_visible(db: Session, photo: ReportPhoto) -> bool:
    """A photo is served without login only while everything it belongs to is
    public: the platform is published, its report has not been rejected and
    its case has not been dismissed. Evaluated on every request, so rejecting
    a report, dismissing a case or unpublishing a platform takes the photo
    down at once — and re-opening brings it back — without touching the row."""
    if not photo.public:
        return False
    platform = db.get(Platform, photo.platform_id)
    if platform is None or platform.status != "published":
        return False
    if photo.report_id is not None:
        report = db.get(Report, photo.report_id)
        if report is None or report.status == "rejected":
            return False
    if photo.case_id is not None:
        case = db.get(IncidentCase, photo.case_id)
        if case is None or case.status == CaseStatus.dismissed.value:
            return False
    return True


def nearby_photo_urls(db: Session, platform_id: uuid.UUID,
                      cluster_ids: list[uuid.UUID]) -> dict[uuid.UUID, list[str]]:
    """Top three visible photos per cluster on an already published platform."""
    if not cluster_ids:
        return {}
    visible_cases = select(IncidentCase.id).where(
        IncidentCase.platform_id == platform_id, IncidentCase.status != CaseStatus.dismissed.value,
    )
    ranked = (
        select(Report.cluster_id, ReportPhoto.id, func.row_number().over(
            partition_by=Report.cluster_id, order_by=(ReportPhoto.created_at.desc(), ReportPhoto.id.desc()),
        ).label("position"))
        .join(Report, ReportPhoto.report_id == Report.id)
        .where(Report.platform_id == platform_id, Report.cluster_id.in_(cluster_ids),
               Report.status != "rejected", ReportPhoto.platform_id == platform_id,
               ReportPhoto.public.is_(True),
               ReportPhoto.case_id.is_(None) | ReportPhoto.case_id.in_(visible_cases))
        .subquery()
    )
    result: dict[uuid.UUID, list[str]] = {}
    for cluster_id, photo in db.execute(
        select(ranked.c.cluster_id, ReportPhoto).join(ReportPhoto, ReportPhoto.id == ranked.c.id)
        .where(ranked.c.position <= 3).order_by(ranked.c.position)
    ):
        result.setdefault(cluster_id, []).append(public_url(photo))
    return result


def photos_for_case(db: Session, case_id: uuid.UUID, *, public_only: bool) -> list[ReportPhoto]:
    q = select(ReportPhoto).where(ReportPhoto.case_id == case_id)
    if public_only:
        rejected = select(Report.id).where(Report.case_id == case_id, Report.status == "rejected")
        q = q.where(ReportPhoto.public.is_(True),
                    ReportPhoto.report_id.is_(None) | ReportPhoto.report_id.not_in(rejected))
    return list(db.scalars(q.order_by(ReportPhoto.created_at.asc())).all())


def photos_for_report(db: Session, report_id: uuid.UUID) -> list[ReportPhoto]:
    return list(db.scalars(
        select(ReportPhoto).where(ReportPhoto.report_id == report_id).order_by(ReportPhoto.created_at.asc())
    ).all())


def delete_photo(db: Session, photo: ReportPhoto, *, actor: str | None) -> None:
    """Staff removal (下架): the row and the stored file are deleted for good."""
    paths = stored_paths([photo])
    if photo.report_id is not None:
        report = db.get(Report, photo.report_id)
        if report is not None:
            report.photo_count = max((report.photo_count or 0) - 1, 0)
    outbox_service.enqueue_event(
        db, event_type="photo.removed", aggregate_id=photo.id,
        payload={"platform_id": str(photo.platform_id), "photo_id": str(photo.id),
                 "report_id": str(photo.report_id) if photo.report_id else None,
                 "case_id": str(photo.case_id) if photo.case_id else None,
                 "kind": photo.kind, "source": photo.source, "by": actor},
    )
    db.delete(photo)
    db.commit()
    remove_files(paths)


def to_item(photo: ReportPhoto, *, visible: bool | None = None) -> dict:
    """Public views list only photos the anonymous URL serves and leave
    ``visible`` out. Staff views pass whether that URL currently works
    (``is_publicly_visible``) and get ``staff_url``, the login-protected copy
    the console must use when it does not."""
    return {
        "id": photo.id,
        "report_id": photo.report_id,
        "case_id": photo.case_id,
        "kind": photo.kind,
        "source": photo.source,
        "content_type": photo.content_type,
        "size_bytes": photo.size_bytes,
        "caption": photo.caption if visible is not None else privacy_service.public_text(photo.caption),
        "url": public_url(photo),
        "public": True if visible is None else visible,
        "staff_url": None if visible is None else staff_url(photo),
        "created_at": photo.created_at,
    }
