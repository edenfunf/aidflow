"""Derive township anchor points from the MOI shelter open-data CSV.

Developer tool, not part of the running service (the image does not contain
this directory). Run from apps/api with the project's virtualenv:

    python scripts/derive_town_centroids.py

Writes ``scripts/out/town_centroids.json``: {county: {town: [lat, lon, n]}}.
The output location is fixed — the script takes no path from the command line.
"""
from __future__ import annotations

import collections
import csv
import io
import json
import pathlib
import statistics
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parents[1]))

from app.connectors.base import http_get  # noqa: E402
from app.core.config import settings  # noqa: E402

OUTPUT = pathlib.Path(__file__).resolve().parent / "out" / "town_centroids.json"
MAX_CSV_BYTES = 20 * 1024 * 1024


def norm(value: str | None) -> str:
    return (value or "").replace("臺", "台").strip()


def split_admin(value: str | None) -> tuple[str, str]:
    v = norm(value)
    for i, ch in enumerate(v):
        if ch in "縣市" and i >= 1:
            return v[: i + 1], v[i + 1:]
    return v, ""


def point(row: dict) -> tuple[float, float] | None:
    """(lat, lon) of a row, or None when it has no usable coordinates."""
    try:
        lat, lon = float(row.get("緯度") or ""), float(row.get("經度") or "")
    except ValueError:
        return None  # an empty or mistyped coordinate: the row is not counted
    if not (21.5 <= lat <= 26.5 and 118.0 <= lon <= 122.5):
        return None
    return lat, lon


def derive(rows: list[dict]) -> dict[str, dict[str, list]]:
    buckets: dict[tuple[str, str], list[tuple[float, float]]] = collections.defaultdict(list)
    for row in rows:
        county, town = split_admin(row.get("縣市及鄉鎮市區"))
        where = point(row)
        if county and town and where is not None:
            buckets[(county, town)].append(where)
    out: dict[str, dict[str, list]] = collections.defaultdict(dict)
    for (county, town), pts in sorted(buckets.items()):
        # median, not mean: immune to a single mis-keyed coordinate
        out[county][town] = [round(statistics.median(p[0] for p in pts), 4),
                             round(statistics.median(p[1] for p in pts), 4), len(pts)]
    return out


def main() -> int:
    resp = http_get(settings.MOI_SHELTER_CSV_URL, timeout=180, max_bytes=MAX_CSV_BYTES)
    text = resp.content.decode("utf-8-sig", errors="replace")
    rows = list(csv.DictReader(io.StringIO(text)))
    print("rows:", len(rows), file=sys.stderr)
    out = derive(rows)
    OUTPUT.parent.mkdir(parents=True, exist_ok=True)
    with open(OUTPUT, "w", encoding="utf-8") as handle:
        json.dump(out, handle, ensure_ascii=False, indent=1)
    print("counties:", len(out), "townships:", sum(len(v) for v in out.values()), file=sys.stderr)
    print("wrote", OUTPUT, file=sys.stderr)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
