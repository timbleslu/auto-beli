from __future__ import annotations

import io
import logging
import threading
from datetime import date
from pathlib import Path
from urllib.parse import urlencode

import segno
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import FileResponse, HTMLResponse
from pydantic import BaseModel

from beli_tool import __version__
from beli_tool.ledger import Ledger
from beli_tool.models import MatchedPlace, PlaceCandidate
from beli_tool.pipeline import Queue, merge_visits, visit_id
from beli_tool.places_client import PlacesError

_PAGE = Path(__file__).parent / "templates"
_ASSETS = {p.name: p for p in _PAGE.iterdir() if p.suffix in (".css", ".js")}
log = logging.getLogger(__name__)


class AddedReq(BaseModel):
    place_id: str
    name: str
    bucket: str
    rating: str | None = None
    # The visits this settles, so they aren't matched to another place later.
    visit_refs: list[str] = []


class ConfirmReq(BaseModel):
    """A place the user confirmed, with what the to-rank list shows for it."""

    place_id: str
    name: str
    address: str = ""
    link: str | None = None
    lat: float | None = None
    lon: float | None = None
    visit_date: date | None = None
    photo_refs: list[str] = []
    visit_refs: list[str] = []


class ReviewReq(BaseModel):
    place_id: str
    review: str


class SkipReq(BaseModel):
    """What to dismiss (or undo): a place, the visits behind a card, or both."""

    place_id: str | None = None
    visit_refs: list[str] = []
    name: str = ""
    bucket: str = ""

    def ids(self) -> list[str]:
        place = [self.place_id] if self.place_id else []
        return place + [visit_id(r) for r in self.visit_refs]


def _google_maps(c: PlaceCandidate) -> str:
    """The place's page on Google Maps, which is where the pictures of it are."""
    query = {"api": 1, "query": f"{c.name}, {c.address}" if c.address else c.name}
    if not c.place_id.startswith(("beli:", "osm:", "overture:")):
        query["query_place_id"] = c.place_id  # Beli and Google both use Google's ids
    return "https://www.google.com/maps/search/?" + urlencode(query)


def _serialize(m: MatchedPlace) -> dict:
    vd = m.raw.visit_date.isoformat() if m.raw.visit_date else None
    return {
        "place_id": m.match.place_id if m.match else None,
        "name": m.match.name if m.match else None,
        "address": m.match.address if m.match else None,
        "raw_name": m.raw.name,  # search string for unmatched cards (match is None)
        "source": m.raw.source,
        "bucket": m.bucket,
        "status": m.status,
        "visit_date": vd,
        "photo_count": m.raw.photo_count,
        "photo_ref": m.raw.photo_ref,
        "photo_refs": m.raw.photo_refs,
        "why": m.match.why if m.match else None,
        "link": m.match.link if m.match else None,
        "lat": m.match.lat if m.match else None,
        "lon": m.match.lon if m.match else None,
        "visit_refs": m.visit_refs,
        "photo_visits": m.photo_visits,
        "note": m.raw.note,
        "maps": _google_maps(m.match) if m.match else None,
        "candidates": [
            {"place_id": c.place_id, "name": c.name, "address": c.address, "why": c.why,
             "link": c.link, "ranked": c.ranked, "lat": c.lat, "lon": c.lon,
             "maps": _google_maps(c)}
            for c in m.candidates
        ],
    }


def _lookup(queue: Queue, ledger: Ledger, place_id: str) -> tuple[str, date | None]:
    """Find (address, visit_date) for a place_id: confirmed, or in the live queue.

    The client only posts place_id/name/bucket/rating, but the log wants the
    address and visit date: they're already on the server, so read them here
    rather than widening the request. Ambiguous cards resolve via candidates.
    """
    for card in ledger.to_rank():
        if card["place_id"] == place_id:
            day = card["visit_date"]
            return card["address"], date.fromisoformat(day) if day else None
    for items in (queue.want_to_try, queue.been, queue.review):
        for m in items:
            if m.match and m.match.place_id == place_id:
                return m.match.address, m.raw.visit_date
            for c in m.candidates:
                if c.place_id == place_id:
                    return c.address, m.raw.visit_date
    return "", None


_DECK = 50


def _visible(items: list[MatchedPlace], handled: set[str]) -> list[MatchedPlace]:
    out = []
    for m in items:
        if m.match and m.match.place_id in handled:
            continue
        if m.status == "ambiguous" and any(c.place_id in handled for c in m.candidates):
            continue
        if any(visit_id(ref) in handled for ref in m.visit_refs):
            # "Not food" can settle one of several visits: ask about the others.
            left = [v for v in m.visits if visit_id(v.raw.photo_ref) not in handled]
            if not left:
                continue
            m = merge_visits(left)
        out.append(m)
    return out


def create_app(
    queue: Queue,
    ledger: Ledger,
    photo_resolver=None,
    token=None,
    rebuild=None,
    obsidian_log=None,
    phone_url=None,
    street_map=None,
) -> FastAPI:
    """photo_resolver: optional callable (uuid -> filesystem path | None) used to
    serve a card's photo thumbnail at /api/photo/{uuid}.

    token: if set, every route requires it. Supplied as ``?t=<token>`` (in the
    phone URL) or the ``beli_token`` cookie that opening that URL sets. Guards
    the LAN server so a shared Wi-Fi neighbor can't read photos/location history.
    token=None disables the check (tests, localhost dev).

    rebuild: optional callable returning a fresh Queue, exposed as POST
    /api/rescan so new photos/CSVs can be picked up without quitting the app.

    obsidian_log: optional ObsidianLog; each added place is mirrored to a vault
    note. Best-effort: a vault write must never fail the ledger write.

    phone_url: what a phone should open, shown on the laptop page as a QR code.

    street_map: optional StreetMap that draws where a visit was, at /api/map.
    """
    app = FastAPI()
    # The live queue is swapped wholesale by a rescan, so route handlers read
    # through this holder rather than closing over the original object.
    state = {"queue": queue}
    rescan_lock = threading.Lock()

    def guard(request: Request) -> None:
        if token is None:
            return
        supplied = request.query_params.get("t") or request.cookies.get("beli_token")
        if supplied != token:
            raise HTTPException(status_code=403, detail="bad or missing token")

    @app.get("/", response_class=HTMLResponse)
    def index(request: Request):
        guard(request)  # first load must carry ?t=; then the cookie takes over
        resp = HTMLResponse((_PAGE / "index.html").read_text())
        if token is not None:
            resp.set_cookie("beli_token", token, httponly=True, samesite="lax")
        return resp

    @app.get("/assets/{name}")
    def asset(name: str, _=Depends(guard)):
        if name not in _ASSETS:
            return Response(status_code=404)
        # no-cache = check first, so an upgrade never runs with an old script.
        return FileResponse(_ASSETS[name], headers={"Cache-Control": "no-cache"})

    @app.get("/api/qr")
    def qr(_=Depends(guard)):
        if not phone_url:
            return Response(status_code=404)
        svg = io.BytesIO()
        segno.make(phone_url, error="l").save(svg, kind="svg", border=0)
        return Response(svg.getvalue(), media_type="image/svg+xml")

    @app.get("/api/photo/{uuid}")
    def photo(uuid: str, _=Depends(guard)):
        path = photo_resolver(uuid) if photo_resolver else None
        if not path:
            return Response(status_code=404)
        return FileResponse(path)

    @app.get("/api/map")
    def visit_map(ref: str, choices: bool = False, tall: bool = False, _=Depends(guard)):
        """Where a visit was, with its match, or with every option numbered."""
        m = next((m for m in _visible(state["queue"].been, ledger.handled_ids("been")) if ref in m.visit_refs), None)
        if street_map is None or m is None:
            return Response(status_code=404)
        places = m.candidates if choices or not m.match else [m.match]
        pins = [
            (c.lat, c.lon, str(i) if places is m.candidates else c.name)
            for i, c in enumerate(places, 1) if c.lat is not None
        ]
        svg = street_map.svg((m.raw.lat, m.raw.lon), pins, m.raw.rough, tall)
        # The same card always gets the same map until the next scan.
        return Response(svg, media_type="image/svg+xml", headers={"Cache-Control": "max-age=600"})

    @app.get("/api/queue")
    def get_queue(_=Depends(guard)) -> dict:
        q = state["queue"]
        been = _visible(q.been, ledger.handled_ids("been"))
        return {
            "version": __version__,
            "can_rescan": rebuild is not None,
            # Beli asks for the rating itself; ask here only if it gets logged.
            "log_ratings": obsidian_log is not None,
            "want_to_try": [_serialize(m) for m in _visible(q.want_to_try, ledger.handled_ids())],
            "been": [_serialize(m) for m in been[:_DECK]],  # polled every few seconds, so keep it light
            "to_check": len(been),
            "to_rank": ledger.to_rank(),
            "done": len(ledger.done()),
            "review": [_serialize(m) for m in q.review],
            "left_out": q.left_out,
            "notice": q.notice,
        }

    @app.get("/api/done")
    def done(_=Depends(guard)) -> list[dict]:
        return ledger.done()

    @app.post("/api/rescan")
    def rescan(_=Depends(guard)) -> dict:
        if rebuild is None:
            raise HTTPException(status_code=501, detail="rescan unavailable")
        # Non-blocking: a double-tap must not run two scans at once. They'd
        # race on the shared photo source's uuid index.
        if not rescan_lock.acquire(blocking=False):
            log.info("rescan rejected: one already running")
            raise HTTPException(status_code=409, detail="a rescan is already running")
        try:
            log.info("rescan requested")
            state["queue"] = rebuild()
        except PlacesError as e:
            log.error("rescan failed: %s", e)
            raise HTTPException(status_code=502, detail=str(e))
        finally:
            rescan_lock.release()
        return {"ok": True}

    @app.post("/api/confirm")
    def confirm(req: ConfirmReq, _=Depends(guard)) -> dict:
        ledger.confirm(req.model_dump(mode="json"))
        for ref in req.visit_refs:
            ledger.mark_dismissed(visit_id(ref), req.name, "been")
        log.info("confirmed: %s id=%s", req.name, req.place_id)
        return {"ok": True}

    @app.post("/api/review")
    def review(req: ReviewReq, _=Depends(guard)) -> dict:
        ledger.set_review(req.place_id, req.review)
        return {"ok": True}

    @app.post("/api/added")
    def added(req: AddedReq, _=Depends(guard)) -> dict:
        address, visit_date = _lookup(state["queue"], ledger, req.place_id)
        # Ledger first: it's the source of truth, the vault note is the mirror.
        ledger.mark_added(req.place_id, req.name, req.bucket, req.rating)
        for ref in req.visit_refs:
            ledger.mark_dismissed(visit_id(ref), req.name, req.bucket)
        log.info(
            "added: %s (%s) rating=%s id=%s",
            req.name, req.bucket, req.rating or "-", req.place_id,
        )
        if obsidian_log is not None:
            if not obsidian_log.append(
                req.name, req.bucket, req.rating, address=address, visit_date=visit_date
            ):
                # The add itself stands; only the mirror line was lost.
                log.warning("obsidian log write failed for %s", req.name)
        return {"ok": True}

    @app.post("/api/skip")
    def skip(req: SkipReq, _=Depends(guard)) -> dict:
        for id_ in req.ids():
            ledger.mark_dismissed(id_, req.name, req.bucket)
        log.info("skipped: %s ids=%s", req.name or "-", req.ids())
        return {"ok": True}

    @app.post("/api/undo")
    def undo(req: SkipReq, _=Depends(guard)) -> dict:
        for id_ in req.ids():
            ledger.undo(id_)
        log.info("undone: %s ids=%s", req.name or "-", req.ids())
        return {"ok": True}

    return app
