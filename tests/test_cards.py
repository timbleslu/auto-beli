"""One card per restaurant, splitting it, and how far "Look harder" looks."""
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

import pytest

from beli_tool import pipeline
from beli_tool.clustering import PhotoPoint
from beli_tool.ledger import Ledger
from beli_tool.matcher import Save
from beli_tool.models import PlaceCandidate, RawPlace
from beli_tool.photos_collector import visit_from
from beli_tool.pipeline import build_queue
from beli_tool.webapp import create_app

LAT, LON = 40.7, -73.9


def _north(metres):
    return LAT + metres / 111_195


class Map:
    """Restaurants by name and metres north of where the photos are."""

    def __init__(self, **metres):
        self._metres = metres

    def _found(self, name):
        return {"place_id": name, "name": name, "vicinity": "Main St", "types": ["restaurant"],
                "geometry": {"location": {"lat": _north(self._metres[name]), "lng": LON}}}

    def nearby_food(self, lat, lon, radius_m=60):
        return [self._found(n) for n, m in self._metres.items() if abs(_north(m) - lat) * 111_195 <= radius_m]

    def text_search(self, query):
        return [self._found(n) for n in self._metres if query.lower() in n.lower()]


def _meal(day, *photos, metres=0):
    """Photos five minutes apart. A photo can be (name, minutes, metres) to differ."""
    points = []
    for i, p in enumerate(photos):
        name, minutes, north = p if isinstance(p, tuple) else (p, 5 * i, metres)
        points.append(PhotoPoint(name, _north(north), LON, datetime(*day, 19) + timedelta(minutes=minutes), True))
    return visit_from(points)


def _saved(name, metres, on, ranked=False):
    where = {"lat": _north(metres), "lon": LON}
    return Save(
        RawPlace(source="beli", name=name, source_list="Want to Try", saved_from=on, saved_to=on, **where),
        PlaceCandidate(place_id=name, name=name, address="", category="restaurant", ranked=ranked, **where),
    )


def _app(visits, client, beli=(), ledger=None):
    ledger = ledger or Ledger(":memory:")
    return TestClient(create_app(build_queue([], visits, client, ledger, beli=beli), ledger))


def _cards(app):
    return app.get("/api/queue").json()["been"]


def _photos(cards):
    return sorted(sorted(c["photo_refs"]) for c in cards)


def _choices(card):
    return [c["name"] for c in card["candidates"]]


# ---- one card per restaurant ----


def test_every_photo_of_a_place_is_on_its_card():
    visits = [_meal((2026, 4, 1), *"abcdefgh"), _meal((2026, 5, 1), "i", "j")]
    [card] = _cards(_app(visits, Map(Lilia=5)))
    assert card["name"] == "Lilia" and len(card["photo_refs"]) == 10 and not card["mixed"]


def test_an_unclear_visit_joins_the_likeliest_place_next_to_it():
    clear, unclear = _meal((2026, 4, 1), "a", metres=-20), _meal((2026, 5, 1), "b", metres=25)
    [card] = _cards(_app([clear, unclear], Map(Lilia=0, Bar=50)))
    assert card["name"] == "Lilia" and card["mixed"]  # so the page asks if they're from two places


def test_unclear_visits_to_one_spot_share_a_card():
    visits = [_meal((2026, 4, 1), "a", metres=14), _meal((2026, 5, 1), "b", metres=16)]
    [card] = _cards(_app(visits, Map(Lilia=0, Bar=30)))
    assert card["status"] == "ambiguous" and _photos([card]) == [["a", "b"]]


def test_photos_that_moved_on_during_a_visit_are_pointed_out():
    [card] = _cards(_app([_meal((2026, 4, 1), "a", ("b", 45, 50))], Map(Lilia=0)))
    assert card["mixed"]


# ---- split ----


def test_split_photos_get_their_own_card_without_the_place_they_are_not_from():
    visits = [_meal((2026, 4, 1), "dinner", "dessert"), _meal((2026, 5, 1), "again")]
    ledger, places = Ledger(":memory:"), Map(Lilia=0, Gelato=40)
    app = _app(visits, places, ledger=ledger)
    app.post("/api/split", json={"photo_refs": ["dessert"], "not_places": ["Lilia"]})
    split, rest = _cards(app)
    assert (split["name"], split["photo_refs"]) == ("Gelato", ["dessert"])
    assert rest["name"] == "Lilia" and _photos([rest]) == [["again", "dinner"]]
    assert _photos(_cards(_app(visits, places, ledger=ledger))) == [["again", "dinner"], ["dessert"]]  # after a restart

    app.post("/api/unsplit", json={"photo_refs": ["dessert"]})
    assert _photos(_cards(app)) == [["again", "dessert", "dinner"]]


def test_a_split_card_stays_when_the_other_half_is_answered():
    app = _app([_meal((2026, 4, 1), "a", "b", metres=15)], Map(Lilia=0, Bar=30))
    app.post("/api/split", json={"photo_refs": ["b"]})
    app.post("/api/confirm", json={"place_id": "Lilia", "name": "Lilia", "visit_refs": ["a"], "photo_refs": ["a"]})
    [card] = _cards(app)
    assert card["photo_refs"] == ["b"] and _choices(card) == ["Bar"]


def test_a_card_the_user_took_photos_off_is_not_asked_about_two_places_again():
    app = _app([_meal((2026, 4, 1), "a", ("b", 45, 50), ("c", 50, 50))], Map(Lilia=0))
    assert [c["mixed"] for c in _cards(app)] == [True]
    app.post("/api/drop", json={"photo_refs": ["c"]})
    assert [(c["photo_refs"], c["mixed"]) for c in _cards(app)] == [(["a", "b"], False)]


# ---- look harder ----

VISIT = _meal((2026, 4, 10), "a", "b")
SAVES = [
    _saved("Before", 3000, date(2026, 4, 8)),
    _saved("After", 9000, date(2026, 4, 14)),
    _saved("Ranked since", 5000, date(2026, 4, 1), ranked=True),
    _saved("Month later", 3000, date(2026, 5, 10)),
    _saved("Long ago", 3000, date(2025, 1, 1)),
    _saved("Long ago, near", 300, date(2025, 1, 1)),
    _saved("That day, far away", 160_000, date(2026, 4, 10)),  # 100 miles
]


def _none(app, card):
    shown = [card["place_id"], *(c["place_id"] for c in card["candidates"])]
    body = {"photo_refs": card["photo_refs"], "not_places": [p for p in shown if p], "search": card["search"]}
    return app.post("/api/none", json=body).json()["search"]


def test_each_time_it_looks_further_and_never_past_the_last_distance():
    app = _app([VISIT], Map(Lilia=0, Diner=400), SAVES)
    shown = []
    for search in (1, 2, 3, 0):
        assert _none(app, _cards(app)[0]) == search
        shown += [(c["miles"], c["last_search"], _choices(c)) for c in _cards(app)]
    assert shown == [
        (2, False, ["Before"]),
        (5, False, ["Ranked since", "Long ago, near", "Month later", "Diner"]),
        (15, True, ["After", "Long ago"]),
    ]


def test_an_option_says_when_it_was_saved_and_how_far_it_is():
    app = _app([VISIT], Map(Lilia=0), SAVES)
    _none(app, _cards(app)[0])
    assert _cards(app)[0]["candidates"][0]["why"] == "Saved 2 days before · 1.9 mi"
    _none(app, _cards(app)[0])
    assert next(c for c in _cards(app)[0]["candidates"] if c["name"] == "Ranked since")["ranked"]


def test_what_an_older_version_offered_from_far_away_is_gone():
    """It had two searches, and the first one had no limit."""
    ledger = Ledger(":memory:")
    ledger.split(["a", "b"], ["Lilia"], 1)
    app = _app([VISIT], Map(Lilia=0), [_saved("Far", 160_000, date(2026, 4, 10))], ledger)
    assert _cards(app) == [] and len(app.get("/api/queue").json()["unplaced"]) == 1


def test_photos_in_couldnt_place_stay_there_now_that_there_is_a_third_search(tmp_path):
    ledger = Ledger(tmp_path / "db")
    ledger.conn.execute("PRAGMA user_version = 1")
    ledger.split(["a", "b"], ["Lilia"], 3)
    for _ in range(2):  # and only what that version put there
        ledger = Ledger(tmp_path / "db")
        app = _app([VISIT], Map(Lilia=0), SAVES, ledger)
        assert _cards(app) == [] and len(app.get("/api/queue").json()["unplaced"]) == 1


def test_after_that_the_card_goes_last_and_searches_wider():
    other = _meal((2026, 1, 1), "z", metres=30_000)
    app = _app([VISIT, other], Map(Lilia=0, Diner=400, Farm=30_000), SAVES)
    _none(app, next(c for c in _cards(app) if "a" in c["photo_refs"]))
    assert _none(app, _cards(app)[0]) == 2
    first, wide = _cards(app)
    assert first["name"] == "Farm"
    # Nothing that was already turned down, and the user's own places first.
    assert _choices(wide) == ["Ranked since", "Long ago, near", "Month later", "Diner"]


def test_saved_places_come_first_even_if_only_one_visit_was_near_the_save():
    visits = [VISIT, _meal((2025, 9, 1), "old")]
    app = _app(visits, Map(Lilia=0, Diner=400), [_saved("Month later", 3000, date(2026, 5, 10))])
    assert _none(app, _cards(app)[0]) == 2
    assert _choices(_cards(app)[0]) == ["Month later", "Diner"]


def test_still_no_leaves_it_to_the_user():
    ledger = Ledger(":memory:")
    app = _app([VISIT], Map(Lilia=0, Diner=400), SAVES, ledger)
    assert [_none(app, _cards(app)[0]) for _ in range(4)] == [1, 2, 3, 0]
    assert _cards(app) == []
    app = _app([VISIT], Map(Lilia=0, Diner=400), SAVES, ledger)  # still there after a restart
    [left] = app.get("/api/queue").json()["unplaced"]
    assert left["photo_refs"] == ["a", "b"] and left["visit_date"] == "2026-04-10"

    found = app.get("/api/find", params={"q": "lon ago", "ref": "a"}).json()
    assert [c["name"] for c in found] == ["Long ago, near", "Long ago"]
    assert [c["name"] for c in app.get("/api/find", params={"q": "DINER", "ref": "a"}).json()] == ["Diner"]
    assert app.get("/api/find", params={"q": "x", "ref": "gone"}).status_code == 404

    drop = {"visit_refs": left["visit_refs"], "bucket": "been"}
    app.post("/api/skip", json=drop)
    assert app.get("/api/queue").json()["unplaced"] == []
    app.post("/api/undo", json=drop)
    app.post("/api/ask-again", json={"photo_refs": left["photo_refs"]})
    assert [c["name"] for c in _cards(app)] == ["Lilia"]
    assert app.get("/api/queue").json()["unplaced"] == []


def test_a_search_that_finds_nothing_is_skipped():
    app = _app([VISIT], Map(Lilia=0, Diner=400))
    assert _none(app, _cards(app)[0]) == 2  # no saves around then, so it goes on
    app = _app([VISIT], Map(Lilia=0))
    assert _none(app, _cards(app)[0]) == 0


def test_undo_takes_back_one_none_at_a_time():
    app = _app([VISIT], Map(Lilia=0, Diner=400), SAVES)
    _none(app, _cards(app)[0])
    _none(app, _cards(app)[0])
    app.post("/api/unsplit", json={"photo_refs": ["a", "b"]})
    assert _choices(_cards(app)[0])[0] == "Before"
    app.post("/api/unsplit", json={"photo_refs": ["a", "b"]})
    assert _cards(app)[0]["name"] == "Lilia"


def test_picking_a_place_that_waits_to_be_ranked_adds_the_photos_and_undo_takes_them_off():
    app = _app([VISIT], Map(Lilia=0), SAVES)
    app.post("/api/confirm", json={"place_id": "Before", "name": "Before", "visit_refs": ["x"], "photo_refs": ["x"]})
    _none(app, _cards(app)[0])
    pick = {"place_id": "Before", "visit_refs": ["a"]}
    assert not _cards(app)[0]["candidates"][0]["ranked"]
    app.post("/api/confirm", json={**pick, "name": "Before", "photo_refs": ["a", "b"]})
    [place] = app.get("/api/queue").json()["to_rank"]
    assert place["photo_refs"] == ["x", "a", "b"] and "before" not in place
    app.post("/api/undo", json=pick)
    data = app.get("/api/queue").json()
    assert data["to_rank"][0]["photo_refs"] == ["x"] and data["been"][0]["photo_refs"] == ["a", "b"]


def test_a_place_already_done_is_marked_rather_than_offered_again():
    app = _app([VISIT], Map(Lilia=0), SAVES)
    app.post("/api/added", json={"place_id": "Before", "name": "Before", "bucket": "been"})
    _none(app, _cards(app)[0])
    done = next(c for c in _cards(app)[0]["candidates"] if c["name"] == "Before")
    assert done["ranked"] and done["why"] == "Already done"


# ---- not food, and what older versions dropped ----


def test_dropping_some_photos_keeps_the_rest_and_undo_puts_them_back():
    ledger, visits = Ledger(":memory:"), [_meal((2026, 4, 1), "menu", "dinner"), _meal((2026, 5, 1), "again")]
    app = _app(visits, Map(Lilia=0), ledger=ledger)
    app.post("/api/drop", json={"photo_refs": ["menu"]})
    assert _photos(_cards(app)) == [["again", "dinner"]]
    assert _photos(_cards(_app(visits, Map(Lilia=0), ledger=ledger))) == [["again", "dinner"]]  # after a restart
    app.post("/api/undrop", json={"photo_refs": ["menu"]})
    assert _photos(_cards(app)) == [["again", "dinner", "menu"]]


def test_photos_dropped_from_couldnt_place_are_gone_until_undone():
    ledger = Ledger(":memory:")
    app = _app([VISIT], Map(Lilia=0), ledger=ledger)
    assert _none(app, _cards(app)[0]) == 0
    app.post("/api/drop", json={"photo_refs": ["a", "b"]})
    data = _app([VISIT], Map(Lilia=0), ledger=ledger).get("/api/queue").json()
    assert data["unplaced"] == data["been"] == []
    app.post("/api/undrop", json={"photo_refs": ["a", "b"]})
    assert [u["photo_refs"] for u in app.get("/api/queue").json()["unplaced"]] == [["a", "b"]]


def test_an_old_none_of_these_comes_back_once_at_the_next_search():
    ledger = Ledger(":memory:")
    ledger.conn.execute("PRAGMA user_version = 0")  # made by an older version
    snack = _meal((2026, 3, 1), "s", metres=20_000)
    ledger.mark_dismissed("visit:a", "", "been")
    ledger.mark_dismissed("visit:s", "Not food", "been")
    places = Map(Lilia=0, Diner=400, Kiosk=20_000)
    app = _app([VISIT, snack], places, SAVES, ledger)
    [card] = _cards(app)
    assert card["search"] == 1 and _choices(card)[0] == "Before"

    ledger.mark_dismissed("visit:a", "", "been")
    assert _cards(_app([VISIT, snack], places, SAVES, ledger)) == []


def test_an_old_answer_that_may_have_been_a_ranked_place_is_asked_again():
    ledger = Ledger(":memory:")
    ledger.conn.execute("PRAGMA user_version = 0")
    ledger.mark_dismissed("visit:a", "", "been")
    saves = [_saved("Ranked", 0, None, ranked=True), _saved("New", 5, None)]
    [card] = _cards(_app([VISIT], Map(), saves, ledger))
    assert card["search"] == 0 and sorted(_choices(card)) == ["New", "Ranked"]


def test_a_split_that_arrives_after_the_answer_still_gets_its_card():
    """The page doesn't wait for one before sending the other."""
    app = _app([_meal((2026, 4, 1), "a", "b")], Map(Lilia=0, Gelato=40))
    app.post("/api/confirm", json={"place_id": "Lilia", "name": "Lilia", "visit_refs": ["b"], "photo_refs": ["b"]})
    app.post("/api/split", json={"photo_refs": ["a"], "not_places": ["Lilia"]})
    [card] = _cards(app)
    assert card["name"] == "Gelato" and card["photo_refs"] == ["a"]


def test_an_unclear_visit_is_only_compared_with_ones_that_share_an_option(monkeypatch):
    """Comparing each with all others took seconds in a big library, on every split."""
    n = 200
    visits = [_meal((2026, 4, 1), f"p{i}", metres=1000 * i + 15) for i in range(n)]
    places = Map(**{f"{side}{i}": 1000 * i + at for i in range(n) for side, at in (("L", 0), ("R", 30))})
    compared = []
    same_spot = pipeline._same_spot
    monkeypatch.setattr(pipeline, "_same_spot", lambda a, b: compared.append(1) or same_spot(a, b))
    visits.append(_meal((2026, 5, 1), "again", metres=16))
    q = build_queue([], visits, places, Ledger(":memory:"))
    assert len(q.been) == n and len(compared) <= 2


@pytest.mark.parametrize("change", ["drop", "split"])
def test_photos_taken_off_a_card_that_looked_harder_stay_off(change):
    app = _app([_meal((2026, 4, 10), "a", "b", "c")], Map(Lilia=0, Diner=400), SAVES)
    _none(app, _cards(app)[0])
    app.post(f"/api/{change}", json={"photo_refs": ["b"]})
    card = next(c for c in _cards(app) if "a" in c["photo_refs"])
    assert card["photo_refs"] == ["a", "c"] and card["search"] == 1


def test_a_change_only_redoes_the_cards_it_touches(monkeypatch):
    """Redoing all of them took half a second in a big library, on every click."""
    app = _app([_meal((2026, 4, 1), f"a{i}", f"b{i}", metres=1000 * i) for i in range(50)], Map(**{f"P{i}": 1000 * i for i in range(50)}))
    made = []
    merge_visits = pipeline.merge_visits
    monkeypatch.setattr(pipeline, "merge_visits", lambda group: made.append(1) or merge_visits(group))
    app.post("/api/drop", json={"photo_refs": ["b7"]})
    assert len(_cards(app)) == 50 and len(made) <= 2


def test_the_card_being_looked_at_stays_on_top_however_far_down_it_belongs():
    others = [_meal((2026, 1, 1), f"o{i}", metres=1000 * i) for i in range(1, 80)]
    app = _app([VISIT, *others], Map(Lilia=0, Diner=400, **{f"P{i}": 1000 * i for i in range(1, 80)}))
    _none(app, next(c for c in _cards(app) if "a" in c["photo_refs"]))  # nothing saved, so it goes last
    data = app.get("/api/queue", params={"keep": "b"}).json()
    assert data["been"][0]["photo_refs"] == ["a", "b"] and len(data["been"]) == 50 and data["to_check"] == 80
    assert not any("a" in c["photo_refs"] for c in _cards(app))
