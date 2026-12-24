from __future__ import annotations

import shutil
import sqlite3
import threading
from datetime import date
from pathlib import Path

from beli_tool.models import RawPlace


def _backup(db_path: str | Path) -> None:
    """Snapshot the previous run's state to <db>.bak before opening it.

    This file is the entire memory of what's been handled: one bad "skip
    selected" spree is otherwise unrecoverable.
    """
    if str(db_path) == ":memory:":
        return
    src = Path(db_path)
    if src.exists():
        try:
            shutil.copy2(src, src.with_suffix(src.suffix + ".bak"))
        except OSError:
            pass  # a backup that fails must never block the actual run


class Ledger:
    def __init__(self, db_path: str | Path = ":memory:"):
        _backup(db_path)
        # Invariant: every access to self.conn MUST hold self._lock (check_same_thread=False removes sqlite's own guard).
        self._lock = threading.Lock()
        self.conn = sqlite3.connect(str(db_path), check_same_thread=False)
        with self._lock:
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS handled (
                    place_id TEXT PRIMARY KEY,
                    name TEXT,
                    bucket TEXT,
                    rating TEXT,
                    action TEXT,
                    ts TEXT DEFAULT (datetime('now'))
                )"""
            )
            self.conn.execute(
                """CREATE TABLE IF NOT EXISTS saves (
                    list TEXT, name TEXT, url TEXT, exported TEXT,
                    PRIMARY KEY (list, name, url)
                )"""
            )
            self.conn.commit()

    def handled_ids(self, bucket: str | None = None) -> set[str]:
        """Places already dealt with, so not to be shown again.

        For bucket="been", places only ever put on Want to Try don't count:
        having gone since is exactly when they need ranking.
        """
        sql = "SELECT place_id FROM handled"
        if bucket == "been":
            sql += " WHERE bucket IS NOT 'want_to_try'"
        with self._lock:
            return {row[0] for row in self.conn.execute(sql)}

    def date_saves(self, places: list[RawPlace]) -> None:
        """Fill in roughly when each undated save was made.

        Google's list CSVs have no dates, but a save missing from one export and
        present in the next was made between the two. The first export of a list
        is the baseline, so its saves stay undated.
        """
        undated = [p for p in places if p.saved_to is None and p.exported]
        with self._lock:
            self.conn.executemany(
                """INSERT INTO saves (list, name, url, exported) VALUES (?, ?, ?, ?)
                   ON CONFLICT DO UPDATE SET exported = min(exported, excluded.exported)""",
                [(p.source_list or "", p.name, p.url or "", p.exported.isoformat()) for p in undated],
            )
            self.conn.commit()
            seen = {
                (row[0], row[1], row[2]): date.fromisoformat(row[3])
                for row in self.conn.execute("SELECT list, name, url, exported FROM saves")
            }
        exports: dict[str, set[date]] = {}
        for (list_name, _, _), day in seen.items():
            exports.setdefault(list_name, set()).add(day)
        for p in undated:
            first = seen[(p.source_list or "", p.name, p.url or "")]
            earlier = [d for d in exports[p.source_list or ""] if d < first]
            if earlier:
                p.saved_from, p.saved_to = max(earlier), first

    def is_handled(self, place_id: str) -> bool:
        with self._lock:
            cur = self.conn.execute(
                "SELECT 1 FROM handled WHERE place_id = ?", (place_id,)
            )
            return cur.fetchone() is not None

    def _upsert(self, place_id, name, bucket, rating, action) -> None:
        with self._lock:
            self.conn.execute(
                """INSERT INTO handled (place_id, name, bucket, rating, action)
                   VALUES (?, ?, ?, ?, ?)
                   ON CONFLICT(place_id) DO UPDATE SET
                     name=excluded.name, bucket=excluded.bucket,
                     rating=excluded.rating, action=excluded.action,
                     ts=datetime('now')""",
                (place_id, name, bucket, rating, action),
            )
            self.conn.commit()

    def mark_added(self, place_id, name, bucket, rating=None) -> None:
        self._upsert(place_id, name, bucket, rating, "added")

    def mark_dismissed(self, place_id, name="", bucket="") -> None:
        self._upsert(place_id, name, bucket, None, "dismissed")

    def undo(self, place_id: str) -> None:
        with self._lock:
            self.conn.execute("DELETE FROM handled WHERE place_id = ?", (place_id,))
            self.conn.commit()
