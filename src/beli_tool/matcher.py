from __future__ import annotations

import unicodedata
from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher
from typing import NamedTuple

from beli_tool.clustering import haversine_m
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace

_FOOD_TYPES = {
    "restaurant", "food", "cafe", "coffee_shop", "bar", "bakery", "ice_cream_shop",
    "meal_takeaway",
}
_NAME_THRESHOLD = 0.6

# Which place a meal was at is decided by distance. Being on your lists counts for
# as much as 75 m; when you saved it only breaks ties, for at most 30 m.
REACH_M = 150.0  # how far a photo's GPS can plausibly be from the place it was taken in
_SAVED_BONUS = 0.5
_TIMING_BONUS = 0.2
_LOGGED_BONUS = 0.8  # ranked, with a visit logged that day
_HALF_LIFE_DAYS = 14
_MAX_WINDOW_DAYS = 60  # a save dated no better than this says nothing about timing
_CLEAR_LEAD = 0.15  # about 22 m, when nothing else separates two places
SAVES_M = 400.0  # every place of yours this near is always on the list
_SAVES_SHOWN, _MAX_CHOICES = 10, 12
_NAMES_SHOWN = 8
_SAME_SPOT_M = 75.0  # how far apart two maps can put one place
MILE_M = 1609.34


class Search(NamedTuple):
    miles: int  # your own places this near the photos
    any_m: int  # and every restaurant this near


# What each "None of these" brings up, nearest first. Nothing shown before comes back.
SEARCHES = {1: Search(2, 150), 2: Search(5, 500), 3: Search(15, 1000)}
_SEARCH_SAVES, _SEARCH_CHOICES = 12, 20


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
    if miles < 0.1:
        return f"{max(10, round(metres * 3.281, -1)):.0f} ft"
    return f"{miles:,.{0 if miles >= 10 else 1}f} mi"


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
            logged = visit and any(abs((visit - d).days) <= 1 for d in self.raw.visits)
            return _SAVED_BONUS + _LOGGED_BONUS * bool(logged)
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

    def why(self, visit: date | None, distance_m: float | None = None) -> str:
        name, days = self.raw.source_list, self.days_from(visit)
        if self.ranked:
            text = "Already ranked in Beli"
        elif days is not None and abs(days) <= 90:
            text = f"Saved {self._when(days)}"
        elif self.raw.source == "beli":
            text = "Saved on Beli"
        else:
            text = "Starred in Google Maps" if name == "Starred" else f"{name} list"
        return text if distance_m is None else f"{_miles(distance_m)} · {text}"

    def _when(self, days: int) -> str:
        if days == 0:
            return "that day" if self.raw.saved_from == self.raw.saved_to else "around then"
        n = f"{abs(days)} day{'s' if abs(days) != 1 else ''}"
        return f"{n} {'before' if days < 0 else 'after'}"


class SavedPlaces:
    """Answers "is this one of mine?" for a place, and "any of mine near here?"."""

    def __init__(self, saves: list[Save] = ()):
        # Ranked last, so that it wins where one place is on several lists.
        self._saves = sorted(saves, key=lambda s: s.ranked)
        self._by_id = {s.place.place_id: s for s in self._saves if s.place}
        # A save without a position is only a name, and looking it up may have landed
        # on a namesake in another city. So an exact name next to a photo counts.
        self._by_name = {_norm(s.raw.name or ""): s for s in self._saves if s.raw.lat is None}

    def near(self, lat: float, lon: float, reach_m: float = REACH_M) -> list[tuple[float, Save]]:
        """Everything of the user's within reach, nearest first."""
        out = []
        for s in self._saves:
            # The first test is only there to skip far ones cheaply.
            if s.position and abs(s.position[0] - lat) <= reach_m / 110_000:
                d = haversine_m(lat, lon, *s.position)
                if d <= reach_m:
                    out.append((d, s))
        return sorted(out, key=lambda pair: pair[0])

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


def leading(cands: list[PlaceCandidate]) -> list[PlaceCandidate]:
    """The places that a meal could well have been at: the likeliest, and any about as likely."""
    lead = max(c.score for c in cands) - _CLEAR_LEAD
    return [c for c in cands if c.score > lead + 1e-9]


def decide(cands: list[PlaceCandidate], reach_m: float = REACH_M) -> dict:
    """The place that clearly leads, or a list to pick from. Either way, every place
    of the user's that's nearby is on it, before the ones that aren't theirs."""
    ranked = sorted(cands, key=lambda c: -c.score)
    first = leading(ranked)
    match = first[0] if len(first) == 1 and (first[0].distance_m or 0) <= reach_m else None
    rest = [c for c in ranked if c is not match]
    mine = [c for c in rest if c.why][:_SAVES_SHOWN]
    others = [c for c in rest if not c.why]
    room = max(_MAX_CHOICES - len(mine), sum(not c.why for c in first))
    return {
        "status": "confident" if match else "ambiguous", "match": match, "candidates": mine + others[:room],
    }


def match_photo_cluster(
    raw: RawPlace, client, saved: SavedPlaces | None = None
) -> MatchedPlace:
    """Decide which place a meal was at: by distance, with a head start for the user's own."""
    saved = saved or SavedPlaces()
    blur = min(raw.accuracy, 2 * MILE_M)  # indoors, a phone can be several streets off, and knows it
    reach, whole = max(REACH_M, blur), max(SAVES_M, blur)
    nearby = saved.near(raw.lat, raw.lon, whole)

    # Good to about a block, a position can support a save but not pick a restaurant.
    found = [] if raw.rough else client.nearby_food(raw.lat, raw.lon)
    cands = {}
    for c in _food(found):
        if c.lat is None:
            continue
        s = saved.find(c, nearby)
        if s and s.place and not s.position and s.raw.source == "beli":  # Beli has no position for it
            c = s.place.model_copy(update={"lat": c.lat, "lon": c.lon})
        cands[c.place_id] = c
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
        c.score = max(0.0, 1 - c.distance_m / reach)
        s = saved.find(c, nearby)
        if s:
            # Past where the photos can be from, a save counts for less and less.
            c.score += s.bonus(raw.visit_date) * min(1.0, reach / max(c.distance_m, 1))
            c.why = s.why(raw.visit_date, c.distance_m)
    return MatchedPlace(bucket="been", raw=raw, **decide(list(cands.values()), reach))


def match_wider(raw: RawPlace, client, saved: SavedPlaces) -> MatchedPlace | None:
    """What the next search finds for a meal the user said "Look harder" to. One that
    finds nothing new goes straight on to the one after; None if there's none left."""
    for search in range(raw.search, max(SEARCHES) + 1):
        reach_m = SEARCHES[search].any_m
        if getattr(client, "local", False):
            client.prefetch_nearby([(raw.lat, raw.lon)], reach_m)
        wider = raw.model_copy(update={"search": search})
        options = _look_wider(wider, client, saved)
        if options:
            return MatchedPlace(bucket="been", status="ambiguous", raw=wider, candidates=options)
    return None


def _look_wider(raw: RawPlace, client, saved: SavedPlaces) -> list[PlaceCandidate]:
    """The nearest of the user's places that weren't on the card before, then the
    nearest other restaurants."""
    miles, any_m = SEARCHES[raw.search]
    nearby = saved.near(raw.lat, raw.lon, miles * MILE_M)
    mine = [
        s.place.model_copy(update={
            "lat": s.position[0], "lon": s.position[1], "distance_m": d, "why": s.why(raw.visit_date, d),
        })
        for d, s in nearby if s.place and s.place.place_id not in raw.not_places
    ][:_SEARCH_SAVES]
    others = []
    for c in _food(client.nearby_food(raw.lat, raw.lon, any_m)):
        # One of the user's is in the list above already, or has been ruled out.
        if c.lat is None or c.place_id in raw.not_places or saved.find(c, nearby):
            continue
        c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
        others.append(c)
    others.sort(key=lambda c: c.distance_m)
    return mine + others[: _SEARCH_CHOICES - len(mine)]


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
            "lat": lat, "lon": lon, "distance_m": d, "why": s.why(raw.visit_date, d),
        }))
    search = getattr(client, "find_food", None)
    others = _food(search(text, raw.lat, raw.lon) if search else client.text_search(text))
    for c in others:
        if c.lat is not None and not any(c.place_id == s.place.place_id or s.is_same(c) for s in mine):
            c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
            c.why = " · ".join(x for x in (_miles(c.distance_m), c.address) if x)
            out.append(c)
    out.sort(key=lambda c: (c.place_id not in {s.place.place_id for s in mine},
                            float("inf") if c.distance_m is None else c.distance_m))
    return out[:_NAMES_SHOWN]
