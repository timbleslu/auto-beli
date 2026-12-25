from urllib.parse import unquote_plus

import httpx
import pytest

from beli_tool.osm_client import OsmClient
from beli_tool.places_client import PlacesError
from beli_tool.places_cache import PlacesCache


def _client(handler, cache=None):
    return OsmClient(
        client=httpx.Client(transport=httpx.MockTransport(handler)),
        cache=cache,
        min_interval_s=0,  # tests must not sit out the fair-use pacing
    )


def test_nearby_food_queries_overpass_and_normalizes():
    def handler(request):
        assert "overpass" in request.url.host
        body = unquote_plus(request.read().decode())
        assert "around:60" in body
        assert "amenity" in body
        return httpx.Response(200, json={"elements": [
            {"type": "node", "id": 42, "lat": 40.7184, "lon": -73.9568,
             "tags": {"name": "Lilia", "amenity": "restaurant",
                      "addr:housenumber": "567", "addr:street": "Union Ave"}},
        ]})

    r = _client(handler).nearby_food(40.7184, -73.9568)[0]
    assert r["place_id"] == "osm:node/42"
    assert r["name"] == "Lilia"
    assert r["vicinity"] == "567 Union Ave"
    assert "restaurant" in r["types"]
    assert r["geometry"]["location"]["lat"] == 40.7184
    assert r["geometry"]["location"]["lng"] == -73.9568


def test_nearby_food_maps_osm_tags_and_uses_way_center():
    def handler(request):
        return httpx.Response(200, json={"elements": [
            {"type": "way", "id": 7, "center": {"lat": 1.0, "lon": 2.0},
             "tags": {"name": "Shake Shack", "amenity": "fast_food"}},
            {"type": "node", "id": 8, "lat": 1.0, "lon": 2.0,
             "tags": {"amenity": "restaurant"}},  # unnamed: dropped
        ]})

    results = _client(handler).nearby_food(1.0, 2.0)
    assert len(results) == 1
    r = results[0]
    assert r["place_id"] == "osm:way/7"
    assert r["types"] == ["meal_takeaway"]  # matcher's vocabulary, not OSM's
    assert r["geometry"]["location"]["lat"] == 1.0


def test_text_search_queries_nominatim_and_normalizes():
    def handler(request):
        assert "nominatim" in request.url.host
        assert request.url.params["q"] == "Dhamaka"
        assert request.url.params["format"] == "jsonv2"
        return httpx.Response(200, json=[
            {"osm_type": "node", "osm_id": 99, "lat": "40.718", "lon": "-73.988",
             "name": "Dhamaka", "type": "restaurant",
             "display_name": "Dhamaka, 119 Delancey Street, New York"},
        ])

    r = _client(handler).text_search("Dhamaka")[0]
    assert r["place_id"] == "osm:node/99"
    assert r["name"] == "Dhamaka"
    assert r["formatted_address"] == "119 Delancey Street, New York"
    assert r["types"] == ["restaurant"]
    assert r["geometry"]["location"]["lat"] == 40.718


def test_non_food_nominatim_hit_keeps_raw_type():
    # A park must not be dressed up as food; the matcher filters it out.
    def handler(request):
        return httpx.Response(200, json=[
            {"osm_type": "way", "osm_id": 5, "lat": "1", "lon": "2",
             "name": "McCarren Park", "type": "park",
             "display_name": "McCarren Park, Brooklyn"},
        ])

    assert _client(handler).text_search("McCarren Park")[0]["types"] == ["park"]


def test_cache_short_circuits_second_lookup():
    seen = {"n": 0}

    def handler(request):
        seen["n"] += 1
        return httpx.Response(200, json={"elements": []})

    c = _client(handler, cache=PlacesCache())
    assert c.nearby_food(1.0, 2.0) == []
    assert c.nearby_food(1.0, 2.0) == []  # served from cache, even though empty
    assert seen["n"] == 1
    assert (c.calls, c.hits) == (1, 1)


def test_retries_transient_failures_then_succeeds(monkeypatch):
    monkeypatch.setattr("beli_tool.osm_client._retry_delay", lambda r, a: 0)
    seen = {"n": 0}

    def handler(request):
        seen["n"] += 1
        if seen["n"] < 3:
            return httpx.Response(504)
        return httpx.Response(200, json={"elements": []})

    assert _client(handler).nearby_food(1.0, 2.0) == []
    assert seen["n"] == 3


def test_rotates_to_mirror_on_server_error(monkeypatch):
    monkeypatch.setattr("beli_tool.osm_client._retry_delay", lambda r, a: 0)
    hosts = []

    def handler(request):
        hosts.append(request.url.host)
        if len(hosts) == 1:
            return httpx.Response(504)
        return httpx.Response(200, json={"elements": []})

    assert _client(handler).nearby_food(1.0, 2.0) == []
    assert hosts[0] != hosts[1]  # second attempt went to the other mirror


def test_sustained_server_errors_raise_actionable_message(monkeypatch):
    monkeypatch.setattr("beli_tool.osm_client._retry_delay", lambda r, a: 0)

    def handler(request):
        return httpx.Response(504)

    with pytest.raises(PlacesError, match="rerun in a few minutes"):
        _client(handler).nearby_food(1.0, 2.0)


def test_transport_timeout_retries_then_succeeds(monkeypatch):
    seen = {"n": 0}

    def handler(request):
        seen["n"] += 1
        if seen["n"] == 1:
            raise httpx.ReadTimeout("read timed out")
        return httpx.Response(200, json={"elements": []})

    c = _client(handler)
    monkeypatch.setattr("beli_tool.osm_client.time.sleep", lambda s: None)
    assert c.nearby_food(1.0, 2.0) == []
    assert seen["n"] == 2


def test_sustained_timeouts_raise_actionable_message(monkeypatch):
    monkeypatch.setattr("beli_tool.osm_client.time.sleep", lambda s: None)

    def handler(request):
        raise httpx.ReadTimeout("read timed out")

    with pytest.raises(PlacesError, match="rerun in a few minutes"):
        _client(handler).nearby_food(1.0, 2.0)


# ---- many spots in one request -------------------------------------------------

_SPOTS = [(1.0, 2.0), (3.0, 4.0), (5.0, 6.0)]
_COUNT = {"type": "count", "id": 0, "tags": {"total": "1"}}


def _place(n):
    return {"type": "node", "id": n, "lat": 1.0, "lon": 2.0,
            "tags": {"name": f"P{n}", "amenity": "restaurant"}}


def _names(client, spot):
    return [p["name"] for p in client.nearby_food(*spot)]


def test_prefetch_answers_every_spot_with_one_request():
    bodies = []

    def handler(request):
        bodies.append(unquote_plus(request.read().decode()))
        return httpx.Response(200, json={"elements": [_place(1), _place(2), _COUNT, _COUNT, _place(3), _COUNT]})

    cache = PlacesCache()
    c = _client(handler, cache=cache)
    c.prefetch_nearby(_SPOTS)
    assert [_names(c, s) for s in _SPOTS] == [["P1", "P2"], [], ["P3"]]
    assert len(bodies) == 1 and all(f"around:60,{a},{b}" in bodies[0] for a, b in _SPOTS)
    assert (c.calls, c.hits) == (3, 0)

    again = _client(handler, cache=cache)  # the next run
    again.prefetch_nearby(_SPOTS)
    assert _names(again, _SPOTS[0]) == ["P1", "P2"]
    assert len(bodies) == 1


@pytest.mark.parametrize("answer", [
    httpx.Response(504),
    httpx.Response(200, text="<html>busy</html>"),
    httpx.Response(200, json={"elements": [_place(1), _COUNT]}),  # stops after one spot
    httpx.Response(200, json={"elements": [_COUNT] * 3, "remark": "runtime error: Query timed out"}),
])
def test_a_failed_batch_falls_back_to_one_spot_at_a_time(answer):
    def handler(request):
        if "out count" in unquote_plus(request.read().decode()):
            return answer
        return httpx.Response(200, json={"elements": [_place(9)]})

    c = _client(handler)
    c.prefetch_nearby(_SPOTS)
    assert [_names(c, s) for s in _SPOTS] == [["P9"]] * 3


def test_batches_stop_after_failing_twice():
    batches = []

    def handler(request):
        batches.append(1)
        return httpx.Response(504)

    c = _client(handler)
    for _ in range(5):
        c.prefetch_nearby(_SPOTS)
    assert len(batches) == 4  # two tries, each on both servers


def test_an_answer_cut_short_is_retried_not_cached(monkeypatch):
    monkeypatch.setattr("beli_tool.osm_client.time.sleep", lambda s: None)
    answers = [{"elements": [], "remark": "runtime error: Query timed out"}, {"elements": [_place(1)]}]
    c = _client(lambda request: httpx.Response(200, json=answers.pop(0)), cache=PlacesCache())
    assert _names(c, (1.0, 2.0)) == ["P1"]
