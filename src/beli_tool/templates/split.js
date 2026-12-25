/* Taking photos off a card: to a card of their own, or dropped for good. */
import {act, draw, state} from './app.js';
import {countPhotos} from './util.js';

export function splitOff(it, photo_refs, place){  // place: what the card suggests, null if it's asking
  takeOff(it, photo_refs);
  state.more++;  // the new card, until the Mac sends it
  draw();
  act('/api/split', {photo_refs, not_places:place ? [place.place_id] : []},
    {text:`${countPhotos(photo_refs.length)} split off. ${photo_refs.length > 1 ? "They're" : "It's"} next.`,
     undo:{path:'/api/unsplit', body:{photo_refs}}});
}
export function dropFrom(it, photo_refs){
  takeOff(it, photo_refs);
  draw();
  dropPhotos(photo_refs);
}

/* Show the card without these photos right away. The Mac, which may take a moment,
   then sends its own version of it. */
function takeOff(it, gone){
  const photo_refs = it.photo_refs.filter(ref => !gone.includes(ref));
  const visits = it.visits
    .map(v => ({...v, photos:v.photos.filter(ref => !gone.includes(ref))}))
    .filter(v => v.photos.length)
    .map(v => ({...v, ref:v.photos[0]}));  // a visit goes by its first photo
  const left = {...it, mixed:false, photo_refs, visits, visit_refs:visits.map(v => v.ref), visit_date:visits[0]?.date,
                map_ref:it.map_ref ?? it.visit_refs[0]};
  state.deck = state.deck.flatMap(other => other !== it ? [other] : photo_refs.length ? [left] : []);
}

/* The one way photos are dropped, wherever the button is. */
export function dropPhotos(photo_refs){
  const n = photo_refs.length;
  act('/api/drop', {photo_refs}, {text:`Dropped ${countPhotos(n)}. Won't ask about ${n > 1 ? 'them' : 'it'} again.`,
    undo:{path:'/api/undrop', body:{photo_refs}}});
}
