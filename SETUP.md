# Setup

Everything needed to go from zero to a list of places to rank. Running from
source, you need steps 2, 5 and 8. Step 1 is only for the `.app`, steps 3 and 4
only if you want Google's restaurant data instead of the free one, step 6 only if
you also save places in Google Maps, and step 7 only if you use its Timeline.

---

## 1. Open the app once (Gatekeeper)

The app is unsigned. There's no $99/yr Apple Developer cert behind it. macOS
will refuse a plain double-click on first launch.

**Right-click the app → Open → Open.** Once per install; normal double-clicks
work afterward.

If macOS says the app "is damaged", it was quarantined on download:

```sh
xattr -dr com.apple.quarantine "/Applications/Beli Staging.app"
```

## 2. Grant Full Disk Access

Beli reads the Photos library's database directly (via `osxphotos`), which macOS
gates behind **Full Disk Access**.

**There is no prompt for this.** Nothing will pop up asking. You have to add the
app by hand:

> System Settings → Privacy & Security → Full Disk Access → **+** → select
> `Beli Staging.app` → make sure the toggle is **on** → reopen Beli.

Running `beli-tool` from a terminal? Add the terminal app instead (Terminal,
iTerm, VS Code…), then quit and reopen it.

If it's not granted, the app tells you so and shows its own path. This is *not*
the "Photos" permission. That one governs a different API and does nothing here.

> Re-granting after an update is expected: the app is unsigned, so macOS may see
> a rebuilt version as a different app.

## 3. Optional: a Google Places API key (with billing on)

Without a key, restaurants come from Overture Maps: free, nothing to set up. Add
a key only if too many visits come up empty or with the wrong place.

Matching goes through **Places API (New)**. Google requires a billing account
even for free-tier usage.

1. Go to <https://console.cloud.google.com/> and create a project.
2. **Enable billing** on it (Billing → link an account). Without this every
   lookup fails.
3. Enable **Places API (New)**: APIs & Services → Library → search for it →
   Enable. Note: "Places API" and "Places API (New)" are *different products*;
   you want the New one.
4. APIs & Services → Credentials → Create credentials → API key. Copy it.
5. Recommended: restrict the key to Places API (New) so a leak can't cost you.

Costs: each saved place and each photo-visit is one lookup, and results are
cached for 90 days, so re-runs are free. Check Google's current pricing for the
free monthly allowance.

If the key is wrong, billing is off, or the API isn't enabled, Beli says so in
plain language rather than dying, but it can't run until it's fixed.

## 4. Paste the key into config.toml

First launch creates `~/Library/Application Support/beli-tool/` containing a
template `config.toml` and an empty `inbox/`.

Open `~/Library/Application Support/beli-tool/config.toml` and replace
`PASTE_YOUR_KEY_HERE` with your key.

Worth setting while you're in there:

```toml
# Ignore photos older than this. If unset: the month of your first Beli save.
since = "2024-01-01"
# Only with a Google key: visits looked up per run, near a saved place first.
max_visits = 300
```

### Optional: mirror adds into Obsidian

Set `obsidian_log` to a note path and every place you tap **Added ✓** on gets
appended there as a table row: date, place, rating, visit date, address, list.
The note is created on first write, with the frontmatter and table your vault
already uses.

```toml
obsidian_log = "~/Library/Mobile Documents/iCloud~md~obsidian/Documents/YOUR_VAULT/08-Lookup/beli-log.md"
```

The ledger stays the source of truth; this is the readable copy that outlives it.
Writes are best-effort: if the vault is missing or mid-sync, the add still
counts and only the log line is skipped.

## 5. Sign in to Beli

```sh
beli-tool login
```

It asks for the email or phone number and password you use in Beli, then prints
what Beli shared: how many saved and ranked places, how many saves have a date,
and whether anything is missing. It's counts only, so it's safe to paste into a
bug report.

Only sign-in and reads are ever sent. The password isn't stored. The session
lasts about a week between uses; after that, `beli-tool run` asks again.
`beli-tool logout` removes the session and the saved copy of your lists.

If you use Beli through Sign in with Apple or Google and have no password, this
won't work.

## 6. Optional: Google Maps saved places

Only if you also save restaurants in Google Maps.

1. Go to <https://takeout.google.com/>.
2. **Deselect all**, then select **Saved** (your lists, like Want to go) and
   **Maps (your places)** (your starred places).
3. Export, wait for the email, download the zip.
4. Drop the `.zip` into `~/Library/Application Support/beli-tool/inbox/` as it
   is. Leave older exports there too.

**About save dates.** Google exports a date for starred places but not for
lists. For lists, the tool compares exports: a place that's in this one and
wasn't in the last was saved in between. So the first export can't tell when list
places were saved, and later ones can. Exporting regularly helps; Takeout can do
it on a schedule (every 2 months for a year).

## 7. Optional: Google Maps Timeline

On your iPhone, in Google Maps: your picture → **Your Timeline** → **…** →
**Location and privacy settings** → **Export Timeline data**. (Some versions have it
under Settings → Personal content.) AirDrop the file to your Mac. That's all: the newest one in Downloads, on the Desktop or in
`~/Library/Application Support/beli-tool/inbox/` is used, and the run says which.
If macOS asks whether Terminal may read those folders, allow it or use `inbox/`.

With it, food photos that have no location are placed by where you were at the time.
That's good to about a block and never based on the place Google guessed, so these
only suggest places of yours, and come last.

The file is read on your Mac and isn't copied or sent anywhere. It's a full
record of where you've been, so delete it from Downloads when you're done with it.

## 8. Run it

From a terminal: `beli-tool run`. Or open **Beli Staging.app**. It scans, then
opens the page in your browser. The first time, it also looks at every photo that
Photos calls food, to be sure that it is. It remembers the answers, so stopping it
loses little and the next run is quick. Scan the code on it with your phone (same Wi-Fi),
or type in the printed address, like `http://192.168.1.42:8000/?t=AbC123`.

The `?t=` token is required: it's what stops anyone else on a coffee-shop
network from browsing your photos and location history. It changes every run.

**Check** shows one meal at a time. It's laid out for a laptop; on a phone, scroll the
card.

- **Yes** (swipe right, or →) sends the place to Rank.
- **No** (swipe left, or ←) asks which nearby place it was. Click it, or press its
  number. Your own places come first, the closest on top.
- **Not listed? Type its name** finds any place on your Beli lists, and any restaurant
  nearby. Enter picks the first one.
- **Look harder** (or `0`), if it was none of these, looks further each time, with the
  closest first:
  1. Up to 2 miles for places on your Beli lists.
  2. Up to 5 miles, and every restaurant within 500 m.
  3. Up to 15 miles, and every restaurant within 1 km.
  4. **Still no** moves the photos to **Couldn't place**, under Rank. There you can
     search for the restaurant by name, put the photos back in Check, or drop them.

  A step with nothing new to show is skipped. The first time, the card stays and shows
  what it found. After that it goes to the end, and has looked further when it comes
  back.
- **Not food** (or `f`) drops all the photos on the card for good. It's the only
  answer that does; the others keep them.
- **Checkboxes** take some photos off a card: check them, then **Not food** (or `f`)
  drops just those, and **Somewhere else** (or `s`) gives them their own card, which
  comes next. Your answer to the card is then about the photos that are left. Esc
  unchecks all.
- Click a photo to see all of it, full size. ← and → go through the rest; click it
  or press Esc to close. Pointing at a small photo shows it on the card.
- On the map, the blue dot is where the photos were taken and the pin is the
  restaurant. A pale circle means the position is from your Timeline, so it's rough.
- **See photos of it on Google Maps** opens the restaurant's page there.

**Rank** lists what you confirmed:

- Type a review of the restaurant if you want one. It's for Beli's Notes, which is
  one per restaurant; a caption on a photo is separate, and added in Beli. It saves
  as you type and shows up on your phone.
- **Rank in Beli** (on the phone) copies the review, opens the place in Beli and
  takes it off the list. If Beli doesn't open on the place itself, tap **Copy
  name** and use its search.
- **Remove** means it's the right place but you don't want to rank it.
- **Done**, at the bottom, keeps every place that has left the list and what you
  wrote about it. **Put back** returns one to the list.

**Undo** (or `z`) takes back the last thing you did.

---

## When something's wrong

| What you see | What it means |
|---|---|
| Nothing happens on double-click | Gatekeeper: right-click → Open (step 1). |
| "Beli needs Full Disk Access" | Step 2. There is no prompt; add it manually. |
| "Google rejected the Places request" | Key wrong, billing off, or Places API (New) not enabled (step 3). |
| "rate-limiting or you're out of quota" | Over the free tier or hitting limits: check the quota page. |
| "Add your Google Places API key to…" | `provider = "google"` with no key. Add one (step 4) or set `provider = "auto"`. |
| "Not connected to Beli" or "sign-in has expired" | Run `beli-tool login` (step 5), then tap Rescan. |
| "Couldn't read your Beli lists" | Beli was unreachable or changed its private API. The last lists it read are used until it works again. |
| "Beli counts N saved places but sent M" | The list is incomplete, so a few saves may not be matched, or a place you ranked may be suggested. The rest works. |
| The map has no streets | They couldn't be downloaded. The dot and pin are still right, and it tries again a minute later. |
| "Couldn't read …Timeline….json" | It isn't an iPhone Timeline export, or it's cut off. Export it again (step 7). |
| Phone can't load the URL | Different Wi-Fi, or the `?t=` token is missing/stale. |
| A meal matched the wrong restaurant | Say No and pick the right one. GPS drifts indoors; the nearest food hit isn't always right. |
| A place you saved wasn't on the list | Type its name on the card. The Terminal window then says how far from the photos Beli has it, which is the thing to look at. |
| A meal is missing | See "left out" under Check once you've been through everything. It's somewhere you photograph constantly, right by a place you've already ranked, or macOS wasn't sure the photos were food. |
| "Couldn't download the list of restaurants" | No internet, or the dataset is briefly unavailable. Your saved places still match. Tap Rescan to try again. |
| Places under "Couldn't match" | On a Google Maps list, but no restaurant was found by that name. |

**Still stuck? Read the log.** Every run appends to
`~/Library/Application Support/beli-tool/beli-tool.log`: what the config was, how
many places were found, what you added or skipped, and any error in full. The
.app is windowed and has no console, so this is the only record of what it did.

```sh
tail -50 ~/Library/Application\ Support/beli-tool/beli-tool.log
```

It never contains your API key. It rotates at ~500KB, keeping 2 old copies.

**Where things live**, all under `~/Library/Application Support/beli-tool/`:

- `config.toml`: your key and settings
- `inbox/`: Takeout and Timeline exports
- `beli-session.json`: your Beli session token. Treat it like a password.
- `beli-places.json`: the last copy of your Beli lists
- `restaurants.sqlite` and `maps/`: downloaded map data. Safe to delete.
- `ledger.sqlite`: what you've handled + the Places cache
- `ledger.sqlite.bak`: the previous run's copy, made at every startup
- `beli-tool.log`: what happened, every run

Plus, if `obsidian_log` is set, the vault note you pointed it at.

Delete a row from `ledger.sqlite` to make a place show up again. Restore the
`.bak` if you skip-spree something you wanted.
