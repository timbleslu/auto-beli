/* Looking a restaurant up by name, on a card or under Couldn't place. */
import {esc} from './util.js';

export async function find(text, ref){
  const r = await fetch(`/api/find?${new URLSearchParams({q:text, ref})}`).catch(() => null);
  return r?.ok ? r.json() : [];
}
export const foundButtons = (found, text) => found.map((c, i) =>
    `<button class="btn" data-pick-found="${i}">${esc(c.name)}<small>${esc(c.why || c.address)}</small></button>`).join('')
  + `<button class="btn" data-pick-found="typed">Use “${esc(text)}”<small>Not found? It goes to Rank under this name.</small></button>`;

/* The place behind a button. meal: where the photos are, for a name that wasn't found. */
export const foundPlace = (which, found, text, meal) => which !== 'typed' ? found[which]
  : {place_id:`typed:${text.toLowerCase()}`, name:text, address:'', link:null, lat:meal.lat, lon:meal.lon};
