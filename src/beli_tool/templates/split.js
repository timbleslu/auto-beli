/* Choose which photos stay on this card. The others get a card of their own, or are
   dropped for good. */
import {act, draw, state} from './app.js';
import {$, esc, facts, photoUrl, countPhotos} from './util.js';

let card = null;
let out = new Set();  // photos that aren't from here

export const splitting = () => card !== null;

export function startSplit(it, place){  // place: what the card suggests, null if it's asking
  card = {it, place};
  out = new Set();
  $('check').innerHTML = `<div class="stack"><article class="card pick"><div class="text">
      <h2>${place ? `Which photos are from ${esc(place.name)}?` : 'Which photos go together?'}</h2>
      <p>Click the ones that ${place ? "aren't" : "don't"}. Click a date for all of that day's.</p></div>
    ${it.visits.filter(v => v.photos.length).map(v => `<button class="day" data-day="${esc(v.ref)}">${facts(v.date)}</button>
      <div class="grid">${v.photos.map(ref => `<button data-pic="${esc(ref)}" aria-pressed="true"><img alt="" loading="lazy" src="${photoUrl(ref, 'medium')}"></button>`).join('')}</div>`).join('')}
    </article></div>
    <div class="answer"><button class="btn" data-split="cancel">Cancel</button><button class="btn" data-split="drop"></button><button class="btn primary" data-split="save"></button></div>`;
  mark();
}
function mark(){
  $('check').querySelectorAll('[data-pic]').forEach(b => b.setAttribute('aria-pressed', !out.has(b.dataset.pic)));
  const save = $('check').querySelector('[data-split=save]');
  const drop = $('check').querySelector('[data-split=drop]');
  const some = out.size ? countPhotos(out.size) : 'photos';
  save.innerHTML = `Another place<small>Give ${some} ${out.size === 1 ? 'its' : 'their'} own card</small>`;
  drop.innerHTML = `Not food<small>Drop ${some} for good</small>`;
  save.disabled = !out.size || out.size === card.it.photo_refs.length;
  drop.disabled = !out.size;
}
export function endSplit(){ card = null; draw(true); }

$('check').addEventListener('click', e => {
  if(!card) return;
  const b = e.target.closest('button');
  if(!b) return;
  if(b.dataset.pic){
    if(!out.delete(b.dataset.pic)) out.add(b.dataset.pic);
    return mark();
  }
  if(b.dataset.day){  // a whole visit at once
    const {photos} = card.it.visits.find(v => v.ref === b.dataset.day);
    const all = photos.every(ref => out.has(ref));
    photos.forEach(ref => all ? out.delete(ref) : out.add(ref));
    return mark();
  }
  if(b.dataset.split === 'cancel') return endSplit();
  const {it, place} = card;
  const photo_refs = [...out];
  takeOff(it, out);
  endSplit();
  if(b.dataset.split === 'drop') return dropPhotos(photo_refs);
  state.more++;  // the new card, until the Mac sends it
  act('/api/split', {photo_refs, not_places:place ? [place.place_id] : []},
    {text:`${countPhotos(photo_refs.length)} split off. ${photo_refs.length > 1 ? "They're" : "It's"} next.`,
     undo:{path:'/api/unsplit', body:{photo_refs}}});
});

/* Show the card without these photos right away. The Mac, which may take a moment,
   then sends its own version of it. */
function takeOff(it, gone){
  const photo_refs = it.photo_refs.filter(ref => !gone.has(ref));
  const visits = it.visits
    .map(v => ({...v, photos:v.photos.filter(ref => !gone.has(ref))}))
    .filter(v => v.photos.length)
    .map(v => ({...v, ref:v.photos[0]}));  // a visit goes by its first photo
  const left = {...it, photo_refs, visits, visit_refs:visits.map(v => v.ref), visit_date:visits[0]?.date,
                map_ref:it.map_ref ?? it.visit_refs[0]};
  state.deck = state.deck.flatMap(other => other !== it ? [other] : photo_refs.length ? [left] : []);
}

/* The one way photos are dropped, wherever the button is. */
export function dropPhotos(photo_refs){
  const n = photo_refs.length;
  act('/api/drop', {photo_refs}, {text:`Dropped ${countPhotos(n)}. Won't ask about ${n > 1 ? 'them' : 'it'} again.`,
    undo:{path:'/api/undrop', body:{photo_refs}}});
}
