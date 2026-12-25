from __future__ import annotations

from datetime import date
from typing import Literal

from pydantic import BaseModel, Field


class RawPlace(BaseModel):
    source: Literal["maps", "photos", "beli", "timeline"]
    name: str | None = None
    address: str | None = None
    lat: float | None = None
    lon: float | None = None
    visit_date: date | None = None
    photo_ref: str | None = None
    photo_refs: list[str] = Field(default_factory=list)
    photo_count: int = 0
    # Did Photos label any picture as food? None = no labels to go on.
    food: bool | None = None
    # The photos themselves (clustering.PhotoPoint), so that a visit can be split.
    points: list = Field(default_factory=list, exclude=True)
    split: str | None = None  # set when the user put these photos on their own card
    sorted: bool = False  # the user has been through these photos and taken some out
    not_places: frozenset[str] = frozenset()  # places the user said these aren't from
    # How far to look: 0 nearby, then what "None of these" asks for (see matcher.SEARCHES).
    search: int = 0
    rough: bool = False  # the position is only good to about a block
    note: str | None = None  # shown on the card
    source_list: str | None = None
    url: str | None = None
    exported: date | None = None  # date of the Takeout export it first shows up in
    # When it was saved, as a window: equal when Google gave an exact date,
    # apart when it's only known to fall between two exports, None if unknown.
    saved_from: date | None = None
    saved_to: date | None = None
    visits: list[date] = Field(default_factory=list)  # logged in Beli, if ranked there


class PlaceCandidate(BaseModel):
    place_id: str
    name: str
    address: str
    category: str
    distance_m: float | None = None
    lat: float | None = None
    lon: float | None = None
    # Why it's suggested, e.g. "Starred, saved 3 days before". None if not saved.
    why: str | None = None
    score: float = 0.0
    link: str | None = None  # opens this place in Beli
    ranked: bool = False  # already ranked in Beli


class MatchedPlace(BaseModel):
    bucket: Literal["been", "want_to_try"]
    status: Literal["confident", "ambiguous", "no_match"]
    raw: RawPlace
    match: PlaceCandidate | None = None
    # ambiguous: the contenders. confident: the runners-up, for "wrong place?".
    candidates: list[PlaceCandidate] = Field(default_factory=list)
    # One photo per visit merged into this card, identifying the visits. The first
    # is the one the match and the map come from.
    visit_refs: list[str] = Field(default_factory=list)
    visits: list[MatchedPlace] = Field(default_factory=list)  # the same visits, before merging
    mixed: bool = False  # the photos could be from more than one place
