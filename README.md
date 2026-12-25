# Beli staging tool

Suggests restaurants for you to rank in Beli, so ranking is the only part left
to do. It matches your geotagged photos against the places you've saved in Beli,
gives extra weight to places saved around the time the photos were taken, and
leaves out what you've already ranked. You swipe to confirm each match, type a
review if you want one, and rank.

How a photo becomes a suggestion:

1. Photos taken close together in place and time count as one visit.
2. Visits with no food in the pictures are left out (Apple Photos has already
   labelled them), unless they're at a place you saved. So are spots you
   photograph constantly, like home.
3. Each remaining visit is matched to a place by distance, whether you saved it,
   and how close the save was to the visit. If two places are about as likely,
   the card asks which one it was. If it's one you've already ranked, there's no
   card.
4. Each card has a small map of where the photos were taken, and a link to the
   place's pictures on Google Maps.

With a Google Maps Timeline export (optional), food photos that have no location
are placed by where you were at the time, and a meal-length stop by a place
you'd just saved gets a card even without photos. Timeline is only trusted to
about a block: which restaurant Google says you were at is ignored.

Restaurants come from [Overture Maps](https://overturemaps.org), a free public
dataset with no key, and so do the streets on the maps. Only the areas you've
been to are downloaded, once, and matching and map drawing happen on your Mac, so
no photo or exact location leaves it. Tapping a Google Maps link opens Google. Your
photos go only to your phone, over your own Wi-Fi. With a Google Places API key
in `config.toml` it asks Google instead, which does get the coordinates. A local
SQLite ledger remembers what you've handled, so each run shows only new places.

**About the Beli connection.** Beli has no public API or export. This reads your
lists through the private API its app uses, via
[`beli-client`](https://pypi.org/project/beli-client/), which is unofficial. It
only reads: nothing is ranked, saved or changed for you. Your password goes to
Beli and isn't stored; a session token is, in a file only your user can read.
Beli could change the API or object to its use, so there's some risk of it
breaking or of your account being flagged. Without signing in, the tool still
works from photos alone.

Photos are read from the month of your first Beli save. Set `since` in
`config.toml` to start earlier or later. Set `obsidian_log` to mirror
every add into an Obsidian note as a running history. Every run appends to
`~/Library/Application Support/beli-tool/beli-tool.log`. The .app has no
console, so that file is the record of what it did.

## Install

**From the terminal** (the only way to get this fork's matching). No Python
needed: [`uv`](https://docs.astral.sh/uv/) downloads its own.

```sh
curl -LsSf https://astral.sh/uv/install.sh | sh
~/.local/bin/uv tool install --python 3.13 https://github.com/timbleslu/auto-beli/archive/refs/heads/main.zip
```

Then `~/.local/bin/beli-tool run`. To update, run the second line again with
`--reinstall`. To work on the code: `pip install -e .` in a Python 3.11+ venv.

**As an app (no terminal):** the original project's build, without the matching
described above. Download from the
[release page](https://kristenharim.github.io/beli-tool/), unzip, and drag
**Beli Staging.app** to Applications. First launch: right-click → Open (it's
unsigned). Double-clicking it runs the same thing as `beli-tool run` below and
shows the phone URL in a dialog.

## One-time setup

**→ [SETUP.md](SETUP.md)** walks the whole thing: the Full Disk Access grant (no
prompt, you add it by hand), signing in to Beli, the optional Places API key and
Google Maps export, and a troubleshooting table.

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

1. `beli-tool run`. It asks you to sign in to Beli if you haven't for about a
   week.
2. The page opens in your browser. Scan the code on it to use your phone too
   (same Wi-Fi); the two stay in step.
3. **Check**: one card per restaurant, with all your photos of it. Swipe right
   (or →) if that's the place, left (or ←) if not. Left asks which nearby place it
   was, and **Look harder** goes on to what you'd saved on Beli around then, up to
   2 miles away, then 5, then 15.
   **Not food** drops the photos for good; no other answer does. To take only some
   photos off a card, check them first, then say **Not food** or **Somewhere else**.
4. **Rank**: type a review of a confirmed place, easiest on the laptop. It's kept
   on your Mac, also after you've ranked the place (see **Done**). On the
   phone, **Rank in Beli** opens Beli with your review copied, ready to paste.
   Beli gives some places a direct link; for the rest the name is copied first,
   for its search, and the review is one more tap. **Undo** if you didn't get to it.

**Rescan** (top right) re-reads your photos and Beli lists in place: no need to
quit and reopen. Cached lookups make it cheap.
