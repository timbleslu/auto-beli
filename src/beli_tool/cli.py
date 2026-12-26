from __future__ import annotations

import getpass
import logging
import secrets
import socket
import sys
import threading
import webbrowser
from datetime import date
from pathlib import Path

import uvicorn
from fastapi import FastAPI

from beli_tool import __version__
from beli_tool.beli_account import FAILURES, BeliAccount
from beli_tool.config import LOG_PATH, Config, load_config
from beli_tool.food import SURE, FoodCheck
from beli_tool.ledger import Ledger
from beli_tool.logsetup import setup_logging
from beli_tool.maps_collector import collect_maps
from beli_tool.matcher import Save
from beli_tool.obsidian_log import ObsidianLog
from beli_tool.osm_client import OsmClient
from beli_tool.overture_client import OvertureClient
from beli_tool.photos_collector import collect_photos
from beli_tool.photos_source import OsxPhotosSource
from beli_tool.pipeline import Queue, build_queue
from beli_tool.places_cache import PlacesCache
from beli_tool.places_client import PlacesClient, PlacesError
from beli_tool.street_map import StreetMap
from beli_tool.timeline import find_timeline
from beli_tool.webapp import create_app


log = logging.getLogger(__name__)


# Where a file sent to this Mac lands.
_DOWNLOADS = (Path.home() / "Downloads", Path.home() / "Desktop")
_LEFT_OUT = {
    "home": "a spot you photograph all the time, like home or work",
    "older": "over the max_visits limit in config.toml",
    "ranked": "already ranked in Beli",
    "no_place": "nowhere to eat nearby",
}


def describe(cfg: Config) -> str:
    """One-line config summary for the log. Deliberately never includes
    api_key: the log is a plain file and the key is the one secret here."""
    return (
        f"provider={cfg.provider} since={cfg.since} max_visits={cfg.max_visits} "
        f"saved_dir={cfg.saved_dir} db={cfg.db_path} "
        f"obsidian_log={'on' if cfg.obsidian_log else 'off'}"
    )


def local_ip() -> str:
    s = socket.socket(socket.AF_INET, socket.SOCK_DGRAM)
    try:
        s.connect(("8.8.8.8", 80))
        return s.getsockname()[0]
    except OSError:
        return "127.0.0.1"
    finally:
        s.close()


def started_using_beli(beli: list[Save]) -> date | None:
    """Start of the month of the earliest save. Meals from before that rarely
    matter for ranking, and a big library takes long to read in full."""
    days = [s.raw.saved_from for s in beli if s.raw.saved_from]
    return min(days).replace(day=1) if days else None


def scan(
    cfg: Config, photo_source, client, ledger: Ledger, account: BeliAccount, food: FoodCheck
) -> Queue:
    """Collect from every source and match them. Repeatable: /api/rescan calls
    this again on the same ledger and cache, so a rescan is cheap and picks up
    newly-added photos or CSVs without a restart."""
    print("Reading your Beli lists…", flush=True)
    beli, notice = account.places()
    ranked = sum(s.ranked for s in beli)
    print(f"  {len(beli) - ranked} saved, {ranked} already ranked.", flush=True)
    for line in [notice] if notice else account.missing:
        print(f"  {line}", flush=True)
    lost = sum(s.position is None for s in beli)
    if lost:
        print(f"  Beli has no location for {lost} of them, so those only match by name.", flush=True)

    maps_places = collect_maps(cfg.saved_dir)
    if maps_places:
        print(f"  {len(maps_places)} more saved in Google Maps.", flush=True)

    since = cfg.since or started_using_beli(beli)
    window = f" taken since {since:%B %-d, %Y}" if since else " from your whole library"
    print(f"Reading photos{window}…", flush=True)
    timeline, about = find_timeline(cfg.saved_dir, *_DOWNLOADS)
    dropped = ledger.not_food()
    photo_raws = collect_photos(
        photo_source, since, timeline.where if timeline else None, food.sure if food.works else None, dropped
    )
    photos = sum(r.photo_count for r in photo_raws)
    print(f"\r  {len(photo_raws)} meals found, with {photos} photos of food.", flush=True)
    if food.works:  # how it does on what the user already answered
        confirmed = {photo for place in [*ledger.to_rank(), *ledger.done()] for photo in place["photo_refs"]}
        for answer, ids in (("Not food", dropped), ("Yes", confirmed - dropped)):
            scores = food.scores(ids).values()
            if scores:
                passed = sum(score >= SURE for score in scores)
                print(f'  Of {len(scores)} photos you answered "{answer}" to, {passed} pass the food check.', flush=True)
                log.info("food check: %d of %d photos answered %s pass", passed, len(scores), answer)
    if about:
        print(f"  {about}", flush=True)

    if cfg.provider == "google":
        print("Matching with Google Places…", flush=True)
    else:
        print("Matching. New areas are downloaded first, which can take a minute…", flush=True)
    log.info(
        "scan: %d in Beli (%d ranked), %d in Google Maps, %d meal(s)%s",
        len(beli),
        ranked,
        len(maps_places),
        len(photo_raws),
        f" since {since}" if since else " (whole library)",
    )
    queue = build_queue(
        maps_places,
        photo_raws,
        client,
        ledger,
        on_progress=lambda done, n: print(f"\r  {done}/{n}   ", end="", flush=True),
        max_visits=cfg.max_visits,
        beli=beli,
    )
    queue.notice = " ".join(n for n in (notice, queue.notice) if n) or None
    print(flush=True)
    for reason, n in queue.left_out.items():
        print(f"  Left out {n} meal(s): {_LEFT_OUT[reason]}.", flush=True)
    hits = getattr(client, "hits", 0)
    if hits:
        print(f"  {hits} lookup(s) served from cache — no API charge.", flush=True)
    if queue.notice and queue.notice != notice:
        print(f"  {queue.notice}", flush=True)
    print(f"Ready: {len(queue.been)} to check, {len(ledger.to_rank())} waiting to be ranked.", flush=True)
    log.info(
        "ready: %d to rank, %d to try, %d unmatched, left out %s (%d cached, %d new lookups)",
        len(queue.been),
        len(queue.want_to_try),
        len(queue.review),
        queue.left_out,
        hits,
        getattr(client, "calls", 0),
    )
    return queue


def build_app_from_config(
    cfg: Config, photo_source=None, client=None, token=None, account=None, phone_url=None
) -> tuple[FastAPI, Ledger]:
    photo_source = photo_source or OsxPhotosSource(
        on_progress=lambda n: print(f"\r  scanned {n} photos…", end="", flush=True),
    )
    if client is None:
        cache = PlacesCache(cfg.db_path)
        if cfg.provider == "google":
            client = PlacesClient(cfg.api_key, cache=cache)
        else:
            client = OvertureClient(
                cfg.db_path.with_name("restaurants.sqlite"), names=OsmClient(cache=cache)
            )
    ledger = Ledger(cfg.db_path)
    food = FoodCheck(
        getattr(photo_source, "smallest", lambda photo: None), cfg.db_path.with_name("food.sqlite"),
        on_progress=lambda n, total: print(f"\r  looking for food in photo {n} of {total}…", end="", flush=True),
    )
    account = account or BeliAccount(cfg.db_path.parent)

    def rebuild() -> Queue:
        return scan(cfg, photo_source, client, ledger, account, food)

    queue = rebuild()
    photo_resolver = getattr(photo_source, "file_for", None)
    obsidian_log = ObsidianLog(cfg.obsidian_log) if cfg.obsidian_log else None
    if obsidian_log:
        print(f"  Mirroring adds to {cfg.obsidian_log}", flush=True)
    app = create_app(
        queue,
        ledger,
        photo_resolver=photo_resolver,
        token=token,
        rebuild=rebuild,
        obsidian_log=obsidian_log,
        phone_url=phone_url,
        street_map=StreetMap(cfg.db_path.with_name("maps")),
    )
    return app, ledger


def sign_in(account: BeliAccount) -> bool:
    print(
        "\nSign in to Beli so this can see the places you've saved and ranked.\n"
        "It only reads. Your password goes to Beli and isn't stored."
    )
    while True:
        who = input("Beli email or phone number (Enter to skip): ").strip()
        if not who:
            return False
        try:
            account.sign_in(who, getpass.getpass("Beli password (nothing shows as you type): "))
            return True
        except FAILURES as e:
            log.error("beli sign-in: %s", type(e).__name__)
            print(f"That didn't work. {e}\n")


def login(account: BeliAccount) -> None:
    if not account.connected and not sign_in(account):
        return
    print("\nSigned in. Reading your lists, about 20 seconds…", flush=True)
    try:
        print(f"\n{account.report()}\n\nNext: beli-tool run")
    except FAILURES as e:
        log.error("beli report: %s: %s", type(e).__name__, e)
        print(f"\nSigned in, but couldn't read your lists.\n{e}", file=sys.stderr)
        raise SystemExit(1)


def main(argv: list[str] | None = None) -> None:
    argv = sys.argv[1:] if argv is None else argv
    command = argv[0] if argv else ""
    if command not in ("run", "login", "logout"):
        print(
            "usage: beli-tool run      find places to rank\n"
            "       beli-tool login    sign in to Beli and check what it shares\n"
            "       beli-tool logout   forget the sign-in and your saved lists"
        )
        return
    logged_to = setup_logging(LOG_PATH)
    log.info("--- beli-tool %s starting (cli) ---", __version__)
    try:
        cfg = load_config()
    except RuntimeError as e:
        log.error("config: %s", e)
        raise
    log.info("config: %s", describe(cfg))
    account = BeliAccount(cfg.db_path.parent)
    if command == "login":
        return login(account)
    if command == "logout":
        account.sign_out()
        return print("Signed out of Beli on this Mac.")
    if sys.stdin.isatty() and not account.connected:
        sign_in(account)
    source = OsxPhotosSource(
        on_progress=lambda n: print(f"\r  scanned {n} photos…", end="", flush=True),
    )
    print(f"beli-tool {__version__}\nOpening your Photos library… this can take a minute.", flush=True)
    probe_error = source.probe()
    if probe_error is not None:  # macOS never prompts for this one
        log.error("photos library unreadable (likely Full Disk Access): %s", probe_error)
        print(
            "\nCan't read your Photos library. Turn on Full Disk Access for the app you're "
            "running this from (Terminal, iTerm, VS Code…):\n"
            "  System Settings → Privacy & Security → Full Disk Access\n"
            "Then quit and reopen that app and run this again.\n\n"
            f"(details: {probe_error})",
            file=sys.stderr,
        )
        raise SystemExit(1)
    token = secrets.token_urlsafe(8)
    port = 8000
    url = f"http://{local_ip()}:{port}/?t={token}"
    try:
        app, _ = build_app_from_config(
            cfg, photo_source=source, token=token, account=account, phone_url=url
        )
    except PlacesError as e:  # setup mistake: print the fix, not a traceback
        log.error("places: %s", e)
        print(f"\n{e}\n", file=sys.stderr)
        if logged_to:
            print(f"(logged to {logged_to})", file=sys.stderr)
        raise SystemExit(1)
    print(
        "\n  Ready. Opening in your browser; scan the code there to use your phone,\n"
        f"  or type this address into it: {url}\n"
    )
    opening = threading.Timer(1, webbrowser.open, [f"http://127.0.0.1:{port}/?t={token}"])
    opening.daemon = True
    opening.start()
    uvicorn.run(app, host="0.0.0.0", port=port)
