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


def _visit(ref, day, lat=40.7, lon=-73.9, **kw):
    return RawPlace(source="photos", lat=lat, lon=lon, visit_date=day,
                    photo_ref=ref, photo_refs=[ref], photo_count=1, **kw)


def _saved_at(lat, lon=-73.9):
    raw = RawPlace(source="maps", name="Saved", source_list="Starred", lat=lat, lon=lon)
    return SavedPlaces([Save(raw)])


def test_home_is_left_out_except_right_by_a_saved_place():
    home = [_visit(f"h{i}", date(2026, 1, 1) + timedelta(days=i), home=True) for i in range(3)]
    out = _visit("out", date(2026, 2, 1), lat=41.0)
    downstairs = _visit("downstairs", date(2026, 3, 1), lat=40.3, home=True)
    picked, left_out = select_visits([*home, out, downstairs], _saved_at(40.3003))
    assert [r.photo_ref for r in picked] == ["downstairs", "out"]  # near a saved place first, then newest
    assert left_out == {"home": 3}


def test_the_cap_keeps_saved_places_over_newer_visits():
    old_save = _visit("save", date(2020, 1, 1), lat=40.3)
    new = _visit("new", date(2026, 1, 1), lat=40.5)
    picked, left_out = select_visits([new, old_save], _saved_at(40.3), max_visits=1)
    assert [r.photo_ref for r in picked] == ["save"] and left_out == {"older": 1}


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
    assert q.been[0].match.why == "Want to go list · 10 ft"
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
    visits = [_visit("a", date(2026, 4, 12))]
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
    raws = [_visit(str(i), date(2026, 1, 1), lat=10.0 + i) for i in range(5)]
    q = build_queue([], raws, client, Ledger(":memory:"), max_visits=2)
    assert len(client.points) == 5 and "older" not in q.left_out


def test_saved_places_still_match_when_restaurants_cannot_be_downloaded():
    class Offline(LocalClient):
        problem = "Couldn't download the list of restaurants"

        def nearby_food(self, lat, lon, radius_m=60):
            return []

    save = _beli_save("Lilia", ranked=False)
    at_save = _visit("a", date(2026, 1, 1), lat=save.position[0], lon=save.position[1])
    elsewhere = _visit("b", date(2026, 1, 2), lat=10.0)
    q = build_queue([], [at_save, elsewhere], Offline(), Ledger(":memory:"), beli=[save])
    assert [m.match.name for m in q.been] == ["Lilia"]
    assert "only your saved places" in q.notice


# ---- photos without a location, placed by the Timeline ----


def _dated_save(id_, name, saved_on, lat=40.7003, lon=-73.9, ranked=False):
    raw = RawPlace(source="beli", name=name, lat=lat, lon=lon, saved_from=saved_on, saved_to=saved_on,
                   source_list="Want to Try")
    return Save(raw, PlaceCandidate(place_id=id_, name=name, address="", category="restaurant",
                                    lat=lat, lon=lon, ranked=ranked))


def test_a_rough_position_only_suggests_the_users_own_places_and_comes_last():
    day = date(2026, 4, 12)
    rough = _visit("r", day, rough=True, accuracy=150)
    q = build_queue([], [rough], FakeClient(), Ledger(":memory:"))
    assert q.been == [] and q.left_out == {"no_place": 1}  # never the nearest restaurant on the map
    saves = [_dated_save("g1", "Dhamaka", date(2023, 1, 1)), _dated_save("g2", "Via Carota", day, lat=40.8)]
    q = build_queue([], [rough, _visit("p", day - timedelta(days=60), lat=40.8)], FakeClient(), Ledger(":memory:"), beli=saves)
    assert [(m.match.name, m.raw.rough) for m in q.been] == [("Via Carota", False), ("Dhamaka", True)]
