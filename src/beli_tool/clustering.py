from __future__ import annotations

import math
from dataclasses import dataclass, field
from datetime import datetime

EARTH_M = 6_371_000.0
_USUAL_M = 20.0  # a phone's accuracy where a photo doesn't say
# One meal: photos this close together, none of them this long after the one before.
MEAL_M, MEAL_GAP_MIN = 50.0, 90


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
    accuracy: float = 0.0  # how many metres off the phone said this could be; 0 = not known


@dataclass
class Cluster:
    points: list[PhotoPoint] = field(default_factory=list)

    def _mean(self, value) -> float:
        # A photo's own GPS beats the Timeline wherever there is any, and one good
        # fix beats several bad ones.
        own = [p for p in self.points if not p.rough] or self.points
        weights = [1 / max(p.accuracy or _USUAL_M, 5) ** 2 for p in own]
        return sum(w * value(p) for w, p in zip(weights, own)) / sum(weights)

    @property
    def accuracy(self) -> float:
        return min(p.accuracy or _USUAL_M for p in self.points)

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
    def earliest(self) -> datetime:
        return min(p.taken for p in self.points)


def cluster_photos(
    points: list[PhotoPoint], radius_m: float = MEAL_M, gap_min: float = MEAL_GAP_MIN
) -> list[Cluster]:
    clusters: list[Cluster] = []
    # Input is time-sorted, so a cluster that has gone quiet for longer than the
    # gap can never grow again. Dropping it keeps a decade of photos fast.
    recent: list[Cluster] = []
    gap = gap_min * 60
    for pt in sorted(points, key=lambda p: p.taken):
        recent = [c for c in recent if (pt.taken - c.points[-1].taken).total_seconds() <= gap]
        for c in recent:
            if all(haversine_m(pt.lat, pt.lon, p.lat, p.lon) <= radius_m for p in c.points):
                c.points.append(pt)
                break
        else:
            c = Cluster(points=[pt])
            clusters.append(c)
            recent.append(c)
    return clusters
