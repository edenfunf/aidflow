"""農業部農村發展及水土保持署 (ARDSWC) connector — debris-flow potential
streams, their impact ranges, large-scale landslide susceptibility zones and
the live red/yellow alerts that are issued against them.

Sources (all public, no key):
  - alerts (JSON, live):  https://ls.ardswc.gov.tw/api/LandSlideAlertOpenData
      (the documented 246.ardswc.gov.tw/webService/GetAlertData.ashx now
       redirects here). Fields: AlertType D=土石流 / L=大規模崩塌, DebrisNo,
       LandslideID / LSNo, County, Town, Vill, AlertLevel y|r, LastUpdateDate.
  - the same alerts from the NCDR public feed, when the API above refuses this
      host (measured 2026-12-28: HTTP 403 from Singapore)
  - potential streams  (data.gov.tw 176524, SHP, TWD97 TM2) — 1,753 polylines
  - impact ranges      (data.gov.tw 176526, SHP, TWD97 TM2) — polygons + overflow point
  - landslide zones    (data.gov.tw 176527, SHP, TWD97 TM2) — 94 polygons

The shapefiles are official annual products: they are downloaded once,
cached on disk for ``OFFICIAL_FILE_CACHE_DAYS`` and converted to WGS84
GeoFeatures in memory. A host that cannot reach data.moa.gov.tw (measured
2026-12-28: connections from the hosting site in Singapore time out) uses the copy shipped in
``app/data/ardswc`` — see SOURCE.txt there for the yearly update. Alerts are joined by stream / zone number so the map
can show *which* stream is under warning, not just which township.
"""
from __future__ import annotations

import codecs
import io
import logging
import os
import struct
import threading
import time
import zipfile
import zlib
from pathlib import Path

from app.connectors import ncdr
from app.connectors.base import (
    ConnectorError,
    check_zip,
    feature,
    NotedFeatures,
    http_get,
    http_get_json,
    matches_county,
    polygon_feature,
    read_zip_member,
)
from app.core.config import settings
from app.utils.geo import simplify_line, twd97_to_wgs84
from app.utils.logsafe import log_safe

logger = logging.getLogger("aidflow.ardswc")

SOURCE = "ardswc"
HOMEPAGE = "https://246.ardswc.gov.tw/"
ATTRIBUTION = "農業部農村發展及水土保持署 土石流及大規模崩塌防災資訊網（政府資料開放授權條款）；警戒備援：國家災害防救科技中心 民生示警公開資料平台"

RISK_SEVERITY = {"高": "high", "中": "medium", "低": "low", "持續觀察": "low"}
ALERT_LEVEL = {"r": "red", "y": "yellow"}

# the official annual files that ship with the service, and the survey year they are
BUNDLED_DIR = Path(__file__).resolve().parents[1] / "data" / "ardswc"
BUNDLED_YEAR = 115
ALERTS_UNAVAILABLE = "即時紅黃警戒暫時無法取得，圖上只顯示潛勢範圍，不代表目前沒有警戒"


def is_live_enabled() -> bool:
    return True


# ── alerts ───────────────────────────────────────────────────────────────
def fetch_alerts() -> list[dict]:
    body = http_get_json(settings.ARDSWC_ALERT_URL, timeout=20)
    if isinstance(body, dict) and str(body.get("errorMessage") or "").strip() == "目前無警戒":
        return []  # how the source says "no alert in force" — not a failure
    if not isinstance(body, list):
        raise ConnectorError("警戒資料格式不符")
    return [r for r in body if isinstance(r, dict)]


def index_alerts(rows: list[dict]) -> tuple[dict[str, dict], dict[str, dict]]:
    """→ (by debris-flow stream number, by landslide zone number)."""
    by_stream: dict[str, dict] = {}
    by_zone: dict[str, dict] = {}
    for r in rows:
        level = ALERT_LEVEL.get(str(r.get("AlertLevel") or "").lower())
        if not level:
            continue
        rec = {"alert": level, "alert_time": r.get("LastUpdateDate"), "report_id": r.get("ReportID"),
               "county": r.get("County"), "town": r.get("Town"), "vill": r.get("Vill")}
        if str(r.get("AlertType") or "").upper() == "L":
            for key in (r.get("LSNo"), r.get("LandslideID")):
                key = str(key or "").strip()
                if key and key != "-" and (key not in by_zone or (level == "red" and by_zone[key]["alert"] != "red")):
                    by_zone[key] = rec
        else:
            key = str(r.get("DebrisNo") or "").strip()
            if key and key != "-":
                # red beats yellow when the same stream appears twice
                if key not in by_stream or (level == "red" and by_stream[key]["alert"] != "red"):
                    by_stream[key] = rec
    return by_stream, by_zone


# ── shapefiles (cached on disk, parsed once per process) ─────────────────
# kind → (monotonic time until which it is used, rows)
_shape_cache: dict[str, tuple[float, list[dict]]] = {}
# how long the bundled copy is used before the download is tried again
_BUNDLED_RETRY_SECONDS = 86400
_shape_lock = threading.Lock()


# Measured 2026-11-30: the largest product (potential streams) is 2.0 MiB
# zipped and 14.5 MiB unpacked in 6 members, the largest member 11.7 MiB. The
# ceilings leave several times that; anything beyond is not the annual survey.
_MAX_ZIP_BYTES = 32 * 1024 * 1024
_MAX_MEMBERS = 64
_MAX_UNPACKED_BYTES = 96 * 1024 * 1024
_MAX_SHAPES = 200_000

# kind → (setting holding the URL, cache file name). The file name is one of
# these three constants: nothing from a request, the database or the upstream
# archive ever becomes part of a path.
_PRODUCTS: dict[str, tuple[str, str]] = {
    "streams": ("ARDSWC_STREAM_SHP_URL", "ardswc-streams.zip"),
    "impact": ("ARDSWC_IMPACT_SHP_URL", "ardswc-impact.zip"),
    "landslide": ("ARDSWC_LANDSLIDE_SHP_URL", "ardswc-landslide.zip"),
}


def _cache_path(kind: str) -> Path:
    """Where the downloaded archive of ``kind`` is kept: a fixed file name in
    ``<MEDIA_ROOT>/official-cache``, checked to resolve inside that directory
    (a symlink planted there cannot redirect the write)."""
    directory = (Path(settings.MEDIA_ROOT).resolve() / "official-cache")
    directory.mkdir(parents=True, exist_ok=True)
    directory = directory.resolve()
    path = (directory / _PRODUCTS[kind][1]).resolve()
    if path.parent != directory:
        raise ConnectorError("圖資快取路徑不正確")
    return path


def _download(kind: str) -> tuple[bytes, Path, bool]:
    """→ (archive bytes, cache file, whether they came from the cache)."""
    path = _cache_path(kind)
    max_age = settings.OFFICIAL_FILE_CACHE_DAYS * 86400
    try:
        stat = path.stat()
    except OSError:
        stat = None  # not downloaded yet
    if stat is not None and time.time() - stat.st_mtime < max_age and 1000 < stat.st_size <= _MAX_ZIP_BYTES:
        return path.read_bytes(), path, True
    data = http_get(getattr(settings, _PRODUCTS[kind][0]), timeout=180, max_bytes=_MAX_ZIP_BYTES).content
    if not data.startswith(b"PK"):
        raise ConnectorError("下載的圖資不是 ZIP 檔")
    # write beside the target and rename: a crash in the middle never leaves a
    # truncated archive behind as "the cache" for the next seven days
    partial = path.with_name(path.name + ".part")
    try:
        partial.write_bytes(data)
        os.replace(partial, path)
    except OSError as exc:
        # a read-only or full volume: serve from memory, download again next time
        logger.warning("could not cache the %s archive: %s", kind, exc.__class__.__name__)
    return data, path, False


def read_shapefile(data: bytes) -> tuple[list[dict], str]:
    """Parse a zipped shapefile → list of {record, geometry(WGS84 rings)}.
    Geometry is returned as a list of parts; each part is [[lon, lat], ...].
    Members are read into memory with a size ceiling; nothing is extracted to
    disk and member names never become paths."""
    import shapefile  # pyshp, pure python

    try:
        with zipfile.ZipFile(io.BytesIO(data)) as z:
            infos = {i.filename: i for i in check_zip(z, max_members=_MAX_MEMBERS, max_total_bytes=_MAX_UNPACKED_BYTES)}
            shp = next((n for n in infos if n.lower().endswith(".shp")), None)
            if not shp:
                raise ConnectorError("ZIP 內沒有 .shp")
            base = shp[:-4]
            if base + ".dbf" not in infos:
                raise ConnectorError("ZIP 內沒有 .dbf")
            budget = [_MAX_UNPACKED_BYTES]

            def member(name: str) -> bytes:
                raw = read_zip_member(z, infos[name], budget[0])
                budget[0] -= len(raw)
                return raw

            enc = "utf-8"
            if base + ".cpg" in infos:
                enc = _encoding(member(base + ".cpg"))
            shp_bytes, dbf_bytes = member(shp), member(base + ".dbf")
            shx_bytes = member(base + ".shx") if base + ".shx" in infos else None
    except (zipfile.BadZipFile, zipfile.LargeZipFile, zlib.error, EOFError, RuntimeError) as exc:
        # RuntimeError: an encrypted member, or (NotImplementedError) an unknown compression
        raise ConnectorError("圖資不是有效的 ZIP 檔") from exc

    out: list[dict] = []
    try:
        with shapefile.Reader(
            shp=io.BytesIO(shp_bytes), dbf=io.BytesIO(dbf_bytes),
            shx=io.BytesIO(shx_bytes) if shx_bytes is not None else None,
            encoding=enc, encodingErrors="replace",
        ) as r:
            shape_type = r.shapeTypeName
            for sr in r.iterShapeRecords():
                if len(out) >= _MAX_SHAPES:
                    raise ConnectorError("圖資筆數超過上限")
                pts = sr.shape.points
                parts = list(sr.shape.parts) + [len(pts)]
                rings = []
                for a, b in zip(parts[:-1], parts[1:]):
                    ring = []
                    for x, y in pts[a:b]:
                        lat, lon = twd97_to_wgs84(x, y)
                        ring.append([round(lon, 6), round(lat, 6)])
                    if len(ring) >= 2:
                        # annual survey geometry is far finer than any map scale needs;
                        # every extra vertex is bytes on the wire and work in the browser
                        rings.append(simplify_line(ring, tolerance_deg=0.00025, max_points=140))
                out.append({"record": sr.record.as_dict(), "parts": rings, "shape_type": shape_type})
    except (shapefile.ShapefileException, struct.error, EOFError, UnicodeError, ArithmeticError,
            IndexError, KeyError, TypeError, ValueError, OSError) as exc:
        # what pyshp raises on a truncated or malformed .shp / .dbf
        logger.warning("shapefile could not be parsed: %s", exc.__class__.__name__)
        raise ConnectorError("圖資格式異常") from exc
    return out, shape_type


def _encoding(cpg: bytes) -> str:
    """The .cpg member names the text encoding of the attribute table; only a
    codec Python actually has is accepted, anything else falls back to UTF-8."""
    name = cpg.decode("ascii", "ignore").strip()
    try:
        return codecs.lookup(name).name if name else "utf-8"
    except LookupError:
        return "utf-8"


def _shapes(kind: str) -> list[dict]:
    with _shape_lock:
        hit = _shape_cache.get(kind)
        if hit and time.monotonic() < hit[0]:
            return hit[1]
        try:
            rows, keep = _current_rows(kind), settings.OFFICIAL_FILE_CACHE_DAYS * 86400
        except ConnectorError as exc:
            bundled = _bundled_rows(kind)
            if bundled is None:
                raise
            logger.warning("%s: using the bundled %d survey (%s)", kind, BUNDLED_YEAR, log_safe(exc.reason))
            rows, keep = bundled, _BUNDLED_RETRY_SECONDS
        _shape_cache[kind] = (time.monotonic() + keep, rows)
        return rows


def _current_rows(kind: str) -> list[dict]:
    """The survey as published: from the disk cache, or downloaded."""
    data, path, cached = _download(kind)
    try:
        return read_shapefile(data)[0]
    except ConnectorError:
        if cached:
            # a damaged cache file must not stay "the data" until it expires
            try:
                path.unlink(missing_ok=True)
            except OSError as exc:
                logger.warning("could not remove a damaged %s cache file: %s", kind, exc.__class__.__name__)
        raise


def _bundled_rows(kind: str) -> list[dict] | None:
    """The copy that ships with the service; None when it is not there."""
    try:
        data = (BUNDLED_DIR / _PRODUCTS[kind][1]).read_bytes()
    except OSError:
        return None
    return read_shapefile(data)[0]


def _sev(risk: str | None, alert: str | None) -> str:
    if alert == "red":
        return "critical"
    if alert == "yellow":
        return "high"
    return RISK_SEVERITY.get(str(risk or "").strip(), "low")


def map_streams(rows: list[dict], alerts_by_stream: dict[str, dict], county: str | None) -> list[dict]:
    out: list[dict] = []
    for row in rows:
        rec = row["record"]
        if county and not (matches_county(rec.get("County01"), county) or matches_county(rec.get("County02"), county)):
            continue
        no = str(rec.get("Debrisno") or "").strip()
        alert = alerts_by_stream.get(no)
        coords = row["parts"][0] if row["parts"] else []
        if len(coords) < 2:
            continue
        props = {
            "name": rec.get("Name") or no,
            "debris_no": no,
            "county": rec.get("County01"),
            "town": rec.get("Town01"),
            "vill": rec.get("Vill01"),
            "landmark": rec.get("Mark"),
            "road": rec.get("Roadname"),
            "households_class": rec.get("TRes_Class"),
            "risk": rec.get("Risk"),
            "length_km": rec.get("Length"),
            "basin": rec.get("Basin"),
            "year": rec.get("Year"),
            "alert": alert["alert"] if alert else None,
            "alert_time": alert["alert_time"] if alert else None,
            "severity": _sev(rec.get("Risk"), alert["alert"] if alert else None),
            "status": (alert["alert"] if alert else "potential"),
            "kind": "stream",
        }
        out.append({"id": f"{SOURCE}:stream:{no}", "source": SOURCE, "layer": "debris_flow", "type": "LineString",
                    "coordinates": coords, "properties": props})
    return out


def map_impact_ranges(rows: list[dict], alerts_by_stream: dict[str, dict], county: str | None) -> list[dict]:
    out: list[dict] = []
    for row in rows:
        rec = row["record"]
        if county and not matches_county(rec.get("County"), county):
            continue
        if not row["parts"]:
            continue
        no = str(rec.get("Debrisno") or "").strip()
        alert = alerts_by_stream.get(no)
        out.append(polygon_feature(
            id=f"{SOURCE}:impact:{no}:{rec.get('Overflowno')}", source=SOURCE, layer="debris_flow",
            rings=row["parts"],
            properties={
                "name": f"{no} 影響範圍",
                "debris_no": no,
                "town": rec.get("Town"),
                "vill": rec.get("Vill"),
                "address": rec.get("Address"),
                "households": rec.get("Total_Res"),
                "households_class": rec.get("Res_Class"),
                "risk": rec.get("Risk"),
                "alert": alert["alert"] if alert else None,
                "severity": _sev(rec.get("Risk"), alert["alert"] if alert else None),
                "status": (alert["alert"] if alert else "potential"),
                "kind": "impact",
            },
        ))
    return out


def map_landslide_zones(rows: list[dict], alerts_by_zone: dict[str, dict], county: str | None) -> list[dict]:
    out: list[dict] = []
    for row in rows:
        rec = row["record"]
        if county and not (matches_county(rec.get("County01"), county) or matches_county(rec.get("County02"), county)):
            continue
        if not row["parts"]:
            continue
        no = str(rec.get("lslno") or rec.get("Lslno") or "").strip()
        alert = alerts_by_zone.get(no)
        out.append(polygon_feature(
            id=f"{SOURCE}:zone:{no}", source=SOURCE, layer="landslide_zone", rings=row["parts"],
            properties={
                "name": rec.get("Name") or no,
                "zone_no": no,
                "county": rec.get("County01"),
                "town": rec.get("Town01"),
                "vill": rec.get("Vill01"),
                "landmark": rec.get("Mark"),
                "road": rec.get("Roadname"),
                "hazard_type": rec.get("Type"),
                "households": rec.get("Dw_count"),
                "households_class": rec.get("TRes_Class"),
                "area_ha": rec.get("P_area"),
                "risk": rec.get("Risk"),
                "alert": alert["alert"] if alert else None,
                "alert_time": alert["alert_time"] if alert else None,
                "severity": _sev(rec.get("Risk"), alert["alert"] if alert else None),
                "status": (alert["alert"] if alert else "potential"),
                "kind": "zone",
            },
        ))
    return out


def map_alert_points(rows: list[dict], county: str | None) -> list[dict]:
    """Township-level alert markers for alerts whose stream is not in the
    shapefile (e.g. a newly numbered stream) — positioned at the township."""
    from app.utils.geo import centroid_for

    out: list[dict] = []
    for r in rows:
        level = ALERT_LEVEL.get(str(r.get("AlertLevel") or "").lower())
        if not level or (county and not matches_county(r.get("County"), county)):
            continue
        ll = centroid_for(r.get("County"), r.get("Town"))
        if ll is None:
            continue
        key = r.get("DebrisNo") if str(r.get("AlertType") or "").upper() != "L" else (r.get("LSNo") or r.get("LandslideID"))
        out.append(feature(
            id=f"{SOURCE}:alert:{key}", source=SOURCE, layer="debris_flow", lat=ll[0], lon=ll[1],
            properties={"name": f"{r.get('Town') or ''} {'紅色' if level == 'red' else '黃色'}警戒", "alert": level,
                        "alert_time": r.get("LastUpdateDate"), "debris_no": key, "town": r.get("Town"),
                        "vill": r.get("Vill"), "severity": "critical" if level == "red" else "high",
                        "status": level, "kind": "alert", "indicative": True},
        ))
    return out


# ── live fetchers ────────────────────────────────────────────────────────
def _alerts_safe() -> tuple[list[dict], str | None]:
    """→ (alerts, what to tell the reader when they could not be fetched).
    The potential map is still valid without live alerts, but a map without
    them must not read as "nothing is under alert"."""
    try:
        return fetch_alerts(), None
    except ConnectorError as exc:
        reason = exc.reason
    try:
        rows = ncdr.fetch_debris_alerts()
        logger.info("debris-flow alerts taken from NCDR (ARDSWC: %s)", log_safe(reason))
        return rows, None
    except ConnectorError as exc:
        logger.warning("debris-flow alerts unavailable: %s; NCDR: %s", log_safe(reason), log_safe(exc.reason))
        return [], ALERTS_UNAVAILABLE


def fetch_debris_flow(county: str | None) -> list[dict]:
    alerts, note = _alerts_safe()
    by_stream, _ = index_alerts(alerts)
    feats = map_streams(_shapes("streams"), by_stream, county)
    known = {f["properties"]["debris_no"] for f in feats}
    try:
        feats += map_impact_ranges(_shapes("impact"), by_stream, county)
    except ConnectorError as exc:
        # impact polygons are a refinement; streams alone are still useful
        logger.info("debris-flow impact polygons unavailable: %s", log_safe(exc.reason))
    feats += [f for f in map_alert_points(alerts, county)
              if str(f["properties"].get("debris_no")) not in known and not str(f["id"]).endswith(":None")]
    return NotedFeatures(feats, note)


def fetch_landslide_zones(county: str | None) -> list[dict]:
    alerts, note = _alerts_safe()
    _, by_zone = index_alerts(alerts)
    return NotedFeatures(map_landslide_zones(_shapes("landslide"), by_zone, county), note)


# representative payloads — tests only
SAMPLE_ALERTS: list[dict] = [
    {"AlertType": "D", "DebrisNo": "投縣DF124", "LandslideID": "-", "LandslideName": "-", "County": "南投縣", "Town": "中寮鄉",
     "Vill": "和興村", "AlertLevel": "r", "LastUpdateDate": "2026-08-22 12:01", "ReportID": "115I-2-0", "LSNo": "-"},
    {"AlertType": "D", "DebrisNo": "投縣DF001", "County": "南投縣", "Town": "仁愛鄉", "Vill": "親愛村", "AlertLevel": "y",
     "LastUpdateDate": "2026-08-22 12:01", "ReportID": "115I-2-0"},
    {"AlertType": "L", "DebrisNo": "-", "LandslideID": "DS145", "LandslideName": "高雄市-六龜區-T001(藤枝林道3.5K)",
     "County": "高雄市", "Town": "六龜區", "Vill": None, "AlertLevel": "r", "LastUpdateDate": "2026-08-22 12:01", "LSNo": "高市LL003"},
]
SAMPLE_STREAM_ROWS: list[dict] = [
    {"record": {"Debrisno": "投縣DF124", "County01": "南投縣", "Town01": "中寮鄉", "Vill01": "和興村", "Name": "平林溪支流",
                "Mark": "炭寮橋", "Roadname": "投26線", "TRes_Class": "1~4戶", "Risk": "中", "Length": 0.751, "Basin": "烏溪", "Year": 115},
     "parts": [[[120.7660, 23.8790], [120.7700, 23.8820], [120.7740, 23.8860]]], "shape_type": "POLYLINE"},
    {"record": {"Debrisno": "宜縣DF135", "County01": "宜蘭縣", "Town01": "三星鄉", "Vill01": "天山村", "Name": "蘭陽溪中游",
                "Mark": "天山農場", "Roadname": "台7丙線", "TRes_Class": "1~4戶", "Risk": "低", "Length": 0.696},
     "parts": [[[121.60, 24.65], [121.61, 24.66]]], "shape_type": "POLYLINE"},
]
SAMPLE_ZONE_ROWS: list[dict] = [
    {"record": {"lslno": "投縣LL001", "County01": "南投縣", "Town01": "仁愛鄉", "Vill01": "親愛村", "Name": "親愛村大規模崩塌潛勢區",
                "Type": "崩塌", "Dw_count": 12, "TRes_Class": "5~50戶", "Risk": "高", "P_area": 35.2},
     "parts": [[[121.12, 23.94], [121.13, 23.94], [121.13, 23.95], [121.12, 23.95], [121.12, 23.94]]], "shape_type": "POLYGON"},
]
