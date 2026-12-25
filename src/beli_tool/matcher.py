from __future__ import annotations

from dataclasses import dataclass
from datetime import date
from difflib import SequenceMatcher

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
_MAX_WINDOW_DAYS = 60  # a save dated no better than this says nothing about timing
_CLEAR_LEAD = 0.15  # about 22 m, when nothing else separates two places
_MAX_CHOICES = 8
_SAME_SPOT_M = 75.0  # how far apart two maps can put one place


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
        if days == 0:
            exact = self.raw.saved_from == self.raw.saved_to
            return f"{text}, saved {'that day' if exact else 'around then'}"
        n = f"{abs(days)} day{'s' if abs(days) != 1 else ''}"
        return f"{text}, saved {n} {'before' if days < 0 else 'after'}"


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
    if not cands:
        return MatchedPlace(bucket="been", status="no_match", raw=raw)

    for c in cands.values():
        c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
        c.score = max(0.0, 1 - c.distance_m / REACH_M)
        s = saved.find(c, nearby)
        if s:
            c.score += s.bonus(raw.visit_date)
            c.why = s.why(raw.visit_date)

    ranked = sorted(cands.values(), key=lambda c: -c.score)
    contenders = [c for c in ranked if ranked[0].score - c.score < _CLEAR_LEAD]
    if len(contenders) > 1:
        return MatchedPlace(
            bucket="been", status="ambiguous", raw=raw, candidates=contenders[:_MAX_CHOICES]
        )
    return MatchedPlace(
        bucket="been", status="confident", raw=raw,
        match=ranked[0], candidates=ranked[1 : _MAX_CHOICES + 1],
    )
