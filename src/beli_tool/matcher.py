from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from math import inf
from typing import NamedTuple

from beli_tool.clustering import haversine_m
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace

_FOOD_TYPES = {
    "restaurant", "food", "cafe", "coffee_shop", "bar", "bakery", "ice_cream_shop",
    "meal_takeaway",
}
_NAME_THRESHOLD = 0.6

# How far a photo's GPS can plausibly be from the place it was taken in.
REACH_M = 150.0
_SAVED_BONUS = 0.5
_TIMING_BONUS = 0.8
_HALF_LIFE_DAYS = 14
_LOGGED_LATE_DAYS = 3  # how long after going someone might log a visit in Beli
_MAX_WINDOW_DAYS = 60  # a save dated no better than this says nothing about timing
_CLEAR_LEAD = 0.15  # about 22 m, when nothing else separates two places
_MAX_CHOICES = 8
_SAME_SPOT_M = 75.0  # how far apart two maps can put one place

# What each "None of these" brings up: 1 is what was saved around then, wherever
# it is; 2 is a wider area, and what was saved longer before and after.
MILE_M = 1609.34


class Search(NamedTuple):
    miles: int  # your own places this near the photos...
    days: float  # ...if saved this close to the visit
    any_m: int  # every restaurant this near, and your own whenever you saved them
    saves: int  # how many of your own to show
    choices: int  # and how many in all


SEARCHES = {
    1: Search(miles=2, days=14, any_m=0, saves=8, choices=8),
    2: Search(miles=5, days=90, any_m=500, saves=10, choices=20),
    3: Search(miles=15, days=inf, any_m=1000, saves=10, choices=20),
}


def _candidate(r: dict) -> PlaceCandidate:
    loc = (r.get("geometry") or {}).get("location") or {}
    return PlaceCandidate(
        place_id=r["place_id"],
        name=r["name"],
        address=r.get("formatted_address") or r.get("vicinity", ""),
        category=(r.get("types") or ["unknown"])[0],
        lat=loc.get("lat"),
        lon=loc.get("lng"),
    )


def _food(results: list[dict]) -> list[PlaceCandidate]:
    return [_candidate(r) for r in results if _FOOD_TYPES & set(r.get("types", []))]


def _norm(s: str) -> str:
    return "".join(c for c in s.lower() if c.isalnum() or c.isspace()).strip()


def _name_matches(query: str, found: str, threshold: float = _NAME_THRESHOLD) -> bool:
    """Does Google's hit actually resemble the name that was saved?

    Guards against text_search confidently returning a same-named place in a
    different city, or an unrelated business entirely.
    """
    q, f = _norm(query), _norm(found)
    if not q or not f:
        return False
    if q in f or f in q:  # "Lilia" vs "Lilia Ristorante"
        return True
    return SequenceMatcher(None, q, f).ratio() >= threshold


def _plain(s: str) -> str:
    """Without accents, for matching what someone types."""
    return _norm("".join(c for c in unicodedata.normalize("NFKD", s) if not unicodedata.combining(c)))


def has_words(typed: str, name: str) -> bool:
    """Is every word typed the start of a word in the name?"""
    words = _plain(name).split()
    return all(any(w.startswith(t) for w in words) for t in _plain(typed).split())


def _miles(metres: float) -> str:
    miles = metres / MILE_M
    return "under 0.1 mi" if miles < 0.1 else f"{miles:,.{0 if miles >= 10 else 1}f} mi"


def _same_name(a: str, b: str) -> bool:
    """Stricter than _name_matches, for telling neighbours apart: "Joe's Pizza"
    is "Joe's Pizza Broadway" but not "John's Pizza"."""
    a, b = _norm(a), _norm(b)
    x, y = set(a.split()), set(b.split())
    return bool(x and y) and (x <= y or y <= x or SequenceMatcher(None, a, b).ratio() >= 0.9)


# ---- saved places -----------------------------------------------------------


@dataclass
class Save:
    raw: RawPlace
    place: PlaceCandidate | None = None  # what the name resolved to, if anything

    @property
    def position(self) -> tuple[float, float] | None:
        if self.raw.lat is not None:
            return self.raw.lat, self.raw.lon
        if self.place and self.place.lat is not None:
            return self.place.lat, self.place.lon
        return None

    @property
    def ranked(self) -> bool:
        return bool(self.place and self.place.ranked)

    def is_same(self, c: PlaceCandidate) -> bool:
        """Is this map result the saved place? Maps disagree on ids, so go by name,
        and by spot as well where Beli gives one."""
        if self.raw.source != "beli":
            return _name_matches(self.raw.name or "", c.name)
        return (
            self.position is not None
            and haversine_m(*self.position, c.lat, c.lon) <= _SAME_SPOT_M
            and _same_name(self.raw.name or "", c.name)
        )

    def bonus(self, visit: date | None) -> float:
        if self.ranked:
            # Photos by a place you've ranked are most likely from there, so
            # don't ask again. This hides about 1 in 20 new places next door;
            # without it nearly every ranked place comes back as a question.
            logged = visit and any(abs((visit - d).days) <= 1 for d in self.raw.visits)
            return _SAVED_BONUS + _TIMING_BONUS * bool(logged)
        return _SAVED_BONUS + _TIMING_BONUS * self.closeness(visit)

    def days_from(self, visit: date | None) -> int | None:
        """Days between saving and visiting, 0 if the visit is inside the save's
        window. Negative = saved before going. None if the save isn't dated."""
        start, end = self.raw.saved_from, self.raw.saved_to
        if not (visit and start and end) or (end - start).days > _MAX_WINDOW_DAYS:
            return None
        if visit > end:
            return (end - visit).days
        return max(0, (start - visit).days)

    def closeness(self, visit: date | None) -> float:
        days = self.days_from(visit)
        return 0.0 if days is None else 0.5 ** (abs(days) / _HALF_LIFE_DAYS)

    def why(self, visit: date | None) -> str:
        if self.ranked:
            return "Already ranked in Beli"
        name = self.raw.source_list
        text = "Starred in Google Maps" if name == "Starred" else f"{name} list"
        days = self.days_from(visit)
        if days is None or abs(days) > 90:
            return text
        return f"{text}, saved {self._when(days)}"

    def _when(self, days: int) -> str:
        if days == 0:
            return "that day" if self.raw.saved_from == self.raw.saved_to else "around then"
        n = f"{abs(days)} day{'s' if abs(days) != 1 else ''}"
        return f"{n} {'before' if days < 0 else 'after'}"

    def apart(self, visit: date | None) -> int | None:
        """Days between the visit and anything Beli has dated for this place."""
        days = [abs((visit - d).days) for d in self.raw.visits] if visit else []
        days = [n for n in days if n <= _LOGGED_LATE_DAYS]  # other visits say nothing about this one
        saved = self.days_from(visit)
        return min(days + ([] if saved is None else [abs(saved)]), default=None)

    def why_far(self, visit: date | None, distance_m: float | None) -> str:
        days = self.days_from(visit)
        if self.ranked:
            text = "Already ranked in Beli"
        elif days is None or abs(days) > 90:
            text = "On your list"
        else:
            text = f"Saved {self._when(days)}"
        return text if distance_m is None else f"{text} · {_miles(distance_m)}"


class SavedPlaces:
    """Answers "is this one of mine?" for a place, and "any of mine near here?"."""

    def __init__(self, saves: list[Save] = ()):
        # Ranked last, so that it wins where one place is on several lists.
        self._saves = sorted(saves, key=lambda s: s.ranked)
        self._by_id = {s.place.place_id: s for s in self._saves if s.place}
        # A bare list entry is only a name, and its lookup may have landed on a
        # namesake in another city. So an exact name next to a photo counts,
        # except when the position is known, or when it's from Beli (exact ids).
        self._by_name = {
            _norm(s.raw.name or ""): s
            for s in self._saves if s.raw.lat is None and s.raw.source != "beli"
        }

    def near(self, lat: float, lon: float) -> list[tuple[float, Save]]:
        out = []
        for s in self._saves:
            # The first test is only there to skip far ones cheaply (0.002° > REACH_M).
            if s.position and abs(s.position[0] - lat) < 0.002:
                d = haversine_m(lat, lon, *s.position)
                if d <= REACH_M:
                    out.append((d, s))
        return sorted(out, key=lambda pair: pair[0])

    def around(self, raw: RawPlace, search: Search) -> list[tuple[float, Save]]:
        """The user's own places that this search covers. Never one that's further
        away, or that has no position to tell by."""
        out = []
        for s in self._saves:
            if not (s.place and s.position):
                continue
            d = haversine_m(raw.lat, raw.lon, *s.position)
            if d > search.miles * MILE_M:
                continue
            apart = s.apart(raw.visit_date)
            if d <= search.any_m or (inf if apart is None else apart) <= search.days:
                out.append((d, s))
        return out

    def named(self, text: str) -> list[Save]:
        return [s for s in self._saves if s.place and has_words(text, s.place.name)]

    def find(self, c: PlaceCandidate, nearby: list[tuple[float, Save]]) -> Save | None:
        if c.place_id in self._by_id:
            return self._by_id[c.place_id]
        for _, s in nearby:
            if s.is_same(c):
                return s
        return self._by_name.get(_norm(c.name))


# ---- matching ---------------------------------------------------------------


def match_maps_place(raw: RawPlace, client) -> MatchedPlace:
    query = f"{raw.name}, {raw.address}" if raw.address else raw.name or ""
    food = _food(client.text_search(query))
    if raw.lat is not None:  # position known: only a hit at that spot is the place
        food = [
            c for c in food
            if c.lat is None or haversine_m(raw.lat, raw.lon, c.lat, c.lon) <= REACH_M
        ]
    if not food:
        # Nothing edible came back (a park, a hotel, or no hit at all). Beli
        # only takes restaurants, so surface it rather than mismatching it.
        return MatchedPlace(bucket="want_to_try", status="no_match", raw=raw)
    cand = food[0]
    if not _name_matches(raw.name or "", cand.name):
        # Best food hit doesn't look like what she saved. Don't call that
        # confident; hand it back as a one-tap confirmation instead.
        return MatchedPlace(
            bucket="want_to_try", status="ambiguous", raw=raw, candidates=[cand]
        )
    return MatchedPlace(bucket="want_to_try", status="confident", raw=raw, match=cand)


def decide(cands: list[PlaceCandidate], scores: dict[str, float]) -> dict:
    """The place that clearly leads, or the contenders if none does."""
    ranked = sorted(cands, key=lambda c: -scores[c.place_id])
    lead = scores[ranked[0].place_id] - _CLEAR_LEAD
    contenders = [c for c in ranked if scores[c.place_id] > lead + 1e-9]
    if len(contenders) > 1:
        return {"status": "ambiguous", "match": None, "candidates": contenders[:_MAX_CHOICES]}
    return {"status": "confident", "match": ranked[0], "candidates": ranked[1 : _MAX_CHOICES + 1]}


def match_photo_cluster(
    raw: RawPlace, client, saved: SavedPlaces | None = None
) -> MatchedPlace:
    """Decide which place a visit was, weighing distance, saves and save dates."""
    saved = saved or SavedPlaces()
    nearby = saved.near(raw.lat, raw.lon)

    # Good to about a block, a position can support a save but not pick a restaurant.
    found = [] if raw.rough else client.nearby_food(raw.lat, raw.lon)
    cands = {c.place_id: c for c in _food(found) if c.lat is not None}
    for _, s in nearby:
        # Photo GPS drifts past the lookup radius, so saves join on their own.
        # Compared by name too: name search and nearby search can give the same
        # place different ids.
        if not s.place:
            continue
        lat, lon = s.position
        if s.raw.source == "beli":
            # Beli's own name and link are what "Rank in Beli" needs, so its
            # entry replaces the map's.
            cands = {i: c for i, c in cands.items() if i != s.place.place_id and not s.is_same(c)}
        elif s.place.place_id in cands or any(
            _name_matches(s.place.name, c.name) for c in cands.values()
        ):
            continue
        cands[s.place.place_id] = s.place.model_copy(update={"lat": lat, "lon": lon})
    for id_ in raw.not_places:
        cands.pop(id_, None)
    if not cands:
        return MatchedPlace(bucket="been", status="no_match", raw=raw)

    for c in cands.values():
        c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
        c.score = max(0.0, 1 - c.distance_m / REACH_M)
        s = saved.find(c, nearby)
        if s:
            c.score += s.bonus(raw.visit_date)
            c.why = s.why(raw.visit_date)

    scores = {c.place_id: c.score for c in cands.values()}
    return MatchedPlace(bucket="been", raw=raw, **decide(list(cands.values()), scores))


def match_wider(raws: list[RawPlace], client, saved: SavedPlaces) -> list[MatchedPlace]:
    """The visits on a card the user said "Look harder" to, with what the next
    search finds. One that finds nothing new goes straight on to the next; empty
    if there's no next one."""
    for search in range(raws[0].search, max(SEARCHES) + 1):
        reach_m = SEARCHES[search].any_m
        if reach_m and getattr(client, "local", False):
            client.prefetch_nearby([(r.lat, r.lon) for r in raws], reach_m)
        wider = [r.model_copy(update={"search": search}) for r in raws]
        found = [_look_wider(r, client, saved) for r in wider]
        if any(found):
            return [
                MatchedPlace(bucket="been", status="ambiguous", raw=r, candidates=options)
                for r, options in zip(wider, found)
            ]
    return []


def _look_wider(raw: RawPlace, client, saved: SavedPlaces) -> list[PlaceCandidate]:
    search = SEARCHES[raw.search]
    around = saved.around(raw, search)
    mine = []
    for d, s in around:
        if s.place.place_id in raw.not_places:
            continue
        apart = s.apart(raw.visit_date)
        # Above 1, so ahead of places that aren't saved.
        score = 1 + (0.5 ** (apart / _HALF_LIFE_DAYS) if apart is not None else 0) + _nearness(d)
        lat, lon = s.position
        mine.append(s.place.model_copy(update={
            "lat": lat, "lon": lon, "distance_m": d, "score": score, "why": s.why_far(raw.visit_date, d),
        }))
    found = sorted(mine, key=lambda c: -c.score)[:search.saves]
    if not search.any_m:
        return found

    near = [(d, s) for d, s in around if d <= search.any_m]
    others = []
    for c in _food(client.nearby_food(raw.lat, raw.lon, search.any_m)):
        # One of the saves is in the list above already, or has been ruled out.
        if c.lat is None or c.place_id in raw.not_places or saved.find(c, near):
            continue
        c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
        c.score = _nearness(c.distance_m)
        others.append(c)
    return found + sorted(others, key=lambda c: -c.score)[: search.choices - len(found)]


def _nearness(metres: float | None) -> float:
    return 0.0 if metres is None else 1 / (1 + metres / 1000)


def find_by_name(text: str, raw: RawPlace, client, saved: SavedPlaces) -> list[PlaceCandidate]:
    """Restaurants called this: the user's own first, then by distance from the photos."""
    if not _plain(text):
        return []
    mine = saved.named(text)
    out = []
    for s in mine:
        lat, lon = s.position or (None, None)
        d = haversine_m(raw.lat, raw.lon, lat, lon) if s.position else None
        out.append(s.place.model_copy(update={
            "lat": lat, "lon": lon, "distance_m": d, "why": s.why_far(raw.visit_date, d),
        }))
    search = getattr(client, "find_food", None)
    others = _food(search(text, raw.lat, raw.lon) if search else client.text_search(text))
    for c in others:
        if c.lat is not None and not any(c.place_id == s.place.place_id or s.is_same(c) for s in mine):
            c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
            c.why = " · ".join(x for x in (c.address, _miles(c.distance_m)) if x)
            out.append(c)
    out.sort(key=lambda c: (c.place_id not in {s.place.place_id for s in mine},
                            float("inf") if c.distance_m is None else c.distance_m))
    return out[:_MAX_CHOICES]
