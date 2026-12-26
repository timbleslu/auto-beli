from __future__ import annotations

import logging
import os
import subprocess
import tempfile
import threading
from datetime import date, datetime
from typing import Protocol

from beli_tool.clustering import PhotoPoint

log = logging.getLogger(__name__)
TIMELINE_M = 150.0  # how far off a position from the Timeline can be
_BROWSER_TYPES = (".jpg", ".jpeg", ".png", ".gif", ".webp")


# Words in the labels Apple Photos puts on pictures of food. Matched per word, so
# "Ice Cream" and "Food" both count. English only: a library in another
# language yields no True at all, which the pipeline treats as "no evidence".
_FOOD_WORDS = {
    "food", "meal", "dessert", "cake", "pastry", "cream", "bread", "pizza", "pasta", "noodles",
    "noodle", "sushi", "seafood", "meat", "steak", "burger", "hamburger",
    "sandwich", "taco", "salad", "soup", "rice", "cheese", "egg",
}
# And on what is often next to food, so it takes a look at the picture to know.
_PERHAPS_WORDS = {
    "drink", "beverage", "restaurant", "cafe", "bar", "menu", "coffee", "tea",
    "wine", "beer", "cocktail", "bowl", "plate", "tableware", "chopsticks",
}


def is_food(labels: list[str]) -> bool | None:
    """None if the labels don't settle it."""
    words = {word for label in labels for word in label.lower().split()}
    if words & _FOOD_WORDS:
        return True
    return None if not labels or words & _PERHAPS_WORDS else False


def _labels(photo) -> list[str]:
    # Labels live in a separate search database whose format moves between
    # macOS releases. Losing them costs precision, never the scan.
    try:
        return photo.labels or []
    except Exception:  # noqa: BLE001
        return []


def _accuracies(db) -> dict[str, float]:
    """How many metres off each photo's position could be, as the phone put it."""
    try:
        return dict(db.execute(
            """SELECT ZASSET.ZUUID, more.ZGPSHORIZONTALACCURACY
               FROM ZASSET JOIN ZADDITIONALASSETATTRIBUTES more ON more.ZASSET = ZASSET.Z_PK
               WHERE more.ZGPSHORIZONTALACCURACY > 0"""
        ).fetchall())
    except Exception as e:  # noqa: BLE001 - osxphotos doesn't offer it, so it may move; same as labels
        log.info("photo accuracy: %s", type(e).__name__)
        return {}


def _from_a_camera(photo) -> bool:
    try:
        return bool(photo.exif_info.camera_make) and not photo.screenshot
    except Exception:  # noqa: BLE001 - same as labels: a bonus, never worth failing over
        return False


class PhotoSource(Protocol):
    def points(self, since: date | None = None, locate=None) -> list[PhotoPoint]: ...


class OsxPhotosSource:
    """Reads the local Apple Photos library; keeps only GPS-stamped, dated photos.

    The matched photos are indexed by UUID so ``file_for`` can resolve a
    card's image to a browser-displayable derivative without re-reading the
    library per request. osxphotos works on a snapshot taken when the library is
    opened, so each scan after the first reopens it to see new photos.

    ``points(since)`` bounds the scan to photos taken on/after that date, pushed
    down into osxphotos rather than filtered here, so older photos cost nothing.
    ``locate`` (a time -> a position or None) places food photos that have no
    location of their own.
    """

    def __init__(self, on_progress=None) -> None:
        self._db = None
        self._by_uuid: dict = {}
        self._on_progress = on_progress
        self._scanned = False
        self._converted: tempfile.TemporaryDirectory | None = None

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

    def points(self, since: date | None = None, locate=None) -> list[PhotoPoint]:
        if self._scanned:
            self._db = None
        db = self._get_db()
        self._scanned = True
        kwargs = {}
        if since is not None:
            kwargs["from_date"] = datetime.combine(since, datetime.min.time())
        accuracy = _accuracies(db)
        out: list[PhotoPoint] = []
        for i, p in enumerate(db.photos(**kwargs), 1):
            if self._on_progress and i % 500 == 0:
                self._on_progress(i)
            if not p.date:
                continue
            loc = p.location  # (lat, lon) or (None, None)
            rough = not loc or loc[0] is None or loc[1] is None
            food = None if rough and not locate else is_food(_labels(p))
            if rough:
                # Only pictures someone took: a saved or sent one could be from anywhere.
                loc = locate(p.date) if locate and food and _from_a_camera(p) else None
                if loc is None:
                    continue
            self._by_uuid[p.uuid] = p
            out.append(PhotoPoint(
                id=p.uuid, lat=loc[0], lon=loc[1], taken=p.date, food=food, rough=rough,
                accuracy=TIMELINE_M if rough else accuracy.get(p.uuid, 0.0),
            ))
        return out

    def file_for(self, uuid: str, size: str = "small") -> str | None:
        """An image file a browser can show, None if the photo is unknown.

        "small" and "medium" are copies Photos already keeps; "full" is the whole
        picture, as edited. Without the original (it can be only in iCloud), the
        biggest copy has to do.
        """
        p = self._by_uuid.get(uuid)
        if p is None:
            return None
        copies, whole = self._copies(p), self._whole(p)
        if size == "full" or not copies:
            if whole and not whole.lower().endswith(_BROWSER_TYPES):
                whole = self._as_jpeg(uuid, whole)
            return whole or (copies[-1] if copies else None)
        return copies[0] if size == "small" else copies[-1]

    def smallest(self, uuid: str) -> str | None:
        """The quickest file to recognize the photo by, whatever its type."""
        p = self._by_uuid.get(uuid)
        return next(iter(self._copies(p)), None) or self._whole(p) if p else None

    @staticmethod
    def _copies(p) -> list[str]:
        """The versions Photos keeps for showing it, smallest first."""
        return sorted(
            (d for d in p.path_derivatives or [] if d.lower().endswith(_BROWSER_TYPES) and os.path.exists(d)),
            key=os.path.getsize,
        )

    @staticmethod
    def _whole(p) -> str | None:
        return next((f for f in (getattr(p, "path_edited", None), p.path) if f and os.path.exists(f)), None)

    def _as_jpeg(self, uuid: str, path: str) -> str | None:
        """iPhone originals are HEIC, which only Safari shows. sips is part of macOS."""
        if self._converted is None:  # emptied when the tool quits
            self._converted = tempfile.TemporaryDirectory(prefix="beli-tool-")
        out = os.path.join(self._converted.name, f"{uuid}.jpg")
        if not os.path.exists(out):
            partial = f"{out}.{threading.get_ident()}.jpg"
            try:
                subprocess.run(
                    ["sips", "-s", "format", "jpeg", "-Z", "3200", path, "--out", partial],
                    check=True, capture_output=True, timeout=30,
                )
                os.replace(partial, out)
            except (OSError, subprocess.SubprocessError) as e:
                log.error("photo conversion: %s", type(e).__name__)
                return None
        return out
