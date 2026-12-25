/* Split: choose which photos stay on this card. The others get a card of their own. */
import {act, draw, state} from './app.js';
import {$, esc, facts, photoUrl} from './util.js';

let card = null;
let out = new Set();  // photos that aren't from here

export const splitting = () => card !== null;

export function startSplit(it, place){  // place: what the card suggests, null if it's asking
  card = {it, place};
  out = new Set();
  $('check').innerHTML = `<div class="stack"><article class="card pick"><div class="text">
      <h2>${place ? `Which photos are from ${esc(place.name)}?` : 'Which photos go together?'}</h2>
      <p>Click the ones that are from somewhere else. They get a card of their own.</p></div>
    ${it.visits.filter(v => v.photos.length).map(v => `<button class="day" data-day="${esc(v.ref)}">${facts(v.date)}</button>
      <div class="grid">${v.photos.map(ref => `<button data-pic="${esc(ref)}" aria-pressed="true"><img alt="" loading="lazy" src="${photoUrl(ref, 'medium')}"></button>`).join('')}</div>`).join('')}
    </article></div>
    <div class="answer"><button class="btn" data-split="cancel">Cancel</button><button class="btn primary" data-split="save"></button></div>`;
  mark();
}
function mark(){
  $('check').querySelectorAll('[data-pic]').forEach(b => b.setAttribute('aria-pressed', !out.has(b.dataset.pic)));
  const save = $('check').querySelector('[data-split=save]');
  save.textContent = out.size ? `Split off ${out.size}` : 'Split off';
  save.disabled = !out.size || out.size === card.it.photo_refs.length;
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
  if(b.dataset.split === 'save'){
    const {it, place} = card;
    const photo_refs = [...out];
    state.keep = it.photo_refs.find(ref => !out.has(ref));  // stays on top
    card = null;
    act('/api/split', {photo_refs, not_places:place ? [place.place_id] : []},
      {text:`${photo_refs.length} photo${photo_refs.length > 1 ? 's' : ''} split off. They're next.`,
       undo:{path:'/api/unsplit', body:{photo_refs}}});
  }
});
