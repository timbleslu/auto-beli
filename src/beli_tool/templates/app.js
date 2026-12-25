/* What's on screen, and keeping it in step with the Mac. The deck and the rank
   list each draw themselves; every change goes through act(). */
import {$, copy, post} from './util.js';
import {answer, deckBusy, drawDeck, notFood, pressNumber, somewhereElse, uncheckAll} from './deck.js';
import {viewing} from './viewer.js';
import {drawRank, rankBusy, withEdits} from './rank.js';

export const state = {deck:[], more:0, rank:[], unplaced:[], done:0, keep:null, other:{}, logRatings:false, loaded:false};
let changes = 0;    // bumped by every change, so a refresh from before it is ignored
let inFlight = 0;
export const changed = () => { changes++; };

export function draw(){
  $('n-check').textContent = state.deck.length + state.more || '';
  $('n-rank').textContent = state.rank.length || '';
  drawDeck(); drawRank();
}

export function show(view){
  document.body.dataset.view = view;
  document.querySelectorAll('[data-view-to]').forEach(b =>
    b.toggleAttribute('aria-current', b.dataset.viewTo === view));
}

function notice(text){ $('notice').textContent = text || ''; $('notice').hidden = !text; }

/* ---- the Mac is the source of truth; phone and laptop both poll it ---- */
export async function refresh(force = false){
  if(!force && (document.hidden || inFlight || deckBusy() || rankBusy())) return;
  const seen = changes;
  let q;
  try {
    const r = await fetch('/api/queue');
    if(!r.ok) throw new Error(r.status);
    q = await r.json();
  } catch {
    notice("Can't reach your Mac. Is beli-tool still running there, on the same Wi-Fi?");
    return;
  }
  if(seen !== changes || (!force && (deckBusy() || rankBusy()))) return;
  const asking = state.deck.find(it => it.asking);
  state.deck = q.been.map(it => {
    const key = it.visit_refs[0] || it.place_id;
    // Its first visit can change when photos are taken off, so go by a photo.
    return {...it, key, asking: Boolean(asking) &&
      (asking.photo_refs.length ? it.photo_refs.includes(asking.photo_refs[0]) : key === asking.key)};
  });
  // Whatever comes in, the card being looked at stays on top.
  const top = state.deck.findIndex(it => it.photo_refs.includes(state.keep));
  if(top > 0) state.deck.unshift(...state.deck.splice(top, 1));
  state.more = q.to_check - q.been.length;  // the Mac sends the next few at a time
  state.rank = withEdits(q.to_rank);
  state.done = q.done;
  state.unplaced = q.unplaced;
  state.other = {review:q.review, wantToTry:q.want_to_try, leftOut:q.left_out};
  state.logRatings = q.log_ratings;
  $('rescan').hidden = !q.can_rescan;
  notice(q.notice);
  draw();
  if(!state.loaded){
    state.loaded = true;
    show(!state.deck.length && state.rank.length ? 'rank' : 'check');
  }
}

/* Tell the Mac what the user decided. The screen has already moved on, so a
   failure puts back what the Mac still has. A receipt that depends on the
   Mac's answer is a function of it. */
export async function act(path, body, receipt){
  changes++; inFlight++;
  const later = typeof receipt === 'function';
  if(receipt && !later) toast(receipt);
  try {
    const answer = await post(path, body);
    if(later) toast(receipt(answer));
  }
  catch(e){ toast({text:`That didn't save: ${e.message}`}); }
  finally { changes++; inFlight--; }
  if(!inFlight) await refresh(true);  // else the last answer in line does it
}

/* ---- the last thing done, with a way back ---- */
let receipt = null;
export function toast(next){  // {text, undo:{path, body} | {ask:key}, copies:[[label, text]]}
  receipt = next;
  // Kept, because opening Beli can throw this page away.
  sessionStorage.setItem('receipt', JSON.stringify(next));
  const el = $('toast');
  el.hidden = !next;
  if(!next) return;
  const text = document.createElement('span');
  text.textContent = next.text;
  const button = (label, onclick) => Object.assign(document.createElement('button'), {textContent:label, onclick});
  el.replaceChildren(text,
    ...(next.copies || []).map(([label, value]) => button(label, e => { copy(value); e.target.textContent = 'Copied'; })),
    ...(next.undo ? [button('Undo', undo)] : []));
}
function undo(){
  const back = receipt?.undo;
  if(!back) return;
  toast(null);
  if(back.path){
    state.keep = back.body.visit_refs?.[0] || back.body.photo_refs?.[0] || state.keep;  // back on top
    return act(back.path, back.body);
  }
  state.deck.forEach(it => { if(it.key === back.ask) it.asking = false; });
  draw();
}

async function rescan(){
  const b = $('rescan');
  b.disabled = true; b.textContent = 'Rescanning…';
  try { await post('/api/rescan'); toast(null); await refresh(true); }
  catch(e){ toast({text:`Rescan failed: ${e.message}`}); }
  b.disabled = false; b.textContent = 'Rescan';
}

$('rescan').onclick = rescan;
document.querySelectorAll('[data-view-to]').forEach(b => b.onclick = () => show(b.dataset.viewTo));
document.addEventListener('keydown', e => {
  if(viewing() || e.target.matches('textarea') || e.metaKey || e.ctrlKey || e.altKey) return;
  if(e.key === 'ArrowRight') answer(true);
  else if(e.key === 'ArrowLeft') answer(false);
  else if(e.key === 'f') notFood();
  else if(e.key === 's') somewhereElse();
  else if(e.key === 'Escape') uncheckAll();
  else if(/^\d$/.test(e.key)) pressNumber(Number(e.key));
  else if(e.key === 'z') undo();
});
document.addEventListener('visibilitychange', () => refresh());
setInterval(refresh, 4000);
toast(JSON.parse(sessionStorage.getItem('receipt') || 'null'));
refresh(true);
