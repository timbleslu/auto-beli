from __future__ import annotations

import json
import time

import httpx

from beli_tool import __version__
from beli_tool.places_client import PlacesError, _retry_delay

_NOMINATIM = "https://nominatim.openstreetmap.org/search"
# A community-run server: at most 1 request/second, and a real User-Agent
# naming the app.
_USER_AGENT = f"beli-tool/{__version__} (github.com/kristenharim/beli-tool)"
_MIN_INTERVAL_S = 1.0
_MAX_RETRIES = 8

# OSM tag values mapped into the matcher's type vocabulary (see
# matcher._FOOD_TYPES). Anything unmapped passes through as-is and the
# matcher's food filter rejects it, same as a park or hotel from Google.
_TYPE_MAP = {
    "restaurant": "restaurant",
    "cafe": "cafe",
    "bar": "bar",
    "pub": "bar",
    "biergarten": "bar",
    "fast_food": "meal_takeaway",
    "food_court": "food",
    "ice_cream": "food",
    "bakery": "bakery",
}


class OsmClient:
    """Finds places by name on OpenStreetMap, for lists that only have names.

    Beli gives exact positions, so only a Google Maps export needs this.
    Answers in PlacesClient's shape. Requests are paced to min_interval_s apart
    (cache hits skip the wait); hits/calls mirror PlacesClient's counters.
    """

    def __init__(
        self,
        client: httpx.Client | None = None,
        cache=None,
        min_interval_s: float = _MIN_INTERVAL_S,
    ):
        self._http = client or httpx.Client(
            timeout=30.0, headers={"User-Agent": _USER_AGENT}
        )
        self._cache = cache
        self._min_interval_s = min_interval_s
        self._last_call = 0.0
        self.hits = 0
        self.calls = 0

    def text_search(self, query: str) -> list[dict]:
        params = {"q": query, "format": "jsonv2", "limit": 10}
        key = f"osm:search:{json.dumps(params, sort_keys=True)}"
        return self._fetch(
            key,
            lambda: self._http.get(_NOMINATIM, params=params),
            _parse_nominatim,
        )

    def _pace(self) -> None:
        wait = self._min_interval_s - (time.monotonic() - self._last_call)
        if wait > 0:
            time.sleep(wait)
        self._last_call = time.monotonic()

    def _fetch(self, key: str, send, parse) -> list[dict]:
        if self._cache is not None:
            cached = self._cache.get(key)
            if cached is not None:  # note: [] is a real hit, not a miss
                self.hits += 1
                return cached
        for attempt in range(_MAX_RETRIES + 1):
            self._pace()
            # Overload shows up as a 5xx status or as a hang past the read timeout.
            try:
                r = send()
            except httpx.TransportError as e:
                if attempt < _MAX_RETRIES:
                    time.sleep(min(2.0**attempt, 30.0))
                    continue
                raise _overloaded(f"kept timing out ({type(e).__name__})") from e
            if (r.status_code == 429 or r.status_code >= 500) and attempt < _MAX_RETRIES:
                time.sleep(_retry_delay(r, attempt))
                continue
            if r.status_code in (403, 429) or r.status_code >= 500:
                raise _overloaded(f"kept failing (HTTP {r.status_code})")
            r.raise_for_status()
            self.calls += 1
            places = parse(r.json())
            if self._cache is not None:
                self._cache.put(key, places)
            return places
        raise RuntimeError("unreachable")  # pragma: no cover


def _overloaded(what: str) -> PlacesError:
    # A dead run with a traceback would throw away nothing (the cache holds
    # every finished lookup), but say so instead of crashing.
    return PlacesError(
        f"OpenStreetMap {what} after {_MAX_RETRIES + 1} tries. "
        "The servers are rate-limiting or overloaded. Finished "
        "lookups are cached, so rerun in a few minutes and it resumes where "
        "it stopped."
    )


def _parse_nominatim(data: list) -> list[dict]:
    """Map Nominatim jsonv2 rows to the internal legacy-shaped dict."""
    out = []
    for item in data:
        display = item.get("display_name", "")
        head, _, rest = display.partition(",")
        mapped = _TYPE_MAP.get(item.get("type", ""))
        out.append(
            {
                "place_id": f"osm:{item.get('osm_type', 'node')}/{item.get('osm_id', '')}",
                "name": item.get("name") or head.strip(),
                "formatted_address": rest.strip() or display,
                "vicinity": rest.strip() or display,
                "types": [mapped or item.get("type") or "unknown"],
                "geometry": {
                    "location": {
                        "lat": float(item.get("lat", 0.0)),
                        "lng": float(item.get("lon", 0.0)),
                    }
                },
            }
        )
    return out
