from __future__ import annotations

import csv
import io
import json
import logging
import zipfile
from collections.abc import Iterator
from datetime import date, datetime
from pathlib import Path, PurePosixPath

from beli_tool.models import RawPlace

log = logging.getLogger(__name__)

_STARRED = "Saved Places.json"


def collect_maps(saved_dir: str | Path) -> list[RawPlace]:
    """Read every saved place in the inbox.

    Accepts what Takeout hands out, without unpacking: the .zip itself, loose
    list CSVs, or a loose "Saved Places.json" (starred places, the only file
    that carries a save date).
    """
    places: dict[tuple, RawPlace] = {}
    # Oldest export first, so each save keeps the date it first appeared.
    for exported, name, text in sorted(_exports(Path(saved_dir))):
        try:
            found = _parse_starred(text) if name.endswith(".json") else _parse_csv(name, text)
        except (ValueError, csv.Error) as e:
            log.warning("skipped unreadable export %s: %s", name, e)
            continue
        for p in found:
            p.exported = exported
            places.setdefault((p.source_list, p.name, p.url), p)
    return list(places.values())


def _exports(saved_dir: Path) -> Iterator[tuple[date, str, str]]:
    """Yield (export date, filename, text) for each list file, loose or zipped."""
    for path in sorted(saved_dir.glob("*")):
        if path.suffix.lower() == ".csv" or path.name == _STARRED:
            text = path.read_text(encoding="utf-8-sig", errors="replace")
            yield _modified(path), path.name, text
        elif path.suffix.lower() == ".zip":
            try:
                with zipfile.ZipFile(path) as z:
                    for info in z.infolist():
                        p = PurePosixPath(info.filename)
                        # Takeout zips hold many CSVs; only Saved/ has lists.
                        if p.name == _STARRED or (
                            p.suffix.lower() == ".csv" and p.parent.name == "Saved"
                        ):
                            text = z.read(info).decode("utf-8-sig", errors="replace")
                            yield _modified(path), p.name, text
            except zipfile.BadZipFile:  # still downloading, or truncated
                log.warning("skipped unreadable zip %s", path.name)


def _modified(path: Path) -> date:
    return date.fromtimestamp(path.stat().st_mtime)


def _parse_csv(filename: str, text: str) -> list[RawPlace]:
    # A list with a description puts it above the header, then a blank line.
    rows = list(csv.reader(io.StringIO(text)))
    start = next((i for i, row in enumerate(rows) if "Title" in row), None)
    if start is None:
        return []
    out = []
    for values in rows[start + 1 :]:
        row = dict(zip(rows[start], values))
        title = (row.get("Title") or "").strip()
        url = (row.get("URL") or "").strip() or None
        if not title or (url and url.startswith("http") and "map" not in url):
            continue  # Saved/ also holds saved web pages and images
        out.append(
            RawPlace(source="maps", name=title, source_list=Path(filename).stem, url=url)
        )
    return out


def _parse_starred(text: str) -> list[RawPlace]:
    """Starred places, GeoJSON. Reads the current key names and the older ones."""
    out = []
    for feature in json.loads(text).get("features", []):
        props = feature.get("properties") or {}
        loc = props.get("location") or props.get("Location") or {}
        name = loc.get("name") or loc.get("Business Name") or props.get("Title")
        if not name:
            continue
        lon, lat = ((feature.get("geometry") or {}).get("coordinates") or [None, None])[:2]
        if not lat and not lon:  # Google writes 0,0 when it has no position
            lat = lon = None
        saved = _iso_date(props.get("date") or props.get("Published"))
        out.append(
            RawPlace(
                source="maps",
                name=name,
                address=loc.get("address") or loc.get("Address"),
                lat=lat,
                lon=lon,
                source_list="Starred",
                url=props.get("google_maps_url") or props.get("Google Maps URL"),
                saved_from=saved,
                saved_to=saved,
            )
        )
    return out


def _iso_date(value: str | None) -> date | None:
    try:
        return datetime.fromisoformat(value).date() if value else None
    except ValueError:
        return None
