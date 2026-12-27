"""Regenerate app/data/county_boundaries.json from the official county SHP.

Source: 內政部國土測繪中心 直轄市、縣市界線(TWD97經緯度), data.gov.tw dataset 7442.

    python scripts/derive_county_boundaries.py <downloaded.zip> <version, e.g. 1140318>

The outline is simplified (about 100 m) and coordinates keep 4 decimals: it
answers "is this position in the county", with the 500 m margin of
``geo.outside_county``. It is not a map of the boundary."""
from __future__ import annotations

import io
import json
import sys
import zipfile
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

import shapefile  # noqa: E402  (pyshp)

from app.utils.geo import normalize_admin, simplify_line  # noqa: E402

TARGET = Path(__file__).resolve().parents[1] / "app" / "data" / "county_boundaries.json"


def main(archive: str, version: str) -> None:
    with zipfile.ZipFile(archive) as z:
        base = next(n for n in z.namelist() if n.lower().endswith(".shp"))[:-4]
        reader = shapefile.Reader(shp=io.BytesIO(z.read(base + ".shp")), dbf=io.BytesIO(z.read(base + ".dbf")), encoding="utf-8")
    counties: dict[str, list] = {}
    for item in reader.iterShapeRecords():
        points, starts = item.shape.points, [*item.shape.parts, len(item.shape.points)]
        rings = []
        for a, b in zip(starts[:-1], starts[1:]):
            ring = [[x, y] for x, y in points[a:b]]
            # split in two: a closed ring has no distinct end points to simplify between
            half = len(ring) // 2
            thin = simplify_line(ring[:half + 1], 0.001, 100_000)[:-1] + simplify_line(ring[half:], 0.001, 100_000)
            thin = [[round(x, 4), round(y, 4)] for x, y in thin]
            if len(thin) >= 4:  # smaller than the simplification itself: a reef
                rings.append(thin)
        rings.sort(key=len, reverse=True)
        counties[normalize_admin(item.record["COUNTYNAME"])] = rings
    lines = ",\n".join(f"{json.dumps(k, ensure_ascii=False)}:{json.dumps(counties[k], separators=(',', ':'))}" for k in sorted(counties))
    source = f"內政部國土測繪中心 直轄市、縣市界線（{version}），data.gov.tw/dataset/7442，政府資料開放授權條款－第1版；已簡化"
    TARGET.write_text(f'{{"source":{json.dumps(source, ensure_ascii=False)},\n"counties":{{\n{lines}\n}}}}\n', encoding="utf-8", newline="\n")
    print({k: sum(map(len, v)) for k, v in counties.items()}, TARGET.stat().st_size)


if __name__ == "__main__":
    main(*sys.argv[1:3])
