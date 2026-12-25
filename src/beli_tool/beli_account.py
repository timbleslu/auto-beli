"""Read-only connection to the user's own Beli account.

Beli has no public API or export, so this goes through `beli-client`, which
refuses to send anything except reads and sign-in. The password goes to Beli and
is never stored; a session token is, and lasts about a week between uses.
"""
from __future__ import annotations

import logging
import os
import re
from collections import Counter
from datetime import date, datetime, time
from pathlib import Path

import httpx
from beli import AuthenticationError, Beli, BeliError
from beli.models import Business
from pydantic import TypeAdapter

from beli_tool.matcher import Save
from beli_tool.models import PlaceCandidate, RawPlace

log = logging.getLogger(__name__)

# Everything a changed or unreachable private API can throw at us.
FAILURES = (BeliError, httpx.HTTPError, ValueError, LookupError)
_LOGIN_HINT = "On your Mac, run: beli-tool login"
_SAVES = TypeAdapter(list[Save])
# Asked for even if the account's settings don't list them.
_CATEGORIES = ("RES", "BAR", "DES", "BAK", "COF")


class BeliAccount:
    def __init__(self, folder: Path, **client_options):
        self._session = Path(folder) / "beli-session.json"
        self._cache = Path(folder) / "beli-places.json"
        self._options = client_options
        self.missing: list[str] = []  # what Beli counts but didn't send, after a read

    @property
    def connected(self) -> bool:
        """Is there a session that hasn't expired? Doesn't touch the network."""
        with self._client() as beli:
            return bool(beli.tokens.refresh)

    def _client(self) -> Beli:
        return Beli.from_session(self._session, **self._options)

    def sign_in(self, who: str, password: str) -> None:
        login = {"email": who} if "@" in who else {"phone": _phone(who)}
        with Beli(password=password, session_file=self._session, **login, **self._options) as beli:
            beli.login()

    def sign_out(self) -> None:
        self._session.unlink(missing_ok=True)
        self._cache.unlink(missing_ok=True)

    def places(self) -> tuple[list[Save], str | None]:
        """Saved and ranked places, and what to tell the user if they're stale or missing."""
        if not self._session.exists():
            return [], f"Not connected to Beli, so your saved places aren't used. {_LOGIN_HINT}"
        try:
            return self._sync(), None
        except FAILURES as e:
            log.error("beli: %s: %s", type(e).__name__, e)
            if isinstance(e, AuthenticationError):
                problem, fix = "Your Beli sign-in has expired", f" {_LOGIN_HINT}"
            else:
                problem, fix = "Couldn't read your Beli lists", ""
            saves, day = self._last_read()
            using = f"this uses your lists from {day}" if day else "your saved places aren't used"
            return saves, f"{problem}, so {using}.{fix}"

    def _sync(self) -> list[Save]:
        with self._client() as beli:
            saves, sent = _read(beli)
            totals = {"saved": _count(beli, "BOOKMARKED"), "ranked": _count(beli, "RANK")}
        self.missing = []
        for kind, total in totals.items():
            got = Counter(sent[kind].values())
            if total and total > got.total():
                by_type = ", ".join(f"{code} {n}" for code, n in got.most_common())
                self.missing.append(
                    f"Beli counts {total} {kind} places but sent {got.total()} ({by_type})."
                )
        for line in self.missing:
            log.warning("beli: %s", line)
        self._remember(saves)
        return saves

    def report(self) -> str:
        """What Beli gave us, in counts only. The API is undocumented, so this is
        how to tell whether save dates and full lists really come through."""
        saves = self._sync()
        saved = [s for s in saves if not s.ranked]
        lines = [f"{len(saves) - len(saved)} ranked places, and {len(saved)} saved but not ranked yet."]

        days = sorted(s.raw.saved_from for s in saved if s.raw.saved_from)
        if len(set(days)) > 1:
            lines.append(
                f"{len(days)} saves have a date: {days[0]} to {days[-1]}, "
                f"on {len(set(days))} different days."
            )
        elif saved:
            lines.append("No usable save dates, so timing can't be used for matching.")
        lost = sum(s.position is None for s in saves)
        if lost:
            lines.append(f"{lost} have no location, so photos can't be matched to them.")
        lines.append(f"{sum(bool(s.place.link) for s in saves)} have a direct link into Beli.")
        return "\n".join(lines + self.missing)

    def _remember(self, saves: list[Save]) -> None:
        fd = os.open(self._cache, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        with os.fdopen(fd, "wb") as f:
            f.write(_SAVES.dump_json(saves))

    def _last_read(self) -> tuple[list[Save], date | None]:
        try:
            day = date.fromtimestamp(self._cache.stat().st_mtime)
            return _SAVES.validate_json(self._cache.read_bytes()), day
        except (OSError, ValueError):
            return [], None


def _read(beli: Beli) -> tuple[list[Save], dict[str, dict]]:
    """Every place once, plus the type of each entry Beli sent, by list.

    The entries are what Beli's own totals count: a place can be ranked under two
    types, or be both saved and ranked, and still be one place here.
    """
    known = [c.code for c in beli.categories()] or ["RES"]
    ranked = {code: beli.rankings.list(code) for code in known}
    saved = {code: beli.bookmarks.list(code) for code in known}
    # Types the settings leave out are a bonus: they may not exist, and nothing
    # that goes wrong with them may cost the lists above.
    extra = [s.category for s in _optional(beli.scores.list) if s.category]
    for code in dict.fromkeys(extra + list(_CATEGORIES)):
        if code not in known:
            ranked[code] = _optional(beli.rankings.list, code)
            saved[code] = _optional(beli.bookmarks.list, code)

    places: dict[int, Save] = {}
    sent: dict[str, dict] = {"saved": {}, "ranked": {}}
    for code, rows in ranked.items():
        for r in rows:
            if r.id in sent["ranked"]:
                continue
            sent["ranked"][r.id] = code
            save = places.setdefault(r.business.id, _save(r.business, ranked=True))
            save.raw.visits += r.visit_dates
    for code, rows in saved.items():
        for b in rows:
            sent["saved"].setdefault(b.id or (code, b.business.id), code)
            saved_on = _day(b.start_dt)
            if b.business.id not in places:
                places[b.business.id] = _save(b.business, saved_on=saved_on)
            else:  # ranked since: nothing left to do, but when it was saved can still help
                raw = places[b.business.id].raw
                raw.saved_from = raw.saved_to = saved_on
    return list(places.values()), sent


def _optional(fetch, *args) -> list:
    try:
        return fetch(*args)
    except FAILURES as e:
        log.info("beli: skipped an optional read: %s", type(e).__name__)
        return []


def _save(b: Business, ranked: bool = False, saved_on: date | None = None) -> Save:
    where = {} if b.lat is None or b.lng is None else {"lat": b.lat, "lon": b.lng}
    area = ", ".join(x for x in (b.neighborhood, b.city) if x)
    link = b.quick_link if (b.quick_link or "").startswith("https://") else None
    return Save(
        RawPlace(
            source="beli", name=b.name, address=area, source_list="Want to Try",
            saved_from=saved_on, saved_to=saved_on, **where,
        ),
        PlaceCandidate(
            place_id=b.place_id or f"beli:{b.id}", name=b.name, address=area,
            category="restaurant", link=link, ranked=ranked, **where,
        ),
    )


def _day(dt: datetime | None) -> date | None:
    if dt is None:
        return None
    # Midnight means Beli only had a date; shifting time zones would move it.
    return dt.date() if dt.time() == time(0) else dt.astimezone().date()


def _count(beli: Beli, field: str) -> int | None:
    try:
        return int(beli.get(f"/api/user-field-count/{{me}}/{field}/"))
    except (*FAILURES, TypeError):
        return None  # only a cross-check, never worth failing over


def _phone(text: str) -> str:
    digits = re.sub(r"\D", "", text)
    if len(digits) == 10 and not text.strip().startswith("+"):
        digits = "1" + digits  # a US number typed without its country code
    return "+" + digits
