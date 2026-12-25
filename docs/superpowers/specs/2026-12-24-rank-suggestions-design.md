# Rank suggestions: design

Date: 2026-12-24
Supersedes parts of `2026-06-27-beli-staging-tool-design.md` where noted.

## Goal

The only work left for the user is ranking. The tool decides which restaurants
to suggest, using geotagged photos matched against the places they saved **in
Beli**, with extra weight on places saved around the time the photos were taken.

## What was wrong before

1. Photos and saved places were two separate lists. Nothing compared them.
2. Marking a saved place "added" to Want to Try hid it forever, so visiting it
   later never produced a suggestion. That is the main use case.
3. In a dense city every photo is within 60 m of some restaurant, so street and
   home photos became suggestions and used up `max_visits`.
4. Google nearby search asked for `restaurant` only: cafes, bars and bakeries
   could not match.
5. Each place took a rating tap, a copy tap and an "Added" tap, then a second
   rating inside Beli.

## Decisions

| Question | Decision | Why |
|:--|:--|:--|
| Where do saves come from? | Beli, read-only, through its private API. | The saves are only in Beli, which has no export. Without them, "saved around then" and "already ranked" can't be known. The risk (it can break, or get the account flagged) was put to the user, who accepted it. Google Maps exports still work as an extra source. |
| Post rankings through that API? | No. | What its ranking `value` field means is undocumented, so writes could publish wrong scores. |
| Own client or a package? | `beli-client`, pinned to 0.2.0. | It refuses anything but reads and sign-in, and doesn't store the password. The exact pin is because it handles that password: read a new version before moving. |
| Beli unreachable or session expired? | Use the last lists read, and say so on the page. | Silently dropping the saves would look like bad matching. |
| What's left for the user? | Confirm the match, write the review, rank. | One question per card ("is this the place?"), answered by swipe, button or arrow key. Confirming and ranking are separate lists, so neither interrupts the other. |
| Where are reviews written? | On the page, saved on the Mac. | Typing is easiest on the laptop and Beli is on the phone. The Mac holds the text; the phone copies it. Posting it to Beli would mean writing through the private API, which is ruled out below. |
| Where does ranking happen? | In Beli. | Beli scores by comparing against places already ranked. A copy of that here would be a second ranking step. |
| Want to Try | Kept, collapsed. | App-store reviews say Beli can import Google Maps pins itself, but only as Want to Try. Been is the gap. |
| Is it a meal? | Use the labels Apple Photos already computed. | On-device metadata; no image leaves the Mac. No labels means "unknown", and unknown visits are kept. |
| Where do restaurants come from? | `auto`: Google with a key, Overture Maps without. | The first run works with no setup. OpenStreetMap's public search server was tried first and timed out on a real run; it's meant for map editors, not apps. Overture is a file, so only the areas needed are downloaded, and nothing rate-limits the matching. Every visit can be matched, not 300 a run. |
| What does the map on a card use? | Overture's vector tiles, drawn as SVG on the Mac. | A hosted map would be told where every photo was taken, or need a key. One 2 km tile covers a neighbourhood: about 1.6 MB to download, 0.2 MB kept. The credit line is required by the data's license. |
| Pictures of the restaurant? | A link to its Google Maps page. | Beli's own API gives no pictures of places. Google's need an API key with billing, and its terms don't allow keeping them. Beli's place ids are Google's, so the link opens the exact place. |
| What is Google Timeline trusted for? | Time, and position to about a block. | The place Google names is a guess, often a building or a block from the recorded path. So it's ignored, a Timeline position never picks a restaurant by itself, and a photo's own position always wins. |

## Matching

Each photo visit scores every candidate (nearby food places, plus saved places
within 150 m):

    score = distance (1.0 at 0 m, 0 at 150 m)
          + 0.5 if saved
          + 0.8 x closeness in time (halves every 14 days between save and visit)

The top score wins outright if it leads by 0.15; otherwise the card lists the
contenders. Saying No to a match offers the other nearby places.

### One card per restaurant

Visits won by the same place share a card, with all their photos. An unclear visit
joins the likeliest place it could be if a visit clearly there was within 50 m;
otherwise unclear visits within 50 m that share half their options go together. The
card's place is decided by the average score over its visits. In a simulated
history with repeat visits this gave 647 cards for 610 restaurants, down from 925;
70 of them mix two neighbours, up from 55. So a card with an unclear visit, or with
photos that moved 40 m after half an hour, asks "From two places?", until the user has
taken photos off it. On any card, checked photos can be given their own card or dropped
as not food, and the next answer is about the rest. A split is stored per photo, so it survives a rescan, and the photos that
were split off can't be matched to the place they were split from.

### Look harder

None of the places shown fit. Each time this rules out everything shown and looks further:

| Search | Your places, up to | Saved around the visit | Any restaurant within | Shown |
|:--|:--|:--|:--|:--|
| 1 | 2 miles | 14 days | | 8 |
| 2 | 5 miles | 90 days | 500 m | 10 of yours, 20 in all |
| 3 | 15 miles | any time | 1 km | 10 of yours, 20 in all |
| none left, "Still no" | | | | moved to Couldn't place |

Before 0.15.0 the first search had no distance limit, which offered places a hundred
miles from the photos. A search with nothing new to show is skipped. The first "Look
harder" answers on the spot; after that the card goes last and comes back with the next
search. A place that's already ranked is
offered too, as picking it settles the photos. In Couldn't place the user can search
by name (saves, then downloaded restaurants within 25 km, or the name as typed), have
the photos asked about again, or drop them.

Only "Not food" drops photos for good, for the whole card or for the checked photos.
Before 0.13.0 "None of these" did too. Those visits come back once, at search
1, with the places that were turned down left out. Where one of the options was a
ranked place they start over, since picking that was stored the same way.

A place already ranked in Beli gets the same 0.5, plus the timing bonus if Beli
has a visit logged within a day of the photos. A visit won by a ranked place is
dropped and counted; in a close call it's offered as "Already ranked in Beli",
and those cards come last. Without the 0.5, a simulated New York history (real
places, 18 m of GPS error) asked about 95% of the visits to ranked places; with
it, 11%, at the cost of hiding 5% of new places.

Save dates come from:

- **Beli**: `start_dt` on each saved place. That it is the save date is inferred
  from the name, not documented; `beli-tool login` prints the range so it can be
  checked against a real account.
- **Starred places** (`Saved Places.json`): exact date.
- **Custom lists** (`Want to go.csv`): Google exports no date. The ledger
  remembers which saves were in the last export, so a save that is new in this
  one is known to fall between the two. The first import has no dates.

A visit placed only by the Timeline is matched against saved places alone, and
only if one within 100 m was saved within two weeks of it. Those cards come after
all the others.

## Left out, and counted on the page

- Visits where Photos labelled the pictures and none of them is food, unless a
  place within 150 m was saved within two weeks of it.
- Spots photographed on 15+ different days (home, work), unless saved.
- Places already ranked in Beli.
- Visits with nowhere to eat nearby.
- Food photos placed by the Timeline with no place saved around then nearby.
