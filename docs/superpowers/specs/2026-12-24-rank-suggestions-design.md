# Rank suggestions: design

Date: 2026-12-24
Supersedes parts of `2026-06-27-beli-staging-tool-design.md` where noted.

## Goal

The only work left for the user is ranking. The tool decides which restaurants
to suggest, using geotagged photos matched against saved places, with extra
weight on places saved around the time the photos were taken.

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
| Unofficial Beli API? | Not used. | It is reverse-engineered, needs the account password, and can break or get the account flagged. What its ranking `value` field means is undocumented, so writes could publish wrong scores. Everything below works without it. |
| Where does ranking happen? | In Beli. | Beli scores by comparing against places already ranked. A copy of that here would be a second ranking step. |
| Want to Try | Kept, collapsed. | App-store reviews say Beli can import Google Maps pins itself, but only as Want to Try. Been is the gap. |
| Is it a meal? | Use the labels Apple Photos already computed. | On-device metadata; no image leaves the Mac. No labels means "unknown", and unknown visits are kept. |
| Provider | `auto`: Google with a key, OpenStreetMap without. | First run works with no setup. |

## Matching

Each photo visit scores every candidate (nearby food places, plus saved places
within 150 m):

    score = distance (1.0 at 0 m, 0 at 150 m)
          + 0.5 if saved
          + 0.8 x closeness in time (halves every 14 days between save and visit)

The top score wins outright if it leads by 0.15; otherwise the card lists the
contenders. Every card can be switched to another nearby place.

Save dates come from:

- **Starred places** (`Saved Places.json`): exact date.
- **Custom lists** (`Want to go.csv`): Google exports no date. The ledger
  remembers which saves were in the last export, so a save that is new in this
  one is known to fall between the two. The first import has no dates.

## Left out, and counted on the page

- Visits where Photos labelled the pictures and none of them is food, unless a
  saved place is within 150 m.
- Spots photographed on 15+ different days (home, work), unless saved.
