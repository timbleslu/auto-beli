from __future__ import annotations

import os
from datetime import date, datetime
from typing import Protocol

from beli_tool.clustering import PhotoPoint


# Words in the labels Apple Photos puts on food and drink pictures. Matched per
# word, so "Ice Cream" and "Food" both count. English only: a library in another
# language yields no True at all, which the pipeline treats as "no evidence".
_FOOD_WORDS = {
    "food", "meal", "drink", "beverage", "restaurant", "cafe", "bar", "menu",
    "dessert", "cake", "pastry", "cream", "bread", "pizza", "pasta", "noodles",
    "noodle", "sushi", "seafood", "meat", "steak", "burger", "hamburger",
    "sandwich", "taco", "salad", "soup", "rice", "cheese", "egg", "coffee", "tea",
    "wine", "beer", "cocktail", "bowl", "tableware", "chopsticks",
}


def is_food(labels: list[str]) -> bool | None:
    if not labels:
        return None
    return any(_FOOD_WORDS & set(label.lower().split()) for label in labels)


def _labels(photo) -> list[str]:
    # Labels live in a separate search database whose format moves between
    # macOS releases. Losing them costs precision, never the scan.
    try:
        return photo.labels or []
    except Exception:  # noqa: BLE001
        return []


class PhotoSource(Protocol):
    def points(self) -> list[PhotoPoint]: ...


class OsxPhotosSource:
    """Reads the local Apple Photos library; keeps only GPS-stamped, dated photos.

    The matched photos are indexed by UUID so ``thumbnail_path`` can resolve a
    card's image to a browser-displayable derivative without re-reading the
    library per request. osxphotos works on a snapshot taken when the library is
    opened, so each scan after the first reopens it to see new photos.

    ``since`` bounds the scan to photos taken on/after that date, pushed down
    into osxphotos rather than filtered here. Without it, every run walks the
    entire library and every old visit costs another Places lookup.
    """

    def __init__(self, since: date | None = None, on_progress=None) -> None:
        self._db = None
        self._by_uuid: dict = {}
        self._since = since
        self._on_progress = on_progress
        self._scanned = False

    def _get_db(self):
        if self._db is None:
            import osxphotos

            self._db = osxphotos.PhotosDB()
        return self._db

    def probe(self) -> str | None:
        """Return None if the Photos library is readable, else an error string.

        osxphotos reads the library's sqlite directly, which macOS gates behind
        Full Disk Access. FDA has *no* automatic prompt, so opening the DB
        just fails. We try it once here; the opened DB is cached for points().
        """
        try:
            self._get_db()
            return None
        except Exception as e:  # noqa: BLE001 - any open failure is user-actionable
            return str(e)

    def points(self) -> list[PhotoPoint]:
        if self._scanned:
            self._db = None
        db = self._get_db()
        self._scanned = True
        kwargs = {}
        if self._since is not None:
            kwargs["from_date"] = datetime.combine(self._since, datetime.min.time())
        out: list[PhotoPoint] = []
        for i, p in enumerate(db.photos(**kwargs), 1):
            if self._on_progress and i % 500 == 0:
                self._on_progress(i)
            loc = p.location  # (lat, lon) or (None, None)
            if loc and loc[0] is not None and loc[1] is not None and p.date:
                self._by_uuid[p.uuid] = p
                out.append(
                    PhotoPoint(
                        id=p.uuid, lat=loc[0], lon=loc[1], taken=p.date,
                        food=is_food(_labels(p)),
                    )
                )
        return out

    def thumbnail_path(self, uuid: str) -> str | None:
        """Resolve a photo UUID to a small, browser-displayable image file.

        Prefers a JPEG derivative (the originals are often HEIC, which browsers
        can't show); falls back to the original. Returns None if unknown.
        """
        p = self._by_uuid.get(uuid)
        if p is None:
            return None
        derivatives = [d for d in (p.path_derivatives or []) if d and os.path.exists(d)]
        if derivatives:
            return min(derivatives, key=os.path.getsize)
        if p.path and os.path.exists(p.path):
            return p.path
        return None
