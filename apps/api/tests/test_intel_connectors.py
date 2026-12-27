"""Second-wave official data connectors: every normaliser is pure and tested
against representative payloads (shapes per the published docs / probed
responses). No network."""
from __future__ import annotations

from datetime import datetime, timedelta, timezone

import httpx
import pytest

from app.connectors import ardswc, base, cwa, moi_population, ncdr, taipower, tdx, wra
from app.connectors.base import ConnectorError
from app.core.config import settings
from app.routers import public
from app.services import official_data_service


def test_ardswc_alert_index_and_streams():
    by_stream, by_zone = ardswc.index_alerts(ardswc.SAMPLE_ALERTS)
    assert by_stream["投縣DF124"]["alert"] == "red" and by_stream["投縣DF001"]["alert"] == "yellow"
    assert by_zone["高市LL003"]["alert"] == "red" and by_zone["DS145"]["alert"] == "red"
    feats = ardswc.map_streams(ardswc.SAMPLE_STREAM_ROWS, by_stream, "南投縣")
    assert len(feats) == 1
    f = feats[0]
    assert f["type"] == "LineString" and f["layer"] == "debris_flow" and len(f["coordinates"]) == 3
    assert f["properties"]["alert"] == "red" and f["properties"]["severity"] == "critical" and f["properties"]["road"] == "投26線"
    # no alert → severity follows the published risk class
    feats_all = ardswc.map_streams(ardswc.SAMPLE_STREAM_ROWS, {}, None)
    assert {x["properties"]["severity"] for x in feats_all} == {"medium", "low"}
    zones = ardswc.map_landslide_zones(ardswc.SAMPLE_ZONE_ROWS, {"投縣LL001": {"alert": "yellow", "alert_time": "t"}}, "南投縣")
    assert zones[0]["type"] == "Polygon" and zones[0]["properties"]["alert"] == "yellow" and zones[0]["properties"]["households"] == 12
    # alerts for streams missing from the shapefile become township markers
    pts = ardswc.map_alert_points(ardswc.SAMPLE_ALERTS, "南投縣")
    assert {p["properties"]["debris_no"] for p in pts} == {"投縣DF124", "投縣DF001"}


def test_ardswc_reads_real_shapefile_format(tmp_path):
    """A tiny shapefile written with pyshp round-trips through the reader
    (TWD97 → WGS84)."""
    import shapefile

    w = shapefile.Writer(str(tmp_path / "s"), shapeType=shapefile.POLYLINE, encoding="utf-8")
    w.field("Debrisno", "C"); w.field("County01", "C"); w.field("Risk", "C")
    w.line([[(240000.0, 2650000.0), (240500.0, 2650400.0)]])
    w.record("投縣DF999", "南投縣", "高")
    w.close()
    import io, zipfile
    buf = io.BytesIO()
    with zipfile.ZipFile(buf, "w") as z:
        for ext in ("shp", "shx", "dbf"):
            z.write(tmp_path / f"s.{ext}", f"s.{ext}")
    rows, kind = ardswc.read_shapefile(buf.getvalue())
    assert kind == "POLYLINE" and rows[0]["record"]["Debrisno"] == "投縣DF999"
    lon, lat = rows[0]["parts"][0][0]
    assert 120.5 < lon < 121.0 and 23.8 < lat < 24.1  # central Taiwan


def test_tdx_cctv_and_news_mapping():
    cams = tdx.map_cctv(tdx.SAMPLE_CCTV, "南投縣", "highway")
    assert len(cams) == 1 and cams[0]["properties"]["image_url"].endswith("14a018.jpg") and cams[0]["properties"]["road"] == "台14甲線"
    news = tdx.map_news(tdx.SAMPLE_NEWS, "南投縣", "highway")
    assert len(news) == 1 and news[0]["properties"]["status"] == "closure" and news[0]["properties"]["indicative"] is True
    assert tdx.map_news(tdx.SAMPLE_NEWS, "南投縣", "city")  # city feed is kept verbatim
    assert tdx._city("南投縣") == "NantouCounty" and tdx._city("台中市") == "Taichung"


def test_tdx_is_disabled_without_credentials(monkeypatch):
    from app.core.config import settings
    from app.connectors.base import ConnectorDisabled
    import pytest

    monkeypatch.setattr(settings, "TDX_CLIENT_ID", "")
    monkeypatch.setattr(settings, "TDX_CLIENT_SECRET", "")
    with pytest.raises(ConnectorDisabled):
        tdx.fetch_road_traffic("南投縣")


def test_population_aggregates_to_towns():
    towns = moi_population.aggregate_towns(moi_population.SAMPLE_ROWS, "南投縣")
    assert [t["town"] for t in towns] == ["埔里鎮", "仁愛鄉"]
    renai = next(t for t in towns if t["town"] == "仁愛鄉")
    assert renai["population"] == 3300 and renai["villages"] == 2 and renai["indigenous_mountain"] == 2160
    feats = moi_population.map_population(moi_population.SAMPLE_ROWS, "南投縣", "11506")
    assert len(feats) == 2 and abs(sum(f["properties"]["share"] for f in feats) - 1) < 0.01
    assert feats[0]["properties"]["county_population"] == 6700
    assert moi_population.roc_months(__import__("datetime").date(2026, 8, 22))[:2] == ["11508", "11507"]


def test_taipower_outages_by_town():
    feats = taipower.map_outages(taipower.SAMPLE_ROWS, "南投縣")
    assert len(feats) == 1 and feats[0]["properties"]["town"] == "埔里鎮" and feats[0]["properties"]["count"] == 2
    assert feats[0]["properties"]["items"][0]["work"] == "改良工程"
    assert taipower.map_outages(taipower.SAMPLE_ROWS, None) == []


def test_wra_reservoirs_join_latest_reading():
    feats = wra.map_reservoirs(wra.SAMPLE_RESERVOIR_BASIC, wra.SAMPLE_RESERVOIR_REALTIME, "南投縣")
    by = {f["properties"]["name"]: f["properties"] for f in feats}
    assert set(by) == {"霧社水庫", "日月潭水庫"}
    assert by["霧社水庫"]["status"] == "releasing" and by["霧社水庫"]["storage_pct"] == 95.9
    assert by["日月潭水庫"]["effective_storage"] == 9800.0  # newest observation wins
    assert by["日月潭水庫"]["town"] == "魚池鄉" and by["日月潭水庫"]["indicative"] is True


def test_cwa_radar_product_parsing(monkeypatch):
    prod = cwa.radar_product(cwa.SAMPLE_RADAR_FILE)
    assert prod["url"].endswith("O-A0058-005.png") and prod["stamp"] == "202608221200"
    assert prod["bounds"] == (115.0, 17.75, 126.5, 29.25)
    from app.core.config import settings
    from app.connectors.base import ConnectorDisabled
    import pytest

    monkeypatch.setattr(settings, "CWA_API_KEY", "")
    with pytest.raises(ConnectorDisabled):
        cwa.fetch_radar_frames()


def test_layers_are_registered():
    from app.services import official_data_service as ods
    from app.modules import registry

    for key in ("radar", "debris_flow", "landslide_zone", "road_traffic", "reservoir", "population", "power_outage"):
        assert key in ods.OFFICIAL_LAYERS and registry.layer_by_key(key) is not None
    ids = {c["id"] for c in ods.connector_statuses()}
    assert {"ardswc_connector", "tdx_connector", "moi_population_connector", "taipower_connector"} <= ids


# ══ bundled debris-flow survey and the state of the live alerts ══
@pytest.fixture
def ardswc_source(tmp_path, monkeypatch):
    """data.moa.gov.tw does not answer; the alert source answers ``alerts``."""
    state = {"alerts": httpx.Response(200, json={"errorMessage": "目前無警戒"}), "downloads": 0, "feed": httpx.Response(503),
             "bulletin": httpx.Response(503), "ncdr": []}

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "ls.ardswc.gov.tw":
            return state["alerts"]
        if request.url.host == "alerts.ncdr.nat.gov.tw":
            state["ncdr"].append(request.url.path)
            return state["feed"] if "RssAtomFeed" in request.url.path else state["bulletin"]
        state["downloads"] += 1
        raise httpx.ConnectTimeout("no route", request=request)

    monkeypatch.setattr(base, "_transport", httpx.MockTransport(handler))
    monkeypatch.setattr(settings, "MEDIA_ROOT", str(tmp_path / "media"))
    monkeypatch.setattr(ardswc, "_shape_cache", {})
    monkeypatch.setattr(ncdr, "_bulletin_cache", None)
    return state


def test_bundled_survey_is_used_when_the_download_site_cannot_be_reached(ardswc_source):
    feats = ardswc.fetch_debris_flow("南投縣")
    streams = [f for f in feats if f["properties"]["kind"] == "stream"]
    assert len(streams) > 200 and any(f["properties"]["kind"] == "impact" for f in feats)
    # "year" is when each stream was designated: the newest one is the survey year
    assert max(int(f["properties"]["year"]) for f in streams) == ardswc.BUNDLED_YEAR
    assert all(120.4 < lon < 121.5 and 23.3 < lat < 24.4 for f in streams for lon, lat in f["coordinates"])
    assert ardswc.fetch_landslide_zones("南投縣")
    assert feats.note is None  # the source said there is no alert: nothing to warn about
    asked = ardswc_source["downloads"]
    ardswc.fetch_debris_flow("南投縣")
    assert asked == 3 and ardswc_source["downloads"] == 3  # not retried on every refresh


def test_live_alert_is_joined_to_the_bundled_stream(ardswc_source):
    stream = next(f for f in ardswc.fetch_debris_flow("南投縣") if f["properties"]["kind"] == "stream")
    no = stream["properties"]["debris_no"]
    ardswc_source["alerts"] = httpx.Response(200, json=[
        {"AlertType": "D", "DebrisNo": no, "County": "南投縣", "Town": stream["properties"]["town"], "AlertLevel": "r",
         "LastUpdateDate": "2026-12-28 12:00"}])
    hit = [f for f in ardswc.fetch_debris_flow("南投縣") if f["properties"].get("alert") == "red"]
    assert any(f["properties"]["debris_no"] == no and f["properties"]["severity"] == "critical" for f in hit)


@pytest.mark.parametrize("answer", [
    httpx.Response(503), httpx.Response(200, text="<html>維護中</html>"),
    httpx.Response(200, json={"errorMessage": "系統錯誤"}), httpx.Response(200, json={}),
])
def test_missing_alerts_are_said_and_never_read_as_no_alert(ardswc_source, answer):
    ardswc_source["alerts"] = answer
    value = official_data_service._fetch_layer("debris_flow", "南投縣", [])
    assert value["status"] == "ok" and value["count"] > 200
    assert value["detail"] == ardswc.ALERTS_UNAVAILABLE
    assert public._public_layer_view(value)["detail"] == ardswc.ALERTS_UNAVAILABLE  # citizens see it too
    ardswc_source["alerts"] = httpx.Response(200, json={"errorMessage": "目前無警戒"})
    assert official_data_service._fetch_layer("debris_flow", "南投縣", [])["detail"] is None


def test_without_a_bundled_copy_the_failure_is_reported(ardswc_source, tmp_path, monkeypatch):
    monkeypatch.setattr(ardswc, "BUNDLED_DIR", tmp_path / "none")
    assert official_data_service._fetch_layer("debris_flow", "南投縣", [])["status"] == "unavailable"


# ══ NCDR stand-in for the alerts (structure of the real bulletins of 2026-10-22…24) ══
_TW = timezone(timedelta(hours=8))
_NOW = datetime(2026, 10, 24, 8, 0, tzinfo=_TW)


def _info(county, colour, streams="", zones="", *, clear=False, expires=_NOW + timedelta(hours=3), areas=()):
    kind, severity = ("AllClear", "Unknown") if clear else ("Evacuate", "Extreme") if colour == "紅色" else ("Prepare", "Moderate")
    headline = f"{county}解除土石流{colour}警戒" if clear else f"{county}土石流及大規模崩塌{colour}警戒"
    params = {"severity_level": f"{colour}警戒", "alert_color": colour, "debrisID": streams, "LandslideID": zones}
    return (f"<info><event>土石流及大規模崩塌</event><responseType>{kind}</responseType><severity>{severity}</severity>"
            f"<expires>{expires.isoformat()}</expires><headline>{headline}</headline>"
            + "".join(f"<parameter><valueName>{k}</valueName><value>{v}</value></parameter>" for k, v in params.items())
            + "".join(f"<area><areaDesc>{a}</areaDesc></area>" for a in (areas or (f"{county}仁愛鄉親愛村",))) + "</info>")


def _bulletin(*infos, sent=_NOW, status="Actual", msg="Alert"):
    return (f'<?xml version="1.0" encoding="utf-8"?><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2"><status>{status}</status>'
            f"<sent>{sent.isoformat()}</sent><msgType>{msg}</msgType>{''.join(infos)}</alert>")


def _feed(*entries):
    body = "".join(f'<entry><updated>{at}</updated><link rel="alternate" href="{href}"/><cap:status>{status}</cap:status></entry>'
                   for at, href, status in entries)
    return ('<?xml version="1.0" encoding="UTF-8"?><feed xmlns="http://www.w3.org/2005/Atom" '
            f'xmlns:cap="urn:oasis:names:tc:emergency:cap:1.1">{body}</feed>')


def test_bulletin_levels_all_clear_and_expiry():
    rows = ncdr.map_debris_bulletin(_bulletin(
        _info("南投縣", "紅色", "投縣DF001"), _info("南投縣", "黃色", "投縣DF002,投縣DF003", "投縣LL001"),
        _info("新竹縣", "黃色", clear=True)), now=_NOW)
    streams, zones = ardswc.index_alerts(rows)
    assert {k: v["alert"] for k, v in streams.items()} == {"投縣DF001": "red", "投縣DF002": "yellow", "投縣DF003": "yellow"}
    assert zones["投縣LL001"]["alert"] == "yellow" and {r["County"] for r in rows} == {"南投縣"}
    text = _bulletin(_info("南投縣", "黃色", "投縣DF001", expires=_NOW))
    assert ncdr.map_debris_bulletin(text, now=_NOW + timedelta(minutes=30))  # the next one is only late
    assert ncdr.map_debris_bulletin(text, now=_NOW + timedelta(hours=2)) == []


def test_bulletin_without_numbers_still_marks_the_townships():
    rows = ncdr.map_debris_bulletin(_bulletin(_info("南投縣", "紅色", areas=("南投縣仁愛鄉親愛村", "南投縣信義鄉神木村"))), now=_NOW)
    points = ardswc.map_alert_points(rows, "南投縣")
    assert {p["properties"]["town"] for p in points} == {"仁愛鄉", "信義鄉"} and all(p["properties"]["alert"] == "red" for p in points)


@pytest.mark.parametrize("text", [
    "<html>", _bulletin(), _bulletin(_info("南投縣", "紅色", "投縣DF001"), status="Exercise"),
    _bulletin(_info("南投縣", "紅色", "投縣DF001"), msg="Cancel"),
    '<!DOCTYPE a [<!ENTITY x "y">]><alert xmlns="urn:oasis:names:tc:emergency:cap:1.2">&x;</alert>',
])
def test_unusable_bulletin_is_an_error_not_an_empty_answer(text):
    with pytest.raises(ConnectorError):
        ncdr.map_debris_bulletin(text, now=_NOW)


def test_newest_real_bulletin_is_chosen_whatever_the_order():
    b = "https://alerts.ncdr.nat.gov.tw/Capstorage/"
    feed = _feed(("2026-10-24T06:30:00+08:00", b + "1.cap", "Actual"), ("2026-10-24T09:30:00+08:00", b + "2.cap", "Actual"),
                 ("2026-10-24T07:30:00+08:00", b + "3.cap", "Actual"), ("2026-10-24T10:00:00+08:00", b + "4.cap", "Exercise"))
    assert ncdr.latest_bulletin_url(feed) == b + "2.cap"
    assert ncdr.latest_bulletin_url(_feed()) is None
    with pytest.raises(ConnectorError):
        ncdr.latest_bulletin_url("<WarningMessage><Warning>限制存取間隔時間為3秒</Warning></WarningMessage>")


def test_ncdr_stands_in_when_the_alert_api_refuses(ardswc_source):
    ardswc_source["alerts"] = httpx.Response(403)
    now = datetime.now(_TW)
    ardswc_source["feed"] = httpx.Response(200, text=_feed((now.isoformat(), "https://alerts.ncdr.nat.gov.tw/Capstorage/x.cap", "Actual")))
    ardswc_source["bulletin"] = httpx.Response(200, text=_bulletin(
        _info("南投縣", "紅色", "投縣DF001", expires=now + timedelta(hours=3)), sent=now))
    value = official_data_service._fetch_layer("debris_flow", "南投縣", [])
    assert value["status"] == "ok" and value["detail"] is None and "國家災害防救科技中心" in value["attribution"]
    red = {f["properties"]["debris_no"] for f in value["features"] if f["properties"].get("alert") == "red"}
    assert red == {"投縣DF001"}
    # the second layer reuses the answer: the feed refuses two requests within 3 seconds
    assert official_data_service._fetch_layer("landslide_zone", "南投縣", [])["detail"] is None
    assert len(ardswc_source["ncdr"]) == 2


def test_ncdr_is_not_asked_while_the_alert_api_answers(ardswc_source):
    assert ardswc.fetch_debris_flow("南投縣").note is None and ardswc_source["ncdr"] == []


def test_a_bulletin_address_on_another_host_is_refused(ardswc_source):
    ardswc_source["alerts"] = httpx.Response(403)
    ardswc_source["feed"] = httpx.Response(200, text=_feed(("2026-10-24T06:30:00+08:00", "https://169.254.169.254/x.cap", "Actual")))
    assert ardswc.fetch_debris_flow("南投縣").note == ardswc.ALERTS_UNAVAILABLE
    assert len(ardswc_source["ncdr"]) == 1
