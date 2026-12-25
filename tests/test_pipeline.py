from datetime import date, timedelta
from beli_tool.models import PlaceCandidate, RawPlace
from beli_tool.ledger import Ledger
from beli_tool.matcher import Save, SavedPlaces
from beli_tool.pipeline import build_queue, select_visits, visit_id


class FakeClient:
    def text_search(self, query):
        return [{"place_id": "w1", "name": query, "formatted_address": "x",
                 "types": ["restaurant"]}]

    def nearby_food(self, lat, lon, radius_m=60):
        return [{"place_id": "b1", "name": "Lilia", "vicinity": "567 Union Ave",
                 "types": ["restaurant"],
                 "geometry": {"location": {"lat": lat, "lng": lon}}}]


def test_build_queue_sorts_and_dedupes():
    maps = [RawPlace(source="maps", name="Dhamaka")]
    photos = [RawPlace(source="photos", lat=40.7, lon=-73.9, visit_date=date(2026, 4, 12))]
    led = Ledger(":memory:")
    q = build_queue(maps, photos, FakeClient(), led)
    assert [m.match.name for m in q.want_to_try] == ["Dhamaka"]
    assert [m.match.name for m in q.been] == ["Lilia"]

    # mark the photo place handled -> disappears next build
    led.mark_added("b1", "Lilia", "been", "loved")
    q2 = build_queue(maps, photos, FakeClient(), led)
    assert q2.been == []
    assert [m.match.name for m in q2.want_to_try] == ["Dhamaka"]


def test_build_queue_reports_progress_for_every_item():
    maps = [RawPlace(source="maps", name="Dhamaka")]
    photos = [RawPlace(source="photos", lat=40.7, lon=-73.9, visit_date=date(2026, 4, 12))]
    calls = []
    build_queue(maps, photos, FakeClient(), Ledger(":memory:"),
                on_progress=lambda done, n: calls.append((done, n)))
    assert len(calls) == 2  # one per place, across both buckets
    assert calls[-1] == (2, 2)


# ---- which visits become suggestions ----------------------------------------


def _visit(ref, day, food=None, lat=40.7, lon=-73.9):
    return RawPlace(source="photos", lat=lat, lon=lon, visit_date=day, food=food,
                    photo_ref=ref, photo_refs=[ref], photo_count=1)


def _saved_at(lat, lon=-73.9):
    raw = RawPlace(source="maps", name="Saved", source_list="Starred", lat=lat, lon=lon)
    return SavedPlaces([Save(raw)])


def test_visits_without_food_are_left_out():
    meal = _visit("meal", date(2026, 1, 1), food=True, lat=40.1)
    street = _visit("street", date(2026, 1, 2), food=False, lat=40.2)
    at_save = _visit("save", date(2025, 1, 3), food=True, lat=40.3)
    unlabelled = _visit("new", date(2026, 1, 4), food=None, lat=40.4)
    picked, left_out = select_visits([meal, street, at_save, unlabelled], _saved_at(40.3))
    assert [r.photo_ref for r in picked] == ["save", "new", "meal"]  # saved first, then newest
    assert left_out == {"no_food": 1}


def test_a_library_with_no_readable_food_labels_is_not_filtered():
    raws = [_visit(str(i), date(2026, 1, i + 1), food=False, lat=40 + i) for i in range(3)]
    picked, left_out = select_visits(raws, SavedPlaces())
    assert len(picked) == 3 and left_out == {}


def test_home_is_left_out_even_when_cooking():
    home = [_visit(f"h{i}", date(2026, 1, 1) + timedelta(days=i), food=True) for i in range(20)]
    out = _visit("out", date(2026, 2, 1), food=True, lat=41.0)
    picked, left_out = select_visits([*home, out], SavedPlaces())
    assert [r.photo_ref for r in picked] == ["out"]
    assert left_out == {"home": 20}


def test_the_cap_keeps_saved_places_over_newer_visits():
    old_save = _visit("save", date(2020, 1, 1), food=True, lat=40.3)
    new = _visit("new", date(2026, 1, 1), food=True, lat=40.5)
    picked, left_out = select_visits([new, old_save], _saved_at(40.3), max_visits=1)
    assert [r.photo_ref for r in picked] == ["save"] and left_out == {"older": 1}


def test_repeat_visits_become_one_card():
    photos = [_visit("a", date(2026, 1, 1)), _visit("b", date(2026, 3, 1))]
    q = build_queue([], photos, FakeClient(), Ledger(":memory:"))
    assert len(q.been) == 1
    assert q.been[0].visit_refs == ["b", "a"] and q.been[0].raw.photo_count == 2


def test_saved_then_visited_is_suggested_for_ranking_not_for_trying():
    class Client(FakeClient):
        def text_search(self, query):
            return [{"place_id": "b1", "name": "Lilia", "formatted_address": "x", "types": ["restaurant"],
                     "geometry": {"location": {"lat": 40.7, "lng": -73.9}}}]

    led = Ledger(":memory:")
    led.mark_added("b1", "Lilia", "want_to_try")  # put on Want to Try months ago
    saves = [RawPlace(source="maps", name="Lilia", source_list="Want to go")]
    q = build_queue(saves, [_visit("a", date(2026, 1, 1))], Client(), led)
    assert [m.match.name for m in q.been] == ["Lilia"]
    assert q.been[0].match.why == "Want to go list"
    assert q.want_to_try == []


def test_a_dismissed_visit_is_not_looked_up_again():
    led = Ledger(":memory:")
    led.mark_dismissed(visit_id("a"), bucket="been")
    calls = []
    q = build_queue([], [_visit("a", date(2026, 1, 1))], FakeClient(), led,
                    on_progress=lambda *a: calls.append(a))
    assert q.been == [] and calls == []


# ---- places from Beli --------------------------------------------------------


def _beli_save(name, ranked):
    where = {"lat": 40.7, "lon": -73.9}
    return Save(
        RawPlace(source="beli", name=name, source_list="Want to Try", **where),
        PlaceCandidate(place_id=f"g-{name}", name=name, address="", category="restaurant",
                       ranked=ranked, **where),
    )


def test_place_already_ranked_in_beli_is_not_suggested():
    visits = [_visit("a", date(2026, 4, 12), food=True)]
    ranked = build_queue([], visits, FakeClient(), Ledger(":memory:"),
                         beli=[_beli_save("Lilia", ranked=True)])
    assert ranked.been == [] and ranked.left_out == {"ranked": 1}
    saved = build_queue([], visits, FakeClient(), Ledger(":memory:"),
                        beli=[_beli_save("Lilia", ranked=False)])
    assert [m.match.name for m in saved.been] == ["Lilia"] and saved.left_out == {}


def test_ranking_in_beli_clears_the_place_from_the_rank_list():
    # Confirmed from an OpenStreetMap result, so the ids differ: name and spot decide.
    led = Ledger(":memory:")
    for place_id, name in (("osm:1", "Lilia"), ("osm:2", "Dhamaka")):
        led.confirm({"place_id": place_id, "name": name, "address": "", "lat": 40.7, "lon": -73.9})
    build_queue([], [], FakeClient(), led, beli=[_beli_save("Lilia", ranked=True)])
    assert [c["name"] for c in led.to_rank()] == ["Dhamaka"]


class LocalClient(FakeClient):
    """Everything is on this Mac, so nothing is capped."""

    local = True
    problem = None

    def prefetch_nearby(self, points):
        self.points = points


def test_every_visit_is_matched_when_lookups_are_free():
    client = LocalClient()
    raws = [_visit(str(i), date(2026, 1, 1), food=True, lat=10.0 + i) for i in range(5)]
    q = build_queue([], raws, client, Ledger(":memory:"), max_visits=2)
    assert len(client.points) == 5 and "older" not in q.left_out


def test_saved_places_still_match_when_restaurants_cannot_be_downloaded():
    class Offline(LocalClient):
        problem = "Couldn't download the list of restaurants"

        def nearby_food(self, lat, lon, radius_m=60):
            return []

    save = _beli_save("Lilia", ranked=False)
    at_save = _visit("a", date(2026, 1, 1), food=True, lat=save.position[0], lon=save.position[1])
    elsewhere = _visit("b", date(2026, 1, 2), food=True, lat=10.0)
    q = build_queue([], [at_save, elsewhere], Offline(), Ledger(":memory:"), beli=[save])
    assert [m.match.name for m in q.been] == ["Lilia"]
    assert "only your saved places" in q.notice


def test_a_saved_place_nearby_needs_food_or_a_recent_save():
    raw = RawPlace(source="beli", name="Saved", lat=40.3, lon=-73.9,
                   saved_from=date(2026, 1, 1), saved_to=date(2026, 1, 1))
    saved = SavedPlaces([Save(raw)])
    meal = _visit("meal", date(2024, 5, 1), food=True, lat=40.3)
    walk_by = _visit("walk", date(2024, 6, 1), food=False, lat=40.3)
    just_saved = _visit("soon", date(2026, 1, 4), food=False, lat=40.3)
    picked, left_out = select_visits([meal, walk_by, just_saved], saved)
    assert {r.photo_ref for r in picked} == {"meal", "soon"} and left_out == {"no_food": 1}


# ---- visits known only from the Timeline ------------------------------------


def _stay(day, ref="stay:1", **kw):
    return RawPlace(source="timeline", lat=40.7, lon=-73.9, visit_date=day, rough=True, photo_ref=ref, **kw)


def _dated_save(id_, name, saved_on, lat=40.7003, lon=-73.9, ranked=False):
    raw = RawPlace(source="beli", name=name, lat=lat, lon=lon, saved_from=saved_on, saved_to=saved_on,
                   source_list="Want to Try")
    return Save(raw, PlaceCandidate(place_id=id_, name=name, address="", category="restaurant",
                                    lat=lat, lon=lon, ranked=ranked))


def test_a_rough_visit_only_suggests_a_place_saved_around_then():
    day = date(2026, 4, 12)
    recent = _dated_save("g1", "Dhamaka", day - timedelta(days=5))

    def suggested(*saves, visits=None, ledger=None):
        q = build_queue([], visits or [_stay(day)], FakeClient(), ledger or Ledger(":memory:"), beli=saves)
        return [m.match.name for m in q.been]

    assert suggested() == []  # never the nearest restaurant on the map
    assert suggested(recent) == ["Dhamaka"]
    assert suggested(_dated_save("g1", "Dhamaka", day - timedelta(days=90))) == []
    assert suggested(_dated_save("g1", "Dhamaka", day - timedelta(days=5), ranked=True)) == []
    assert suggested(_dated_save("g1", "Dhamaka", day - timedelta(days=5), lat=40.7012)) == []

    ledger = Ledger(":memory:")
    ledger.mark_dismissed(visit_id("stay:1"))
    assert suggested(recent, ledger=ledger) == []  # answered already


def test_rough_visits_come_after_everything_with_photos_and_never_replace_them():
    day = date(2026, 4, 12)
    saves = [_dated_save("g1", "Dhamaka", day - timedelta(days=1)),
             _dated_save("g2", "Via Carota", day - timedelta(days=1), lat=40.8)]
    photo = _visit("p1", day - timedelta(days=60), food=True, lat=40.8)
    q = build_queue([], [_stay(day), photo], FakeClient(), Ledger(":memory:"), beli=saves)
    assert [m.raw.rough for m in q.been] == [False, True]

    # The same place from photos and from the Timeline: one card, at the photos' spot.
    photo = _visit("p2", day - timedelta(days=60), food=True, lat=40.7002)
    q = build_queue([], [_stay(day), photo], FakeClient(), Ledger(":memory:"), beli=saves[:1])
    (card,) = q.been
    assert not card.raw.rough and card.raw.photo_refs == ["p2"]
    assert set(card.visit_refs) == {"p2", "stay:1"}


def test_a_merged_card_opens_on_the_visit_its_date_is_from():
    saved_on = date(2026, 4, 10)
    first = _visit("dinner", date(2026, 4, 12), food=True, lat=40.7003)
    later = _visit("again", date(2026, 8, 1), food=True, lat=40.7003)
    q = build_queue([], [later, first], FakeClient(), Ledger(":memory:"),
                    beli=[_dated_save("g1", "Dhamaka", saved_on, lat=40.7003)])
    (card,) = q.been
    assert card.raw.visit_date == first.visit_date
    assert card.raw.photo_refs == card.visit_refs == card.photo_visits == ["dinner", "again"]
