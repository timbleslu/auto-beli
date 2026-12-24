import json
import zipfile
from datetime import date
from pathlib import Path

from beli_tool.maps_collector import collect_maps

FIXTURES = Path(__file__).parent / "fixtures"


def test_collect_maps_reads_titles_and_skips_blank():
    places = collect_maps(FIXTURES)
    names = [p.name for p in places]
    assert "Tatiana by Kwame Onwuachi" in names
    assert "Dhamaka" in names
    assert len(places) == 2  # blank-title row skipped
    assert all(p.source == "maps" for p in places)
    assert places[0].source_list == "Want to go"


def test_collect_maps_handles_utf8_bom(tmp_path):
    csv_path = tmp_path / "Faves.csv"
    csv_path.write_text("Title,Note,URL\nLilia,,u\n", encoding="utf-8-sig")
    places = collect_maps(tmp_path)
    assert [p.name for p in places] == ["Lilia"]
    assert places[0].source_list == "Faves"


def _zip(path, files):
    with zipfile.ZipFile(path, "w") as z:
        for name, text in files.items():
            z.writestr(name, text)


STARRED = json.dumps({"type": "FeatureCollection", "features": [
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [-73.9524, 40.7175]},
     "properties": {"date": "2026-04-10T01:02:03Z", "google_maps_url": "http://maps.google.com/?cid=9",
                    "location": {"name": "Lilia", "address": "567 Union Ave, Brooklyn"}}},
    {"type": "Feature", "geometry": {"type": "Point", "coordinates": [0, 0]},  # older key names
     "properties": {"Published": "2020-01-02T00:00:00Z", "Title": "Old Star"}},
    {"type": "Feature", "geometry": None, "properties": {}},
]})


def test_reads_a_takeout_zip_without_unpacking(tmp_path):
    _zip(tmp_path / "takeout-1.zip", {
        "Takeout/Saved/Want to go.csv": "Title,Note,URL\nDhamaka,,https://maps.google.com/?cid=2\n",
        "Takeout/Maps (your places)/Saved Places.json": STARRED,
        "Takeout/YouTube/history.csv": "Title,URL\nNot a place,https://youtube.com\n",
    })
    (tmp_path / "half-downloaded.zip").write_bytes(b"PK\x03\x04nope")
    places = {p.name: p for p in collect_maps(tmp_path)}
    assert set(places) == {"Dhamaka", "Lilia", "Old Star"}
    lilia = places["Lilia"]
    assert (lilia.lat, lilia.lon, lilia.saved_from) == (40.7175, -73.9524, date(2026, 4, 10))
    assert lilia.source_list == "Starred"
    assert places["Old Star"].lat is None  # 0,0 is Google's "no position"
    assert places["Dhamaka"].saved_from is None  # list CSVs carry no date


def test_list_description_above_the_header_is_not_the_header(tmp_path):
    (tmp_path / "Date night.csv").write_text('"Places, with candles"\n\nTitle,Note,URL\nLilia,,\n')
    assert [p.name for p in collect_maps(tmp_path)] == ["Lilia"]


def test_saved_web_pages_are_not_places(tmp_path):
    (tmp_path / "Reading.csv").write_text("Title,Note,URL\nAn article,,https://example.com/a\n")
    assert collect_maps(tmp_path) == []
