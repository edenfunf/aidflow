"""A position outside the county: accepted, but never given one of its towns."""
from uuid import uuid4

import pytest

from app.utils import geo


# Reference points that are themselves wrong in the generated town list (checked
# against the unsimplified outline: 0.8 to 66 km outside). None is in 南投縣.
WRONG_REFERENCE_POINTS = {("桃園市", "新屋區"), ("澎湖縣", "望安鄉"), ("苗栗縣", "三義鄉"),
                          ("苗栗縣", "苑裡鎮"), ("金門縣", "金沙鎮")}


def test_every_county_has_an_outline_that_holds_its_own_towns():
    assert set(geo._county_outlines()) == set(geo.TOWN_CENTROIDS) == set(geo.COUNTY_CENTROIDS)
    wrong = {(county, town) for county, towns in geo.TOWN_CENTROIDS.items()
             for town, (lat, lon) in towns.items() if geo.outside_county(county, lat, lon)}
    assert wrong == WRONG_REFERENCE_POINTS


@pytest.mark.parametrize("name,lat,lon,outside", [
    ("台北", 25.0613, 121.6408, True), ("台中市區", 24.1477, 120.6736, True), ("彰化市", 24.0809, 120.5385, True),
    ("斗六", 23.7117, 120.5411, True), ("花蓮市", 23.9872, 121.6015, True), ("東京", 35.68, 139.76, True),
    ("南投縣政府", 23.9026, 120.6903, False), ("合歡山武嶺", 24.1371, 121.2757, False),
    ("塔塔加", 23.4870, 120.8840, False), ("清境", 24.0580, 121.1630, False),
])
def test_known_places(name, lat, lon, outside):
    assert geo.outside_county("南投縣", lat, lon) is outside


def test_positioning_error_at_the_border_is_not_outside():
    lon, lat = min(geo.county_boundary("南投縣")[0])  # the westernmost corner
    assert not geo.outside_county("南投縣", lat, lon - 0.004)  # about 400 m
    assert geo.outside_county("南投縣", lat, lon - 0.007)  # about 700 m


def test_unknown_county_has_no_outside():
    assert not geo.outside_county(None, 25.0, 121.5) and not geo.outside_county("某縣", 25.0, 121.5)
    assert geo.outside_county("臺北市", 23.9, 120.7) and geo.county_boundary("臺北市") == geo.county_boundary("台北市")


def _send(client, slug, **extra):
    r = client.post(f"/v1/public/platforms/{slug}/reports",
                    json={"category": "road_collapse", "client_key": str(uuid4()), **extra})
    assert r.status_code in (200, 201), r.text
    return r.json()


def test_report_from_outside_is_kept_without_a_town(client, platform):
    slug = platform["slug"]
    taipei = {"lat": 25.0613, "lon": 121.6408}
    first = _send(client, slug, **taipei)
    stored = client.get(f"/v1/reports/{first['report_id']}").json()["report"]
    assert stored["town"] is None and stored["lat"] == taipei["lat"]
    case_id = _send(client, slug, **taipei)["case_id"]
    case = client.get(f"/v1/cases/{case_id}").json()["case"]
    assert case["town"] is None and case["location_label"] == "位置待確認" and "鄉" not in case["title"]
    # a town the reporter chose is their own statement and stays
    named = _send(client, slug, lat=24.95, lon=121.2, town="埔里鎮")
    assert client.get(f"/v1/reports/{named['report_id']}").json()["report"]["town"] == "埔里鎮"
    inside = _send(client, slug, lat=24.075, lon=121.1709)
    assert client.get(f"/v1/reports/{inside['report_id']}").json()["report"]["town"] == "仁愛鄉"


def test_public_platform_carries_the_outline_but_the_list_does_not(client, platform):
    one = client.get(f"/v1/public/platforms/{platform['slug']}").json()
    assert one["county_boundary"] == geo.county_boundary("南投縣")
    assert all("county_boundary" not in p for p in client.get("/v1/public/platforms").json()["items"])
