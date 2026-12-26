from __future__ import annotations

from collections import defaultdict
from datetime import date

from beli_tool.clustering import Cluster, PhotoPoint, cluster_photos
from beli_tool.models import RawPlace
from beli_tool.photos_source import PhotoSource

# Photographed on this many different days = home or work, not a restaurant.
_HOME_DAYS = 15


def collect_photos(
    source: PhotoSource, since: date | None = None, locate=None, sure=None, dropped=frozenset()
) -> list[RawPlace]:
    """The meals in the photo library: pictures of food, taken at one spot, close together.

    ``sure`` looks at the pictures themselves and says which are definitely food.
    ``dropped`` are photos the user said aren't.
    """
    points = source.points(since, locate) if locate else source.points(since)
    days: dict[tuple, set[date]] = defaultdict(set)
    for p in points:
        if not p.rough:
            days[_block(p)].add(p.taken.date())
    # No food label anywhere means that the labels can't be read (another language, a
    # new macOS), not that nobody ever ate.
    labelled = any(p.food for p in points)
    maybe = [p for p in points if p.id not in dropped and (p.food or p.food is None or not labelled)]
    food = sure(maybe) if sure else {p.id for p in maybe}
    meals = [visit_from(c.points) for c in cluster_photos([p for p in maybe if p.id in food])]
    for meal in meals:
        meal.home = any(len(days[_block(p)]) >= _HOME_DAYS for p in meal.points)
    return meals


def _block(p: PhotoPoint) -> tuple[float, float]:
    return round(p.lat, 3), round(p.lon, 3)  # roughly a 100 m square


def visit_from(points: list[PhotoPoint]) -> RawPlace:
    """One meal, from its photos."""
    c = Cluster(points)
    refs = [p.id for p in points]
    return RawPlace(
        source="photos",
        lat=c.lat,
        lon=c.lon,
        visit_date=c.earliest.date(),
        photo_count=c.count,
        photo_ref=refs[0],
        photo_refs=refs,
        points=points,
        accuracy=c.accuracy,
        rough=c.rough,
        note="These photos have no location, so your Timeline placed them." if c.rough else None,
    )
