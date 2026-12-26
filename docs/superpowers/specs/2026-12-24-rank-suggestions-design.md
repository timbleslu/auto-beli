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
| Is it food? | Apple Photos' label picks the photos, then macOS's image recognition (`VNClassifyImageRequest`) has to be sure too. | The label alone let through far too much that isn't food. Both work on the Mac, so no image leaves it. A photo that isn't on the Mac goes by the label. The cutoff is a confidence of 0.1: measured on macOS 15, 89% of 700 pictures of dishes score higher, and none of 900 pictures without food or tableware do (the highest is 0.03). At 0.6 it would have missed 62% of the dishes. A photo of only a drink doesn't count. |
| Where do restaurants come from? | `auto`: Google with a key, Overture Maps without. | The first run works with no setup. OpenStreetMap's public search server was tried first and timed out on a real run; it's meant for map editors, not apps. Overture is a file, so only the areas needed are downloaded, and nothing rate-limits the matching. Every visit can be matched, not 300 a run. |
| What does the map on a card use? | Overture's vector tiles, drawn as SVG on the Mac. | A hosted map would be told where every photo was taken, or need a key. One 2 km tile covers a neighbourhood: about 1.6 MB to download, 0.2 MB kept. The credit line is required by the data's license. |
| Pictures of the restaurant? | A link to its Google Maps page. | Beli's own API gives no pictures of places. Google's need an API key with billing, and its terms don't allow keeping them. Beli's place ids are Google's, so the link opens the exact place. |
| What is Google Timeline trusted for? | Time, and position to about a block. | The place Google names is a guess, often a building or a block from the recorded path. So it's ignored, a Timeline position never picks a restaurant by itself, and a photo's own position always wins. |

## Matching

Each meal scores every candidate (nearby food places, plus saved places within
150 m, or as far as the photos' position is unsure if that's more):

    score = distance (1.0 at 0 m, 0 at 150 m)
          + 0.5 if saved or ranked
          + up to 0.2 for a save close in time to the meal (halves every 14 days)
          + 0.8 if Beli has a visit logged within a day of it

Distance decides. The timing bonus is worth 30 m at most, so it only settles places
that are about as close. The top score wins outright if it leads by 0.15; otherwise
the card asks. Either way every saved place within 400 m is among the options, whatever
its date, with the user's own places first and the closest on top. The name can also be
typed on the card, and what the page finds that way is logged with its distance, as
that's a place the list missed.

### One card per meal

A photo joins a meal if it was taken within 50 m of every photo of it and at most 90
minutes after the last one. So a card can't drift down a street, or hold two days or
two meals. The meal is put where its photos are, the ones with the most accurate
positions counting most.

Up to 0.15.0 a card was one restaurant: visits up to six hours long, merged over days
and near neighbours. One wrong match then hid several meals, and a card could mix
places. Three more rules hid places the user had saved: any answered place among the
options hid the card, a place more than 150 m away was only offered if saved within two
weeks, and a recent save outweighed a closer one. In a simulated history (433 saves, 304
ranked, real places, 12 to 180 m of GPS error) these changes took saved places that never
came up from 50 of 263 to 7.

On any card, checked photos can be given their own card or dropped as not food, and the
next answer is about the rest. A split is stored per photo, so it survives a rescan, and
the photos that were split off can't be matched to the place they were split from.

### Look harder

None of the places shown fit. Each time this rules out everything shown and looks further:

| Search | Your places, up to | Any restaurant within |
|:--|:--|:--|
| 1 | 2 miles | 150 m |
| 2 | 5 miles | 500 m |
| 3 | 15 miles | 1 km |
| none left, "Still no" | | moved to Couldn't place |

The closest come first, and when they were saved doesn't matter. A search with nothing new to show is skipped. The first "Look
harder" answers on the spot; after that the card goes last and comes back with the next
search. A place that's already ranked is
offered too, as picking it settles the photos. In Couldn't place the user can search
by name (saves, then downloaded restaurants within 25 km, or the name as typed), have
the photos asked about again, or drop them.

Only "Not food" drops photos for good, for the whole card or for the checked photos.
The first run of 0.16.0 asks again about photos that "Look harder" or "Somewhere else"
was the answer to, since the lists were wrong. Yes, Not food and reviews are kept.

A meal won by a ranked or already answered place is left out only if no place still to
rank trails it by 0.7 or less, about 100 m. Otherwise the card asks which of them it
was, after all the surer ones. In the simulation that's 65 more cards than a limit of
0.35, for 5 more places found.

Save dates come from:

- **Beli**: `start_dt` on each saved place. That it is the save date is inferred
  from the name, not documented; `beli-tool login` prints the range so it can be
  checked against a real account.
- **Starred places** (`Saved Places.json`): exact date.
- **Custom lists** (`Want to go.csv`): Google exports no date. The ledger
  remembers which saves were in the last export, so a save that is new in this
  one is known to fall between the two. The first import has no dates.

A meal whose photos are only placed by the Timeline is matched against the user's own
places alone, and comes after the others.

## Left out, and counted on the page

- Photos that aren't definitely food.
- Spots photographed on 15+ different days (home, work), unless saved.
- Places already ranked in Beli.
- Meals with nowhere to eat nearby.
