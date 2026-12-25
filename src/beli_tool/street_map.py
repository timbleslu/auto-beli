from __future__ import annotations

import gzip
import json
import logging
import math
import threading
import time
from functools import lru_cache
from html import escape
from pathlib import Path

import pyarrow as pa
import pyarrow.fs as pafs
from pmtiles.reader import Reader

from beli_tool.vector_tile import features

log = logging.getLogger(__name__)

_ROOT = "overturemaps-extras-us-west-2/tiles"
_ZOOM = 14  # the most detailed there is; one tile is about 2 km across
_EXTENT = 4096
_WORLD = _EXTENT * 2**_ZOOM
_WIDTH = 360
_STRIP, _TALL = 150, 400  # heights: under the photos, and in place of them
_MARGIN_X = 44
_CLOSEST = 0.6  # metres per pixel; closer in there's nothing to recognise
_ROADS = {  # width in pixels; anything else (paths, driveways) is left out
    "motorway": 9, "trunk": 9, "primary": 9, "secondary": 8, "tertiary": 7,
    "residential": 6, "unclassified": 6, "living_street": 6, "pedestrian": 4,
}
_ROUGH_M = 60  # how far off a Timeline position typically is
_RETRY_S = 60  # don't hold every card up while offline


class StreetMap:
    """Small street maps for the cards, drawn on this Mac from Overture's tiles.

    Tiles are downloaded once per area, stripped to streets and buildings, and
    kept in `folder`. Without them the map still shows the photos and the place.
    """

    def __init__(self, folder: str | Path, filesystem=None, root: str = _ROOT):
        self._folder = Path(folder)
        self._fs = filesystem
        self._root = root
        self._lock = threading.Lock()  # two cards often want the same tile
        self._readers: dict[str, Reader] = {}
        self._offline_until = 0.0

    def svg(self, visit: tuple[float, float], pins: list[tuple[float, float, str]],
            rough: bool = False, tall: bool = False) -> str:
        """The visit as a blue dot, and a labelled pin for each place."""
        height = _TALL if tall else _STRIP
        here = _project(*visit)
        spots = [_project(lat, lon) for lat, lon, _ in pins]
        metre = _WORLD / (40_075_017 * math.cos(math.radians(visit[0])))  # in map units
        xs, ys = zip(here, *spots)
        cx, cy = (min(xs) + max(xs)) / 2, (min(ys) + max(ys)) / 2
        scale = max(
            _CLOSEST * metre,
            (max(xs) - min(xs)) / (_WIDTH - 2 * _MARGIN_X),
            (max(ys) - min(ys)) / (height * 0.6),
        )  # map units per pixel

        def at(point) -> tuple[float, float]:
            return (point[0] - cx) / scale + _WIDTH / 2, (point[1] - cy) / scale + height / 2

        roads, buildings = self._area((
            cx - _WIDTH / 2 * scale, cy - height / 2 * scale,
            cx + _WIDTH / 2 * scale, cy + height / 2 * scale,
        ))
        x, y = at(here)
        dot = (f'<circle cx="{x:.1f}" cy="{y:.1f}" r="{_ROUGH_M * metre / scale:.1f}" class="rough"/>' if rough else "")
        dot += f'<circle cx="{x:.1f}" cy="{y:.1f}" r="7" class="here"/>'
        placed = [at(s) for s in spots]
        if len(pins) > 1:
            placed = _spread([(x, y), *placed])[1:]  # clear of the blue dot too
        labels = [  # where a single pin's name goes, below its point
            (px + side * len(name) * 3, py + 9)
            for (px, py), (_, _, name) in zip(placed, pins) if not name.isdigit() for side in (-1, 0, 1)
        ]
        return (
            f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {_WIDTH} {height}" '
            f'preserveAspectRatio="xMidYMid slice"><style>{_STYLE}</style>'
            f'<rect width="{_WIDTH}" height="{height}" fill="#f1f2f4"/>'
            + _draw_buildings(buildings, at) + _draw_roads(roads, at, [(x, y), *placed, *labels], height)
            + dot + "".join(_pin(px, py, label) for (px, py), (_, _, label) in zip(placed, pins))
            + "</svg>"
        )

    # ---- tiles ----

    def _area(self, box) -> tuple[list, list]:
        west, north, east, south = box
        roads, buildings = [], []
        for tx in range(int(west // _EXTENT), int(east // _EXTENT) + 1):
            for ty in range(int(north // _EXTENT), int(south // _EXTENT) + 1):
                try:
                    tile = self._tile(tx, ty)
                except (OSError, ValueError, pa.ArrowException) as e:
                    log.error("street map: %s: %s", type(e).__name__, e)
                    continue

                def visible(line, tx=tx, ty=ty):
                    moved = [(px + tx * _EXTENT, py + ty * _EXTENT) for px, py in line]
                    xs, ys = zip(*moved)
                    if max(xs) >= west and min(xs) <= east and max(ys) >= north and min(ys) <= south:
                        return moved

                roads += [(kind, name, line) for kind, name, raw in tile["roads"] if (line := visible(raw))]
                buildings += [line for raw in tile["buildings"] if (line := visible(raw))]
        return roads, buildings

    def _tile(self, tx: int, ty: int) -> dict:
        path = self._folder / f"{tx}-{ty}.json.gz"
        with self._lock:
            if not path.exists():
                if time.monotonic() < self._offline_until:
                    raise OSError("waiting before trying the map download again")
                self._offline_until = time.monotonic() + _RETRY_S
                streets, houses = self._read("transportation", tx, ty), self._read("buildings", tx, ty)
                self._offline_until = 0.0
                tile = {
                    "roads": [
                        (p["class"], p.get("@name"), line)
                        for p, lines in features(streets, "segment", ("class", "@name"))
                        if p.get("class") in _ROADS for line in lines
                    ],
                    "buildings": [
                        lines[0] for _, lines in features(houses, "building", ()) if lines
                    ],
                }
                self._folder.mkdir(parents=True, exist_ok=True)
                partial = path.with_suffix(".part")
                partial.write_bytes(gzip.compress(json.dumps(tile).encode(), 5))
                partial.rename(path)
        return json.loads(gzip.decompress(path.read_bytes()))

    def _read(self, theme: str, tx: int, ty: int) -> bytes:
        if theme not in self._readers:
            if self._fs is None:
                self._fs = pafs.S3FileSystem(
                    anonymous=True, region="us-west-2", connect_timeout=5, request_timeout=20
                )
            newest = max(
                f.base_name for f in self._fs.get_file_info(pafs.FileSelector(self._root))
                if f.type == pafs.FileType.Directory
            )
            source = self._fs.open_input_file(f"{self._root}/{newest}/{theme}.pmtiles")
            self._readers[theme] = Reader(lru_cache(16)(lambda offset, size: source.read_at(size, offset)))
        data = self._readers[theme].get(_ZOOM, tx, ty) or b""  # nothing there: open sea
        return gzip.decompress(data) if data[:2] == b"\x1f\x8b" else data


# ---- drawing ----

_STYLE = (
    "text{font:600 11px -apple-system,system-ui,sans-serif;text-anchor:middle}"
    ".street{font-weight:400;font-size:9px;fill:#5b6270;dominant-baseline:central}"
    ".name{fill:#111;stroke:#fff;stroke-width:3.5px;paint-order:stroke;stroke-linejoin:round}"
    ".number{fill:#fff;dominant-baseline:central}"
    ".here{fill:#2f6fed;stroke:#fff;stroke-width:2.5}.rough{fill:#2f6fed;opacity:.18}"
    ".pin{fill:#111;stroke:#fff;stroke-width:1.5}"
)


def _project(lat: float, lon: float) -> tuple[float, float]:
    x = (lon + 180) / 360
    y = (1 - math.asinh(math.tan(math.radians(lat))) / math.pi) / 2
    return x * _WORLD, y * _WORLD


def _path(line, at) -> str:
    return "M" + "L".join(f"{x:.1f} {y:.1f}" for x, y in map(at, line))


def _draw_buildings(buildings, at) -> str:
    return f'<path d="{"".join(_path(b, at) for b in buildings)}" fill="#e1e4e9"/>' if buildings else ""


def _draw_roads(roads, at, busy, height) -> str:
    out, longest = [], {}
    for kind, name, line in sorted(roads, key=lambda r: _ROADS[r[0]]):
        out.append(f'<path d="{_path(line, at)}" fill="none" stroke="#fff" stroke-width="{_ROADS[kind]}" '
                   'stroke-linecap="round" stroke-linejoin="round"/>')
        for a, b in zip(line, line[1:]):
            piece = _inside(at(a), at(b), height)
            if name and piece and math.dist(*piece) > longest.get(name, (0,))[0]:
                longest[name] = (math.dist(*piece), *piece)
    for name, (length, a, b) in sorted(longest.items(), key=lambda kv: -kv[1][0]):
        width = len(name) * 4.6
        if length < width:
            continue
        # Slide along the street to a spot that's clear of the pins and labels.
        for t in (0.5, 0.3, 0.7, 0.15, 0.85):
            x, y = a[0] + (b[0] - a[0]) * t, a[1] + (b[1] - a[1]) * t
            if width / 2 <= min(t, 1 - t) * length + 1 and all(math.dist((x, y), p) > width / 2 + 12 for p in busy):
                angle = math.degrees(math.atan2(b[1] - a[1], b[0] - a[0]))
                angle = (angle + 90) % 180 - 90  # never upside down
                out.append(f'<text class="street" transform="translate({x:.1f} {y:.1f}) rotate({angle:.1f})">{escape(name)}</text>')
                busy = [*busy, (x, y)]
                break
    return "".join(out)


def _inside(a, b, height) -> tuple | None:
    """The part of a line that's on the map (Liang-Barsky)."""
    (x0, y0), (dx, dy) = a, (b[0] - a[0], b[1] - a[1])
    lo, hi = 0.0, 1.0
    for p, q in ((-dx, x0), (dx, _WIDTH - x0), (-dy, y0), (dy, height - y0)):
        if p == 0:
            if q < 0:
                return None
        elif p < 0:
            lo = max(lo, q / p)
        else:
            hi = min(hi, q / p)
    return ((x0 + lo * dx, y0 + lo * dy), (x0 + hi * dx, y0 + hi * dy)) if lo < hi else None


def _spread(points, gap: float = 19) -> list[tuple[float, float]]:
    """Nudge numbered pins apart: neighbours often share one address."""
    out = []
    for x, y in points:
        best = (x, y)
        for step in range(1, 60):
            if all(math.dist(best, p) >= gap for p in out):
                break
            best = (x + step * 1.6 * math.cos(step * 2.4), y + step * 1.6 * math.sin(step * 2.4))
        out.append(best)
    return out


def _pin(x: float, y: float, label: str) -> str:
    if label.isdigit():
        return f'<circle cx="{x:.1f}" cy="{y:.1f}" r="9" class="pin"/><text x="{x:.1f}" y="{y:.1f}" class="number">{label}</text>'
    # Keep the name on the map.
    half = min(len(label) * 3.1, _WIDTH / 2 - 6)
    middle = min(max(x, half + 6), _WIDTH - half - 6)
    return (
        f'<path class="pin" d="M{x:.1f} {y:.1f}c-3-6-8-9-8-14a8 8 0 0 1 16 0c0 5-5 8-8 14z"/>'
        f'<circle cx="{x:.1f}" cy="{y - 14:.1f}" r="3" fill="#fff"/>'
        f'<text x="{middle:.1f}" y="{y + 13:.1f}" class="name">{escape(label)}</text>'
    )
