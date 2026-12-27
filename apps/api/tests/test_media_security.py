"""Regression tests for the anonymous photo-upload pipeline.

The upload endpoints need no login, so the pipeline must: hand the bytes to the
JPEG / PNG / WebP decoder only, whatever type the client declares; refuse an
image by its *declared* dimensions before decoding a single pixel; never read
more than the size limit; and store nothing but pixels.
"""
from __future__ import annotations

import io
import struct
import threading
import time
import uuid
import zlib

import pytest
from PIL import Image, PngImagePlugin

from app.core.config import settings
from app.services import media_service


# ── builders ────────────────────────────────────────────────────────────
def _encoded(fmt: str, size=(64, 48), mode="RGB", **save) -> bytes:
    out = io.BytesIO()
    Image.new(mode, size, 7).save(out, fmt, **save)
    return out.getvalue()


def _png_chunk(tag: bytes, data: bytes) -> bytes:
    return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)


def _png_header_only(width: int, height: int) -> bytes:
    """A PNG that *declares* width × height and carries no pixel data."""
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", zlib.compress(b"")) + _png_chunk(b"IEND", b""))


def _png_bomb(width: int, height: int) -> bytes:
    """A valid, fully decodable solid-colour PNG: megapixels in a few KB."""
    comp = zlib.compressobj(9)
    row = b"\x00" * (1 + width * 3)
    data = b"".join(comp.compress(row) for _ in range(height)) + comp.flush()
    return (b"\x89PNG\r\n\x1a\n" + _png_chunk(b"IHDR", struct.pack(">IIBBBBB", width, height, 8, 2, 0, 0, 0))
            + _png_chunk(b"IDAT", data) + _png_chunk(b"IEND", b""))


def _webp_vp8x_header(width: int, height: int) -> bytes:
    body = b"VP8X" + struct.pack("<I", 10) + b"\x00\x00\x00\x00" + (width - 1).to_bytes(3, "little") + (height - 1).to_bytes(3, "little")
    return b"RIFF" + struct.pack("<I", 4 + len(body)) + b"WEBP" + body


def _new_report(client, slug) -> tuple[str, dict]:
    resp = client.post(f"/v1/public/platforms/{slug}/reports",
                       json={"category": "flooding", "lat": 23.9712, "lon": 120.9612, "client_key": uuid.uuid4().hex})
    assert resp.status_code == 201, resp.text
    return f"/v1/public/reports/{resp.json()['report_id']}/photos", {"X-Upload-Token": resp.json()["upload_token"]}


OTHER_FORMATS = ["BMP", "GIF", "TIFF", "PPM", "TGA", "PCX", "ICO", "SGI", "JPEG2000", "DDS"]


# ── decoder allow-list ──────────────────────────────────────────────────
@pytest.mark.parametrize("fmt", OTHER_FORMATS)
@pytest.mark.parametrize("declared", ["image/jpeg", "image/png", "image/webp", "", None])
def test_only_jpeg_png_webp_bytes_reach_a_decoder(fmt, declared, monkeypatch):
    try:
        data = _encoded(fmt, size=(32, 32))
    except (KeyError, OSError):
        pytest.skip(f"this Pillow build cannot write {fmt}")
    # the file never gets as far as Image.open: its magic number is not accepted
    monkeypatch.setattr(media_service.Image, "open", lambda *a, **k: pytest.fail("a decoder was asked"))
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(data, declared)


def test_image_open_is_restricted_to_the_sniffed_format(monkeypatch):
    seen = []
    real_open = Image.open

    def spy(fp, mode="r", formats=None):
        seen.append(formats)
        return real_open(fp, mode, formats)

    monkeypatch.setattr(media_service.Image, "open", spy)
    for fmt in ("JPEG", "PNG", "WEBP"):
        media_service.prepare(_encoded(fmt))
    assert seen == [["JPEG"], ["PNG"], ["WEBP"]]


@pytest.mark.parametrize("fmt,ctype", [("JPEG", "image/jpeg"), ("PNG", "image/png"), ("WEBP", "image/webp")])
@pytest.mark.parametrize("declared", ["text/plain", "application/octet-stream", "image/gif", "", None])
def test_the_declared_content_type_is_ignored(fmt, ctype, declared):
    data, got = media_service.prepare(_encoded(fmt), declared)
    assert got == ctype
    with Image.open(io.BytesIO(data)) as out:
        assert out.format == fmt


def test_a_jpeg_magic_number_on_other_bytes_is_not_enough():
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(b"\xff\xd8\xff" + _encoded("GIF"), "image/jpeg")
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(b"\x89PNG\r\n\x1a\n" + _encoded("BMP"), "image/png")


def test_other_formats_get_415_on_both_public_upload_routes(client, platform, helper_submission):
    slug = platform["slug"]
    url, token = _new_report(client, slug)
    for fmt in ("TIFF", "GIF", "BMP"):
        resp = client.post(url, files={"file": ("a.png", io.BytesIO(_encoded(fmt)), "image/png")}, headers=token)
        assert resp.status_code == 415, (fmt, resp.text)

    body = {"category": "flooding", "lat": 24.0401, "lon": 121.1401, "description": "積水"}
    client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": uuid.uuid4().hex})
    case_id = client.post(f"/v1/public/platforms/{slug}/reports", json={**body, "client_key": uuid.uuid4().hex}).json()["case_id"]
    assert client.post(f"/v1/cases/{case_id}/review", json={"decision": "community"}).status_code == 200
    community = f"/v1/public/platforms/{slug}/cases/{case_id}/community-report"
    resp = client.post(community, **helper_submission([("files", ("done.jpg", _encoded("TIFF"), "image/jpeg"))]))
    assert resp.status_code == 415, resp.text
    # the case is still open: nothing was stored for the refused upload
    assert client.get(f"/v1/public/platforms/{slug}/cases/{case_id}").json()["case"]["status"] == "community_open"


# ── pixel budget before decoding ────────────────────────────────────────
def test_declared_dimensions_are_refused_before_any_decoder_runs(monkeypatch):
    monkeypatch.setattr(media_service.Image, "open", lambda *a, **k: pytest.fail("the decoder was started"))
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(_png_header_only(13_000, 13_000))  # 169 MP in 60 bytes
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(_webp_vp8x_header(16_383, 16_383))  # 268 MP in 30 bytes


def test_a_decodable_png_bomb_is_refused_without_decoding_pixels(monkeypatch):
    bomb = _png_bomb(5_000, 5_000)  # 25 MP, valid and fully decodable, ~75 KB
    assert len(bomb) < 200_000 and 5_000 * 5_000 > media_service.MAX_PIXELS["PNG"]
    monkeypatch.setattr(media_service, "_transcode", lambda *a, **k: pytest.fail("pixels were decoded"))
    started = time.perf_counter()
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(bomb)
    assert time.perf_counter() - started < 0.5


def test_pixel_budget_applies_to_what_the_decoder_reports_too(monkeypatch):
    # JPEG has no cheap header look: the check after Image.open (headers only,
    # nothing decoded) is the one that counts
    monkeypatch.setitem(media_service.MAX_PIXELS, "JPEG", 1_000_000)
    monkeypatch.setattr(media_service, "_transcode", lambda *a, **k: pytest.fail("pixels were decoded"))
    with pytest.raises(media_service.UnsupportedMediaError):
        media_service.prepare(_encoded("JPEG", size=(1200, 1000)))


def test_budgets_admit_phone_photos_and_stay_under_pillows_warning_threshold():
    assert 8160 * 6120 <= media_service.MAX_PIXELS["JPEG"] and 8192 * 6144 <= media_service.MAX_PIXELS["JPEG"]
    assert 4032 * 3024 <= media_service.MAX_PIXELS["WEBP"] and 6000 * 4000 <= media_service.MAX_PIXELS["PNG"]
    # Pillow warns (and only warns) between MAX_IMAGE_PIXELS and twice that
    assert max(media_service.MAX_PIXELS.values()) < Image.MAX_IMAGE_PIXELS
    # every budget on its own fits the decode memory budget
    worst = {fmt: px * media_service._COST_PER_PIXEL[fmt] for fmt, px in media_service.MAX_PIXELS.items()}
    assert worst["PNG"] <= media_service._DECODE_BUDGET.total and worst["WEBP"] <= media_service._DECODE_BUDGET.total


def test_png_bomb_gets_415_over_http(client, platform):
    url, token = _new_report(client, platform["slug"])
    resp = client.post(url, files={"file": ("big.png", io.BytesIO(_png_bomb(5_000, 5_000)), "image/png")}, headers=token)
    assert resp.status_code == 415, resp.text


def test_large_phone_jpeg_is_decoded_at_reduced_scale_rotated_and_stripped():
    exif = Image.Exif()
    exif[0x0112] = 6  # stored sideways, as phones do
    exif[0x010F] = "PhoneMaker"
    out = io.BytesIO()
    Image.new("RGB", (5600, 5200), (30, 90, 160)).save(out, "JPEG", quality=80, exif=exif.tobytes())
    with Image.open(io.BytesIO(out.getvalue())) as probe:
        # both edges are at least twice the kept size: the decoder works at half scale
        assert media_service._decode_cost("JPEG", probe) == (5600 // 2) * (5200 // 2) * media_service._COST_PER_PIXEL["JPEG"]
        probe.draft(None, (media_service.MAX_EDGE_PX, media_service.MAX_EDGE_PX))
        assert probe.size == (2800, 2600)
    data, ctype = media_service.prepare(out.getvalue())
    assert ctype == "image/jpeg" and b"PhoneMaker" not in data
    with Image.open(io.BytesIO(data)) as im:
        assert im.height == 2560 and im.width in (2377, 2378)  # upright (rotated), longest edge 2560
        assert not im.getexif()


# ── only pixels are stored ──────────────────────────────────────────────
def _allowed_leftovers(info: dict) -> set:
    # written by the encoders themselves, not carried over from the upload
    return set(info) - {"jfif", "jfif_version", "jfif_unit", "jfif_density", "transparency", "loop", "background",
                        "duration", "timestamp"}


def test_jpeg_comment_icc_exif_and_xmp_do_not_survive():
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    exif[0x8825] = {1: "N", 2: (24.0, 1.0, 24.6), 3: "E", 4: (121.0, 9.0, 25.9)}  # GPS IFD
    out = io.BytesIO()
    Image.new("RGB", (80, 60), (9, 9, 9)).save(
        out, "JPEG", exif=exif.tobytes(), icc_profile=b"ICC-MARKER-" + b"\x00" * 200,
        comment=b"COMMENT-MARKER owner=someone", xmp=b"<x:xmpmeta>XMP-MARKER</x:xmpmeta>", dpi=(300, 300))
    raw = out.getvalue()
    assert b"COMMENT-MARKER" in raw and b"ICC-MARKER" in raw and b"XMP-MARKER" in raw and b"PhoneMaker" in raw
    data, _ = media_service.prepare(raw)
    for marker in (b"COMMENT-MARKER", b"ICC-MARKER", b"XMP-MARKER", b"PhoneMaker"):
        assert marker not in data
    with Image.open(io.BytesIO(data)) as im:
        assert not im.getexif() and not _allowed_leftovers(im.info), im.info.keys()


def test_png_icc_text_exif_and_dpi_do_not_survive_and_transparency_does():
    meta = PngImagePlugin.PngInfo()
    meta.add_text("Comment", "TEXT-MARKER")
    meta.add_itxt("XML:com.adobe.xmp", "<x:xmpmeta>XMP-MARKER</x:xmpmeta>")
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    out = io.BytesIO()
    Image.new("RGB", (80, 60), (9, 9, 9)).save(out, "PNG", pnginfo=meta, icc_profile=b"ICC-MARKER-" + b"\x00" * 200,
                                               exif=exif.tobytes(), dpi=(300, 300))
    raw = out.getvalue()
    assert b"TEXT-MARKER" in raw and b"iCCP" in raw and b"eXIf" in raw and b"pHYs" in raw
    data, _ = media_service.prepare(raw)
    for marker in (b"TEXT-MARKER", b"XMP-MARKER", b"PhoneMaker", b"iCCP", b"eXIf", b"pHYs", b"tEXt", b"iTXt"):
        assert marker not in data
    with Image.open(io.BytesIO(data)) as im:
        assert not _allowed_leftovers(im.info), im.info.keys()

    palette = Image.new("P", (40, 30), 0)
    palette.putpalette([0, 0, 0, 255, 0, 0] + [0] * 762)
    out = io.BytesIO()
    palette.save(out, "PNG", transparency=0)
    data, _ = media_service.prepare(out.getvalue())
    with Image.open(io.BytesIO(data)) as im:
        assert im.mode == "P" and im.info.get("transparency") == 0  # pixel data, kept


def test_webp_exif_icc_and_xmp_do_not_survive():
    exif = Image.Exif()
    exif[0x010F] = "PhoneMaker"
    out = io.BytesIO()
    Image.new("RGB", (80, 60), (9, 9, 9)).save(out, "WEBP", exif=exif.tobytes(), icc_profile=b"ICC-MARKER-" + b"\x00" * 200,
                                               xmp=b"<x:xmpmeta>XMP-MARKER</x:xmpmeta>")
    raw = out.getvalue()
    assert b"PhoneMaker" in raw and b"ICC-MARKER" in raw and b"XMP-MARKER" in raw
    data, _ = media_service.prepare(raw)
    for marker in (b"PhoneMaker", b"ICC-MARKER", b"XMP-MARKER", b"EXIF", b"ICCP", b"XMP "):
        assert marker not in data
    with Image.open(io.BytesIO(data)) as im:
        assert not im.getexif() and not _allowed_leftovers(im.info), im.info.keys()


def test_cmyk_jpeg_and_rgba_png_still_convert():
    data, ctype = media_service.prepare(_encoded("JPEG", mode="CMYK"))
    with Image.open(io.BytesIO(data)) as im:
        assert ctype == "image/jpeg" and im.mode == "RGB"
    data, ctype = media_service.prepare(_encoded("PNG", mode="RGBA"))
    with Image.open(io.BytesIO(data)) as im:
        assert ctype == "image/png" and im.mode == "RGBA"


# ── bounded reads ───────────────────────────────────────────────────────
class _Upload:
    def __init__(self, data: bytes, size: int | None = None) -> None:
        self.file = io.BytesIO(data)
        self.size = size
        self.asked: list[int] = []
        real = self.file.read

        def read(n=-1):
            self.asked.append(n)
            return real(n)

        self.file.read = read  # type: ignore[method-assign]


def test_read_upload_never_reads_past_the_limit(monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_MAX_BYTES", 1000)
    ok = _Upload(b"x" * 1000)
    assert len(media_service.read_upload(ok)) == 1000 and ok.asked == [1001]
    big = _Upload(b"x" * 50_000)
    with pytest.raises(media_service.MediaTooLargeError):
        media_service.read_upload(big)
    assert big.asked == [1001]  # one bounded read, not the whole file
    declared = _Upload(b"x" * 50_000, size=50_000)
    with pytest.raises(media_service.MediaTooLargeError):
        media_service.read_upload(declared)
    assert declared.asked == []  # refused on the stated size alone


def test_oversized_file_gets_413_with_the_form_wording(client, platform, monkeypatch):
    url, token = _new_report(client, platform["slug"])
    monkeypatch.setattr(settings, "MEDIA_MAX_BYTES", 2 * 1024 * 1024)
    resp = client.post(url, files={"file": ("a.jpg", io.BytesIO(b"\xff\xd8\xff" + b"0" * (2 * 1024 * 1024)), "image/jpeg")},
                       headers=token)
    assert resp.status_code == 413 and resp.json()["detail"] == "照片需小於 2 MB"


# ── decode admission ────────────────────────────────────────────────────
def test_memory_budget_admits_up_to_its_total_and_makes_the_rest_wait():
    budget = media_service._MemoryBudget(100)
    assert budget.acquire(60, 0.01) and budget.acquire(40, 0.01)
    assert not budget.acquire(1, 0.05)  # full: refused after the timeout
    woke = []
    waiter = threading.Thread(target=lambda: woke.append(budget.acquire(50, 5)))
    waiter.start()
    time.sleep(0.05)
    budget.release(60)
    waiter.join(timeout=5)
    assert woke == [True]
    budget.release(40)
    budget.release(50)
    # a request larger than the whole budget still runs, alone
    assert budget.acquire(10_000, 0.01) and not budget.acquire(1, 0.01)
    budget.release(10_000)
    assert budget.acquire(100, 0.01)


def test_busy_decoder_answers_503_and_stores_nothing(client, platform, monkeypatch):
    url, token = _new_report(client, platform["slug"])
    monkeypatch.setattr(media_service._DECODE_BUDGET, "acquire", lambda cost, timeout: False)
    resp = client.post(url, files={"file": ("a.png", io.BytesIO(_encoded("PNG")), "image/png")}, headers=token)
    assert resp.status_code == 503 and resp.headers.get("retry-after") == "10"
    monkeypatch.undo()
    assert client.post(url, files={"file": ("a.png", io.BytesIO(_encoded("PNG")), "image/png")},
                       headers=token).status_code == 201


def test_radar_crop_only_opens_png_or_jpeg_and_refuses_oversized_frames(monkeypatch):
    from app.connectors import cwa

    bounds = (115.0, 17.75, 126.5, 29.25)
    seen = []
    real_open = Image.open

    def spy(fp, mode="r", formats=None):
        seen.append(formats)
        return real_open(fp, mode, formats)

    monkeypatch.setattr(Image, "open", spy)
    out, _, fmt = cwa.crop_and_shrink(_encoded("PNG", size=(360, 360), mode="RGBA"), bounds)
    assert seen == [["PNG", "JPEG"]] and fmt in ("png", "webp") and out
    # another format is passed through untouched rather than decoded
    tiff = _encoded("TIFF")
    assert cwa.crop_and_shrink(tiff, bounds)[0] == tiff
    huge = _png_header_only(20_000, 20_000)
    assert cwa.crop_and_shrink(huge, bounds)[0] == huge
