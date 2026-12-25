from __future__ import annotations

import logging
import sqlite3
import threading
from concurrent.futures import ThreadPoolExecutor
from math import cos, radians
from pathlib import Path

import pyarrow as pa
import pyarrow.fs as pafs
import pyarrow.parquet as pq

from beli_tool.clustering import haversine_m
from beli_tool.matcher import _norm, has_words

log = logging.getLogger(__name__)

_ROOT = "overturemaps-us-west-2/release"
_THEME = "theme=places/type=place"
# A release stays online for about two months, and restaurants change.
_REFRESH_DAYS = 30
_MIN_CONFIDENCE = 0.4  # Overture's own estimate that the place exists
_WORKERS = 8
_FIND_M = 25_000  # searching by name goes as far as this
_COLUMNS = [
    "id", "names.primary", "confidence", "taxonomy.hierarchy", "addresses",
    "bbox.xmin", "bbox.ymin",
]
_SCHEMA = """
CREATE TABLE IF NOT EXISTS release (name TEXT, ts TEXT DEFAULT (datetime('now')));
CREATE TABLE IF NOT EXISTS chunks (
    file TEXT, grp INTEGER, west REAL, south REAL, east REAL, north REAL,
    loaded INTEGER DEFAULT 0, PRIMARY KEY (file, grp)
);
CREATE TABLE IF NOT EXISTS places (
    id TEXT PRIMARY KEY, name TEXT, address TEXT, confidence REAL, lat REAL, lon REAL
);
CREATE INDEX IF NOT EXISTS places_lat ON places (lat);
"""


class OvertureClient:
    """Restaurants from Overture Maps, a free public dataset of the world's places.

    The dataset is a few thousand chunks, each covering one area, of which only
    the ones under your photos are downloaded, once. Lookups then run on this
    Mac: no key, no rate limit, and no photo location leaves it.

    Answers in the same shape as PlacesClient, so matcher.py can't tell them
    apart. `names` is asked for text searches, which only a Google Maps export
    needs.
    """

    local = True  # lookups cost nothing, so every visit can be matched

    def __init__(self, path: str | Path = ":memory:", names=None, filesystem=None, root: str = _ROOT):
        self._names = names
        self._fs = filesystem
        self._root = root
        self._lock = threading.Lock()
        self.problem: str | None = None  # set when places couldn't be downloaded
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.executescript(_SCHEMA)

    def text_search(self, query: str) -> list[dict]:
        return self._names.text_search(query) if self._names else []

    def prefetch_nearby(self, points: list[tuple[float, float]], radius_m: int = 60) -> None:
        """Download the areas around these points that aren't here yet.

        Never raises: without the download, saved places can still be matched.
        """
        self.problem = None
        try:
            with self._lock:
                self._download(points, radius_m)
        except (OSError, pa.ArrowException) as e:
            log.error("overture: %s: %s", type(e).__name__, e)
            self.problem = "Couldn't download the list of restaurants"

    def nearby_food(self, lat: float, lon: float, radius_m: int = 60) -> list[dict]:
        dlat, dlon = _reach(lat, radius_m)
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name, address, lat, lon FROM places "
                "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ? ORDER BY confidence DESC",
                (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
            ).fetchall()
        kept: list[tuple] = []
        words: list[set[str]] = []
        for row in rows:
            if haversine_m(lat, lon, *row[3:]) > radius_m:
                continue
            # The same place is often listed twice; the surer entry came first.
            name = set(_norm(row[1]).split())
            if any(name <= other or other <= name for other in words):
                continue
            kept.append(row)
            words.append(name)
        return [_result(*row) for row in kept]

    def find_food(self, text: str, lat: float, lon: float) -> list[dict]:
        """Places with this name around here, as far as the area was downloaded."""
        dlat, dlon = _reach(lat, _FIND_M)
        with self._lock:
            rows = self._db.execute(
                "SELECT id, name, address, lat, lon FROM places "
                "WHERE lat BETWEEN ? AND ? AND lon BETWEEN ? AND ?",
                (lat - dlat, lat + dlat, lon - dlon, lon + dlon),
            ).fetchall()
        return [_result(*row) for row in rows if has_words(text, row[1])]

    # ---- downloading ----

    def _download(self, points, radius_m) -> None:
        if not points or (self._has_index() and not self._missing(points, radius_m)):
            return
        fresh = self._db.execute(
            "SELECT 1 FROM release WHERE ts > datetime('now', ?)", (f"-{_REFRESH_DAYS} days",)
        ).fetchone()
        if not fresh:
            self._read_index()
        missing = self._missing(points, radius_m)
        with ThreadPoolExecutor(_WORKERS) as pool:
            for chunk, places in zip(missing, pool.map(self._read_chunk, missing)):
                with self._db:  # one at a time, so an interrupted download resumes
                    self._db.executemany("INSERT OR REPLACE INTO places VALUES (?,?,?,?,?,?)", places)
                    self._db.execute("UPDATE chunks SET loaded = 1 WHERE file = ? AND grp = ?", chunk)

    def _has_index(self) -> bool:
        return self._db.execute("SELECT 1 FROM chunks LIMIT 1").fetchone() is not None

    def _missing(self, points, radius_m) -> list[tuple[str, int]]:
        chunks = self._db.execute(
            "SELECT file, grp, west, south, east, north FROM chunks WHERE loaded = 0"
        ).fetchall()
        # Visits cluster in a few neighbourhoods: check each ~100 m square once.
        spots = {(round(lat, 3), round(lon, 3)) for lat, lon in points}
        out = set()
        for lat, lon in spots:
            dlat, dlon = _reach(lat, radius_m + 80)  # 80 m covers the rounding
            out.update(
                (file, grp) for file, grp, w, s, e, n in chunks
                if w <= lon + dlon and e >= lon - dlon and s <= lat + dlat and n >= lat - dlat
            )
        return sorted(out)

    def _files(self):
        if self._fs is None:
            self._fs = pafs.S3FileSystem(
                anonymous=True, region="us-west-2", connect_timeout=10, request_timeout=60
            )
        return self._fs

    def _read_index(self) -> None:
        """Start over from the newest release: which chunk covers which area."""
        files = self._files()
        release = max(
            f.base_name for f in files.get_file_info(pafs.FileSelector(self._root))
            if f.type == pafs.FileType.Directory
        )
        folder = f"{self._root}/{release}/{_THEME}"
        paths = [f.path for f in files.get_file_info(pafs.FileSelector(folder)) if f.is_file]
        with ThreadPoolExecutor(_WORKERS) as pool:
            chunks = [c for found in pool.map(self._read_bounds, paths) for c in found]
        with self._db:
            for table in ("release", "chunks", "places"):
                self._db.execute(f"DELETE FROM {table}")
            self._db.execute("INSERT INTO release (name) VALUES (?)", (release,))
            self._db.executemany(
                "INSERT INTO chunks (file, grp, west, south, east, north) VALUES (?,?,?,?,?,?)", chunks
            )
        log.info("overture: release %s, %d chunks", release, len(chunks))

    def _read_bounds(self, path: str) -> list[tuple]:
        meta = pq.read_metadata(path, filesystem=self._files())
        names = [meta.schema.column(i).path for i in range(meta.num_columns)]
        west, south, east, north = (names.index(f"bbox.{k}") for k in ("xmin", "ymin", "xmax", "ymax"))
        out = []
        for g in range(meta.num_row_groups):
            stats = [meta.row_group(g).column(i).statistics for i in (west, south, east, north)]
            out.append((path, g, stats[0].min, stats[1].min, stats[2].max, stats[3].max))
        return out

    def _read_chunk(self, chunk: tuple[str, int]) -> list[tuple]:
        path, group = chunk
        table = pq.ParquetFile(path, filesystem=self._files(), pre_buffer=True)
        return [p for p in map(_place, table.read_row_group(group, columns=_COLUMNS).to_pylist()) if p]


def _reach(lat: float, radius_m: float) -> tuple[float, float]:
    """A distance in degrees of latitude and longitude."""
    return radius_m / 111_000, radius_m / (111_000 * max(cos(radians(lat)), 0.01))


def _result(id: str, name: str, address: str, lat: float, lon: float) -> dict:
    return {
        "place_id": f"overture:{id}", "name": name, "formatted_address": address,
        "vicinity": address, "types": ["food"], "geometry": {"location": {"lat": lat, "lng": lon}},
    }


def _place(row: dict) -> tuple | None:
    kinds = (row["taxonomy"] or {}).get("hierarchy") or []
    name = (row["names"] or {}).get("primary")
    if not name or kinds[:1] != ["food_and_drink"] or (row["confidence"] or 0) < _MIN_CONFIDENCE:
        return None
    where = (row["addresses"] or [{}])[0]
    address = ", ".join(x for x in (where.get("freeform"), where.get("locality")) if x)
    return row["id"], name, address, row["confidence"], row["bbox"]["ymin"], row["bbox"]["xmin"]

