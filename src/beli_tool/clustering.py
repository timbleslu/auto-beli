from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

EARTH_M = 6_371_000.0


def haversine_m(lat1: float, lon1: float, lat2: float, lon2: float) -> float:
    p = math.pi / 180
    a = (
        0.5
        - math.cos((lat2 - lat1) * p) / 2
        + math.cos(lat1 * p) * math.cos(lat2 * p) * (1 - math.cos((lon2 - lon1) * p)) / 2
    )
    return 2 * EARTH_M * math.asin(math.sqrt(a))


@dataclass
class PhotoPoint:
    id: str
    lat: float
    lon: float
    taken: datetime
    # Photos' own labels: True = food in frame, False = labelled but no food,
    # None = not labelled (yet), so no evidence either way.
    food: bool | None = None
    rough: bool = False  # placed by the Timeline, not by the photo itself


@dataclass
class Cluster:
    points: list[PhotoPoint] = field(default_factory=list)

    def _mean(self, value) -> float:
        # A photo's own GPS beats the Timeline wherever there is any.
        own = [p for p in self.points if not p.rough] or self.points
        return sum(map(value, own)) / len(own)

    @property
    def lat(self) -> float:
        return self._mean(lambda p: p.lat)

    @property
    def lon(self) -> float:
        return self._mean(lambda p: p.lon)

    @property
    def rough(self) -> bool:
        return all(p.rough for p in self.points)

    @property
    def count(self) -> int:
        return len(self.points)

    @property
    def food(self) -> bool | None:
        known = [p.food for p in self.points if p.food is not None]
        return any(known) if known else None

    @property
    def earliest(self) -> datetime:
        return min(p.taken for p in self.points)


def cluster_photos(
    points: list[PhotoPoint], radius_m: float = 75.0, time_gap_hours: float = 6.0
) -> list[Cluster]:
    clusters: list[Cluster] = []
    # Input is time-sorted, so a cluster that has gone quiet for longer than the
    # gap can never grow again. Dropping it keeps a decade of photos fast.
    recent: list[Cluster] = []
    gap = time_gap_hours * 3600
    for pt in sorted(points, key=lambda p: p.taken):
        recent = [c for c in recent if (pt.taken - c.points[-1].taken).total_seconds() <= gap]
        for c in recent:
            if haversine_m(pt.lat, pt.lon, c.lat, c.lon) <= radius_m:
                c.points.append(pt)
                break
        else:
            c = Cluster(points=[pt])
            clusters.append(c)
            recent.append(c)
    return clusters
