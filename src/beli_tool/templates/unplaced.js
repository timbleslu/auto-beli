/* Couldn't place: photos that even the widest search had no restaurant for. Find it
   by name, have them asked about again, or drop them. */
import {act, state} from './app.js';
import {esc, facts, photoUrl} from './util.js';
import {view} from './viewer.js';

// Kept between redraws, so that it stays open and keeps what was typed.
export const box = document.createElement('details');
box.className = 'unplaced';
box.innerHTML = '<summary></summary><div></div>';
const rows = new Map();  // first photo -> its row
let timer = 0;

export function drawUnplaced(){
  box.hidden = !state.unplaced.length;
  box.firstElementChild.textContent = `Couldn't place (${state.unplaced.length})`;
  const now = state.unplaced.map(u => u.photo_refs[0]);
  for(const [ref, row] of rows) if(!now.includes(ref)){ row.remove(); rows.delete(ref); }
  state.unplaced.forEach(u => {
    const ref = u.photo_refs[0];
    if(!rows.has(ref)) rows.set(ref, newRow(u));
    rows.get(ref).unplaced = u;
    if(!rows.get(ref).isConnected || !box.contains(rows.get(ref))) box.lastElementChild.append(rows.get(ref));
  });
}
function newRow(u){
  const row = document.createElement('article');
  const n = u.photo_refs.length;
  row.className = 'place';
  row.innerHTML = `<img alt="Your photos" src="${photoUrl(u.photo_refs[0], 'medium')}">
    <div><h2>${facts(u.visit_date) || 'No date'}</h2><p class="muted">${n} photo${n > 1 ? 's' : ''}</p></div>
    <input type="search" placeholder="Search by restaurant name" aria-label="Search by restaurant name" autocomplete="off">
    <div class="choices"></div>
    <div class="answer"><button class="btn quiet" data-do="again">Put back in Check</button><button class="btn quiet" data-do="drop">Drop for good</button></div>`;
  return row;
}
async function search(row, text){
  const list = row.querySelector('.choices');
  if(!text){ list.replaceChildren(); return; }
  const r = await fetch(`/api/find?${new URLSearchParams({q:text, ref:row.unplaced.visit_refs[0]})}`).catch(() => null);
  if(row.querySelector('input').value.trim() !== text) return;  // more was typed meanwhile
  row.found = r?.ok ? await r.json() : [];
  list.innerHTML = row.found.map((c, i) =>
      `<button class="btn" data-pick="${i}">${esc(c.name)}<small>${esc(c.why || c.address)}</small></button>`).join('')
    + `<button class="btn" data-pick="typed">Use “${esc(text)}”<small>Not found? It goes to Rank under this name.</small></button>`;
}
box.addEventListener('input', e => {
  clearTimeout(timer);
  timer = setTimeout(search, 250, e.target.closest('.place'), e.target.value.trim());
});
box.addEventListener('click', e => {
  const row = e.target.closest('.place');
  if(!row) return;
  const {photo_refs, visit_refs, visit_date, lat, lon} = row.unplaced;
  if(e.target.matches('.place > img')) return view(photo_refs, 0);
  const {do:what, pick} = e.target.closest('button')?.dataset ?? {};
  if(what === 'again') return act('/api/ask-again', {photo_refs}, {text:'Back in Check, from the start.'});
  const ids = {visit_refs, bucket:'been', name:''};
  if(what === 'drop') return act('/api/skip', ids, {text:"Dropped. Won't ask about these photos again.", undo:{path:'/api/undo', body:ids}});
  if(!pick) return;
  const name = row.querySelector('input').value.trim();
  const place = pick === 'typed' ? {place_id:`typed:${name.toLowerCase()}`, name, address:'', link:null, lat, lon} : row.found[pick];
  if(place.ranked) return act('/api/skip', ids, {text:`${place.name} is already ranked.`, undo:{path:'/api/undo', body:ids}});
  act('/api/confirm', {place_id:place.place_id, name:place.name, address:place.address, link:place.link,
    lat:place.lat, lon:place.lon, visit_date, photo_refs, visit_refs},
    {text:`${place.name} is ready to rank.`, undo:{path:'/api/undo', body:{place_id:place.place_id, visit_refs}}});
});
