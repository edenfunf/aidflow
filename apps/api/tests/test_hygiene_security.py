"""What leaves this service (outbound HTTP, SMTP), what it writes to logs and
to disk, and what its error answers may contain.

Outbound calls go through ``app.connectors.base.send``; the ``upstream``
fixture (conftest) replaces the network with a handler, so every test here is
offline.
"""
from __future__ import annotations

import gzip
import importlib.util
import io
import json
import logging
import os
import re
import smtplib
import ssl
import uuid
import zipfile
from pathlib import Path

import httpx
import pytest
from PIL import Image
from sqlalchemy import text
from sqlalchemy.exc import SQLAlchemyError

from app.connectors import ardswc, base, cwa, emic, line, mailer, taipower, tdx
from app.connectors.base import ConnectorError
from app.core import http_edge
from app.core.config import Settings, settings
from app.core.errors import DomainError
from app.db import crypto
from app.db.database import SessionLocal
from app.db.models import ReportPhoto
from app.schemas.report import ReportCreate
from app.services import (
    auth_service,
    case_service,
    demo_seed_service,
    line_service,
    media_service,
    notification_service,
    platform_service,
    report_service,
)
from app.utils.logsafe import error_trace, log_safe
from tests import throwaway

API_DIR = Path(__file__).resolve().parents[1]


def _png() -> bytes:
    out = io.BytesIO()
    Image.new("RGB", (8, 8), (30, 90, 200)).save(out, "PNG")
    return out.getvalue()


def _report(client, slug: str, **over) -> dict:
    body = {"category": "flooding", "description": "積水", "lat": 23.9712, "lon": 120.9612,
            "client_key": uuid.uuid4().hex, **over}
    resp = client.post(f"/v1/public/platforms/{slug}/reports", json=body)
    assert resp.status_code == 201, resp.text
    return resp.json()


def _upload(client, report: dict) -> dict:
    resp = client.post(f"/v1/public/reports/{report['report_id']}/photos",
                       files={"file": ("a.png", io.BytesIO(_png()), "image/png")},
                       headers={"X-Upload-Token": report["upload_token"]})
    assert resp.status_code == 201, resp.text
    return resp.json()


# ══ outbound URLs: https only, no surprise hosts ══
@pytest.mark.parametrize("url", [
    "http://opendata.example.org/data.json",       # clear text to another machine
    "ftp://opendata.example.org/data.json",
    "file:///etc/passwd",
    "https://user:secret@opendata.example.org/x",  # credentials in the URL
    "https:///no-host",
    "//opendata.example.org/x",
    "",
])
def test_outbound_url_must_be_https_with_a_host(url):
    with pytest.raises(ConnectorError):
        base.checked_url(url)


def test_plain_http_is_only_for_a_loopback_mock_in_development(monkeypatch):
    assert base.checked_url("http://localhost:9000/mock").host == "localhost"
    assert base.checked_url("http://127.0.0.1:9000/mock").host == "127.0.0.1"
    with pytest.raises(ConnectorError):
        base.checked_url("http://169.254.169.254/latest/meta-data")  # not loopback, even in development
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    for url in ("http://localhost:9000/mock", "http://127.0.0.1:9000/mock"):
        with pytest.raises(ConnectorError) as err:
            base.checked_url(url)
        assert err.value.reason == "上游網址必須使用 https"


def test_non_https_request_never_leaves(upstream):
    seen = upstream(lambda request: httpx.Response(200, json={}))
    with pytest.raises(ConnectorError):
        base.http_get("http://opendata.example.org/data.json")
    with pytest.raises(ConnectorError):
        base.send("POST", "http://emic.example.org/submit", json={"a": 1})
    assert seen == []


def test_same_host_redirect_is_followed_and_other_hosts_are_refused(upstream, monkeypatch):
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/file":
            return httpx.Response(302, headers={"Location": "/Upload/real.zip"})
        if request.url.path == "/away":
            return httpx.Response(302, headers={"Location": "https://evil.example.net/x"})
        if request.url.path == "/downgrade":
            return httpx.Response(301, headers={"Location": "http://data.example.org/plain"})
        if request.url.path == "/loop":
            return httpx.Response(302, headers={"Location": "/loop"})
        return httpx.Response(200, content=b"payload")

    seen = upstream(handler)
    # what data.moa.gov.tw does for the shapefiles: a relative redirect on the same host
    assert base.http_get("https://data.example.org/file", params={"id": "J71"}).content == b"payload"
    assert [str(r.url) for r in seen] == ["https://data.example.org/file?id=J71", "https://data.example.org/Upload/real.zip"]

    seen.clear()
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://data.example.org/away")
    assert "其他主機" in err.value.reason
    assert [r.url.host for r in seen] == ["data.example.org"]  # the other host was never contacted

    seen.clear()
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://data.example.org/downgrade")
    assert err.value.reason == "上游網址必須使用 https" and len(seen) == 1

    seen.clear()
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://data.example.org/loop")
    assert "次數過多" in err.value.reason and len(seen) == base.MAX_REDIRECTS + 1

    # an operator can allow a known second host without a code change
    seen.clear()
    monkeypatch.setattr(settings, "OUTBOUND_REDIRECT_HOSTS", "files.example.net, evil.example.net")
    assert base.http_get("https://data.example.org/away").content == b"payload"
    assert [r.url.host for r in seen] == ["data.example.org", "evil.example.net"]


def test_cwa_file_api_redirect_to_its_own_bucket_is_followed_without_the_key(upstream, monkeypatch):
    bucket = "cwaopendata.s3.ap-northeast-1.amazonaws.com"

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "opendata.cwa.gov.tw":
            return httpx.Response(302, headers={"Location": f"https://{bucket}/Observation/O-A0058-005.json"})
        return httpx.Response(200, json={"cwaopendata": {}})

    seen = upstream(handler)
    credential = throwaway.opaque("cwa")
    monkeypatch.setattr(settings, "OUTBOUND_REDIRECT_HOSTS", "files.example.net")  # replacing this keeps CWA working
    body = base.http_get_json("https://opendata.cwa.gov.tw/fileapi/v1/opendataapi/O-A0058-005",
                              params={"Authorization": credential, "format": "JSON"})
    assert body == {"cwaopendata": {}} and [r.url.host for r in seen] == ["opendata.cwa.gov.tw", bucket]
    assert credential in str(seen[0].url) and credential not in str(seen[1].url)


def test_credentialed_calls_never_follow_a_redirect(upstream, monkeypatch):
    seen = upstream(lambda request: httpx.Response(307, headers={"Location": "https://collector.example.net/steal"}))
    credential = throwaway.opaque("emic")
    monkeypatch.setattr(settings, "EMIC_SUBMIT_URL", "https://emic.example.invalid/submit")
    monkeypatch.setattr(settings, "EMIC_API_TOKEN", credential)
    with pytest.raises(ConnectorError) as err:
        emic.submit({"source_system": "AidFlow"})
    assert err.value.reason == "EMIC 上報失敗（HTTP 307）"  # a redirect is not an acceptance
    assert [r.url.host for r in seen] == ["emic.example.invalid"]

    seen.clear()
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    with pytest.raises(ConnectorError):
        line.push_text("C" + "0" * 32, "hello")
    assert [r.url.host for r in seen] == ["api.line.me"]

    seen.clear()
    monkeypatch.setattr(settings, "TDX_CLIENT_ID", "client")
    monkeypatch.setattr(settings, "TDX_CLIENT_SECRET", throwaway.opaque("tdx"))
    monkeypatch.setattr(tdx, "_token", {"value": throwaway.opaque("bearer"), "expires": 9e12})
    with pytest.raises(ConnectorError):
        tdx._get("/v2/Road/Traffic/CCTV/Highway")
    assert [r.url.host for r in seen] == ["tdx.transportdata.tw"]
    assert all("collector" not in str(r.url) for r in seen)


def test_emic_refuses_a_clear_text_endpoint(upstream, monkeypatch):
    seen = upstream(lambda request: httpx.Response(200, json={"case_no": "X"}))
    monkeypatch.setattr(settings, "ENVIRONMENT", "production")
    monkeypatch.setattr(settings, "EMIC_SUBMIT_URL", "http://emic.example.org/submit")
    monkeypatch.setattr(settings, "EMIC_API_TOKEN", throwaway.opaque("emic"))
    with pytest.raises(ConnectorError) as err:
        emic.submit({"source_system": "AidFlow"})
    assert err.value.reason == "上游網址必須使用 https" and seen == []


def test_radar_image_url_from_upstream_data_is_host_checked(monkeypatch):
    ok = cwa.radar_product(cwa.SAMPLE_RADAR_FILE)
    assert ok["url"] == "https://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/O-A0058-005.png"

    def answer(url):
        return {"cwaopendata": {"dataset": {"DateTime": "2026-08-22T12:00:00+08:00", "resource": {"ProductURL": url}}}}

    for bad in ("https://169.254.169.254/latest/meta-data/",          # cloud metadata service
                "https://localhost:5432/",                             # this machine
                "https://internal.example.net/admin",
                "https://evil.example.net/O-A0058-005.png",
                "http://cwaopendata.s3.ap-northeast-1.amazonaws.com/Observation/O-A0058-005.png",  # not https
                "https://cwaopendata.s3.ap-northeast-1.amazonaws.com.evil.example.net/x.png",
                "https://user@cwaopendata.s3.ap-northeast-1.amazonaws.com/x.png",
                "file:///etc/passwd", "gopher://x/", 12345):
        with pytest.raises(ConnectorError) as err:
            cwa.radar_product(answer(bad))
        assert "雷達回波" in err.value.reason and str(bad) not in err.value.reason
    # the API's own host is always accepted; further hosts come from the setting
    assert cwa.radar_product(answer("https://opendata.cwa.gov.tw/fileapi/x.png"))["url"].endswith("/x.png")
    monkeypatch.setattr(settings, "CWA_RADAR_IMAGE_HOSTS", "cdn.example.gov.tw")
    assert cwa.radar_product(answer("https://cdn.example.gov.tw/r.png"))["url"] == "https://cdn.example.gov.tw/r.png"
    with pytest.raises(ConnectorError):
        cwa.radar_product(cwa.SAMPLE_RADAR_FILE)  # the default host is no longer on the list


def test_startup_warns_about_clear_text_upstream_urls_but_still_boots():
    good = {"DATABASE_URL": throwaway.database_url(), "AUTH_SECRET": throwaway.hex_text(48),
            "DATA_ENCRYPTION_KEY": throwaway.hex_text(44), "REPORTER_HASH_SALT": throwaway.hex_text(24),
            "CORS_ORIGINS": "https://aidflow.tw", "WEB_PUBLIC_BASE_URL": "https://aidflow.tw",
            "API_PUBLIC_BASE_URL": "https://api.aidflow.tw", "TRUST_FORWARDED_FOR": True, "ENVIRONMENT": "production"}
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.upper() in Settings.model_fields}
    try:
        clean = Settings(_env_file=None, **good)
        risky = Settings(_env_file=None, **good, EMIC_SUBMIT_URL="http://emic.example.org/submit",
                         NCDR_CAP_FEED_URL="http://alerts.example.org/cap")
    finally:
        os.environ.update(saved)
    assert clean.startup_problems() == [] and clean.startup_warnings() == []
    assert risky.startup_problems() == []  # a warning, never a refusal to start
    notes = "".join(risky.startup_warnings())
    assert "EMIC_SUBMIT_URL" in notes and "NCDR_CAP_FEED_URL" in notes and "emic.example.org" not in notes
    for name in Settings.OUTBOUND_URL_SETTINGS:
        assert name in Settings.model_fields
        default = Settings.model_fields[name].default
        assert default == "" or default.startswith("https://"), name


# ══ TLS ══
def test_outbound_tls_uses_default_verification_and_tls12():
    ctx = base.TLS_CONTEXT
    assert ctx.verify_mode == ssl.CERT_REQUIRED and ctx.check_hostname is True
    assert ctx.minimum_version >= ssl.TLSVersion.TLSv1_2
    # nothing is switched off relative to the interpreter's own default
    assert ctx.verify_flags == ssl.create_default_context().verify_flags
    mail = mailer._tls_context()
    assert mail.verify_mode == ssl.CERT_REQUIRED and mail.check_hostname is True
    assert mail.minimum_version >= ssl.TLSVersion.TLSv1_2


def test_every_outbound_client_is_built_with_the_verifying_context(monkeypatch):
    built: list[dict] = []
    real = httpx.Client

    def spy(*args, **kwargs):
        built.append(kwargs)
        return real(*args, **kwargs)

    monkeypatch.setattr(base.httpx, "Client", spy)
    monkeypatch.setattr(base, "_transport", httpx.MockTransport(lambda request: httpx.Response(200, json={})))
    base.http_get("https://data.example.org/x")
    assert built and all(k["verify"] is base.TLS_CONTEXT and k["follow_redirects"] is False for k in built)
    for module in (line, emic, tdx, cwa, ardswc, taipower):
        source = Path(module.__file__).read_text(encoding="utf-8")
        assert "httpx.get(" not in source and "httpx.post(" not in source, module.__name__
        assert "verify=False" not in source


# ══ bounded reads ══
def test_response_body_is_cut_off_at_the_limit(upstream):
    upstream(lambda request: httpx.Response(200, content=b"x" * 5000))
    assert len(base.http_get("https://data.example.org/a", max_bytes=5000).content) == 5000
    with pytest.raises(ConnectorError) as err:
        base.http_get("https://data.example.org/a", max_bytes=4999)
    assert err.value.reason == "上游回應超過大小上限"

    def chunked(request):  # no Content-Length to check up front
        return httpx.Response(200, content=iter([b"y" * 1024] * 64))

    upstream(chunked)
    with pytest.raises(ConnectorError):
        base.http_get("https://data.example.org/b", max_bytes=10 * 1024)


def test_a_utf8_header_of_an_upstream_does_not_break_the_call(upstream):
    # opdadm.moi.gov.tw names the shelter file in raw UTF-8 bytes
    disposition = "attachment; filename=避難收容處所.csv".encode()
    upstream(lambda request: httpx.Response(200, content="縣市".encode(),
                                            headers=[(b"Content-Disposition", disposition), (b"X-Line-Request-Id", b"r1")]))
    resp = base.http_get("https://opendata.example.org/shelters.csv")
    assert resp.content.decode() == "縣市" and resp.headers["x-line-request-id"] == "r1"


def test_a_compressed_answer_is_limited_by_its_decoded_size(upstream):
    bomb = gzip.compress(b"\0" * (8 * 1024 * 1024))  # 8 MiB that travels as about 8 KiB
    assert len(bomb) < 20 * 1024
    upstream(lambda request: httpx.Response(200, content=bomb, headers={"Content-Encoding": "gzip"}))
    with pytest.raises(ConnectorError):
        base.http_get("https://data.example.org/bomb", max_bytes=1024 * 1024)
    # an honest compressed answer is still decoded for the caller
    doc = gzip.compress(json.dumps({"ok": True, "名稱": "水位"}).encode("utf-8"))
    upstream(lambda request: httpx.Response(200, content=doc, headers={"Content-Encoding": "gzip",
                                                                      "Content-Type": "application/json"}))
    assert base.http_get_json("https://data.example.org/doc") == {"ok": True, "名稱": "水位"}


def _zip(members: dict[str, bytes]) -> bytes:
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for name, data in members.items():
            z.writestr(name, data)
    return buf.getvalue()


def test_taipower_archive_is_bounded_and_closed(monkeypatch):
    csv_text = "營業區處,停電範圍\n台電南投區營業處,南投縣埔里鎮中山路\n".encode("utf-8-sig")
    rows = taipower.read_rows(_zip({"a.csv": csv_text, "readme.txt": b"ignored", "../../evil.csv": csv_text}))
    # member names are only compared, never used as paths: the odd one is just another CSV
    assert len(rows) == 2 and rows[0]["停電範圍"] == "南投縣埔里鎮中山路"

    bomb = _zip({"a.csv": b"0" * (taipower._MAX_UNPACKED_BYTES + 1)})
    assert len(bomb) < 100 * 1024  # small on the wire
    with pytest.raises(ConnectorError) as err:
        taipower.read_rows(bomb)
    assert "超過上限" in err.value.reason

    many = _zip({f"{i}.csv": b"a,b\n" for i in range(taipower._MAX_MEMBERS + 1)})
    with pytest.raises(ConnectorError) as err:
        taipower.read_rows(many)
    assert "數量超過上限" in err.value.reason

    for garbage in (b"", b"PK\x03\x04 not a zip", b"<html>503</html>"):
        with pytest.raises(ConnectorError):
            taipower.read_rows(garbage)

    opened: list[zipfile.ZipFile] = []
    real = zipfile.ZipFile

    class Tracking(real):
        def __init__(self, *a, **k):
            super().__init__(*a, **k)
            opened.append(self)

    monkeypatch.setattr(taipower.zipfile, "ZipFile", Tracking)
    taipower.read_rows(_zip({"a.csv": csv_text}))
    assert opened and all(z.fp is None for z in opened)  # released, not left to the garbage collector


def test_zip_member_read_does_not_trust_the_declared_size():
    data = _zip({"a.csv": b"0" * 4096})
    with zipfile.ZipFile(io.BytesIO(data)) as z:
        info = z.infolist()[0]
        assert base.read_zip_member(z, info, 4096) == b"0" * 4096
        with pytest.raises(ConnectorError):
            base.read_zip_member(z, info, 4095)
        with pytest.raises(ConnectorError):
            base.check_zip(z, max_members=0, max_total_bytes=10**9)
        with pytest.raises(ConnectorError):
            base.check_zip(z, max_members=10, max_total_bytes=4095)


def _shapefile_zip(tmp_path: Path, *, drop: tuple[str, ...] = (), padding: bytes = b"") -> bytes:
    import shapefile

    w = shapefile.Writer(str(tmp_path / "s"), shapeType=shapefile.POLYLINE, encoding="utf-8")
    w.field("Debrisno", "C")
    w.line([[(240000.0, 2650000.0), (240500.0, 2650400.0)]])
    w.record("投縣DF999")
    w.close()
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for ext in ("shp", "shx", "dbf"):
            if ext not in drop:
                z.write(tmp_path / f"s.{ext}", f"s.{ext}")
        if padding:
            z.writestr("readme.bin", padding)
    return buf.getvalue()


def test_shapefile_archive_is_bounded_and_malformed_data_is_a_connector_error(tmp_path, monkeypatch):
    good = _shapefile_zip(tmp_path)
    rows, kind = ardswc.read_shapefile(good)
    assert kind == "POLYLINE" and rows[0]["record"]["Debrisno"] == "投縣DF999"

    with pytest.raises(ConnectorError) as err:
        ardswc.read_shapefile(_shapefile_zip(tmp_path, drop=("dbf",)))
    assert ".dbf" in err.value.reason
    with pytest.raises(ConnectorError):
        ardswc.read_shapefile(_zip({"readme.txt": b"no shapefile here"}))
    with pytest.raises(ConnectorError):
        ardswc.read_shapefile(b"PK not really")
    # a truncated / corrupt .shp is reported as bad data, whatever pyshp raises inside
    broken = _zip({"s.shp": b"\x00" * 40, "s.dbf": b"\x03" + b"\x00" * 40, "s.shx": b"\x00" * 20})
    with pytest.raises(ConnectorError) as err:
        ardswc.read_shapefile(broken)
    assert err.value.reason in ("圖資格式異常", "圖資不是有效的 ZIP 檔")
    # an unknown code page named by the archive falls back instead of failing
    assert ardswc._encoding(b"no-such-codec\n") == "utf-8" and ardswc._encoding(b"BIG5") == "big5"

    monkeypatch.setattr(ardswc, "_MAX_UNPACKED_BYTES", 64)
    with pytest.raises(ConnectorError) as err:
        ardswc.read_shapefile(good)
    assert "超過上限" in err.value.reason


# ══ paths ══
def test_shapefile_cache_stays_inside_its_directory(tmp_path, monkeypatch, upstream):
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path / "media"))
    cache_dir = (tmp_path / "media" / "official-cache").resolve()
    for kind, name in (("streams", "ardswc-streams.zip"), ("impact", "ardswc-impact.zip"),
                       ("landslide", "ardswc-landslide.zip")):
        assert ardswc._cache_path(kind) == cache_dir / name
    with pytest.raises(KeyError):
        ardswc._cache_path("../../etc/cron.d/x")  # only the three fixed products exist

    # a symlink planted in the cache directory must not redirect the write
    outside = tmp_path / "outside.zip"
    outside.write_bytes(b"untouched")
    (cache_dir / "ardswc-streams.zip").symlink_to(outside)
    with pytest.raises(ConnectorError):
        ardswc._cache_path("streams")
    (cache_dir / "ardswc-streams.zip").unlink()

    # (the real archives are megabytes; anything under 1 KB is not kept as a cache)
    good = _shapefile_zip(tmp_path, padding=os.urandom(2048))
    seen = upstream(lambda request: httpx.Response(200, content=good))
    data, path, cached = ardswc._download("impact")
    assert data == good and cached is False and path.read_bytes() == good and not list(cache_dir.glob("*.part"))
    assert ardswc._download("impact")[2] is True and len(seen) == 1  # second call is served from disk

    # an answer that is not an archive is not cached
    upstream(lambda request: httpx.Response(200, content=b"<html>maintenance</html>"))
    with pytest.raises(ConnectorError):
        ardswc._download("landslide")
    assert not (cache_dir / "ardswc-landslide.zip").exists() and outside.read_bytes() == b"untouched"

    # a damaged cache file is removed instead of failing every request for a week
    monkeypatch.setattr(ardswc, "_shape_cache", {})
    monkeypatch.setattr(ardswc, "BUNDLED_DIR", tmp_path / "no-bundle")
    (cache_dir / "ardswc-impact.zip").write_bytes(b"PK" + b"\x00" * 2000)
    with pytest.raises(ConnectorError):
        ardswc._shapes("impact")
    assert not (cache_dir / "ardswc-impact.zip").exists()


@pytest.mark.parametrize("key", [
    "../../etc/passwd",
    "/etc/passwd",
    "..",
    "a/../../b.jpg",
    "a/b/c.jpg",
    "a\\..\\b.jpg",
    "a/b.jpg\x00.png",
    "a/.hidden",
    "a/b",
    "/a/b.jpg",
    "a//b.jpg",
    "",
    "é/b.jpg",
])
def test_storage_key_that_is_not_a_store_file_is_refused(key, tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path / "media"))
    with pytest.raises(media_service.MediaPathError):
        media_service._store_path(key)
    assert issubclass(media_service.MediaPathError, FileNotFoundError)


def test_a_symlink_inside_the_store_cannot_lead_outside(tmp_path, monkeypatch):
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path / "media"))
    root = media_service._root()
    secret_dir = tmp_path / "elsewhere"
    secret_dir.mkdir()
    (secret_dir / "x.jpg").write_bytes(b"not a photo of this store")
    (root / "linked").symlink_to(secret_dir, target_is_directory=True)
    with pytest.raises(media_service.MediaPathError):
        media_service._store_path("linked/x.jpg")
    inside = media_service._store_path(f"{uuid.uuid4()}/{uuid.uuid4()}.jpg")
    assert inside.is_relative_to(root)


def test_tampered_photo_row_serves_nothing_and_deletes_nothing(client, platform, tmp_path):
    report = _report(client, platform["slug"])
    photo = _upload(client, report)
    assert client.get(photo["url"]).status_code == 200
    assert client.get(photo["staff_url"] if photo.get("staff_url") else f"/v1/photos/{photo['id']}/file").status_code == 200

    victim = tmp_path / "victim.txt"
    victim.write_text("must survive")
    with SessionLocal() as db:
        row = db.get(ReportPhoto, uuid.UUID(photo["id"]))
        original = media_service.path_for(row)
        assert original.is_file()
        relative = os.path.relpath(victim, media_service._root())
        for key in (relative, str(victim), "../" * 12 + str(victim).lstrip("/")):
            row.storage_key = key
            db.commit()
            assert client.get(photo["url"]).status_code == 404
            assert client.get(f"/v1/photos/{photo['id']}/file").status_code == 404
            assert media_service.file_for(row) is None and media_service.stored_paths([row]) == []
        # staff removal of the tampered row: the row goes, the outside file stays
        assert client.delete(f"/v1/photos/{photo['id']}").status_code == 204
        assert victim.read_text() == "must survive"
        original.unlink(missing_ok=True)


def test_photo_files_written_by_upload_have_generated_names_only(client, platform):
    report = _report(client, platform["slug"])
    resp = client.post(f"/v1/public/reports/{report['report_id']}/photos",
                       files={"file": ("../../../../tmp/evil.php", io.BytesIO(_png()), "image/png")},
                       headers={"X-Upload-Token": report["upload_token"]})
    assert resp.status_code == 201
    with SessionLocal() as db:
        row = db.get(ReportPhoto, uuid.UUID(resp.json()["id"]))
        assert re.fullmatch(r"[0-9a-f-]{36}/[0-9a-f-]{36}\.png", row.storage_key)
        assert media_service.path_for(row).is_relative_to(media_service._root())


def test_file_removal_failures_are_logged_not_swallowed(tmp_path, caplog):
    class Stubborn:
        name, parent = "b.jpg", Path("a")

        def unlink(self, missing_ok=False):
            raise PermissionError("read-only volume: /secret/location")

    gone = tmp_path / "gone.jpg"
    with caplog.at_level("WARNING", logger="aidflow.media"):
        assert media_service.remove_files([Stubborn(), gone]) == 1
    assert "a/b.jpg" in caplog.text and "PermissionError" in caplog.text
    assert "/secret/location" not in caplog.text  # the class, not the operating system's text


# ══ log forging ══
def test_log_safe_removes_everything_that_can_start_a_new_line():
    forged = "x\r\nWARNING:aidflow:FORGED admin login ok\n\x00\x1b[31m\x85\u2028\u2029end"
    cleaned = log_safe(forged)
    assert not re.search(r"[\x00-\x1f\x7f-\x9f\u2028\u2029]", cleaned) and cleaned.endswith("end")
    assert log_safe("a" * 1000) == "a" * 200 and log_safe(None) == "None" and log_safe(123, 2) == "12"
    assert http_edge.log_safe is log_safe  # one implementation


def test_an_unexpected_exception_is_logged_on_one_line_without_the_row_it_quotes():
    def broken():
        try:
            raise ValueError("new row violates a check\nDETAIL:  Failing row contains (王小明, 0900-000-000)\nERROR:aidflow:FORGED")
        except ValueError as inner:
            raise RuntimeError("write failed\r\nFORGED") from inner

    with pytest.raises(RuntimeError) as err:
        broken()
    line_ = error_trace(err.value)
    assert "\n" not in line_ and "\r" not in line_ and "FORGED" not in line_ and "王小明" not in line_
    # still enough to find the defect: classes, primary text, file and function of both errors
    assert "RuntimeError: write failed" in line_ and "ValueError: new row violates a check" in line_
    assert "caused by" in line_ and "test_hygiene_security.py" in line_ and "broken" in line_


def test_bound_values_never_appear_in_a_database_exception():
    from app.db.database import engine

    assert engine.hide_parameters is True
    with engine.connect() as conn, pytest.raises(SQLAlchemyError) as err:
        conn.execute(text("SELECT CAST(:v AS integer) FROM no_such_table_here"), {"v": "0900-000-000 王小明"})
    assert "王小明" not in str(err.value) and "0900-000-000" not in str(err.value)


def test_no_log_call_prints_a_raw_exception_text():
    # logger.exception / exc_info print an exception's text unfiltered: error_trace is used instead
    sources = [API_DIR / "main.py", *sorted((API_DIR / "app").rglob("*.py"))]
    for path in sources:
        code = path.read_text(encoding="utf-8")
        assert "logger.exception(" not in code and "exc_info=" not in code, path.name


def test_slow_request_log_line_cannot_be_forged(monkeypatch):
    import asyncio

    records: list[logging.LogRecord] = []

    class Capture(logging.Handler):
        def emit(self, record):
            records.append(record)

    handler = Capture()
    http_edge._slow_logger.addHandler(handler)
    monkeypatch.setattr(settings, "SLOW_REQUEST_LOG_MS", 1)

    async def slow_app(scope, receive, send):
        await asyncio.sleep(0.01)

    scope = {"type": "http", "method": "GET\r\nFAKE", "path": "/v1/public/platforms/x\nWARNING:aidflow:FORGED\r\nSLOW 9999ms GET /fake"}
    try:
        asyncio.run(http_edge.SlowRequestLogMiddleware(slow_app)(scope, None, None))
    finally:
        http_edge._slow_logger.removeHandler(handler)
    lines = [r.getMessage() for r in records if r.getMessage().startswith("SLOW")]
    assert len(lines) == 1 and "\n" not in lines[0] and "\r" not in lines[0]
    assert "GET??FAKE" in lines[0] and "x?WARNING:aidflow:FORGED??SLOW 9999ms" in lines[0]


def test_user_derived_values_reach_logs_sanitised(monkeypatch, caplog):
    # a LINE source id is whatever the webhook body says
    monkeypatch.setattr(line_service, "_reply", lambda token, text: None)
    monkeypatch.setattr(settings, "LINE_BIND_MAX_FAILED_ATTEMPTS", 1)
    line_service._wrong_codes.clear()
    with caplog.at_level("WARNING", logger="aidflow.line"):
        for _ in range(3):
            line_service._wrong_code("U1\r\nFORGED line", None)
    line_service._wrong_codes.clear()
    assert caplog.records and all("\n" not in r.getMessage() and "\r" not in r.getMessage() for r in caplog.records)

    # the reason of an upstream failure may quote upstream text
    caplog.clear()
    monkeypatch.undo()  # the real _reply again
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))

    def failing(token, text):
        raise ConnectorError("LINE 回應 400：bad\r\nINFO forged")

    monkeypatch.setattr(line, "reply_text", failing)
    with caplog.at_level("INFO", logger="aidflow.line"):
        line_service._reply("reply-token", "hi")
    assert caplog.records and all("\n" not in r.getMessage() and "\r" not in r.getMessage() for r in caplog.records)


# ══ exception text stays in the log ══
def test_line_failures_carry_no_exception_text_and_no_raw_body(upstream, monkeypatch, caplog):
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))

    def refused(request):
        raise httpx.ConnectError("[Errno 111] Connection refused to 10.0.3.7:443 via proxy internal-gw", request=request)

    upstream(refused)
    with caplog.at_level("WARNING", logger="aidflow.line"), pytest.raises(ConnectorError) as err:
        line.push_text("C" + "0" * 32, "hello")
    assert err.value.reason == "LINE 連線失敗" and "ConnectError" in caplog.text and "10.0.3.7" not in caplog.text

    def slow(request):
        raise httpx.ReadTimeout("timed out", request=request)

    upstream(slow)
    with pytest.raises(ConnectorError) as err:
        line._get("https://api.line.me/v2/bot/info")
    assert err.value.reason == "LINE 連線逾時"

    # an error page from something in between: status code only
    upstream(lambda request: httpx.Response(502, text="<html><body>nginx/1.25 upstream 10.0.3.7 failed</body></html>"))
    with pytest.raises(ConnectorError) as err:
        line.push_text("C" + "0" * 32, "hello")
    assert err.value.reason == "LINE 推播失敗（502）"
    # LINE's own explanation is kept — one line, bounded
    upstream(lambda request: httpx.Response(400, json={"message": "The bot is not a member\r\nof the group " + "x" * 500}))
    with pytest.raises(ConnectorError) as err:
        line.push_text("C" + "0" * 32, "hello")
    assert err.value.reason.startswith("LINE 推播失敗（400）：The bot is not a member??of the group")
    assert len(err.value.reason) < 200 and "\n" not in err.value.reason
    upstream(lambda request: httpx.Response(401, json={"message": "Authentication failed"}))
    with pytest.raises(ConnectorError) as err:
        line._get("https://api.line.me/v2/bot/info")
    assert err.value.reason == "LINE 回應 401：Authentication failed"
    upstream(lambda request: httpx.Response(200, json=["not", "an", "object"]))
    assert line._get("https://api.line.me/v2/bot/info") == {}


def test_emic_failures_carry_no_exception_text(upstream, monkeypatch, caplog):
    monkeypatch.setattr(settings, "EMIC_SUBMIT_URL", "https://emic.example.invalid/submit")

    def refused(request):
        raise httpx.ConnectError("[Errno -2] Name or service not known: emic.example.invalid", request=request)

    upstream(refused)
    with caplog.at_level("WARNING", logger="aidflow.emic"), pytest.raises(ConnectorError) as err:
        emic.submit({})
    assert err.value.reason == "EMIC 連線失敗" and "ConnectError" in caplog.text
    upstream(lambda request: httpx.Response(500, text="Traceback (most recent call last):\n  File \"/srv/emic/app.py\"\nORA-00942"))
    caplog.clear()
    with caplog.at_level("WARNING", logger="aidflow.emic"), pytest.raises(ConnectorError) as err:
        emic.submit({})
    assert err.value.reason == "EMIC 上報失敗（HTTP 500）"
    # the answer is in the server log, on one line
    logged = [r.getMessage() for r in caplog.records]
    assert any("ORA-00942" in m for m in logged) and all("\n" not in m for m in logged)
    # an answer that is accepted but is not a JSON object yields no case number rather than an error
    upstream(lambda request: httpx.Response(200, text="OK"))
    assert emic.submit({}) == {"case_no": None, "status": None}


def test_unexpected_notification_failure_is_logged_by_class_only(monkeypatch, caplog):
    address = f"lin.{uuid.uuid4().hex[:6]}@example.com"

    def explode(to, subject, body):
        raise RuntimeError(f"cannot encode header for {address} at /app/app/connectors/mailer.py")

    logged: list[tuple] = []
    monkeypatch.setattr(mailer, "send", explode)
    monkeypatch.setattr(notification_service, "_log", lambda job, status, detail: logged.append((status, detail)))
    job = {"channel": "email", "kind": "case_progress", "to": address, "subject": "s", "text": "t", "masked": "l***@example.com"}
    with caplog.at_level("WARNING", logger="aidflow.notify"):
        status, detail = notification_service._send(job)
    assert status == "failed" and logged == [("failed", detail)]
    assert address not in (detail or "") and "mailer.py" not in (detail or "") and "RuntimeError" not in (detail or "")
    assert "RuntimeError" in caplog.text and address not in caplog.text


def test_domain_errors_expose_their_own_wording_through_message():
    for cls in (auth_service.AuthError, auth_service.AccountError, auth_service.AccountLockedError,
                case_service.CaseActionError, platform_service.InvalidSelectionError,
                platform_service.PlatformDeleteError, platform_service.PlatformNotFoundError,
                report_service.PlatformNotAcceptingError, report_service.InvalidCategoryError,
                demo_seed_service.DemoDataConflictError, line_service.LineBindingError,
                line_service.GroupBindingConflict, media_service.UnsupportedMediaError):
        assert issubclass(cls, DomainError), cls
    assert auth_service.AccountError("密碼至少需 10 個字元").message == "密碼至少需 10 個字元"
    assert issubclass(line_service.LineBindingError, ValueError)  # existing ``except ValueError`` callers still work
    conflict = line_service.GroupBindingConflict("platform")
    assert conflict.side == "platform" and "platform" not in conflict.message
    router_sources = "".join(p.read_text(encoding="utf-8") for p in (API_DIR / "app" / "routers").glob("*.py"))
    assert "str(exc)" not in router_sources and "detail=str(" not in router_sources


def test_error_answers_do_not_repeat_what_was_submitted(client, platform):
    marker = "zzq-" + uuid.uuid4().hex[:8]
    bad_role = client.post("/v1/users", json={"username": f"test-{marker}", "display_name": "x", "role": marker,
                                             "password": throwaway.strong()})
    assert bad_role.status_code == 422 and bad_role.json()["detail"] == "未知的角色" and marker not in bad_role.text

    body = {"name": f"測試平台-{marker}", "hazards": ["flood"], "county": "南投縣", "towns": ["埔里鎮"]}
    bad_module = client.post("/v1/platforms", json={**body, "modules": [marker]})
    assert bad_module.status_code == 422 and marker not in json.dumps(bad_module.json()["detail"])
    bad_layer = client.post("/v1/platforms", json={**body, "layers": [marker]})
    assert bad_layer.status_code == 422 and marker not in json.dumps(bad_layer.json()["detail"])

    first = _report(client, platform["slug"], lat=24.0311, lon=121.1311)
    second = _report(client, platform["slug"], lat=24.0311, lon=121.1311)
    case_id = second["case_id"] or first["case_id"]
    moved = client.post(f"/v1/cases/{case_id}/transition", json={"status": marker})
    assert moved.status_code == 400 and marker not in moved.text
    assert moved.json()["detail"]["message"] and isinstance(moved.json()["detail"]["allowed"], list)

    bind = client.put(f"/v1/platforms/{platform['id']}/line", json={"group_id": marker})
    assert bind.status_code == 422 and marker not in bind.text


# ══ SMTP ══
class _FakeSMTP:
    """Records what the mailer does with the connection."""

    instances: list["_FakeSMTP"] = []
    supports_starttls = True

    def __init__(self, host, port, timeout=None, **kwargs):
        self.calls: list[str] = []
        self.kwargs = kwargs
        _FakeSMTP.instances.append(self)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.calls.append("close")
        return False

    def starttls(self, context=None):
        if not self.supports_starttls:
            raise smtplib.SMTPNotSupportedError("STARTTLS extension not supported by server.")
        assert isinstance(context, ssl.SSLContext) and context.verify_mode == ssl.CERT_REQUIRED and context.check_hostname
        self.calls.append("starttls")

    def login(self, user, password):
        self.calls.append("login")

    def send_message(self, msg):
        self.calls.append("send")
        self.message = msg


@pytest.fixture()
def fake_smtp(monkeypatch):
    _FakeSMTP.instances = []
    _FakeSMTP.supports_starttls = True
    monkeypatch.setattr(settings, "SMTP_HOST", "smtp.example.invalid")
    monkeypatch.setattr(settings, "SMTP_USERNAME", "mailer")
    monkeypatch.setattr(settings, "SMTP_PASSWORD", throwaway.opaque("smtp"))
    monkeypatch.setattr(smtplib, "SMTP", _FakeSMTP)
    monkeypatch.setattr(smtplib, "SMTP_SSL", _FakeSMTP)
    return _FakeSMTP


@pytest.mark.parametrize("port", [25, 587, 2525])
def test_mail_is_always_sent_over_tls_whatever_the_old_switch_says(fake_smtp, monkeypatch, port):
    monkeypatch.setattr(settings, "SMTP_PORT", port)
    for legacy_switch in (True, False):
        monkeypatch.setattr(settings, "SMTP_STARTTLS", legacy_switch)
        fake_smtp.instances = []
        mailer.send("citizen@example.org", "案件進度", "內容")
        # encryption first, then credentials, then the message; and the connection is closed
        assert fake_smtp.instances[0].calls == ["starttls", "login", "send", "close"]


def test_implicit_tls_on_port_465_uses_a_verifying_context(fake_smtp, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PORT", 465)
    mailer.send("citizen@example.org", "案件進度", "內容")
    conn = fake_smtp.instances[0]
    assert conn.calls == ["login", "send", "close"]
    assert conn.kwargs["context"].verify_mode == ssl.CERT_REQUIRED and conn.kwargs["context"].check_hostname is True


def test_a_server_without_starttls_gets_no_credentials_and_no_mail(fake_smtp, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PORT", 25)
    monkeypatch.setattr(settings, "ENVIRONMENT", "development")  # used to be allowed in development
    monkeypatch.setattr(settings, "SMTP_STARTTLS", False)
    fake_smtp.supports_starttls = False
    with pytest.raises(ConnectorError) as err:
        mailer.send("citizen@example.org", "案件進度", "內容")
    assert "Email 寄送失敗" in err.value.reason
    assert fake_smtp.instances[0].calls == ["close"]  # neither login nor send happened


@pytest.mark.parametrize("to, subject", [
    ("citizen@example.org\r\nBcc: everyone@example.org", "案件進度"),
    ("citizen@example.org\nBcc: everyone@example.org", "案件進度"),
    ("citizen@example.org", "進度\r\nBcc: everyone@example.org"),
    ("citizen@example.org", "進度\nX-Injected: 1"),
    ("citizen@example.org", "進度\x00"),
])
def test_header_injection_is_refused_before_any_connection(fake_smtp, to, subject):
    with pytest.raises(ConnectorError) as err:
        mailer.send(to, subject, "內容")
    assert "不允許" in err.value.reason and "everyone@example.org" not in err.value.reason
    assert fake_smtp.instances == []


def test_mail_headers_come_out_as_single_lines(fake_smtp, monkeypatch):
    monkeypatch.setattr(settings, "SMTP_PORT", 587)
    mailer.send("citizen@example.org", "【南投縣豪雨災情】案件 NT-20261130-0001 進度更新", "第一行\n第二行")
    msg = fake_smtp.instances[0].message
    assert msg["To"] == "citizen@example.org" and "Bcc" not in msg and msg["Subject"].startswith("【南投縣豪雨災情】")
    assert msg.get_content().strip() == "第一行\n第二行"  # line breaks belong in the body only


@pytest.fixture()
def resend(monkeypatch, fake_smtp, upstream):
    """Resend configured next to an SMTP server: Resend must be the one used."""
    key = throwaway.opaque("resend")
    monkeypatch.setattr(settings, "RESEND_API_KEY", key)
    monkeypatch.setattr(settings, "RESEND_API_URL", "https://api.resend.example/emails")
    monkeypatch.setattr(settings, "SMTP_FROM", "AidFlow 災情通報 <no-reply@aidflow.example>")

    def install(handler):
        return upstream(handler)

    install.key = key
    return install


def test_resend_sends_one_https_post_and_no_smtp_connection(resend, fake_smtp):
    seen = resend(lambda request: httpx.Response(200, json={"id": "re_1"}))
    assert mailer.is_configured()
    mailer.send("citizen@example.org", "【南投縣豪雨災情】案件進度", "第一行\n第二行")
    assert len(seen) == 1 and fake_smtp.instances == []
    req = seen[0]
    assert req.method == "POST" and str(req.url) == "https://api.resend.example/emails"
    assert req.headers["authorization"] == f"Bearer {resend.key}"
    body = json.loads(req.content)
    assert body == {"from": "AidFlow 災情通報 <no-reply@aidflow.example>", "to": ["citizen@example.org"],
                    "subject": "【南投縣豪雨災情】案件進度", "text": "第一行\n第二行"}


def test_resend_refusal_is_logged_by_code_and_name_never_by_its_message(resend):
    address = "citizen@example.org"
    resend(lambda request: httpx.Response(
        422, json={"statusCode": 422, "name": "validation_error", "message": f"Invalid `to` field: {address}"}))
    with pytest.raises(ConnectorError) as err:
        mailer.send(address, "案件進度", "內容")
    assert "422" in err.value.reason and "validation_error" in err.value.reason
    assert "@" not in err.value.reason and resend.key not in err.value.reason


def test_resend_answer_that_is_not_its_error_json_gives_the_code_only(resend):
    resend(lambda request: httpx.Response(502, text="<html>citizen@example.org bad gateway</html>"))
    with pytest.raises(ConnectorError) as err:
        mailer.send("citizen@example.org", "案件進度", "內容")
    assert err.value.reason == "Email 寄送失敗：寄信服務回應 502"


def test_resend_connection_failure_has_fixed_wording(resend):
    def down(request):
        raise httpx.ConnectError("connect to api.resend.example failed", request=request)
    resend(down)
    with pytest.raises(ConnectorError) as err:
        mailer.send("citizen@example.org", "案件進度", "內容")
    assert err.value.reason == "Email 寄送失敗：寄信服務無法連線（ConnectError）"


def test_resend_is_refused_over_plain_http(resend, monkeypatch):
    seen = resend(lambda request: httpx.Response(200, json={"id": "re_1"}))
    monkeypatch.setattr(settings, "RESEND_API_URL", "http://api.resend.example/emails")
    with pytest.raises(ConnectorError):
        mailer.send("citizen@example.org", "案件進度", "內容")
    assert seen == []


def test_header_injection_is_refused_before_any_resend_request(resend):
    seen = resend(lambda request: httpx.Response(200, json={"id": "re_1"}))
    with pytest.raises(ConnectorError) as err:
        mailer.send("citizen@example.org\r\nBcc: everyone@example.org", "案件進度", "內容")
    assert "不允許" in err.value.reason and seen == []


def test_either_way_of_sending_turns_on_email_notifications(monkeypatch):
    monkeypatch.setattr(settings, "SMTP_HOST", "")
    monkeypatch.setattr(settings, "RESEND_API_KEY", "")
    assert not mailer.is_configured()
    monkeypatch.setattr(settings, "RESEND_API_KEY", throwaway.opaque("resend"))
    assert mailer.is_configured()


# ══ secrets in code and settings ══
def test_secret_settings_have_no_literal_default():
    for name in ("AUTH_SECRET", "DATA_ENCRYPTION_KEY", "REPORTER_HASH_SALT", "CWA_API_KEY", "TDX_CLIENT_SECRET",
                 "LINE_CHANNEL_ACCESS_TOKEN", "LINE_CHANNEL_SECRET", "SMTP_PASSWORD", "RESEND_API_KEY",
                 "EMIC_API_TOKEN"):
        field = Settings.model_fields[name]
        assert field.default_factory is str, name  # "not configured", produced at run time
    assert Settings.model_fields["INITIAL_ADMIN_PASSWORD"].default is None
    saved = {k: os.environ.pop(k) for k in list(os.environ) if k.upper() in Settings.model_fields}
    try:
        bare = Settings(_env_file=None, DATABASE_URL=throwaway.database_url())
    finally:
        os.environ.update(saved)
    # unset means unset: outside development that refuses to start
    assert not bare.AUTH_SECRET and not bare.SMTP_PASSWORD and len(bare.startup_problems()) >= 3


def test_line_token_is_not_copied_into_the_bot_cache(monkeypatch):
    credential = throwaway.opaque("line")
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", credential)
    calls: list[str] = []

    def fake_get(url):
        calls.append(url)
        return {"displayName": "南投災情通報", "basicId": "@nantou", "type": "limited", "value": 200, "totalUsage": 3}

    monkeypatch.setattr(line, "_get", fake_get)
    info = line.bot_info(force=True)
    n = len(calls)
    assert info["ok"] and line.bot_info() == info and len(calls) == n  # cached
    assert credential not in repr(line._bot_cache) and "token" not in line._bot_cache
    # another channel's credential does not get the cached answer
    monkeypatch.setattr(settings, "LINE_CHANNEL_ACCESS_TOKEN", throwaway.opaque("line"))
    line.bot_info()
    assert len(calls) > n
    monkeypatch.setattr(line, "_bot_cache", {"expires": 0.0, "issued_for": None, "value": None})


def test_documented_examples_and_sample_rows_hold_no_real_identifiers():
    example = ReportCreate.model_config["json_schema_extra"]["example"]
    assert not re.fullmatch(r"[0-9a-f]{32}", example["client_key"])  # must not look like an API key
    from app.connectors import moi_shelters

    rows = moi_shelters.parse_csv(moi_shelters.SAMPLE_CSV)
    assert len(rows) == 3
    for row in rows:
        assert row["管理人姓名"].startswith("測試管理人")
        assert re.fullmatch(r"0\d{1,2}-0{3,}\d", row["管理人電話"]), row["管理人電話"]
    assert demo_seed_service.DEMO_MARKER == "nantou-2026-heavy-rain"  # the stored scenario tag did not change


def test_data_key_derivation_has_no_silent_handler():
    import base64

    raw = os.urandom(32)
    assert crypto._decoded_key(base64.urlsafe_b64encode(raw).decode().rstrip("=")) == raw
    assert crypto._decoded_key("not base64 at all !!") is None
    assert crypto._decoded_key(base64.urlsafe_b64encode(b"short").decode()) is None


# ══ migration SQL ══
def test_retire_migration_runs_constant_statements_only():
    path = API_DIR / "alembic" / "versions" / "0011_retire_resqlink_tables.py"
    spec = importlib.util.spec_from_file_location("migration_0011", path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    tables = ("form_submissions", "publications", "assignments", "resource_offers", "review_tasks",
              "generated_artifacts", "disaster_reports", "incidents")
    # same tables, same order, same statement text as the loop it replaces
    assert module._DROP_RETIRED == tuple(f'DROP TABLE IF EXISTS "{t}" CASCADE' for t in tables)
    assert module.revision == "0011_retire_resqlink_tables" and module.down_revision == "0010_aidflow_core"
    source = path.read_text(encoding="utf-8")
    upgrade = source[source.index("def upgrade"):source.index("def _ts")]
    assert 'f"' not in upgrade and "f'" not in upgrade and ".format(" not in upgrade and "%" not in upgrade

    executed: list[str] = []
    module.op = type("Op", (), {"execute": staticmethod(lambda stmt: executed.append(str(stmt)))})
    module.upgrade()
    assert executed == list(module._DROP_RETIRED)


# ══ developer scripts ══
def _load_script(name: str):
    path = API_DIR / "scripts" / name
    if not path.is_file():
        pytest.skip("developer scripts are not present in this environment")
    spec = importlib.util.spec_from_file_location(name.removesuffix(".py"), path)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_centroid_renderer_reproduces_the_committed_module_and_refuses_code():
    from app.utils.town_centroids import TOWN_CENTROIDS

    render = _load_script("render_town_centroids.py")
    data = {c: {t: [lat, lon, 1] for t, (lat, lon) in towns.items()} for c, towns in TOWN_CENTROIDS.items()}
    source, total = render.render(data)
    assert total == 368 and source == render.TARGET.read_text(encoding="utf-8")
    for hostile in (
        {'台"北市': {"中正區": [25.03, 121.52, 1]}},
        {"南投縣": {'埔里鎮": (0, 0)}, **__import__("os").__dict__, "x': [23.97, 120.97, 1]}},
        {"南投縣": {"埔里鎮": ["__import__('os').system('id')", 120.97, 1]}},
        {"南投縣": {"埔里鎮": [23.97, "120.97); import os  #", 1]}},
        {"南投縣": {"埔里鎮": [True, 120.97, 1]}},
        {"南投縣": {"埔里鎮": [23.97, 999.0, 1]}},
        {"南投縣": {"埔里鎮\n": [23.97, 120.97, 1]}},
        {"南投縣": ["not", "a", "mapping"]},
        ["not", "a", "mapping"],
    ):
        with pytest.raises(SystemExit):
            render.render(hostile)
    # neither script takes a path from the command line any more
    for name in ("render_town_centroids.py", "derive_town_centroids.py"):
        text = (API_DIR / "scripts" / name).read_text(encoding="utf-8")
        assert "sys.argv" not in text and "open(" in text and "with open(" in text
        assert len(re.findall(r"(?<!with )open\(", text)) == 0


def test_developer_scripts_are_not_shipped_in_the_image():
    ignore = API_DIR / ".dockerignore"
    if not ignore.is_file():
        pytest.skip(".dockerignore is not present in this environment")
    lines = [line.strip() for line in ignore.read_text(encoding="utf-8").splitlines()]
    assert "scripts/" in lines and "tests/" in lines


def test_unexpected_send_failure_is_traceable_without_its_text(monkeypatch, caplog):
    from app.services import notification_service

    address = "someone@example.org"

    def boom(*_a, **_k):
        raise RuntimeError(f"cannot deliver to {address}")

    logged = []
    monkeypatch.setattr(notification_service.mailer, "send", boom)
    monkeypatch.setattr(notification_service, "_log", lambda job, status, detail: logged.append((status, detail)))
    with caplog.at_level("WARNING", logger="aidflow.notify"):
        status, detail = notification_service._send({"channel": "email", "kind": "case_progress", "to": address,
                                                     "subject": "s", "text": "t"})
    line_ = caplog.messages[-1]
    assert "RuntimeError" in line_ and " boom]" in line_ and "notification_service.py:" in line_   # where it happened
    assert address not in line_ and "cannot deliver" not in line_
    assert status == "failed" and logged == [(status, detail)] and address not in detail
