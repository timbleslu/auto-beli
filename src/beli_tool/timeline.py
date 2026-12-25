from __future__ import annotations

import json
import logging
from bisect import bisect_left, bisect_right
from dataclasses import dataclass
from datetime import datetime
from pathlib import Path
from statistics import median

from beli_tool.clustering import haversine_m
from beli_tool.models import RawPlace

log = logging.getLogger(__name__)

_NAMES = ("*Timeline*.json", "location-history*.json")
_MEAL_MIN, _MEAL_MAX = 25 * 60, 240 * 60  # seconds
_NEAR_IN_TIME = 10 * 60
_SAME_OUTING_M = 150.0


@dataclass
class Stay:
    start: datetime
    end: datetime
    lat: float
    lon: float


class Timeline:
    """Where a Google Maps Timeline export puts you, as a rough area.

    Google also names the place it thinks you were at. That's a guess, often a
    building or a block off, so it's ignored: positions here come only from the
    recorded path, and are good to about a block.
    """

    def __init__(self, entries: list[dict]):
        path = []
        for e in entries:
            start = datetime.fromisoformat(e["startTime"]).timestamp()
            for p in e.get("timelinePath", ()):
                minutes = float(p["durationMinutesOffsetFromStartTime"])
                path.append((start + minutes * 60, *_position(p["point"])))
        path.sort()
        self._times = [p[0] for p in path]
        self._path = path
        self.stays = [s for e in entries if (s := self._stay(e))]

    def where(self, when: datetime) -> tuple[float, float] | None:
        """Roughly where you were at a moment, None if it wasn't recorded."""
        t = when.timestamp()
        near = self._middle(t - _NEAR_IN_TIME, t + _NEAR_IN_TIME)
        if near:
            return near
        return next(((s.lat, s.lon) for s in self.stays if s.start.timestamp() <= t <= s.end.timestamp()), None)

    def visits(self, photo_visits: list[RawPlace], since=None) -> list[RawPlace]:
        """Meal-length stays that no photo visit already covers."""
        by_day: dict = {}
        for r in photo_visits:
            if r.food is not False:
                by_day.setdefault(r.visit_date, []).append(r)
        out = []
        for s in self.stays:
            day = s.start.date()
            if (since and day < since) or any(
                haversine_m(s.lat, s.lon, r.lat, r.lon) <= _SAME_OUTING_M for r in by_day.get(day, ())
            ):
                continue
            minutes = round((s.end - s.start).total_seconds() / 60)
            length = f"{minutes // 60} h {minutes % 60} min" if minutes >= 60 else f"{minutes} min"
            out.append(RawPlace(
                source="timeline", lat=s.lat, lon=s.lon, visit_date=day, rough=True,
                photo_ref=f"stay:{s.start.isoformat()}",
                note=f"No photos, but your Timeline has you around here for {length}.",
            ))
        return out

    def _stay(self, entry: dict) -> Stay | None:
        visit = entry.get("visit")
        if not visit or visit.get("hierarchyLevel", "0") != "0":  # 1 = a place inside another
            return None
        if visit["topCandidate"].get("semanticType") in ("Home", "Work"):
            return None
        start, end = (datetime.fromisoformat(entry[k]) for k in ("startTime", "endTime"))
        if not _MEAL_MIN <= (end - start).total_seconds() <= _MEAL_MAX:
            return None
        spot = self._middle(start.timestamp(), end.timestamp())
        return Stay(start, end, *spot) if spot else None

    def _middle(self, start: float, end: float) -> tuple[float, float] | None:
        points = self._path[bisect_left(self._times, start):bisect_right(self._times, end)]
        if not points:
            return None
        return median(p[1] for p in points), median(p[2] for p in points)


def _position(geo: str) -> tuple[float, float]:
    lat, lon = geo.removeprefix("geo:").split(",")
    return float(lat), float(lon)


def find_timeline(*folders: Path) -> tuple[Timeline | None, str | None]:
    """The newest Timeline export in these folders, and what to tell the user."""
    files = []
    for folder in folders:
        for name in _NAMES:
            try:
                files += [(f.stat().st_mtime, f) for f in folder.glob(name)]
            except OSError:  # a folder macOS won't let us read
                continue
    if not files:
        return None, None
    for _, path in sorted(files, reverse=True):
        try:
            return Timeline(json.loads(path.read_text())), f"Using your Google Maps Timeline ({path})."
        except (OSError, ValueError, KeyError, TypeError, AttributeError) as e:
            log.error("timeline: %s", type(e).__name__)  # not the message: it can quote a location
    return None, f"Couldn't read {max(files)[1].name}. Export it again from Google Maps on your iPhone."
