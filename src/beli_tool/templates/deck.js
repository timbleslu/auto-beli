/* Check: one visit at a time. Right (or →) = yes, that's the place. Left (or ←)
   = no; if other places were nearby, it asks which one it was. */
import {act, draw, show, state, toast} from './app.js';
import {$, esc, facts, mapUrl, photoUrl} from './util.js';

const LEFT_OUT = {
  no_food: 'with no food in the photos',
  home: 'at a spot you photograph all the time',
  older: 'over the per-run limit',
  ranked: "at places you've already ranked",
  no_place: 'with nowhere to eat nearby',
  rough: "with no location, and not near a place you'd just saved",
};
const SWIPE = 90;     // px that count as an answer
const FLICK = 0.5;    // px per ms that do too
let drawn = '';
let drag = null;
let flying = false;

const choosing = it => it.asking || it.status === 'ambiguous';
// Without photos the map takes their place, so it's drawn taller.
const mapOf = it => mapUrl(it.visit_refs[0],
  {...(choosing(it) && {choices:1}), ...(!it.photo_refs.length && {tall:1})});
const top = () => document.querySelector('.card.live');

export const deckBusy = () => Boolean(drag || flying);

export function drawDeck(){
  const [it, next] = state.deck;
  const look = JSON.stringify([it?.key, it?.name, it?.visit_refs, it && choosing(it), next?.key, it ? 0 : state.other]);
  if(look === drawn) return;
  // A map of a new area takes a few seconds, so ask for the next few early.
  for(const ahead of state.deck.slice(2, 6)) new Image().src = mapOf(ahead);
  drawn = look;
  $('check').innerHTML = !it ? emptyDeck()
    : `<div class="stack">${next ? card(next) : ''}${card(it, !choosing(it))}</div>`
      + answers(it);
}

function answers(it){
  const notFood = it.photo_refs.length ? '<button class="btn" data-answer="not-food">Not food</button>' : '';
  return `<div class="answer">${choosing(it)
    ? `${notFood}<button class="btn" data-choice="none">None of these</button>`
    : `<button class="btn" data-answer="no">← No</button>${notFood}
       <button class="btn primary" data-answer="yes">Yes →</button>`}</div>`;
}

function card(it, live = false){
  const refs = it.photo_refs;
  const map = `<figure class="map"><img alt="Map of where this was" draggable="false" src="${mapOf(it)}"
    onerror="this.parentNode.remove()"><figcaption>© OpenStreetMap, Overture</figcaption></figure>`;
  const photo = `<div class="photo" data-at="0">
    ${refs.length ? `<img alt="" draggable="false" src="${photoUrl(refs[0])}">` : map}
    ${refs.length > 1 ? `<div class="bars">${refs.map((_, i) => `<i class="${i ? '' : 'on'}"></i>`).join('')}</div>` : ''}
    <span class="stamp yes">Yes</span><span class="stamp no">No</span></div>`;
  if(choosing(it)) return `<article class="card choosing">${photo}
    <div class="text"><h2>Which one was it?</h2><p class="muted">${facts(it.visit_date)}</p></div>${refs.length ? map : ''}
    <div class="choices">${it.candidates.map((c, i) =>
      `<div class="choice"><button class="btn" data-choice="${i}">${i + 1}. ${esc(c.name)}${c.why ? `<small>${esc(c.why)}</small>` : ''}</button>
        <a href="${esc(c.maps)}" target="_blank" rel="noreferrer">Photos</a></div>`).join('')}</div></article>`;
  return `<article class="card ${live ? 'live' : ''}">${photo}
    <div class="text"><h2>${esc(it.name)}?</h2>${it.why ? `<p>${esc(it.why)}</p>` : ''}
    ${it.note ? `<p>${esc(it.note)}</p>` : ''}
    <p class="muted">${facts(it.visit_date)}</p>
    <a href="${esc(it.maps)}" target="_blank" rel="noreferrer" draggable="false">See photos of it on Google Maps</a></div>${refs.length ? map : ''}</article>`;
}

function emptyDeck(){
  const {review = [], wantToTry = [], leftOut = {}} = state.other;
  const parts = Object.entries(leftOut).map(([why, n]) => `${n} ${LEFT_OUT[why]}`);
  const row = (it, buttons = '') => `<article class="place">
    ${it.photo_ref ? `<img alt="" src="${photoUrl(it.photo_ref)}">` : ''}
    <div><h2>${esc(it.name || it.raw_name || 'No restaurant found here')}</h2>
    <p class="muted">${facts(it.visit_date, it.address)}</p></div>${buttons}</article>`;
  const fold = (title, rows) => rows.length ? `<details><summary>${title} (${rows.length})</summary>${rows.join('')}</details>` : '';
  return `<p class="empty">Nothing left to check.${parts.length ? ` Photo visits left out: ${parts.join(', ')}.` : ''}</p>`
    + fold("Couldn't match", review.map(it => row(it)))
    + fold('Saved in Google Maps, not in Beli', wantToTry.map((it, i) => row(it,
        `<div class="answer"><button class="btn" data-try="${i}">Saved in Beli</button></div>`)));
}

/* ---- answers ---- */
export function answer(yes){
  const it = state.deck[0];
  if(!it || deckBusy() || choosing(it)) return;
  if(yes) return leave(1, () => confirm(it, it));
  if(it.candidates.length){
    settle();
    it.asking = true;
    toast({text:`Not ${it.name}.`, undo:{ask:it.key}});
    return draw();
  }
  leave(-1, () => dismiss(it, `Not ${it.name}. Won't ask about these photos again.`));
}
export function notFood(){
  const it = state.deck[0];
  if(!it || deckBusy() || !it.photo_refs.length) return;
  const text = "Not food. Won't ask about these photos again.";
  if(it.visit_refs.length > 1){  // only the visit on screen; the Mac sends back the others
    const shown = document.querySelector('.stack .card:last-child .photo').dataset.at;
    const body = {visit_refs:[it.photo_visits[shown]], bucket:'been', name:'Not food'};
    return act('/api/skip', body, {text, undo:{path:'/api/undo', body}});
  }
  if(choosing(it)) return dismiss(it, text, 'Not food');
  leave(-1, () => dismiss(it, text, 'Not food'));
}
function confirm(it, place){
  const {place_id, name, address, link, lat, lon} = place;
  const ids = {place_id, visit_refs:it.visit_refs};
  done(it);
  act('/api/confirm', {...ids, name, address:address || '', link, lat, lon,
    visit_date:it.visit_date, photo_refs:it.photo_refs},
    {text:`${name} is ready to rank.`, undo:{path:'/api/undo', body:ids}});
  if(!state.deck.length) show('rank');
}
function dismiss(it, text, name = ''){
  const body = {visit_refs:it.visit_refs, bucket:'been', name};
  done(it);
  act('/api/skip', body, {text, undo:{path:'/api/undo', body}});
  if(!state.deck.length && state.rank.length) show('rank');
}
function done(it){
  state.deck = state.deck.filter(other => other !== it);
  draw();
}
function choose(which){
  const it = state.deck[0];
  if(which === 'none') return dismiss(it, "Won't ask about these photos again.");
  const place = it.candidates[which];
  if(place.ranked) return dismiss(it, `${place.name} is already ranked.`);
  confirm(it, place);
}

/* ---- swiping ---- */
function move(dx){
  const el = top();
  el.style.transform = `translateX(${dx}px) rotate(${dx / 25}deg)`;
  el.querySelector('.yes').style.opacity = Math.min(1, Math.max(0, dx / SWIPE));
  el.querySelector('.no').style.opacity = Math.min(1, Math.max(0, -dx / SWIPE));
}
function settle(){ const el = top(); if(el){ el.classList.add('moving'); move(0); } }
function leave(direction, then){
  flying = true;
  top().classList.add('moving');
  move(direction * (innerWidth + 200));
  setTimeout(() => { flying = false; then(); }, 200);
}
const deck = $('check');
deck.addEventListener('pointerdown', e => {
  const el = e.target.closest('.card.live');
  if(!el || e.button || flying) return;
  drag = {id:e.pointerId, x:e.clientX, y:e.clientY, t:e.timeStamp, dx:0, moved:false};
  el.classList.remove('moving');
});
deck.addEventListener('pointermove', e => {
  if(e.pointerId !== drag?.id) return;
  drag.dx = e.clientX - drag.x;
  if(!drag.moved && Math.abs(drag.dx) < 8) return;
  if(!drag.moved){ drag.moved = true; top().setPointerCapture(e.pointerId); }
  move(drag.dx);
});
deck.addEventListener('pointerup', e => {
  if(e.pointerId !== drag?.id) return;
  const {dx, t, moved} = drag;
  drag = null;
  if(!moved) return nextPhoto(e);
  const flick = Math.abs(dx) > 30 && Math.abs(dx) / (e.timeStamp - t) > FLICK;
  if(Math.abs(dx) > SWIPE || flick) answer(dx > 0);
  else settle();
});
deck.addEventListener('pointercancel', () => { if(drag){ drag = null; settle(); } });

function nextPhoto(e){  // tap the right or left half of the photo
  const box = e.target.closest('.photo');
  const refs = state.deck[0]?.photo_refs || [];
  if(!box || refs.length < 2) return;
  const {left, width} = box.getBoundingClientRect();
  const step = e.clientX > left + width / 2 ? 1 : -1;
  const at = Math.min(refs.length - 1, Math.max(0, Number(box.dataset.at) + step));
  box.dataset.at = at;
  box.querySelector('img').src = photoUrl(refs[at]);
  box.querySelectorAll('.bars i').forEach((bar, i) => bar.classList.toggle('on', i === at));
}

deck.addEventListener('click', e => {
  const b = e.target.closest('button');
  if(!b) return;
  if(b.dataset.answer === 'not-food') notFood();
  else if(b.dataset.answer) answer(b.dataset.answer === 'yes');
  else if(b.dataset.choice) choose(b.dataset.choice);
  else if(b.dataset.try){
    const it = state.other.wantToTry[b.dataset.try];
    const place = it.place_id ? it : it.candidates[0];
    const body = {place_id:place.place_id, name:place.name, bucket:'want_to_try'};
    act('/api/added', body, {text:`${place.name} checked off.`, undo:{path:'/api/undo', body}});
  }
});
deck.addEventListener('error', e => { if(e.target.matches('img')) e.target.style.visibility = 'hidden'; }, true);
