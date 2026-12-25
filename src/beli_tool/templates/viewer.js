/* A photo, whole and uncropped, over the page. Arrow keys, the side buttons or a
   swipe go through the rest; a click, a tap or Esc closes it. */
import {photoUrl} from './util.js';

const box = document.createElement('dialog');
box.className = 'viewer';
box.tabIndex = -1;
box.innerHTML = `<img alt="" draggable="false"><p></p>
  <button data-go="-1" aria-label="Previous photo">←</button><button data-go="1" aria-label="Next photo">→</button>`;
document.body.append(box);
const img = box.querySelector('img');
let refs = [], at = 0, moved = () => {}, start = null, swiped = false;

export const viewing = () => box.open;

export function view(photos, first, onMove = () => {}){
  [refs, at, moved] = [photos, first, onMove];
  draw();
  box.showModal();
  box.focus();  // rather than an arrow, which would look picked
}
function draw(){
  const ref = refs[at];
  img.src = photoUrl(ref, 'medium');  // at once, while the full one loads
  const full = new Image();
  full.onload = () => { if(refs[at] === ref) img.src = full.src; };
  full.src = photoUrl(ref, 'full');
  box.querySelector('p').textContent = refs.length > 1 ? `${at + 1} of ${refs.length}` : '';
  box.querySelector('[data-go="-1"]').hidden = at === 0;
  box.querySelector('[data-go="1"]').hidden = at === refs.length - 1;
}
function go(step){
  const to = at + step;
  if(to < 0 || to >= refs.length) return;
  at = to;
  draw();
  moved(at);
}
box.addEventListener('keydown', e => {
  if(e.key === 'ArrowLeft') go(-1);
  else if(e.key === 'ArrowRight') go(1);
});
const zoomed = () => (visualViewport?.scale || 1) > 1.01;  // pinched in: let it pan
box.addEventListener('pointerdown', e => { start = e.isPrimary && !zoomed() ? e.clientX : null; swiped = false; });
box.addEventListener('pointerup', e => {
  if(start === null || !e.isPrimary || zoomed()) return;
  const dx = e.clientX - start;
  if(Math.abs(dx) > 50){ swiped = true; go(dx < 0 ? 1 : -1); }
});
box.addEventListener('click', e => {
  const step = e.target.dataset.go;
  if(step) return go(Number(step));
  if(!swiped && !zoomed()) box.close();
});
