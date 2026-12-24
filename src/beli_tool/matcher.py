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
_MAX_CHOICES = 6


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
        name = self.raw.source_list
        text = "Starred in Google Maps" if name == "Starred" else f"On your {name} list"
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
        self._saves = list(saves)
        self._by_id = {s.place.place_id: s for s in self._saves if s.place}
        # A bare list entry is only a name, and its lookup may have landed on a
        # namesake in another city. So an exact name next to a photo counts,
        # except when Google itself gave the position.
        self._by_name = {_norm(s.raw.name or ""): s for s in self._saves if s.raw.lat is None}

    def near(self, lat: float, lon: float) -> list[tuple[float, Save]]:
        out = []
        for s in self._saves:
            if s.position:
                d = haversine_m(lat, lon, *s.position)
                if d <= REACH_M:
                    out.append((d, s))
        return sorted(out, key=lambda pair: pair[0])

    def find(self, c: PlaceCandidate, nearby: list[tuple[float, Save]]) -> Save | None:
        if c.place_id in self._by_id:
            return self._by_id[c.place_id]
        for _, s in nearby:
            if _name_matches(s.raw.name or "", c.name):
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

    cands = {c.place_id: c for c in _food(client.nearby_food(raw.lat, raw.lon)) if c.lat is not None}
    for _, s in nearby:
        # Photo GPS drifts past the lookup radius, so saves join on their own.
        # Compared by name too: name search and nearby search can give the same
        # place different ids.
        if s.place and s.place.place_id not in cands and not any(
            _name_matches(s.place.name, c.name) for c in cands.values()
        ):
            lat, lon = s.position
            cands[s.place.place_id] = s.place.model_copy(update={"lat": lat, "lon": lon})
    if not cands:
        return MatchedPlace(bucket="been", status="no_match", raw=raw)

    for c in cands.values():
        c.distance_m = haversine_m(raw.lat, raw.lon, c.lat, c.lon)
        c.score = max(0.0, 1 - c.distance_m / REACH_M)
        s = saved.find(c, nearby)
        if s:
            c.score += _SAVED_BONUS + _TIMING_BONUS * s.closeness(raw.visit_date)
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
