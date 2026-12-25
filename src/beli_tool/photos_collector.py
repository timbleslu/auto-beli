from __future__ import annotations

from datetime import date

from beli_tool.clustering import Cluster, PhotoPoint, cluster_photos
from beli_tool.models import RawPlace
from beli_tool.photos_source import PhotoSource

def collect_photos(
    source: PhotoSource,
    since: date | None = None,
    locate=None,
    radius_m: float = 75.0,
    time_gap_hours: float = 6.0,
) -> list[RawPlace]:
    clusters = cluster_photos(source.points(since, locate) if locate else source.points(since), radius_m, time_gap_hours)
    return [visit_from(c.points) for c in clusters]


def visit_from(points: list[PhotoPoint]) -> RawPlace:
    """One visit, from photos taken around the same time and place."""
    c = Cluster(points)
    # Chronological, food pictures first: they say where this was fastest.
    refs = [p.id for p in sorted(points, key=lambda p: not p.food)]
    return RawPlace(
        source="photos",
        lat=c.lat,
        lon=c.lon,
        visit_date=c.earliest.date(),
        photo_count=c.count,
        photo_ref=refs[0],
        photo_refs=refs,
        points=points,
        food=c.food,
        rough=c.rough,
        note="These photos have no location, so your Timeline placed them." if c.rough else None,
    )
