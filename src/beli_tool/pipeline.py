from __future__ import annotations

from collections import defaultdict
from dataclasses import dataclass, field
from datetime import date

from beli_tool.ledger import Ledger
from beli_tool.matcher import Save, SavedPlaces, match_maps_place, match_photo_cluster
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace

# Photographed on this many different days = home or work, not a restaurant.
_HOME_DAYS = 15
_GALLERY_CAP = 6
_ROUGH_REACH_M = 100.0


@dataclass
class Queue:
    want_to_try: list[MatchedPlace] = field(default_factory=list)
    been: list[MatchedPlace] = field(default_factory=list)
    review: list[MatchedPlace] = field(default_factory=list)
    # Visits not suggested, by reason, so nothing disappears unannounced.
    left_out: dict[str, int] = field(default_factory=dict)
    notice: str | None = None  # something the user has to know or fix


def visit_id(photo_ref: str) -> str:
    """Ledger key for dismissing one visit rather than a whole place."""
    return f"visit:{photo_ref}"


def build_queue(
    maps_places: list[RawPlace],
    photo_raws: list[RawPlace],
    client,
    ledger: Ledger,
    on_progress=None,
    max_visits: int | None = None,
    beli: list[Save] = (),
) -> Queue:
    q = Queue()
    ledger.date_saves(maps_places)
    _settle_ranked(ledger, beli)
    total = len(maps_places) + min(len(photo_raws), max_visits or len(photo_raws))
    done = 0

    wanted: list[MatchedPlace] = []
    for raw in maps_places:
        m = match_maps_place(raw, client)
        (q.review if m.status == "no_match" else wanted).append(m)
        done += 1
        if on_progress:
            on_progress(done, total)

    # Every save counts as evidence, resolved or not, handled or not.
    saved = SavedPlaces([Save(m.raw, m.match) for m in wanted + q.review] + list(beli))
    handled = ledger.handled_ids("been")
    fresh = [
        r for r in photo_raws
        if not any(visit_id(ref) in handled for ref in r.photo_refs or [r.photo_ref])
    ]
    # The cap is there to bound lookups that cost money.
    local = getattr(client, "local", False)
    visits, q.left_out = select_visits(fresh, saved, None if local else max_visits)
    if local:
        client.prefetch_nearby([(r.lat, r.lon) for r in visits if not r.rough])
        if client.problem:
            q.notice = (
                f"{client.problem}, so only your saved places are matched. "
                "Check your internet connection, then tap Rescan."
            )
    total = len(maps_places) + len(visits)

    been: list[MatchedPlace] = []
    for raw in visits:
        m = match_photo_cluster(raw, client, saved)
        options = [m.match] if m.match else m.candidates
        if m.status == "no_match":
            q.left_out["no_place"] = q.left_out.get("no_place", 0) + 1
        elif all(c.ranked for c in options):
            q.left_out["ranked"] = q.left_out.get("ranked", 0) + 1
        elif not (m.match and m.match.place_id in handled):
            # An ambiguous card has no .match to dedupe on; webapp._visible
            # filters it by candidate instead.
            been.append(m)
        done += 1
        if on_progress:
            on_progress(done, total)
    q.been = _one_card_per_place(been)

    # Already suggested, dealt with, or in Beli: not "to try".
    skip = ledger.handled_ids() | {m.match.place_id for m in q.been if m.match}
    skip |= {s.place.place_id for s in beli}
    for m in wanted:
        if m.match:
            if m.match.place_id in skip:
                continue
            skip.add(m.match.place_id)  # the same place can be on two lists
        q.want_to_try.append(m)
    return q


def _settle_ranked(ledger: Ledger, beli: list[Save]) -> None:
    """Take places off the to-rank list if they've been ranked in Beli since."""
    ranked = [s for s in beli if s.ranked]
    for card in ledger.to_rank():
        c = PlaceCandidate(category="", **{k: card[k] for k in ("place_id", "name", "address", "lat", "lon")})
        if any(s.place.place_id == c.place_id or (c.lat is not None and s.is_same(c)) for s in ranked):
            ledger.mark_added(c.place_id, c.name, "been")


def select_visits(
    raws: list[RawPlace], saved: SavedPlaces, max_visits: int | None = None
) -> tuple[list[RawPlace], dict[str, int]]:
    """Pick the visits worth a lookup: near a saved place first, then newest."""
    # No food label anywhere means the labels can't be read (macOS version,
    # other language), not that nobody ever ate.
    labels_work = any(r.food for r in raws)
    days: dict[tuple, set[date]] = defaultdict(set)
    for r in raws:
        if not r.rough:
            days[_block(r)].add(r.visit_date)

    near_saved, other = [], []
    left_out = {"home": 0, "no_food": 0, "rough": 0, "older": 0}
    for r in raws:
        if r.rough:
            # You were somewhere around here: only worth asking about a place you
            # saved around then.
            if any(
                d <= _ROUGH_REACH_M and s.closeness(r.visit_date) >= 0.5
                for d, s in saved.near(r.lat, r.lon) if not s.ranked
            ):
                near_saved.append(r)
            elif r.photo_refs:
                left_out["rough"] += 1
            continue
        food = r.food or not labels_work or r.food is None
        # In a city there's always a saved place nearby, so without food in the
        # photos that only counts if it was saved around then.
        by_save = any(
            (food and d <= 60) or s.closeness(r.visit_date) >= 0.5
            for d, s in saved.near(r.lat, r.lon) if not s.ranked
        )
        if len(days[_block(r)]) >= _HOME_DAYS and not (by_save and food):
            left_out["home"] += 1
        elif by_save:
            near_saved.append(r)
        elif food:
            other.append(r)
        else:
            left_out["no_food"] += 1

    def newest_first(items):
        return sorted(items, key=lambda r: r.visit_date or date.min, reverse=True)

    picked = newest_first(near_saved) + newest_first(other)
    if max_visits and len(picked) > max_visits:
        left_out["older"] = len(picked) - max_visits
        picked = picked[:max_visits]
    return picked, {k: n for k, n in left_out.items() if n}


def _block(r: RawPlace) -> tuple[float, float]:
    return round(r.lat, 3), round(r.lon, 3)  # roughly a 100 m square


def _one_card_per_place(items: list[MatchedPlace]) -> list[MatchedPlace]:
    """Merge repeat visits, then put the best-evidenced suggestions on top."""
    groups: dict[object, list[MatchedPlace]] = defaultdict(list)
    for m in items:
        key = m.match.place_id if m.match else frozenset(c.place_id for c in m.candidates)
        groups[key].append(m)

    cards = [merge_visits(group) for group in groups.values()]
    # Saved places by strength of evidence, then newest first. Where a ranked
    # place is among the options it's probably that one, so nothing's left to do.
    # Visits known only from the Timeline come after all of those.
    cards.sort(
        key=lambda m: (
            not m.raw.rough, _strength(m), not any(c.ranked for c in m.candidates), m.raw.visit_date or date.min
        ),
        reverse=True,
    )
    return cards


def merge_visits(group: list[MatchedPlace]) -> MatchedPlace:
    """One card for visits that matched the same place."""
    group = sorted(group, key=lambda m: m.raw.visit_date or date.min, reverse=True)
    best = max(group, key=lambda m: (not m.raw.rough, _strength(m)))
    in_order = [best] + [m for m in group if m is not best]
    photos = [(ref, m.raw.photo_ref) for m in in_order for ref in m.raw.photo_refs]
    raw = best.raw.model_copy(
        update={
            "photo_refs": [ref for ref, _ in photos[:_GALLERY_CAP]],
            "photo_ref": photos[0][0] if photos else best.raw.photo_ref,
            "photo_count": sum(m.raw.photo_count for m in group),
        }
    )
    return best.model_copy(
        update={
            "raw": raw,
            "visit_refs": [m.raw.photo_ref for m in in_order if m.raw.photo_ref],
            "photo_visits": [visit for _, visit in photos[:_GALLERY_CAP]],
            "visits": group,
        }
    )


def _strength(m: MatchedPlace) -> float:
    places = [m.match] if m.match else m.candidates
    return max((round(c.score, 1) for c in places if c.why and not c.ranked), default=0.0)
