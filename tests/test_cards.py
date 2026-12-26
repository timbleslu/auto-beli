"""One card per meal, what's on its list, splitting it, and how far "Look harder" looks."""
from datetime import date, datetime, timedelta

from fastapi.testclient import TestClient

import pytest

from beli_tool import pipeline
from beli_tool.clustering import PhotoPoint
from beli_tool.ledger import Ledger
from beli_tool.matcher import Save
from beli_tool.models import PlaceCandidate, RawPlace
from beli_tool.photos_collector import collect_photos, visit_from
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


# ---- one card per meal ----


def _library(*photos):
    """Cards for photos given as (name, day, hour, metres north)."""
    class Source:
        def points(self, since=None):
            return [PhotoPoint(n, _north(m), LON, datetime(*day, 0) + timedelta(hours=h), True) for n, day, h, m in photos]

    return _photos(_cards(_app(collect_photos(Source()), Map(Lilia=0, Bar=30))))


DAY, NEXT = (2026, 4, 10), (2026, 4, 11)


def test_a_card_never_mixes_days():
    assert _library(("a", DAY, 19, 0), ("b", DAY, 20, 0), ("c", NEXT, 19, 0)) == [["a", "b"], ["c"]]


def test_a_card_never_mixes_two_meals_of_one_day():
    assert _library(("lunch", DAY, 12, 0), ("dinner", DAY, 19, 0)) == [["dinner"], ["lunch"]]


def test_a_card_never_mixes_locations():
    # Each is near the one before, but the last isn't where the first was taken.
    assert _library(("a", DAY, 19, 0), ("b", DAY, 19.2, 40), ("c", DAY, 19.4, 80)) == [["a", "b"], ["c"]]


# ---- which places are on the list ----


def _offered(card):
    return [n for n in [card["name"], *_choices(card)] if n]


def test_every_saved_place_nearby_is_offered_however_long_ago_it_was_saved():
    saves = [_saved(f"S{m}", m, date(2024, 1, 1)) for m in (30, 90, 200, 390)] + [_saved("Too far", 420, None)]
    [card] = _cards(_app([VISIT], Map(Deli=5, Bar=20), saves))
    assert [n for n in _offered(card) if n.startswith("S")] == ["S30", "S90", "S200", "S390"]
    assert "Too far" not in _offered(card)


def test_how_close_it_is_matters_more_than_when_it_was_saved():
    saves = [_saved("Closest", 10, date(2023, 1, 1)), _saved("That day", 60, date(2026, 4, 10))]
    [card] = _cards(_app([VISIT], Map(), saves))
    assert _offered(card) == ["Closest", "That day"]
    saves = [_saved("Long ago", 20, date(2023, 1, 1)), _saved("That week", 25, date(2026, 4, 9))]
    [card] = _cards(_app([VISIT], Map(), saves))
    assert _offered(card) == ["That week", "Long ago"]  # about as close, so then the date does count


def test_an_answer_about_the_place_next_door_does_not_hide_a_saved_place():
    app = _app([VISIT], Map(), [_saved("Lilia", 20, None), _saved("Next door", 30, None)])
    app.post("/api/added", json={"place_id": "Lilia", "name": "Lilia", "bucket": "been"})
    [card] = _cards(app)
    assert {c["name"]: c["ranked"] for c in card["candidates"]} == {"Lilia": True, "Next door": False}


def test_a_saved_place_beside_a_ranked_one_is_a_question():
    [card] = _cards(_app([VISIT], Map(), [_saved("Ranked", 10, None, ranked=True), _saved("New", 45, None)]))
    assert _choices(card) == ["Ranked", "New"]
    app = _app([VISIT], Map(), [_saved("Ranked", 10, None, ranked=True), _saved("New", 140, None)])
    assert _cards(app) == [] and app.get("/api/queue").json()["left_out"] == {"ranked": 1}


def test_a_position_that_is_far_off_makes_the_list_reach_as_far():
    meal = _meal((2026, 4, 10), "a")
    meal.accuracy = 1400
    [card] = _cards(_app([meal], Map(), [_saved("Saved", 1200, None), _saved("Further", 1500, None)]))
    assert _offered(card) == ["Saved"]


def test_a_place_that_beli_has_no_position_for_goes_by_its_name():
    lost = Save(RawPlace(source="beli", name="Lilia"), PlaceCandidate(
        place_id="g1", name="Lilia", address="", category="restaurant", link="https://beli.app.link/l"))
    [card] = _cards(_app([VISIT], Map(Lilia=10), [lost]))
    assert (card["place_id"], card["link"], card["why"]) == ("g1", "https://beli.app.link/l", "Saved on Beli · 30 ft")


def test_any_place_can_be_found_by_name_from_a_card():
    app = _app([VISIT], Map(Lilia=0), SAVES)
    found = app.get("/api/find", params={"q": "far away", "ref": "b"}).json()
    assert [c["name"] for c in found] == ["That day, far away"]


# ---- split ----


def test_split_photos_get_their_own_card_without_the_place_they_are_not_from():
    visits = [_meal((2026, 4, 1), "dinner", "dessert")]
    ledger, places = Ledger(":memory:"), Map(Lilia=0, Gelato=40)
    app = _app(visits, places, ledger=ledger)
    app.post("/api/split", json={"photo_refs": ["dessert"], "not_places": ["Lilia"]})
    split, rest = _cards(app)
    assert (split["name"], split["photo_refs"]) == ("Gelato", ["dessert"])
    assert (rest["name"], rest["photo_refs"]) == ("Lilia", ["dinner"])
    assert _photos(_cards(_app(visits, places, ledger=ledger))) == [["dessert"], ["dinner"]]  # after a restart

    app.post("/api/unsplit", json={"photo_refs": ["dessert"]})
    assert _photos(_cards(app)) == [["dessert", "dinner"]]


def test_a_split_card_stays_when_the_other_half_is_answered():
    app = _app([_meal((2026, 4, 1), "a", "b", metres=15)], Map(Lilia=0, Bar=30))
    app.post("/api/split", json={"photo_refs": ["b"]})
    app.post("/api/confirm", json={"place_id": "Lilia", "name": "Lilia", "visit_refs": ["a"], "photo_refs": ["a"]})
    [card] = _cards(app)
    assert card["photo_refs"] == ["b"] and _choices(card) == ["Lilia", "Bar"]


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


def test_each_time_it_looks_further_nearest_first_and_never_past_the_distance():
    app = _app([VISIT], Map(Lilia=0, Diner=400), SAVES)
    assert "Long ago, near" in _choices(_cards(app)[0])
    shown = []
    for search in (1, 2, 3, 0):
        assert _none(app, _cards(app)[0]) == search
        shown += [(c["miles"], c["last_search"], _choices(c)) for c in _cards(app)]
    assert shown == [
        (2, False, ["Before", "Month later", "Long ago"]), (5, False, ["Ranked since", "Diner"]), (15, True, ["After"]),
    ]


def test_an_option_says_when_it_was_saved_and_how_far_it_is():
    app = _app([VISIT], Map(Lilia=0), SAVES)
    _none(app, _cards(app)[0])
    assert _cards(app)[0]["candidates"][0]["why"] == "Saved 2 days before · 1.9 mi"
    _none(app, _cards(app)[0])
    assert next(c for c in _cards(app)[0]["candidates"] if c["name"] == "Ranked since")["ranked"]


def test_after_the_first_time_the_card_goes_last():
    other = _meal((2026, 1, 1), "z", metres=30_000)
    app = _app([VISIT, other], Map(Lilia=0, Farm=30_000), SAVES)
    _none(app, next(c for c in _cards(app) if "a" in c["photo_refs"]))
    assert _photos(_cards(app)[:1]) == [["a", "b"]]
    assert _none(app, _cards(app)[0]) == 2
    assert _photos(_cards(app)[:1]) == [["z"]]


def test_answers_to_the_old_lists_are_asked_again_but_not_the_photos_that_were_dropped(tmp_path):
    old = Ledger(tmp_path / "db")
    old.split(["a", "b"], ["Lilia"], 4)  # it was in Couldn't place
    old.drop(["s"])
    old.confirm({"place_id": "Bar", "name": "Bar", "photo_refs": ["z"], "visit_refs": ["z"], "visit_date": None, "address": "", "lat": None, "lon": None})
    old.set_review("Bar", "good")
    old.conn.execute("PRAGMA user_version = 2")
    old.conn.commit()
    for _ in range(2):  # once, and then what's new is kept
        ledger = Ledger(tmp_path / "db")
        app = _app([VISIT], Map(Lilia=0), ledger=ledger)
        assert [c["name"] for c in _cards(app)] == ["Lilia"]
        assert ledger.not_food() == {"s"} and ledger.to_rank()[0]["review"] == "good"
    assert ledger.conn.execute("SELECT count(*) FROM splits_before_3").fetchone() == (3,)
    ledger.split(["a"])
    assert Ledger(tmp_path / "db").splits().keys() == {"a"}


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
    assert _none(app, _cards(app)[0]) == 2  # nothing within 2 miles, so it goes on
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


# ---- not food ----


def test_dropping_some_photos_keeps_the_rest_and_undo_puts_them_back():
    ledger, visits = Ledger(":memory:"), [_meal((2026, 4, 1), "menu", "dinner")]
    app = _app(visits, Map(Lilia=0), ledger=ledger)
    app.post("/api/drop", json={"photo_refs": ["menu"]})
    assert _photos(_cards(app)) == [["dinner"]] and ledger.not_food() == {"menu"}
    assert _photos(_cards(_app(visits, Map(Lilia=0), ledger=ledger))) == [["dinner"]]  # after a restart
    app.post("/api/undrop", json={"photo_refs": ["menu"]})
    assert _photos(_cards(app)) == [["dinner", "menu"]] and ledger.not_food() == set()


def test_photos_dropped_from_couldnt_place_are_gone_until_undone():
    ledger = Ledger(":memory:")
    app = _app([VISIT], Map(Lilia=0), ledger=ledger)
    assert _none(app, _cards(app)[0]) == 0
    app.post("/api/drop", json={"photo_refs": ["a", "b"]})
    data = _app([VISIT], Map(Lilia=0), ledger=ledger).get("/api/queue").json()
    assert data["unplaced"] == data["been"] == []
    app.post("/api/undrop", json={"photo_refs": ["a", "b"]})
    assert [u["photo_refs"] for u in app.get("/api/queue").json()["unplaced"]] == [["a", "b"]]


def test_a_split_that_arrives_after_the_answer_still_gets_its_card():
    """The page doesn't wait for one before sending the other."""
    app = _app([_meal((2026, 4, 1), "a", "b")], Map(Lilia=0, Gelato=40))
    app.post("/api/confirm", json={"place_id": "Lilia", "name": "Lilia", "visit_refs": ["b"], "photo_refs": ["b"]})
    app.post("/api/split", json={"photo_refs": ["a"], "not_places": ["Lilia"]})
    [card] = _cards(app)
    assert card["name"] == "Gelato" and card["photo_refs"] == ["a"]


def test_a_change_only_redoes_the_card_it_touches(monkeypatch):
    """Redoing all of them took half a second in a big library, on every click."""
    app = _app([_meal((2026, 4, 1), f"a{i}", f"b{i}", metres=1000 * i) for i in range(50)], Map(**{f"P{i}": 1000 * i for i in range(50)}))
    made = []
    match = pipeline.match_photo_cluster
    monkeypatch.setattr(pipeline, "match_photo_cluster", lambda *a: made.append(1) or match(*a))
    app.post("/api/drop", json={"photo_refs": ["b7"]})
    assert len(_cards(app)) == 50 and len(made) <= 2


@pytest.mark.parametrize("change", ["drop", "split"])
def test_photos_taken_off_a_card_that_looked_harder_stay_off(change):
    app = _app([_meal((2026, 4, 10), "a", "b", "c")], Map(Lilia=0, Diner=400), SAVES)
    _none(app, _cards(app)[0])
    app.post(f"/api/{change}", json={"photo_refs": ["b"]})
    card = next(c for c in _cards(app) if "a" in c["photo_refs"])
    assert card["photo_refs"] == ["a", "c"] and card["search"] == 1


def test_the_card_being_looked_at_stays_on_top_however_far_down_it_belongs():
    others = [_meal((2026, 1, 1), f"o{i}", metres=1000 * i) for i in range(1, 80)]
    app = _app([VISIT, *others], Map(Lilia=0, Diner=400, **{f"P{i}": 1000 * i for i in range(1, 80)}))
    _none(app, next(c for c in _cards(app) if "a" in c["photo_refs"]))  # nothing saved, so it goes last
    data = app.get("/api/queue", params={"keep": "b"}).json()
    assert data["been"][0]["photo_refs"] == ["a", "b"] and len(data["been"]) == 50 and data["to_check"] == 80
    assert not any("a" in c["photo_refs"] for c in _cards(app))
