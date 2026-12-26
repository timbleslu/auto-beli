from datetime import date
from beli_tool.models import PlaceCandidate, RawPlace
from beli_tool.matcher import Save, SavedPlaces, match_maps_place, match_photo_cluster


class FakeClient:
    def __init__(self, text=None, nearby=None):
        self._text = text or []
        self._nearby = nearby or []

    def text_search(self, query):
        return self._text

    def nearby_food(self, lat, lon, radius_m=60):
        return self._nearby


def test_match_maps_confident():
    client = FakeClient(text=[
        {"place_id": "p1", "name": "Dhamaka", "formatted_address": "119 Delancey St",
         "types": ["restaurant", "food"]},
    ])
    m = match_maps_place(RawPlace(source="maps", name="Dhamaka"), client)
    assert m.status == "confident" and m.bucket == "want_to_try"
    assert m.match.place_id == "p1"


def test_match_maps_no_results():
    m = match_maps_place(RawPlace(source="maps", name="Nowhere"), FakeClient(text=[]))
    assert m.status == "no_match" and m.match is None


def test_match_maps_confident_on_partial_name():
    client = FakeClient(text=[
        {"place_id": "p1", "name": "Lilia Ristorante", "formatted_address": "567 Union Ave",
         "types": ["restaurant"]},
    ])
    m = match_maps_place(RawPlace(source="maps", name="Lilia"), client)
    assert m.status == "confident" and m.match.place_id == "p1"


def test_match_maps_skips_non_food_top_hit():
    # A saved park used to come back as a "confident" restaurant match.
    client = FakeClient(text=[
        {"place_id": "park", "name": "Prospect Park", "formatted_address": "Brooklyn",
         "types": ["park", "tourist_attraction"]},
        {"place_id": "p2", "name": "Prospect Park Cafe", "formatted_address": "Brooklyn",
         "types": ["cafe", "food"]},
    ])
    m = match_maps_place(RawPlace(source="maps", name="Prospect Park"), client)
    assert m.match.place_id == "p2"  # the first *edible* hit, not results[0]


def test_match_maps_no_food_at_all_goes_to_review():
    client = FakeClient(text=[
        {"place_id": "park", "name": "Prospect Park", "formatted_address": "Brooklyn",
         "types": ["park"]},
    ])
    m = match_maps_place(RawPlace(source="maps", name="Prospect Park"), client)
    assert m.status == "no_match" and m.match is None


def test_match_maps_unrelated_name_is_ambiguous_not_confident():
    # Google returned *a* restaurant, but nothing like what she saved. This
    # used to be silently marked confident.
    client = FakeClient(text=[
        {"place_id": "p9", "name": "Joe's Pizza", "formatted_address": "7 Carmine St",
         "types": ["restaurant"]},
    ])
    m = match_maps_place(RawPlace(source="maps", name="Tatiana by Kwame Onwuachi"), client)
    assert m.status == "ambiguous"
    assert m.match is None
    assert [c.place_id for c in m.candidates] == ["p9"]  # confirmable, not lost


def test_match_photo_confident_single():
    nearby = [
        {"place_id": "p1", "name": "Lilia", "vicinity": "567 Union Ave",
         "types": ["restaurant"], "geometry": {"location": {"lat": 40.7184, "lng": -73.9568}}},
    ]
    raw = RawPlace(source="photos", lat=40.7184, lon=-73.9568, visit_date=date(2026, 4, 12))
    m = match_photo_cluster(raw, FakeClient(nearby=nearby))
    assert m.status == "confident" and m.bucket == "been"
    assert m.match.name == "Lilia"


def test_match_photo_ambiguous_two_close():
    nearby = [
        {"place_id": "p1", "name": "Los Tacos No. 1", "vicinity": "75 9th Ave",
         "types": ["restaurant"], "geometry": {"location": {"lat": 40.7220, "lng": -73.9876}}},
        {"place_id": "p2", "name": "Time Out Market", "vicinity": "55 Water St",
         "types": ["restaurant"], "geometry": {"location": {"lat": 40.72205, "lng": -73.98762}}},
    ]
    raw = RawPlace(source="photos", lat=40.7220, lon=-73.9876)
    m = match_photo_cluster(raw, FakeClient(nearby=nearby))
    assert m.status == "ambiguous"
    assert {c.place_id for c in m.candidates} == {"p1", "p2"}
    assert m.match is None


def test_match_photo_no_food_nearby():
    raw = RawPlace(source="photos", lat=40.0, lon=-73.0)
    client = FakeClient(nearby=[
        {"place_id": "p9", "name": "Some Park", "vicinity": "x",
         "types": ["park"], "geometry": {"location": {"lat": 40.0, "lng": -73.0}}}])
    m = match_photo_cluster(raw, client)
    assert m.status == "no_match" and m.bucket == "been" and m.match is None


# ---- photos against saved places --------------------------------------------

HERE = (40.7175, -73.9524)
VISIT = date(2026, 4, 12)


def _north(metres):
    return HERE[0] + metres / 111_195


def _place(pid, name, metres):
    return {"place_id": pid, "name": name, "vicinity": "x", "types": ["restaurant"],
            "geometry": {"location": {"lat": _north(metres), "lng": HERE[1]}}}


def _visit():
    return RawPlace(source="photos", lat=HERE[0], lon=HERE[1], visit_date=VISIT)


def _saved(name, metres=None, on=None, pid=None):
    raw = RawPlace(source="maps", name=name, source_list="Want to go", saved_from=on, saved_to=on)
    place = None
    if metres is not None:
        place = PlaceCandidate(place_id=pid or name, name=name, address="", category="restaurant",
                               lat=_north(metres), lon=HERE[1])
    return Save(raw, place)


def test_a_saved_place_beats_a_nearer_unsaved_one():
    client = FakeClient(nearby=[_place("near", "Deli", 5), _place("Lilia", "Lilia", 40)])
    m = match_photo_cluster(_visit(), client, SavedPlaces([_saved("Lilia", 40)]))
    assert m.status == "confident" and m.match.name == "Lilia"
    assert m.match.why == "Want to go list · 130 ft"
    assert [c.name for c in m.candidates] == ["Deli"]  # still offered under "Wrong place?"


def test_when_it_was_saved_only_breaks_ties():
    def order(alpha, beta):
        client = FakeClient(nearby=[_place("A", "Alpha", alpha), _place("B", "Beta", beta)])
        saves = SavedPlaces([_saved("Alpha", alpha, on=date(2023, 1, 1)), _saved("Beta", beta, on=date(2026, 4, 9))])
        m = match_photo_cluster(_visit(), client, saves)
        return m.status, [c.name for c in [m.match, *m.candidates] if c]

    assert order(10, 12) == ("confident", ["Beta", "Alpha"])
    assert order(10, 30) == ("ambiguous", ["Beta", "Alpha"])
    assert order(10, 70) == ("confident", ["Alpha", "Beta"])  # however recently Beta was saved


def test_two_equally_likely_saved_places_are_put_to_the_user():
    client = FakeClient(nearby=[_place("A", "Alpha", 10), _place("B", "Beta", 15), _place("C", "Deli", 5)])
    m = match_photo_cluster(_visit(), client, SavedPlaces([_saved("Alpha", 10), _saved("Beta", 15)]))
    assert m.status == "ambiguous"
    assert [c.name for c in m.candidates] == ["Alpha", "Beta", "Deli"]  # what isn't saved comes after


def test_a_save_beyond_the_lookup_radius_is_still_considered():
    m = match_photo_cluster(_visit(), FakeClient(nearby=[]), SavedPlaces([_saved("Lilia", 120)]))
    assert m.status == "confident" and m.match.name == "Lilia"


def test_a_save_whose_lookup_hit_the_wrong_city_still_matches_by_name():
    client = FakeClient(nearby=[_place("right", "Lilia", 10)])
    wrong_city = _saved("Lilia", 900_000, pid="wrong")
    m = match_photo_cluster(_visit(), client, SavedPlaces([wrong_city]))
    assert m.match.place_id == "right" and m.match.why


def test_save_timing_wording():
    def why(start, end=None):
        s = _saved("X")
        s.raw.saved_from, s.raw.saved_to = start, end or start
        return s.why(VISIT)

    assert why(VISIT) == "Saved that day"
    assert why(date(2026, 4, 13)) == "Saved 1 day after"
    assert why(date(2026, 4, 1), date(2026, 5, 1)) == "Saved around then"
    assert why(date(2025, 1, 1)) == "Want to go list"  # too long ago to mean anything
    assert why(date(2025, 1, 1), date(2026, 5, 1)) == "Want to go list"  # window too wide to mean anything


# ---- places from Beli --------------------------------------------------------


def _beli(name, metres=0, ranked=False, saved=None, visits=(), id_=None, link=None):
    lat = 40.7 + metres / 111_195
    raw = RawPlace(source="beli", name=name, lat=lat, lon=-73.9, source_list="Want to Try",
                   saved_from=saved, saved_to=saved, visits=list(visits))
    place = PlaceCandidate(place_id=id_ or f"g-{name}", name=name, address="Brooklyn",
                           category="restaurant", lat=lat, lon=-73.9, ranked=ranked, link=link)
    return Save(raw, place)


def _rec(name, metres=0, id_=None):
    return {"place_id": id_ or f"osm:{name}", "name": name, "vicinity": "x",
            "types": ["restaurant"],
            "geometry": {"location": {"lat": 40.7 + metres / 111_195, "lng": -73.9}}}


_VISIT = RawPlace(source="photos", lat=40.7, lon=-73.9, visit_date=date(2026, 4, 12))


def test_beli_save_from_around_the_visit_beats_a_closer_place():
    client = FakeClient(nearby=[_rec("Bedford Deli", 5), _rec("Lilia", 60)])
    lilia = _beli("Lilia", 50, saved=date(2026, 4, 9), link="https://beli.app.link/l")
    m = match_photo_cluster(_VISIT, client, SavedPlaces([lilia]))
    assert m.status == "confident" and m.match.name == "Lilia"
    assert m.match.why == "Saved 3 days before · 160 ft"
    # Beli's own entry replaces the map's, so the link and id carry over once.
    assert m.match.link == "https://beli.app.link/l" and m.match.place_id == "g-Lilia"
    assert [c.name for c in m.candidates] == ["Bedford Deli"]


def test_photos_beside_a_ranked_place_are_taken_to_be_from_there():
    client = FakeClient(nearby=[_rec("New Spot", 5)])
    m = match_photo_cluster(_VISIT, client, SavedPlaces([_beli("Old Haunt", 25, ranked=True)]))
    assert m.match.name == "Old Haunt" and m.match.ranked


def test_ranked_place_down_the_block_does_not_hide_a_new_one():
    client = FakeClient(nearby=[_rec("New Spot", 5)])
    m = match_photo_cluster(_VISIT, client, SavedPlaces([_beli("Old Haunt", 110, ranked=True)]))
    assert m.match.name == "New Spot"


def test_visit_logged_in_beli_settles_it():
    client = FakeClient(nearby=[_rec("New Spot", 5)])
    old = _beli("Old Haunt", 45, ranked=True, visits=[date(2026, 4, 12)])
    m = match_photo_cluster(_VISIT, client, SavedPlaces([old]))
    assert m.match.name == "Old Haunt" and m.match.ranked


def test_similar_name_next_door_is_not_the_ranked_place():
    client = FakeClient(nearby=[_rec("John's Pizza", 5)])
    m = match_photo_cluster(_VISIT, client, SavedPlaces([_beli("Joe's Pizza", 40, ranked=True)]))
    options = {c.name: c.ranked for c in [m.match, *m.candidates]}
    assert options == {"Joe's Pizza": True, "John's Pizza": False}
