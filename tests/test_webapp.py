from datetime import date
from fastapi.testclient import TestClient

from beli_tool import __version__
from beli_tool.models import MatchedPlace, PlaceCandidate, RawPlace
from beli_tool.pipeline import Queue
from beli_tool.ledger import Ledger
from beli_tool.places_client import PlacesError
from beli_tool.webapp import create_app


def _queue():
    been = MatchedPlace(
        bucket="been", status="confident",
        raw=RawPlace(source="photos", lat=40.7, lon=-73.9, visit_date=date(2026, 4, 12),
                     photo_count=4, photo_ref="uuid-b1", photo_refs=["uuid-b1", "uuid-b2"]),
        match=PlaceCandidate(place_id="b1", name="Lilia", address="567 Union Ave", category="restaurant"),
    )
    want = MatchedPlace(
        bucket="want_to_try", status="confident",
        raw=RawPlace(source="maps", name="Dhamaka"),
        match=PlaceCandidate(place_id="w1", name="Dhamaka", address="119 Delancey", category="restaurant"),
    )
    return Queue(want_to_try=[want], been=[been])


def test_queue_endpoint_lists_items():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    data = client.get("/api/queue").json()
    assert [i["name"] for i in data["been"]] == ["Lilia"]
    assert data["been"][0]["photo_count"] == 4
    assert data["been"][0]["photo_ref"] == "uuid-b1"
    assert data["been"][0]["photo_refs"] == ["uuid-b1", "uuid-b2"]
    assert [i["name"] for i in data["want_to_try"]] == ["Dhamaka"]


_PNG_1x1 = bytes.fromhex(
    "89504e470d0a1a0a0000000d49484452000000010000000108060000001f15c4"
    "890000000d4944415478da6360000002000001e5274de40000000049454e44ae426082"
)


def test_photo_endpoint_serves_image(tmp_path):
    img = tmp_path / "uuid-b1.png"
    img.write_bytes(_PNG_1x1)
    client = TestClient(create_app(_queue(), Ledger(":memory:"),
                                   photo_resolver=lambda u, size: str(img) if (u, size) == ("uuid-b1", "small") else None))
    r = client.get("/api/photo/uuid-b1")
    assert r.status_code == 200
    assert "image/png" in r.headers["content-type"]
    assert r.content == _PNG_1x1


def test_photo_endpoint_404_when_unknown():
    client = TestClient(create_app(_queue(), Ledger(":memory:"), photo_resolver=lambda u, size: None))
    assert client.get("/api/photo/nope").status_code == 404


def test_photo_endpoint_404_without_resolver():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    assert client.get("/api/photo/anything").status_code == 404


def test_added_marks_handled_and_filters_next_queue():
    led = Ledger(":memory:")
    client = TestClient(create_app(_queue(), led))
    r = client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been", "rating": "loved"})
    assert r.json() == {"ok": True}
    assert led.is_handled("b1")
    data = client.get("/api/queue").json()
    assert data["been"] == []  # filtered out after being handled


class FakeLog:
    def __init__(self):
        self.rows = []

    def append(self, name, bucket, rating=None, address="", visit_date=None):
        self.rows.append((name, bucket, rating, address, visit_date))
        return True


def test_added_mirrors_to_the_obsidian_log_with_server_side_details():
    log = FakeLog()
    client = TestClient(create_app(_queue(), Ledger(":memory:"), obsidian_log=log))
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been", "rating": "loved"})
    # Address and visit date come from the queue, not the client's request.
    assert log.rows == [("Lilia", "been", "loved", "567 Union Ave", date(2026, 4, 12))]


def test_added_mirrors_an_ambiguous_pick_via_its_candidate():
    amb = MatchedPlace(
        bucket="been", status="ambiguous", raw=RawPlace(source="photos", lat=40.7, lon=-73.9),
        candidates=[PlaceCandidate(place_id="c1", name="Los Tacos", address="75 9th Ave", category="restaurant")],
    )
    log = FakeLog()
    client = TestClient(create_app(Queue(been=[amb]), Ledger(":memory:"), obsidian_log=log))
    client.post("/api/added", json={"place_id": "c1", "name": "Los Tacos", "bucket": "been", "rating": "fine"})
    assert log.rows[0][3] == "75 9th Ave"  # resolved from the chosen candidate


def test_no_log_configured_is_fine():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    assert client.post(
        "/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been", "rating": "loved"}
    ).json() == {"ok": True}


def test_queue_reports_version_and_rescan_availability():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    data = client.get("/api/queue").json()
    assert data["version"] == __version__
    assert data["can_rescan"] is False  # no rebuild wired -> UI hides the button


def test_rescan_swaps_in_the_new_queue():
    fresh = MatchedPlace(
        bucket="want_to_try", status="confident", raw=RawPlace(source="maps", name="Rezdora"),
        match=PlaceCandidate(place_id="w2", name="Rezdora", address="27 E 20th", category="restaurant"),
    )
    client = TestClient(
        create_app(_queue(), Ledger(":memory:"), rebuild=lambda: Queue(want_to_try=[fresh]))
    )
    assert [i["name"] for i in client.get("/api/queue").json()["want_to_try"]] == ["Dhamaka"]
    assert client.post("/api/rescan").json() == {"ok": True}
    assert [i["name"] for i in client.get("/api/queue").json()["want_to_try"]] == ["Rezdora"]


def test_rescan_preserves_the_ledger():
    led = Ledger(":memory:")
    client = TestClient(create_app(_queue(), led, rebuild=_queue))
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been", "rating": "loved"})
    client.post("/api/rescan")
    # The rescan re-finds Lilia, but it stays handled: the point of rescanning
    # is picking up new places, not re-litigating old ones.
    assert led.is_handled("b1")
    assert client.get("/api/queue").json()["been"] == []


def test_rescan_501_without_a_rebuild():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    assert client.post("/api/rescan").status_code == 501


def test_rescan_surfaces_places_setup_errors():
    def boom():
        raise PlacesError("billing isn't enabled")

    client = TestClient(create_app(_queue(), Ledger(":memory:"), rebuild=boom))
    r = client.post("/api/rescan")
    assert r.status_code == 502
    assert "billing" in r.json()["detail"]


def test_rescan_lock_is_released_after_a_failure():
    calls = {"n": 0}

    def flaky():
        calls["n"] += 1
        if calls["n"] == 1:
            raise PlacesError("transient")
        return Queue()

    client = TestClient(create_app(_queue(), Ledger(":memory:"), rebuild=flaky))
    assert client.post("/api/rescan").status_code == 502
    # A failed rescan must not wedge the lock and 409 forever after.
    assert client.post("/api/rescan").status_code == 200


def test_rescan_requires_the_token():
    client = TestClient(create_app(_queue(), Ledger(":memory:"), token="s3cret", rebuild=Queue))
    assert client.post("/api/rescan").status_code == 403
    assert client.post("/api/rescan?t=s3cret").status_code == 200


def test_index_serves_html():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    r = client.get("/")
    assert r.status_code == 200
    assert "text/html" in r.headers["content-type"]


def test_review_items_exposed_with_raw_name():
    rev = MatchedPlace(
        bucket="want_to_try", status="no_match",
        raw=RawPlace(source="maps", name="Prospect Park"),
    )
    client = TestClient(create_app(Queue(review=[rev]), Ledger(":memory:")))
    data = client.get("/api/queue").json()
    assert data["review"][0]["raw_name"] == "Prospect Park"
    assert data["review"][0]["name"] is None  # no match, so no resolved name


def test_token_guards_every_route():
    app = create_app(_queue(), Ledger(":memory:"), token="s3cret")
    # A fresh client (no cookie) with no token is rejected everywhere.
    assert TestClient(app).get("/api/queue").status_code == 403
    assert TestClient(app).get("/api/map?ref=uuid-b1").status_code == 403
    assert TestClient(app).get("/").status_code == 403
    assert TestClient(app).get("/", params={"t": "wrong"}).status_code == 403
    # The right token in the query works, and opening index sets the cookie
    # so later same-client calls (incl. photo/img loads) pass without ?t=.
    c = TestClient(app)
    assert c.get("/", params={"t": "s3cret"}).status_code == 200
    assert c.get("/api/queue").status_code == 200
    assert c.post("/api/skip", json={"place_id": "b1"}).status_code == 200


def test_ambiguous_item_filtered_when_candidate_handled():
    amb = MatchedPlace(
        bucket="been", status="ambiguous",
        raw=RawPlace(source="photos", lat=40.72, lon=-73.98),
        candidates=[
            PlaceCandidate(place_id="c1", name="Los Tacos No. 1", address="75 9th Ave", category="restaurant"),
            PlaceCandidate(place_id="c2", name="Time Out Market", address="55 Water St", category="restaurant"),
        ],
    )
    led = Ledger(":memory:")
    client = TestClient(create_app(Queue(been=[amb]), led))
    data = client.get("/api/queue").json()
    assert len(data["been"]) == 1
    assert data["been"][0]["place_id"] is None
    assert {c["name"] for c in data["been"][0]["candidates"]} == {"Los Tacos No. 1", "Time Out Market"}
    client.post("/api/added", json={"place_id": "c1", "name": "Los Tacos No. 1", "bucket": "been", "rating": "loved"})
    assert client.get("/api/queue").json()["been"] == []


def test_undo_brings_a_card_back():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been"})
    assert client.get("/api/queue").json()["been"] == []
    client.post("/api/undo", json={"place_id": "b1"})
    assert len(client.get("/api/queue").json()["been"]) == 1


def test_none_of_these_dismisses_the_visit_not_the_places():
    amb = MatchedPlace(
        bucket="been", status="ambiguous", raw=RawPlace(source="photos", lat=40.72, lon=-73.98),
        visit_refs=["v1", "v2"],
        candidates=[PlaceCandidate(place_id="c1", name="A", address="", category="restaurant")],
    )
    led = Ledger(":memory:")
    client = TestClient(create_app(Queue(been=[amb]), led))
    client.post("/api/skip", json={"visit_refs": ["v1", "v2"], "bucket": "been"})
    assert client.get("/api/queue").json()["been"] == []
    assert not led.is_handled("c1")


def test_runner_up_being_handled_does_not_hide_a_confident_card():
    q = _queue()
    q.been[0].candidates = [PlaceCandidate(place_id="x", name="Next door", address="", category="cafe")]
    led = Ledger(":memory:")
    led.mark_added("x", "Next door", "been")
    assert len(TestClient(create_app(q, led)).get("/api/queue").json()["been"]) == 1


def test_correcting_a_card_settles_its_visits():
    # "Wrong place?" -> picked the deli next door. The visit is dealt with, so a
    # rescan must not suggest Lilia for it again, but Lilia itself stays open.
    q = _queue()
    q.been[0].visit_refs = ["uuid-b1"]
    q.been[0].candidates = [PlaceCandidate(place_id="deli", name="Deli", address="", category="cafe")]
    led = Ledger(":memory:")
    client = TestClient(create_app(q, led))
    body = {"place_id": "deli", "name": "Deli", "bucket": "been", "visit_refs": ["uuid-b1"]}
    client.post("/api/added", json=body)
    assert client.get("/api/queue").json()["been"] == []
    assert not led.is_handled("b1")
    client.post("/api/undo", json=body)
    assert led.handled_ids() == set()


# ---- check, review, rank -----------------------------------------------------

_LILIA = {"place_id": "b1", "name": "Lilia", "address": "567 Union Ave", "lat": 40.7, "lon": -73.9,
          "link": None, "visit_date": "2026-04-12", "photo_refs": ["uuid-b1"],
          "visit_refs": ["uuid-b1"]}


def _to_rank(client):
    return client.get("/api/queue").json()["to_rank"]


def test_confirmed_place_moves_to_the_rank_list_and_survives_a_rescan():
    client = TestClient(create_app(_queue(), Ledger(":memory:"), rebuild=lambda: Queue()))
    client.post("/api/confirm", json=_LILIA)
    data = client.get("/api/queue").json()
    assert data["been"] == []
    assert data["to_rank"] == [{**_LILIA, "review": ""}]
    client.post("/api/rescan")
    assert [p["name"] for p in _to_rank(client)] == ["Lilia"]


def test_review_is_kept_through_ranking_and_undo():
    client = TestClient(create_app(_queue(), Ledger(":memory:")))
    client.post("/api/confirm", json=_LILIA)
    client.post("/api/review", json={"place_id": "b1", "review": "Get the\nagnolotti"})
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been"})
    assert _to_rank(client) == []
    client.post("/api/confirm", json=_LILIA)  # what Undo sends
    assert _to_rank(client)[0]["review"] == "Get the\nagnolotti"


def test_undoing_a_yes_puts_the_card_back():
    q = _queue()
    q.been[0].visit_refs = ["uuid-b1"]
    client = TestClient(create_app(q, Ledger(":memory:")))
    client.post("/api/confirm", json=_LILIA)
    client.post("/api/undo", json={"place_id": "b1", "visit_refs": ["uuid-b1"]})
    data = client.get("/api/queue").json()
    assert len(data["been"]) == 1 and data["to_rank"] == []


def test_ranking_a_confirmed_place_logs_its_details_after_a_rescan():
    log = FakeLog()
    app = create_app(_queue(), Ledger(":memory:"), obsidian_log=log, rebuild=lambda: Queue())
    client = TestClient(app)
    client.post("/api/confirm", json=_LILIA)
    client.post("/api/rescan")
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been"})
    assert log.rows == [("Lilia", "been", None, "567 Union Ave", date(2026, 4, 12))]


def test_page_files_and_qr_code_need_the_token():
    app = create_app(_queue(), Ledger(":memory:"), token="s3cret", phone_url="http://x/?t=s3cret")
    paths = ("/assets/app.js", "/assets/deck.js", "/assets/rank.js", "/assets/util.js",
             "/assets/style.css", "/api/qr", "/api/done")
    assert {TestClient(app).get(p).status_code for p in paths} == {403}
    client = TestClient(app)
    client.get("/?t=s3cret")
    assert {client.get(p).status_code for p in paths} == {200}
    assert client.get("/assets/index.html").status_code == 404
    assert "svg" in client.get("/api/qr").headers["content-type"]


def test_a_long_deck_is_sent_a_few_cards_at_a_time():
    cards = [_queue().been[0].model_copy(deep=True) for _ in range(120)]
    for i, m in enumerate(cards):
        m.match.place_id, m.visit_refs = f"p{i}", [f"v{i}"]
    client = TestClient(create_app(Queue(been=cards), Ledger(":memory:")))
    data = client.get("/api/queue").json()
    assert (len(data["been"]), data["to_check"]) == (50, 120)
    client.post("/api/confirm", json={**_LILIA, "place_id": "p0", "visit_refs": ["v0"]})
    data = client.get("/api/queue").json()
    assert (len(data["been"]), data["to_check"], data["been"][-1]["place_id"]) == (50, 119, "p50")


def test_map_shows_the_match_or_every_option_numbered():
    class Map:
        def svg(self, visit, pins, rough, height):
            return f"<svg>{visit} {[p[2] for p in pins]} {height}</svg>"

    q = _queue()
    q.been[0].match.lat, q.been[0].match.lon = 40.7, -73.9
    q.been[0].candidates = [
        PlaceCandidate(place_id=i, name=i, address="", category="x", lat=40.7, lon=-73.9) for i in "xy"
    ]
    q.been[0].visit_refs = ["uuid-b1"]
    client = TestClient(create_app(q, Ledger(":memory:"), street_map=Map()))
    r = client.get("/api/map?ref=uuid-b1")
    assert r.headers["content-type"].startswith("image/svg+xml") and r.text == "<svg>(40.7, -73.9) ['Lilia'] 150</svg>"
    assert "['1', '2'] 400" in client.get("/api/map?ref=uuid-b1&choices=1&height=400").text
    assert client.get("/api/map?ref=uuid-b1&height=99999").status_code == 422
    assert client.get("/api/map?ref=nope").status_code == 404
    assert TestClient(create_app(q, Ledger(":memory:"))).get("/api/map?ref=uuid-b1").status_code == 404


def test_places_link_to_their_photos_on_google_maps():
    def link(**kw):
        q = _queue()
        q.been[0].match = PlaceCandidate(**{"name": "Joe & Co", "address": "7 Carmine St", "category": "x", **kw})
        return TestClient(create_app(q, Ledger(":memory:"))).get("/api/queue").json()["been"][0]["maps"]

    base = "https://www.google.com/maps/search/?api=1&query=Joe+%26+Co%2C+7+Carmine+St"
    assert link(place_id="ChIJabc") == base + "&query_place_id=ChIJabc"
    assert link(place_id="overture:1") == base  # not an id Google knows


def test_not_food_settles_one_visit_and_keeps_asking_about_the_others():
    from beli_tool.pipeline import merge_visits

    def visit(ref, day):
        raw = RawPlace(source="photos", lat=40.7, lon=-73.9, visit_date=date(2026, 4, day),
                       photo_count=2, photo_ref=ref, photo_refs=[ref, ref + "-2"])
        return _queue().been[0].model_copy(update={"raw": raw})

    client = TestClient(create_app(Queue(been=[merge_visits([visit("a", 1), visit("b", 9)])]), Ledger(":memory:")))

    def cards():
        return client.get("/api/queue").json()["been"]

    (card,) = cards()
    assert card["photo_refs"] == ["b", "b-2", "a", "a-2"]
    assert [(v["ref"], v["date"], v["photos"]) for v in card["visits"]] == [
        ("b", "2026-04-09", ["b", "b-2"]), ("a", "2026-04-01", ["a", "a-2"])]

    body = {"visit_refs": ["b"], "bucket": "been", "name": "Not food"}
    client.post("/api/skip", json=body)
    (card,) = cards()
    assert (card["photo_refs"], card["visit_refs"], card["visit_date"]) == (["a", "a-2"], ["a"], "2026-04-01")
    client.post("/api/skip", json={**body, "visit_refs": ["a"]})
    assert cards() == []
    client.post("/api/undo", json=body)
    assert cards()[0]["visit_refs"] == ["b"]


def test_what_you_wrote_can_be_found_after_a_place_leaves_the_list(tmp_path):
    client = TestClient(create_app(_queue(), Ledger(tmp_path / "l.sqlite")))
    client.post("/api/confirm", json=_LILIA)
    client.post("/api/review", json={"place_id": "b1", "review": "Get the agnolotti"})
    assert client.get("/api/done").json() == []
    client.post("/api/added", json={"place_id": "b1", "name": "Lilia", "bucket": "been"})

    # Also the next time the tool runs.
    client = TestClient(create_app(Queue(), Ledger(tmp_path / "l.sqlite")))
    assert client.get("/api/queue").json()["done"] == 1
    assert client.get("/api/done").json() == [{**_LILIA, "review": "Get the agnolotti", "removed": False}]
    client.post("/api/confirm", json=_LILIA)  # Put back
    assert client.get("/api/done").json() == []
    assert _to_rank(client)[0]["review"] == "Get the agnolotti"
    client.post("/api/skip", json={"place_id": "b1", "name": "Lilia", "bucket": "been"})
    assert client.get("/api/done").json()[0]["removed"] is True
