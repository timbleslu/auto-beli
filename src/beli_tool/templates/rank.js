/* Rank: confirmed places. Type the review here (easiest on the laptop); on the
   phone, "Rank in Beli" copies it and opens the place. */
import {act, changed, draw, state, toast} from './app.js';
import {box as unplaced, drawUnplaced} from './unplaced.js';
import {$, copy, esc, facts, photoUrl, post} from './util.js';
import {view} from './viewer.js';

const BELI = 'https://beli.app.link/';  // opens the app, for places without their own link
const onPhone = matchMedia('(pointer: coarse)').matches;  // where the Beli app is
const list = $('rank');
const edits = new Map();    // place_id -> review the Mac doesn't have yet
const timers = new Map();
let drawn = '';

const typing = () => document.activeElement?.matches('#rank textarea, #rank input');
export const rankBusy = () => edits.size > 0 || typing();
export const withEdits = rows =>
  rows.map(p => edits.has(p.place_id) ? {...p, review:edits.get(p.place_id)} : p);

export function drawRank(){
  const look = JSON.stringify([state.rank, state.unplaced, state.done, state.logRatings, state.loaded]);
  if(look === drawn || typing()) return;
  drawn = look;
  drawUnplaced();
  list.innerHTML = `<details class="phone"><summary>Rank from your phone</summary><img alt="QR code for this page" src="/api/qr" onerror="this.parentNode.remove()">
      <p>Scan to open this on your phone. Reviews you type here show up there, ready to paste into Beli.</p></details>`
    + (state.rank.map(place).join('') || '<p class="empty">Places you say yes to land here.</p>')
    + (state.done ? `<details class="done"><summary>Done (${state.done})</summary><div></div></details>` : '');
  const last = list.querySelector('.done');
  if(last) last.before(unplaced); else list.append(unplaced);
}

/* ---- done: places that have left the list, with what was written ---- */
let done = [];
list.addEventListener('toggle', async e => {
  if(!e.target.open || !e.target.matches('.done')) return;
  const r = await fetch('/api/done').catch(() => null);
  done = r?.ok ? await r.json() : [];
  e.target.lastElementChild.innerHTML = done.map((p, i) => `<article class="place">
    ${p.photo_refs.length ? `<img alt="" src="${photoUrl(p.photo_refs[0])}" onerror="this.style.visibility='hidden'">` : '<span></span>'}
    <div><h2>${esc(p.name)}</h2><p class="muted">${p.removed ? 'Removed · ' : ''}${facts(p.visit_date, p.address)}</p>
      ${p.review ? `<p class="written">${esc(p.review)}</p>` : ''}</div>
    <div class="answer"><button class="btn" data-back="${i}">Put back</button></div></article>`).join('');
}, true);

function place(p, i){
  const ratings = state.logRatings ? `<div class="ratings">${[['😍', 'loved'], ['😐', 'fine'], ['😞', 'disliked']]
    .map(([face, value]) => `<button data-rating="${value}" aria-label="${value}" aria-pressed="false">${face}</button>`).join('')}</div>` : '';
  return `<article class="place" data-i="${i}">
    ${p.photo_refs.length ? `<img alt="Your photos" src="${photoUrl(p.photo_refs[0], 'medium')}" onerror="this.style.visibility='hidden'">` : '<span></span>'}
    <div><h2>${esc(p.name)}</h2><p class="muted">${facts(p.visit_date, p.address)}</p></div>
    <textarea aria-label="Review of ${esc(p.name)}" placeholder="Review of the restaurant, for Beli's Notes (optional)">${esc(p.review)}</textarea>
    ${ratings}
    <div class="answer">${onPhone ? `<a class="btn primary" data-do="rank" href="${esc(p.link || BELI)}">Rank in Beli</a>` : ''}
      <button class="btn quiet" data-do="remove">Remove</button></div></article>`;
}

/* ---- reviews save as you type ---- */
function saveSoon(p, wait){
  clearTimeout(timers.get(p.place_id));
  timers.set(p.place_id, setTimeout(save, wait, p));
}
async function save(p){
  const review = edits.get(p.place_id);
  if(review === undefined) return;
  clearTimeout(timers.get(p.place_id));
  try {
    await post('/api/review', {place_id:p.place_id, review});
    if(edits.get(p.place_id) === review) edits.delete(p.place_id);  // else more was typed meanwhile
    changed();
  } catch(e){
    toast({text:`Your review of ${p.name} isn't saved yet: ${e.message}`, copies:[['Copy it', review]]});
    saveSoon(p, 4000);
  }
}
list.addEventListener('input', e => {
  if(!e.target.matches('textarea')) return;
  const p = state.rank[e.target.closest('.place').dataset.i];
  p.review = e.target.value;
  edits.set(p.place_id, p.review);
  saveSoon(p, 400);
});
const saveAll = () => state.rank.forEach(save);
list.addEventListener('focusout', saveAll);
addEventListener('pagehide', saveAll);

/* ---- handing over to Beli ---- */
list.addEventListener('click', e => {
  if(e.composedPath().includes(unplaced)) return;  // its row can be gone by now
  const back = done[e.target.closest('[data-back]')?.dataset.back];
  if(back){
    const {review, removed, ...card} = back;  // the Mac still has the review
    return act('/api/confirm', card, {text:`${back.name} is back on your list.`});
  }
  const el = e.target.closest('.place');
  const p = el && state.rank[el.dataset.i];
  if(p && e.target.matches('.place > img')) return view(p.photo_refs, 0);
  const rating = e.target.closest('[data-rating]');
  if(rating) return el.querySelectorAll('[data-rating]').forEach(b => b.setAttribute('aria-pressed', b === rating));
  const what = e.target.closest('[data-do]')?.dataset.do;
  if(!what) return;
  document.activeElement?.blur();  // iOS keeps the review box focused, and that blocks drawing
  // Undo puts it back on this list; the Mac still has the review.
  const {review, ...card} = p;
  const undo = {path:'/api/confirm', body:card};
  const ids = {place_id:p.place_id, visit_refs:p.visit_refs, name:p.name, bucket:'been'};
  if(what === 'remove'){
    drop(p);
    return act('/api/skip', ids, {text:`${p.name} won't be suggested again.`, undo});
  }
  // One thing fits on the clipboard. With a direct link that's the review; without
  // one, Beli's search needs the name first.
  const first = p.link && review ? 'review' : 'name';
  copy(first === 'review' ? review : p.name);
  drop(p);
  act('/api/added', {...ids, rating:el.querySelector('[aria-pressed=true]')?.dataset.rating || null}, {
    text: first === 'review' ? `Your review of ${p.name} is copied.` : `“${p.name}” is copied for Beli's search.`,
    copies: first === 'review' ? [['Copy name', p.name]] : review ? [['Copy review', review]] : [],
    undo,
  });
});
function drop(p){ state.rank = state.rank.filter(other => other !== p); draw(); }
