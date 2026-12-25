from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from beli_tool.clustering import haversine_m
from beli_tool.ledger import Ledger
from beli_tool.matcher import (
    SEARCHES, Save, SavedPlaces, decide, find_by_name, match_maps_place, match_photo_cluster,
    match_wider,
)
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace
from beli_tool.photos_collector import visit_from

# Photographed on this many different days = home or work, not a restaurant.
_HOME_DAYS = 15
_ROUGH_REACH_M = 100.0
_SAME_SPOT_M = 50.0  # visits this close, with the same options, share a card
# Between two photos of one visit, this much time and distance is a change of place.
_MOVED_MIN, _MOVED_M = 30, 40.0


@dataclass
class Queue:
    want_to_try: list[MatchedPlace] = field(default_factory=list)
    been: list[MatchedPlace] = field(default_factory=list)
    review: list[MatchedPlace] = field(default_factory=list)
    # Visits not suggested, by reason, so nothing disappears unannounced.
    left_out: dict[str, int] = field(default_factory=dict)
    notice: str | None = None  # something the user has to know or fix
    # Photos that no search placed, a list of visits for each card they were on.
    unplaced: list[list[RawPlace]] = field(default_factory=list)
    # Makes the cards again after the user moved photos, looking up only what changed.
    deal: Callable[[], None] = lambda: None
    find: Callable[[str, RawPlace], list[PlaceCandidate]] = lambda text, raw: []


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
    nones = ledger.old_nones()
    handled = ledger.handled_ids("been") - nones
    splits = ledger.splits()
    fresh = [
        r for whole in photo_raws for r in split_visit(whole, splits)
        if not any(visit_id(ref) in handled for ref in r.photo_refs or [r.photo_ref])
    ]
    # The cap is there to bound lookups that cost money.
    local = getattr(client, "local", False)
    visits, not_picked = select_visits(fresh, saved, None if local else max_visits)
    total = len(maps_places) + len(visits)
    # Kept, so that deal() only has to redo what a change touched: it runs on
    # every one, and the user is waiting.
    matched: dict[tuple, MatchedPlace] = {}
    searched: dict[tuple, list[MatchedPlace]] = {}
    merged: dict[tuple, tuple] = {}
    visit_of = {ref: i for i, whole in enumerate(visits) for ref in whole.photo_refs}

    def deal() -> None:
        nonlocal done
        splits = ledger.splits()
        pieces, wider = {}, defaultdict(list)
        changed = {visit_of[photo] for photo in splits if photo in visit_of}
        for i, whole in enumerate(visits):
            if i not in changed and not whole.split:
                pieces[i,] = whole
                continue
            for r in split_visit(whole, splits):
                if r.search:
                    wider[r.split].append(r)
                else:
                    pieces[r.split, r.not_places, r.photo_ref, *r.photo_refs] = r
        new = [r for key, r in pieces.items() if key not in matched]
        if local and new:
            client.prefetch_nearby([(r.lat, r.lon) for r in new if not r.rough])
        been: list[MatchedPlace] = []
        left_out = {**not_picked, "no_place": 0, "ranked": 0}
        for key, raw in pieces.items():
            if key not in matched:
                matched[key] = match_photo_cluster(raw, client, saved)
                done += 1
                if on_progress:
                    on_progress(min(done, total), total)
            m = matched[key]
            options = [m.match] if m.match else m.candidates
            if m.status == "no_match":
                left_out["no_place"] += 1
            elif all(c.ranked for c in options):
                left_out["ranked"] += 1
            elif not (m.match and m.match.place_id in handled):
                # An ambiguous card has no .match to dedupe on; webapp._visible
                # filters it by candidate instead.
                been.append(m)
        unplaced = []
        for label, raws in wider.items():
            key = (label, raws[0].search, *(ref for r in raws for ref in r.photo_refs))
            if key not in searched:
                searched[key] = match_wider(raws, client, saved)
            been += searched[key]
            if not searched[key]:
                unplaced.append(raws)
        if local and client.problem:
            q.notice = (
                f"{client.problem}, so only your saved places are matched. "
                "Check your internet connection, then tap Rescan."
            )
        q.been = _one_card_per_place(been, merged)
        q.unplaced = unplaced
        q.left_out = {why: n for why, n in left_out.items() if n}

    deal()
    if not (local and client.problem):
        _bring_back(ledger, q.been, nones)
        if nones:
            deal()
    q.deal = deal
    q.find = lambda text, raw: find_by_name(text, raw, client, saved)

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


def _bring_back(ledger: Ledger, cards: list[MatchedPlace], nones: set[str]) -> None:
    """Go on from an old "None of these" where the new one would: with the next search."""
    back = []
    for card in cards:
        visits = [v for v in card.visits if visit_id(v.raw.photo_ref) in nones]
        shown = [c for c in [card.match, *card.candidates] if c]
        # Picking a ranked place was stored the same way, so then ask that again.
        if visits and not any(c.ranked for c in shown):
            ledger.split([ref for v in visits for ref in v.raw.photo_refs], [c.place_id for c in shown], 1)
        back += [visit_id(v.raw.photo_ref) for v in visits]
    ledger.bring_back(back)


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
        if r.split:  # the user is working on it
            near_saved.append(r)
            continue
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


def split_visit(raw: RawPlace, splits: dict) -> list[RawPlace]:
    """A visit, divided the way the user split its photos."""
    parts = defaultdict(list)
    for p in raw.points:
        parts[splits.get(p.id, (None, frozenset(), 0))].append(p)
    if not parts or set(parts) == {(raw.split, raw.not_places, raw.search)}:
        return [raw]
    return [
        visit_from(points).model_copy(update={
            "split": label, "not_places": not_places, "search": search, "sorted": True})
        for (label, not_places, search), points in parts.items()
    ]


def _one_card_per_place(items: list[MatchedPlace], merged: dict[tuple, tuple]) -> list[MatchedPlace]:
    """Merge repeat visits, then put the best-evidenced suggestions on top.

    ``merged`` keeps each card by the visits on it, for the next time.
    """
    cards = []
    for group in _by_place(items):
        key = tuple(map(id, group))
        if key not in merged:
            card = merge_visits(group)
            merged[key] = (_priority(card), card, group)  # the group, so that its ids stay taken
        cards.append(merged[key])
    cards.sort(key=lambda entry: entry[0], reverse=True)
    return [card for _, card, _ in cards]


def _priority(m: MatchedPlace) -> tuple:
    # What was just split off or searched again, then saved places by strength of
    # evidence, then newest first. Where a ranked place is among the options it's probably that
    # one, so nothing's left to do. Visits known only from the Timeline come
    # after all of those, and the ones set aside for a wider search last.
    return (
        m.raw.search < 2, bool(m.raw.split), not m.raw.rough, _strength(m),
        not any(c.ranked for c in m.candidates), m.raw.visit_date or date.min,
    )


def _by_place(items: list[MatchedPlace]) -> list[list[MatchedPlace]]:
    """Which visits share a card. An unclear one joins the likeliest place it could
    be that another visit is clearly at; the user can split it off again."""
    places: dict[object, list[MatchedPlace]] = defaultdict(list)
    unclear = []
    for m in items:
        if m.raw.split:
            places["split", m.raw.split].append(m)
        elif m.match:
            places[m.match.place_id].append(m)
        else:
            unclear.append(m)
    spots: list[list[MatchedPlace]] = []
    by_option: dict[str, list[int]] = defaultdict(list)  # which spots could be this place
    for m in sorted(unclear, key=_strength, reverse=True):
        home = next((
            places[c.place_id] for c in m.candidates
            if c.place_id in places and any(_apart(m, v) <= _SAME_SPOT_M for v in places[c.place_id])
        ), None)
        if home is None:
            near = {i for c in m.candidates for i in by_option[c.place_id]}
            home = next((spots[i] for i in sorted(near) if _same_spot(m, spots[i][0])), None)
        if home is None:
            home = []
            spots.append(home)
            for c in m.candidates:
                by_option[c.place_id].append(len(spots) - 1)
        home.append(m)
    return list(places.values()) + spots


def _apart(a: MatchedPlace, b: MatchedPlace) -> float:
    return haversine_m(a.raw.lat, a.raw.lon, b.raw.lat, b.raw.lon)


def _same_spot(a: MatchedPlace, b: MatchedPlace) -> bool:
    if _apart(a, b) > _SAME_SPOT_M:
        return False
    ours, theirs = ({c.place_id for c in m.candidates} for m in (a, b))
    return 2 * len(ours & theirs) >= min(len(ours), len(theirs))


def merge_visits(group: list[MatchedPlace]) -> MatchedPlace:
    """One card for these visits, at the place they fit best on average."""
    scores: dict[str, float] = defaultdict(float)
    found: dict[str, PlaceCandidate] = {}
    for m in group:
        for c in [m.match, *m.candidates] if m.match else m.candidates:
            scores[c.place_id] += c.score / len(group)
            if c.place_id not in found or c.score > found[c.place_id].score:
                found[c.place_id] = c
    search = group[0].raw.search
    if search:  # a list to pick from, however far ahead the first one is
        options = sorted(found.values(), key=lambda c: -c.score)
        verdict = {"status": "ambiguous", "match": None, "candidates": options[: SEARCHES[search].choices]}
    else:
        verdict = decide(list(found.values()), scores)

    # The card's date, map and reason come from the visit that fits best.
    place = verdict["match"]
    group = sorted(group, key=lambda m: m.raw.visit_date or date.min, reverse=True)
    best = max(group, key=lambda m: (
        not m.raw.rough,
        place is None or place.place_id in {c.place_id for c in [m.match, *m.candidates] if c},
        _strength(m),
    ))
    group = [best] + [m for m in group if m is not best]
    refs = [ref for m in group for ref in m.raw.photo_refs]
    raw = best.raw.model_copy(
        update={
            "photo_refs": refs,
            "photo_ref": refs[0] if refs else best.raw.photo_ref,
            "photo_count": sum(m.raw.photo_count for m in group),
        }
    )
    return best.model_copy(
        update={
            **verdict,
            "raw": raw,
            "visit_refs": [m.raw.photo_ref for m in group if m.raw.photo_ref],
            "visits": group,
            "mixed": not any(m.raw.sorted for m in group) and (
                any(_moved(m.raw) for m in group)
                or (len(group) > 1 and any(m.status == "ambiguous" for m in group))
            ),
        }
    )


def _moved(raw: RawPlace) -> bool:
    """Did the photos of one visit move on, like to dessert next door?"""
    return any(
        (b.taken - a.taken).total_seconds() >= _MOVED_MIN * 60
        and haversine_m(a.lat, a.lon, b.lat, b.lon) >= _MOVED_M
        for a, b in zip(raw.points, raw.points[1:]) if not (a.rough or b.rough)
    )


def _strength(m: MatchedPlace) -> float:
    places = [m.match] if m.match else m.candidates
    return max((round(c.score, 1) for c in places if c.why and not c.ranked), default=0.0)
