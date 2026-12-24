# Beli staging tool

Suggests restaurants for you to rank in Beli, so ranking is the only part left
to do. It matches your geotagged photos against the places you've saved in
Google Maps, and gives extra weight to places saved around the time the photos
were taken. The result is a list on your phone: tap **Rank in Beli**, paste the
name, rank.

How a photo becomes a suggestion:

1. Photos taken close together in place and time count as one visit.
2. Visits with no food in the pictures are left out (Apple Photos has already
   labelled them), unless they're at a place you saved. So are spots you
   photograph constantly, like home.
3. Each remaining visit is matched to a place by distance, whether you saved it,
   and how close the save was to the visit. If two places are about as likely,
   the card asks which one it was.

Nearby places come from OpenStreetMap, free and with no key. Add a Google Places
API key in `config.toml` for better coverage. Lookups are cached, and a local
SQLite ledger remembers what you've handled, so each run shows only new places.
Your photos go only to your phone, over your own Wi-Fi; the map lookups send
coordinates and saved-place names.

Beli has no public API. This tool doesn't use the unofficial ones, which need
your password and could break or get an account flagged.

Set `since` in `config.toml` to bound how far back the Photos scan reaches;
without it, every run walks your whole library. Set `obsidian_log` to mirror
every add into an Obsidian note as a running history. Every run appends to
`~/Library/Application Support/beli-tool/beli-tool.log`. The .app has no
console, so that file is the record of what it did.

## Install

**From source** (the only way to get this fork's matching):
`python3 -m venv .venv && . .venv/bin/activate && pip install -e .`

**As an app (no terminal):** the original project's build, without the matching
described above. Download from the
[release page](https://kristenharim.github.io/beli-tool/), unzip, and drag
**Beli Staging.app** to Applications. First launch: right-click → Open (it's
unsigned). Double-clicking it runs the same thing as `beli-tool run` below and
shows the phone URL in a dialog.

## One-time setup

**→ [SETUP.md](SETUP.md)** walks the whole thing: the Full Disk Access grant (no
prompt, you add it by hand), the Takeout export, the optional Places API key,
and a troubleshooting table.

First run creates `~/Library/Application Support/beli-tool/` with a template
`config.toml` and an `inbox/` folder.

> **Upgrading from 0.1.0?** Config and ledger moved to
> `~/Library/Application Support/beli-tool/`. Copy your old `config.toml` and
> `ledger.sqlite` in, or just paste your key into the new template. You'll only
> lose the record of which places you'd already handled.

## Building the .app yourself

`pip install pyinstaller && pyinstaller beli-tool.spec --noconfirm` → `dist/Beli Staging.app`.
Pushing a `v*` tag builds and publishes it via GitHub Actions (`.github/workflows/release.yml`).

## Each run

1. If you've saved new places, export Google Takeout → **Saved** and **Maps
   (your places)**, and drop the `.zip` into
   `~/Library/Application Support/beli-tool/inbox/`. No unzipping.
2. `beli-tool run`
3. Open the printed `http://<ip>:8000/?t=<token>` URL on your phone (same Wi-Fi).
   The token in the URL keeps others on the network out; open the whole URL.
4. Tap **Rank in Beli**: it copies the name, opens Beli and checks the card off.
   Paste into Beli's search and rank. **Undo** if you didn't get to it.

**Rescan** (top right) re-reads photos and exports in place: no need to quit and
reopen. Cached lookups make it cheap.
