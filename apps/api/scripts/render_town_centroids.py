"""Render ``app/utils/town_centroids.py`` from the derived JSON.

Developer tool, not part of the running service. Both locations are fixed
(nothing is taken from the command line):

    scripts/out/town_centroids.json  →  app/utils/town_centroids.py

The JSON comes from a file downloaded from the Internet, and the result is a
Python module the API imports — so no value is pasted into the source as it
is. Names must be plain CJK place names and are written as escaped string
literals; coordinates must be numbers inside Taiwan's extent and are written
as float literals. Anything else stops the script.
"""
from __future__ import annotations

import json
import pathlib
import re

API_DIR = pathlib.Path(__file__).resolve().parents[1]
SOURCE = API_DIR / "scripts" / "out" / "town_centroids.json"
TARGET = API_DIR / "app" / "utils" / "town_centroids.py"

HEADER = '''"""台灣 368 個鄉鎮市區的代表點（generated — do not edit by hand）。

來源：內政部消防署「避難收容處所點位檔」(data.gov.tw dataset 73242)。
每個鄉鎮市區取該轄內所有收容處所座標的**中位數**——中位數而非平均數，
單一筆打錯的座標就無法把代表點拉走。收容處所一定位於有人居住的陸地上，
所以這些點必然落在該鄉鎮的可居住區域內，比幾何形心更適合用來定位。

這不是權威的行政區形心，也不能當作地理編碼結果使用；它的用途是
「把一個點歸到最近的鄉鎮」以及「在該鄉鎮附近放一個點」。

重新產生：
    cd apps/api && python scripts/derive_town_centroids.py
    python scripts/render_town_centroids.py
"""
from __future__ import annotations

# {縣市: {鄉鎮市區: (lat, lon)}}
TOWN_CENTROIDS: dict[str, dict[str, tuple[float, float]]] = {'''

# a county / township name: CJK ideographs only, nothing that could end a string
_NAME = re.compile(r"[一-鿿]{2,12}")


def _name(value: object) -> str:
    if not isinstance(value, str) or not _NAME.fullmatch(value):
        raise SystemExit(f"unexpected place name in the source data: {value!r}")
    # json.dumps escapes quotes and back-slashes; the result is also a valid
    # Python string literal for the characters the pattern allows
    return json.dumps(value, ensure_ascii=False)


def _coordinate(value: object, low: float, high: float) -> str:
    if isinstance(value, bool) or not isinstance(value, (int, float)) or not low <= float(value) <= high:
        raise SystemExit(f"unexpected coordinate in the source data: {value!r}")
    return repr(float(value))


def render(data: dict) -> tuple[str, int]:
    """→ (module source, number of townships)."""
    if not isinstance(data, dict):
        raise SystemExit("the source data is not a {county: {town: [lat, lon, n]}} object")
    lines = [HEADER]
    total = 0
    for county in sorted(data):
        towns = data[county]
        if not isinstance(towns, dict):
            raise SystemExit(f"unexpected entry for {county!r}")
        lines.append(f"    {_name(county)}: {{")
        for town in sorted(towns):
            entry = towns[town]
            if not isinstance(entry, (list, tuple)) or len(entry) < 2:
                raise SystemExit(f"unexpected entry for {town!r}")
            lines.append(f"        {_name(town)}: ({_coordinate(entry[0], 21.5, 26.5)}, "
                         f"{_coordinate(entry[1], 118.0, 122.5)}),")
            total += 1
        lines.append("    },")
    lines.append("}")
    lines.append("")
    return "\n".join(lines), total


def main() -> int:
    with open(SOURCE, encoding="utf-8") as handle:
        data = json.load(handle)
    source, total = render(data)
    compile(source, str(TARGET), "exec")  # must at least be valid Python before it replaces the module
    with open(TARGET, "w", encoding="utf-8") as handle:
        handle.write(source)
    print("wrote", TARGET, "townships:", total)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
