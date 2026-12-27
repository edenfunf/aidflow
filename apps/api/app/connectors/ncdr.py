"""NCDR 民生示警公開資料平台 (CAP v1.2) connector.

The platform publishes multi-hazard alerts (淹水、土石流、道路封閉、停水…) in
CAP. Feed access requires a platform membership, so the live URL is supplied
through ``NCDR_CAP_FEED_URL``; without it the layer is reported as disabled.
The CAP mapper accepts JSON (one alert or a list) or CAP XML and is tested
offline.

Separate from that, the platform's *public* Atom feed (no membership) lists the
debris-flow bulletins. ``fetch_debris_alerts`` reads the newest one: the
stand-in for the ARDSWC alert API where that API refuses the host.
"""
from __future__ import annotations

import re
import threading
import time
from datetime import datetime, timedelta, timezone

import defusedxml.ElementTree as ET

from app.connectors.base import (
    ConnectorDisabled,
    ConnectorError,
    checked_url,
    feature,
    http_get,
    matches_county,
    polygon_feature,
)
from app.core.config import settings
from app.utils.geo import COUNTY_CENTROIDS, normalize_admin

SOURCE = "ncdr"
HOMEPAGE = "https://alerts.ncdr.nat.gov.tw/"
ATTRIBUTION = "國家災害防救科技中心 民生示警公開資料平台（CAP）"

_CAP_SEVERITY = {"extreme": "critical", "severe": "high", "moderate": "medium", "minor": "low"}
_NS = {"cap": "urn:oasis:names:tc:emergency:cap:1.2"}


def is_live_enabled() -> bool:
    return bool(settings.NCDR_CAP_FEED_URL)


def cap_severity(value: str | None) -> str:
    return _CAP_SEVERITY.get((value or "").strip().lower(), "medium")


def cap_polygon_to_rings(polygon: str | None) -> list | None:
    """CAP <polygon> is 'lat,lon lat,lon ...'; GeoJSON wants [[lon, lat], ...]."""
    if not polygon or not polygon.strip():
        return None
    coords = []
    for pair in polygon.strip().split():
        try:
            lat_s, lon_s = pair.split(",")
            coords.append([float(lon_s), float(lat_s)])
        except ValueError:
            return None
    if len(coords) < 4:
        return None
    if coords[0] != coords[-1]:
        coords.append(coords[0])
    return [coords]


def _county_of(area_desc: str | None) -> str | None:
    text = normalize_admin(area_desc)
    for county in COUNTY_CENTROIDS:
        if county in text:
            return county
    return None


def _info_to_feature(identifier: str, idx: int, info: dict, sent: str | None, county: str | None) -> dict | None:
    areas = info.get("area") or []
    if isinstance(areas, dict):
        areas = [areas]
    area = areas[0] if areas else {}
    desc = area.get("areaDesc")
    if county and not matches_county(desc, county):
        return None
    props = {
        "name": info.get("event") or info.get("headline") or "示警",
        "headline": info.get("headline") or info.get("event"),
        "description": info.get("description"),
        "instruction": info.get("instruction"),
        "area": desc,
        "severity": cap_severity(info.get("severity")),
        "urgency": info.get("urgency"),
        "certainty": info.get("certainty"),
        "issuer": info.get("senderName") or "NCDR",
        "sent": sent,
        "valid_to": info.get("expires"),
        "status": "active",
        "kind": "cap",
    }
    rings = cap_polygon_to_rings(area.get("polygon"))
    fid = f"{SOURCE}:{identifier}#{idx}"
    if rings:
        return polygon_feature(id=fid, source=SOURCE, layer="official_alert", rings=rings, properties=props)
    centre = COUNTY_CENTROIDS.get(_county_of(desc) or "")
    if centre is None:
        return None
    return feature(id=fid, source=SOURCE, layer="official_alert", lat=centre[0], lon=centre[1], properties=props)


def map_cap(payload: dict | list, county: str | None = None) -> list[dict]:
    alerts = payload if isinstance(payload, list) else [payload]
    out: list[dict] = []
    for alert in alerts:
        if not isinstance(alert, dict):
            continue
        identifier = alert.get("identifier") or alert.get("id") or "ncdr"
        infos = alert.get("info") or []
        if isinstance(infos, dict):
            infos = [infos]
        for idx, info in enumerate(infos):
            f = _info_to_feature(str(identifier), idx, info, alert.get("sent"), county)
            if f:
                out.append(f)
    return out


def parse_cap_xml(text: str) -> list[dict]:
    """Minimal CAP 1.2 XML → the same dict shape map_cap consumes."""
    try:
        root = ET.fromstring(text)
    except (ET.ParseError, ValueError) as exc:
        # ValueError: defusedxml refusing a DTD / entity declaration
        raise ConnectorError("CAP XML 解析失敗") from exc
    alerts = [root] if root.tag.endswith("alert") else root.findall(".//cap:alert", _NS)
    out: list[dict] = []
    for a in alerts:
        def t(el, name):
            node = el.find(f"cap:{name}", _NS)
            return node.text if node is not None else None

        infos = []
        for info in a.findall("cap:info", _NS):
            areas = [{"areaDesc": t(ar, "areaDesc"), "polygon": t(ar, "polygon")} for ar in info.findall("cap:area", _NS)]
            infos.append({
                "event": t(info, "event"), "headline": t(info, "headline"), "description": t(info, "description"),
                "instruction": t(info, "instruction"), "severity": t(info, "severity"), "urgency": t(info, "urgency"),
                "certainty": t(info, "certainty"), "expires": t(info, "expires"), "senderName": t(info, "senderName"),
                "area": areas,
            })
        out.append({"identifier": t(a, "identifier"), "sent": t(a, "sent"), "info": infos})
    return out


def fetch_cap(county: str | None) -> list[dict]:
    if not is_live_enabled():
        raise ConnectorDisabled("未設定 NCDR_CAP_FEED_URL（需民生示警平台會員授權）")
    resp = http_get(settings.NCDR_CAP_FEED_URL)
    ctype = resp.headers.get("content-type", "")
    if "json" in ctype:
        return map_cap(resp.json(), county)
    return map_cap(parse_cap_xml(resp.text), county)


# ── debris-flow bulletins (public feed) ──────────────────────────────────
# Every bulletin is the complete national picture (all counties, streams listed
# by number), re-issued every three to six hours while anything is in force and
# closed by an "AllClear" one. So the newest bulletin is the whole answer.
_ATOM = "{http://www.w3.org/2005/Atom}"
_FEED_CAP = "{urn:oasis:names:tc:emergency:cap:1.1}"
_MAX_FEED_BYTES = 4 * 1024 * 1024
# A bulletin that has just expired is normally replaced a little late: keep it
# this long, rather than show "no alert" in the gap.
_EXPIRY_GRACE = timedelta(hours=1)
# The feed answers 429 to a second request within 3 seconds, and two map layers
# need it: one answer serves both.
_BULLETIN_CACHE_SECONDS = 60
_bulletin_cache: tuple[float, list[dict]] | None = None
_bulletin_lock = threading.Lock()
_AREA_RE = re.compile(r"^(\S{2}[縣市])(\S{1,3}?[鄉鎮市區])?(\S*)$")


def _when(text: str | None) -> datetime:
    try:
        at = datetime.fromisoformat((text or "").strip())
    except ValueError as exc:
        raise ConnectorError("警戒通報的時間格式不符") from exc
    return at if at.tzinfo else at.replace(tzinfo=timezone(timedelta(hours=8)))


def _parse(text: str):
    try:
        return ET.fromstring(text)
    except (ET.ParseError, ValueError) as exc:
        raise ConnectorError("警戒通報不是有效的 XML") from exc


def latest_bulletin_url(feed: str) -> str | None:
    """The newest real bulletin in the feed (exercises and tests are skipped)."""
    root = _parse(feed)
    if root.tag != f"{_ATOM}feed":
        raise ConnectorError("警戒通報清單格式不符")
    found = []
    for entry in root.findall(f"{_ATOM}entry"):
        link = entry.find(f"{_ATOM}link")
        if (entry.findtext(f"{_FEED_CAP}status") or "Actual").strip() != "Actual" or link is None or not link.get("href"):
            continue
        found.append((_when(entry.findtext(f"{_ATOM}updated")), link.get("href")))
    return max(found)[1] if found else None


def map_debris_bulletin(text: str, now: datetime | None = None) -> list[dict]:
    """CAP bulletin → rows in the shape of the ARDSWC alert API."""
    root = _parse(text)

    def t(el, name: str) -> str:
        return (el.findtext(f"cap:{name}", namespaces=_NS) or "").strip()

    if not root.tag.endswith("}alert") or t(root, "status") != "Actual" or t(root, "msgType") not in ("Alert", "Update"):
        raise ConnectorError("警戒通報格式不符")
    infos = root.findall("cap:info", _NS)
    if not infos:
        raise ConnectorError("警戒通報沒有內容")
    now = now or datetime.now(timezone.utc)
    issued = _when(t(root, "sent")).strftime("%Y-%m-%d %H:%M")
    rows: list[dict] = []
    for info in infos:
        # a cancellation still says "黃色警戒" in its level fields
        if t(info, "responseType") == "AllClear" or "解除" in t(info, "headline"):
            continue
        if _when(t(info, "expires")) + _EXPIRY_GRACE < now:
            continue
        params = {t(p, "valueName"): t(p, "value") for p in info.findall("cap:parameter", _NS)}
        level = params.get("severity_level") or params.get("alert_color") or t(info, "headline")
        red = "紅" in level or t(info, "severity") == "Extreme"
        areas = [t(a, "areaDesc") for a in info.findall("cap:area", _NS)]
        places = [m.groups() for m in map(_AREA_RE.match, areas) if m]
        base = {"County": places[0][0] if places else t(info, "headline")[:3], "AlertLevel": "r" if red else "y",
                "LastUpdateDate": issued}
        streams = [x.strip() for x in params.get("debrisID", "").split(",") if x.strip()]
        zones = [x.strip() for x in params.get("LandslideID", "").split(",") if x.strip()]
        rows += [{**base, "AlertType": "D", "DebrisNo": no} for no in streams]
        rows += [{**base, "AlertType": "L", "LSNo": no} for no in zones]
        if not streams and not zones:
            # no numbers given: the alert still has to show, at its townships
            rows += [{**base, "AlertType": "D", "DebrisNo": "".join(p for p in place if p), "County": place[0],
                      "Town": place[1], "Vill": place[2] or None} for place in places]
    return rows


def fetch_debris_alerts() -> list[dict]:
    """Debris-flow / landslide alerts in force, from the public NCDR feed."""
    global _bulletin_cache
    url = settings.NCDR_DEBRIS_FEED_URL
    if not url:
        raise ConnectorError("未設定警戒備援來源")
    with _bulletin_lock:
        if _bulletin_cache and time.monotonic() < _bulletin_cache[0]:
            return _bulletin_cache[1]
        host = checked_url(url).host
        latest = latest_bulletin_url(http_get(url, timeout=20, max_bytes=_MAX_FEED_BYTES).text)
        rows: list[dict] = []
        if latest:
            # the address comes out of the feed: only the platform's own host
            checked_url(latest, allowed_hosts=[host])
            rows = map_debris_bulletin(http_get(latest, timeout=20, max_bytes=_MAX_FEED_BYTES).text)
        _bulletin_cache = (time.monotonic() + _BULLETIN_CACHE_SECONDS, rows)
        return rows


SAMPLE_CAP: dict = {
    "identifier": "WRA_FloodWarn_20260821105730_0001",
    "sender": "ncdr.nat.gov.tw",
    "sent": "2026-08-21T10:57:30+08:00",
    "status": "Actual",
    "msgType": "Alert",
    "info": [
        {"event": "淹水警戒", "severity": "Severe", "certainty": "Observed", "urgency": "Immediate",
         "headline": "南投縣埔里鎮發布一級淹水警戒", "description": "未來 3 小時內可能積淹水。",
         "senderName": "經濟部水利署",
         "area": [{"areaDesc": "南投縣埔里鎮",
                   "polygon": "23.94,120.94 23.94,120.99 23.99,120.99 23.99,120.94 23.94,120.94"}]},
        {"event": "土石流黃色警戒", "severity": "Moderate", "certainty": "Likely",
         "headline": "南投縣仁愛鄉土石流黃色警戒", "senderName": "農業部農村發展及水土保持署",
         "area": [{"areaDesc": "南投縣仁愛鄉"}]},
        {"event": "大雨特報", "severity": "Moderate", "headline": "花蓮縣大雨特報",
         "area": [{"areaDesc": "花蓮縣"}]},
    ],
}
