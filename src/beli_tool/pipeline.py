from __future__ import annotations

from collections import defaultdict
from collections.abc import Callable
from dataclasses import dataclass, field
from datetime import date

from beli_tool.ledger import Ledger
from beli_tool.matcher import (
    SAVES_M, Save, SavedPlaces, find_by_name, leading, match_maps_place, match_photo_cluster, match_wider,
)
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace
from beli_tool.photos_collector import visit_from

_HOME_M = 60.0  # food at home counts only this close to a saved place
_CLOSE_SECOND = 0.35  # about 50 m: how far a place still to rank can trail one that's done


@dataclass
class Queue:
    want_to_try: list[MatchedPlace] = field(default_factory=list)
    been: list[MatchedPlace] = field(default_factory=list)
    review: list[MatchedPlace] = field(default_factory=list)
    # Visits not suggested, by reason, so nothing disappears unannounced.
    left_out: dict[str, int] = field(default_factory=dict)
    notice: str | None = None  # something the user has to know or fix
    unplaced: list[RawPlace] = field(default_factory=list)  # meals that no search placed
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
    handled = ledger.handled_ids("been")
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
    visit_of = {ref: i for i, whole in enumerate(visits) for ref in whole.photo_refs}

    def deal() -> None:
        nonlocal done
        splits = ledger.splits()
        pieces = {}
        changed = {visit_of[photo] for photo in splits if photo in visit_of}
        for i, whole in enumerate(visits):
            if i not in changed and not whole.split:
                pieces[i,] = whole
                continue
            for r in split_visit(whole, splits):
                pieces[r.split, r.search, r.not_places, *r.photo_refs, r.photo_ref] = r
        new = [r for key, r in pieces.items() if key not in matched]
        if local and new:
            client.prefetch_nearby([(r.lat, r.lon) for r in new if not (r.rough or r.search)])
        been: list[MatchedPlace] = []
        unplaced = []
        left_out = {**not_picked, "no_place": 0, "ranked": 0}
        for key, raw in pieces.items():
            if key not in matched:
                matched[key] = (match_wider if raw.search else match_photo_cluster)(raw, client, saved)
                done += 1
                if on_progress:
                    on_progress(min(done, total), total)
            m = matched[key]
            if m is None:
                unplaced.append(raw)
            elif m.status == "no_match":
                left_out["no_place"] += 1
            elif settled(m, handled):
                left_out["ranked"] += settled(m, set())
            else:
                been.append(m)
        if local and client.problem:
            q.notice = (
                f"{client.problem}, so only your saved places are matched. "
                "Check your internet connection, then tap Rescan."
            )
        q.been = sorted(been, key=_priority, reverse=True)
        q.unplaced = unplaced
        q.left_out = {why: n for why, n in left_out.items() if n}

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
    near_saved, other = [], []
    left_out = {"home": 0, "older": 0}
    for r in raws:
        nearest = min((d for d, s in saved.near(r.lat, r.lon, SAVES_M) if not s.ranked), default=None)
        if r.home and not r.split and (nearest is None or nearest > _HOME_M):
            left_out["home"] += 1
        else:
            (other if nearest is None else near_saved).append(r)

    def newest_first(items):
        return sorted(items, key=lambda r: r.visit_date or date.min, reverse=True)

    picked = newest_first(near_saved) + newest_first(other)
    if max_visits and len(picked) > max_visits:
        left_out["older"] = len(picked) - max_visits
        picked = picked[:max_visits]
    return picked, {k: n for k, n in left_out.items() if n}


def split_visit(raw: RawPlace, splits: dict) -> list[RawPlace]:
    """A visit, divided the way the user split its photos."""
    parts = defaultdict(list)
    for p in raw.points:
        parts[splits.get(p.id, (None, frozenset(), 0))].append(p)
    if not parts or set(parts) == {(raw.split, raw.not_places, raw.search)}:
        return [raw]
    return [
        visit_from(points).model_copy(update={
            "split": label, "not_places": not_places, "search": search})
        for (label, not_places, search), points in parts.items()
    ]


def settled(m: MatchedPlace, handled: set[str]) -> bool:
    """Is this meal most likely at a place that's done, ranked in Beli or answered here?

    Not if a place that's still to rank is about as close: then it's a question.
    """
    if m.raw.split or m.raw.search:  # the user is working on it
        return False
    options = [m.match, *m.candidates] if m.match else m.candidates
    done = {c.place_id for c in options if c.ranked or c.place_id in handled}
    top = max(options, key=lambda c: c.score)
    return top.place_id in done and not any(
        c.why and c.place_id not in done and c.score >= top.score - _CLOSE_SECOND for c in options
    )


def _priority(m: MatchedPlace) -> tuple:
    # What was just split off or searched again first, and what was set aside for a
    # wider search last. In between: places still to rank by how surely it's them.
    options = [m.match, *m.candidates] if m.match else m.candidates
    first = leading(options)
    mine = [c.score for c in first if c.why and not c.ranked]
    return (
        m.raw.search < 2, bool(m.raw.split), not m.raw.rough, bool(m.match and mine),
        bool(mine) and not any(c.ranked for c in first), any(c.why and not c.ranked for c in options),
        round(max(mine, default=0.0), 1), m.raw.visit_date or date.min,
    )
