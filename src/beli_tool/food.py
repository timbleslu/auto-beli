"""Is this definitely a picture of food? macOS's own image recognition decides, on this Mac."""
from __future__ import annotations

import logging
import sqlite3
import threading
from collections.abc import Callable, Iterable
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

from beli_tool.clustering import PhotoPoint

log = logging.getLogger(__name__)

# How sure it has to be, from 0 to 1. Of 700 pictures of dishes 89% score higher than this,
# and of 900 pictures without food or tableware none do (the highest is 0.03).
SURE = 0.1
_WORKERS = 4


def _recognizer() -> Callable[[str], float] | None:
    """A function that says how sure macOS is that an image file shows food, or None
    where there's no image recognition."""
    try:
        import objc
        import Vision
        from Foundation import NSURL
    except ImportError:
        return None

    def look(path: str) -> float:
        with objc.autorelease_pool():
            request = Vision.VNClassifyImageRequest.alloc().init()
            image = Vision.VNImageRequestHandler.alloc().initWithURL_options_(NSURL.fileURLWithPath_(path), {})
            done, error = image.performRequests_error_([request], None)
            if not done:
                raise OSError(str(error))
            # It lists every label it knows. If "food" isn't one, that says nothing about the photo.
            return next(float(o.confidence()) for o in request.results() if o.identifier() == "food")

    return look


class FoodCheck:
    """Looks at each photo once and remembers the answer.

    ``file_for`` finds a photo's image file, None if there isn't one on this Mac.
    """

    def __init__(self, file_for, path: str | Path = ":memory:", look=None, on_progress=None):
        self._file_for = file_for
        self._look = look or _recognizer()
        self._on_progress = on_progress
        self._lock = threading.Lock()
        self._db = sqlite3.connect(str(path), check_same_thread=False)
        self._db.execute("CREATE TABLE IF NOT EXISTS looked (photo TEXT PRIMARY KEY, food REAL)")

    @property
    def works(self) -> bool:
        return self._look is not None

    def sure(self, photos: list[PhotoPoint]) -> set[str]:
        """Which of these are definitely food. Without an image to look at, it's up to
        the label that Photos gave it."""
        scores = self.scores([p.id for p in photos])
        return {p.id for p in photos if (scores[p.id] >= SURE if p.id in scores else p.food)}

    def scores(self, ids: Iterable[str]) -> dict[str, float]:
        ids = list(ids)
        with self._lock:
            known = dict(self._db.execute("SELECT photo, food FROM looked"))
        new = [i for i in ids if i not in known]
        if self._look and new:
            with ThreadPoolExecutor(_WORKERS) as pool:
                for n, (id_, score) in enumerate(zip(new, pool.map(self._score, new)), 1):
                    if score is not None:
                        known[id_] = score
                        with self._lock:
                            self._db.execute("INSERT OR REPLACE INTO looked VALUES (?, ?)", (id_, score))
                    if n % 100 == 0 or n == len(new):
                        with self._lock:
                            self._db.commit()  # so that stopping it doesn't lose much
                        if self._on_progress:
                            self._on_progress(n, len(new))
        return {i: known[i] for i in ids if i in known}

    def _score(self, id_: str) -> float | None:
        path = self._file_for(id_)
        if not path:
            return None
        try:
            return self._look(path)
        except Exception as e:  # noqa: BLE001 - one unreadable picture must not end the scan
            log.warning("food check: %s", type(e).__name__)
            return None
