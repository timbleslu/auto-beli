/* Check: one meal at a time. Right (or →) = yes, that's the place. Left (or ←)
   = no; if other places were nearby, it asks which one it was. */
import {act, draw, show, state, toast} from './app.js';
import {find, foundButtons, foundPlace} from './find.js';
import {dropFrom, splitOff} from './split.js';
import {$, esc, facts, mapUrl, photoUrl, countPhotos} from './util.js';
import {view, viewing} from './viewer.js';

const LEFT_OUT = {
  home: 'at a spot you photograph all the time',
  older: 'over the per-run limit',
  ranked: "at places you've already ranked",
  no_place: 'with nowhere to eat nearby',
};
const SWIPE = 90;     // px that count as an answer
const FLICK = 0.5;    // px per ms that do too
let drawn = '';      // what's shown when there are no cards
let drag = null;
let flying = false;
let sending = false;  // waiting for the Mac to say what comes next
const picked = new Set();  // the photos checked on the card
let dragged = 0;     // when the last drag ended, as its click still comes

const choosing = it => it.asking || it.status === 'ambiguous';
const mapKind = it => `${choosing(it)}${!it.photo_refs.length}`;
const heights = {};  // kind of card -> how tall its map is, for a width of 360
// `pins` is only there so that a new list of places gets a new map, not the browser's old one.
const pins = it => (choosing(it) ? it.candidates.map(c => c.place_id).join() : it.place_id).split('').reduce((n, c) => (n * 31 + c.charCodeAt(0)) >>> 0, 7);
const mapOf = it => mapUrl(it.map_ref ?? it.visit_refs[0], {...(choosing(it) && {choices:1}), height:heights[mapKind(it)], pins:pins(it)});
const top = () => document.querySelector('.card.live');

const typing = () => Boolean(document.querySelector('.stack .find')?.value);
export const deckBusy = () => Boolean(drag || flying || sending || picked.size || viewing() || typing());

/* A card that's still the same stays as it is, down to the photos that were loaded
   and how far they were scrolled. */
export function drawDeck(fresh){
  const [it, after] = state.deck;
  const check = $('check');
  state.keep = it?.photo_refs[0];
  for(const ref of picked) if(!it?.photo_refs.includes(ref)) picked.delete(ref);
  document.body.classList.toggle('all-checked', state.loaded && !it);
  if(!it){
    const empty = emptyDeck();
    if(empty !== drawn) check.innerHTML = empty;
    drawn = empty;
    return;
  }
  drawn = '';
  if(!check.querySelector('.stack')) check.innerHTML = '<div class="stack"></div><div class="answer"></div>';
  const stack = check.querySelector('.stack');
  const had = [...stack.children];
  const cards = (after ? [after, it] : [it]).map(card);
  const els = cards.map(html => had.find(el => el.html === html) ?? newCard(html));
  if(had.length && !had.includes(els.at(-1))) carryOver(had.at(-1), els.at(-1));
  had.filter(el => !els.includes(el)).forEach(el => el.remove());
  els.forEach((el, i) => { if(stack.children[i] !== el) stack.insertBefore(el, stack.children[i] ?? null); });
  els.at(-1).querySelector('.thumbs')?.scrollTo(els.at(-1).scrolled ?? {});
  delete els.at(-1).scrolled;
  markPicked(fresh);
  drawMaps(after ? [after, it] : [it]);
}
function newCard(html){
  const box = document.createElement('template');
  box.innerHTML = html;
  const el = box.content.firstElementChild;
  el.html = html;
  return el;
}
function carryOver(old, el){  // the same card with some photos gone, usually
  const loaded = new Map([...old.querySelectorAll('img[src^="/api/photo"]')].map(img => [img.getAttribute('src'), img]));
  let same = 0;
  el.querySelectorAll('.photo img').forEach(img => {
    const was = loaded.get(img.getAttribute('src'));
    if(!was) return;
    same++;
    was.className = img.className;
    if(img.dataset.photo) was.dataset.photo = img.dataset.photo;
    img.replaceWith(was);
  });
  const strip = old.querySelector('.thumbs');
  if(same && strip) el.scrolled = {top:strip.scrollTop, left:strip.scrollLeft};
  const [map, was] = [el, old].map(card => card.querySelector('.map'));
  if(same && map && map.dataset.pins === was?.dataset.pins) map.replaceWith(was);
}

// Drawn to fit the space the layout left for it, which depends on the screen.
function drawMaps(cards){
  document.querySelectorAll('.stack .map').forEach((box, i) => {
    const it = cards[i];
    heights[mapKind(it)] = Math.min(1000, Math.max(80, Math.round(36 * box.clientHeight / box.clientWidth) * 10));
    const img = box.querySelector('img');
    if(img.getAttribute('src') !== mapOf(it)) img.src = mapOf(it);
  });
  // One of a new area takes a few seconds, so ask for the next few early.
  // One at a time: a browser has few connections, and answers need one too.
  clearTimeout(waiting);
  waiting = setTimeout(fetchMaps, 300, state.deck.slice(2, 6).filter(it => heights[mapKind(it)]).map(mapOf));
}
let waiting = 0;
function fetchMaps([url, ...rest]){
  if(!url || fetched.has(url)) return url && fetchMaps(rest);
  fetched.add(url);
  const img = new Image();
  img.onload = img.onerror = () => fetchMaps(rest);
  img.src = url;
}
const fetched = new Set();

// Each button says what it leads to. Only "Not food" gives photos up.
function answers(it){
  const n = it.photo_refs.length;
  const button = (look, data, label, key, hint) =>
    `<button class="btn ${look}" ${data}>${label}${key ? ` <kbd>${key}</kbd>` : ''}<small>${hint}</small></button>`;
  const notFood = n ? button('', 'data-answer="not-food"', 'Not food', 'F', `Drop ${countPhotos(n)} for good`) : '';
  if(picked.size) return `<div class="answer">${button('', 'data-picked="clear"', 'Cancel', 'Esc', 'Uncheck all')
    + button('', 'data-answer="not-food"', 'Not food', 'F', `Drop ${countPhotos(picked.size)} for good`)
    + (picked.size === n ? button('', 'data-picked="split" disabled', 'Somewhere else', '', 'Leave one unchecked')
      : button('', 'data-picked="split"', 'Somewhere else', 'S', `Give ${countPhotos(picked.size)} ${picked.size > 1 ? 'their' : 'its'} own card`))}</div>`;
  const none = !n ? ['None of these', '0', "Don't ask again"]
    : it.last_search ? ['Still no', '0', 'Decide later'] : ['Look harder', '0', 'None of these'];
  return `<div class="answer">${choosing(it)
    ? notFood + button('', 'data-choice="none"', ...none)
    : button('', 'data-answer="no"', '← No', '', it.candidates.length ? 'See other places' : n ? 'Look harder' : "Don't ask again") + notFood
      + button('primary', 'data-answer="yes"', 'Yes →', '', 'Add to Rank')}</div>`;
}

function card(it){
  const refs = it.photo_refs;
  const map = `<figure class="map" data-pins="${pins(it)}"><img alt="Map of where this was" draggable="false"
    onerror="this.parentNode.remove()"><figcaption>© OpenStreetMap, Overture</figcaption></figure>`;
  const photo = `<div class="photo" data-at="0">
    ${refs.length ? `<img alt="Your photo" draggable="false" src="${photoUrl(refs[0], 'medium')}">` : map}
    ${refs.length > 1 ? strip(it) : ''}
    <span class="stamp yes">Yes</span><span class="stamp no">No</span></div>`;
  const day = `<p class="muted">${facts(it.visit_date)}</p>`;
  if(choosing(it)) return `<article class="card choosing">${photo}<div class="side">
    <div class="text"><h2>Which one was it?</h2>
      ${it.search ? `<p>Up to ${it.miles} miles away.</p>` : ''}${day}</div>${refs.length ? map : ''}
    <input class="find" type="search" placeholder="Not listed? Type its name" aria-label="Type the restaurant's name" autocomplete="off">
    <div class="choices">${it.candidates.map((c, i) =>
      `<div class="choice"><button class="btn" data-choice="${i}">${i + 1}. ${esc(c.name)}${c.why ? `<small>${esc(c.why)}</small>` : ''}</button>
        <a href="${esc(c.maps)}" target="_blank" rel="noreferrer">Photos</a></div>`).join('')}</div></div></article>`;
  return `<article class="card">${photo}<div class="side">
    <div class="text"><h2>${esc(it.name)}?</h2>${it.why ? `<p>${esc(it.why)}</p>` : ''}
    ${it.note ? `<p>${esc(it.note)}</p>` : ''}
    ${day}
    <a href="${esc(it.maps)}" target="_blank" rel="noreferrer" draggable="false">See photos of it on Google Maps</a></div>${refs.length ? map : ''}</div></article>`;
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
  if(it.photo_refs.length){ settle(); return none(it); }
  leave(-1, () => dismiss(it, `Not ${it.name}. Won't ask about that day again.`));
}
export function notFood(){  // the checked photos, or all of them
  const it = state.deck[0];
  if(!it || !it.photo_refs.length || drag || flying || sending || viewing()) return;
  const gone = picked.size ? [...picked] : it.photo_refs;
  picked.clear();
  const drop = () => dropFrom(it, gone);
  if(choosing(it) || gone.length < it.photo_refs.length) drop(); else leave(-1, drop);
}
function confirm(it, place, found = null){  // found: what the search by name said about it
  const {place_id, name, address, link, lat, lon} = place;
  const ids = {place_id, visit_refs:it.visit_refs};
  done(it);
  act('/api/confirm', {...ids, name, address:address || '', link, lat, lon,
    visit_date:it.visit_date, photo_refs:it.photo_refs, found},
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
/* Look harder: the first time, the card stays and shows the nearest places that
   weren't on it. After that it's set aside
   for a wider one once the other cards are done, and then it's up to the user. */
const next = (first, {search, miles}) =>
  !search ? "Moved to Couldn't place, under Rank."
  : !first ? `Set aside. It comes back last, looking up to ${miles} miles away.`
  : `Now looking up to ${miles} miles away.`;
async function none(it){
  if(sending) return;
  const {photo_refs, search} = it;
  const not_places = [it.place_id, ...it.candidates.map(c => c.place_id)].filter(Boolean);
  sending = true;
  const button = document.querySelector('.answer [data-choice=none], .answer [data-answer=no]');
  button.textContent = 'Looking…';  // a new area can take a few seconds
  await act('/api/none', {photo_refs, not_places, search}, found => {
    if(search || !found.search) state.keep = null;
    return {text:next(!search, found), undo:{path:'/api/unsplit', body:{photo_refs}}};
  });
  sending = false;
  if(button.isConnected) drawDeck(true);  // it didn't get through
}
export function pressNumber(n){  // the numbers on the list and the map; 0 is none of them
  const it = state.deck[0];
  if(it && !deckBusy() && choosing(it) && n <= it.candidates.length) choose(n ? n - 1 : 'none');
}
function choose(which){
  const it = state.deck[0];
  if(which === 'none') return it.photo_refs.length ? none(it) : dismiss(it, "Won't ask about that day again.");
  pick(it, it.candidates[which]);
}
function pick(it, place, found){
  if(place.ranked) return dismiss(it, `${place.name} is already ranked.`, place.name);
  confirm(it, place, found);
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
  if(!el || e.button || flying || e.target.closest('.thumbs')) return;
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
  if(!moved) return;
  dragged = e.timeStamp;
  const flick = Math.abs(dx) > 30 && Math.abs(dx) / (e.timeStamp - t) > FLICK;
  if(Math.abs(dx) > SWIPE || flick) answer(dx > 0);
  else settle();
});
deck.addEventListener('pointercancel', () => { if(drag){ drag = null; settle(); } });

function showPhoto(at){
  const box = document.querySelector('.stack .card:last-child .photo');
  box.dataset.at = at;
  box.querySelector('img').src = photoUrl(state.deck[0].photo_refs[at], 'medium');
  box.querySelectorAll('.thumbs img').forEach((img, i) => {
    img.classList.toggle('on', i === at);
    if(i === at) img.scrollIntoView({block:'nearest', inline:'nearest'});
  });
}

/* ---- checking photos, to take them off the card ---- */
function strip(it){
  return `<div class="thumbs">${it.photo_refs.map((ref, i) =>
    `<div class="thumb"><img alt="" draggable="false" loading="lazy" data-photo="${i}" class="${i ? '' : 'on'}" src="${photoUrl(ref)}">
      <label class="check"><input type="checkbox" data-pick="${esc(ref)}" aria-label="Select this photo"></label></div>`).join('')}</div>`;
}
function markPicked(fresh){
  const it = state.deck[0];
  const card = document.querySelector('.stack .card:last-child');
  card.querySelectorAll('[data-pick]').forEach(box => { box.checked = picked.has(box.dataset.pick); });
  // The question is now about these photos, so the rest of the card waits.
  document.querySelectorAll('.stack .card').forEach(el => el.classList.toggle('live', el === card && !choosing(it) && !picked.size));
  card.querySelector('.side').inert = picked.size > 0;
  const box = document.querySelector('#check > .answer');
  const buttons = answers(it);
  if(box.buttons === buttons && !fresh) return;  // redrawn mid-click, a button misses the click
  box.outerHTML = buttons;
  document.querySelector('#check > .answer').buttons = buttons;
}
export function uncheckAll(){
  if(!picked.size) return;
  picked.clear();
  markPicked();
}
export function somewhereElse(){
  const it = state.deck[0];
  if(!picked.size || picked.size === it.photo_refs.length || sending || viewing()) return;
  const gone = [...picked];
  picked.clear();
  splitOff(it, gone, choosing(it) ? null : it);
}
deck.addEventListener('change', e => {
  const ref = e.target.dataset.pick;
  if(!ref || !e.target.closest('.card:last-child')) return;
  if(e.target.checked) picked.add(ref); else picked.delete(ref);
  e.target.blur();  // so that the keyboard goes back to answering
  markPicked();
});

/* ---- the right place isn't on the list: type it ---- */
let waitToFind = 0;
deck.addEventListener('input', e => {
  if(!e.target.matches('.find')) return;
  clearTimeout(waitToFind);
  waitToFind = setTimeout(showFound, 200, e.target);
});
async function showFound(input){
  const text = input.value.trim();
  const list = input.nextElementSibling;
  list.listed ??= list.innerHTML;
  const found = text ? await find(text, state.deck[0].visit_refs[0]) : null;
  if(input.value.trim() !== text) return;  // more was typed meanwhile
  list.found = found;
  list.innerHTML = found ? foundButtons(found, text) : list.listed;
}
function pickFound(which){
  const input = document.querySelector('.stack .card:last-child').querySelector('.find');
  const {found} = input.nextElementSibling;
  if(!found) return;
  const it = state.deck[0];
  const place = foundPlace(which, found, input.value.trim(), it);
  input.value = '';
  pick(it, place, place.why || 'not on the map');
}
deck.addEventListener('keydown', e => {
  if(!e.target.matches('.find')) return;
  if(e.key === 'Escape'){ e.target.value = ''; showFound(e.target); e.target.blur(); }
  else if(e.key === 'Enter') pickFound(e.target.nextElementSibling.found?.length ? 0 : 'typed');
});
deck.addEventListener('pointerover', e => {  // pointing at a small photo is enough
  if(e.target.dataset.photo && !drag && e.target.closest('.card:last-child')) showPhoto(Number(e.target.dataset.photo));
});

deck.addEventListener('click', e => {
  const photo = e.target.closest('.card:last-child .photo');
  if(photo && e.target.matches('img') && !e.target.closest('.map')){  // the whole picture
    if(e.timeStamp - dragged > 100) view(state.deck[0].photo_refs, Number(e.target.dataset.photo ?? photo.dataset.at), showPhoto);
    return;
  }
  const b = e.target.closest('button');
  if(!b) return;
  if(b.dataset.picked === 'clear') uncheckAll();
  else if(b.dataset.picked === 'split') somewhereElse();
  else if(b.dataset.answer === 'not-food') notFood();
  else if(b.dataset.answer) answer(b.dataset.answer === 'yes');
  else if(b.dataset.pickFound) pickFound(b.dataset.pickFound);
  else if(b.dataset.choice) choose(b.dataset.choice);
  else if(b.dataset.try){
    const it = state.other.wantToTry[b.dataset.try];
    const place = it.place_id ? it : it.candidates[0];
    const body = {place_id:place.place_id, name:place.name, bucket:'want_to_try'};
    act('/api/added', body, {text:`${place.name} checked off.`, undo:{path:'/api/undo', body}});
  }
});
deck.addEventListener('error', e => { if(e.target.matches('img')) e.target.style.visibility = 'hidden'; }, true);
