export const $ = id => document.getElementById(id);

// Names come from map data anyone can edit, so escape for attributes too.
export const esc = s => String(s ?? '').replace(/[&<>"']/g, c => `&#${c.charCodeAt(0)};`);

export const photoUrl = (ref, size = 'small') => `/api/photo/${encodeURIComponent(ref)}?size=${size}`;

export const mapUrl = (ref, options) => `/api/map?${new URLSearchParams({ref, ...options})}`;

export const countPhotos = n => `${n} photo${n === 1 ? '' : 's'}`;

export function facts(visitDate, address){
  const day = visitDate && new Date(visitDate + 'T12:00')
    .toLocaleDateString(undefined, {year:'numeric', month:'short', day:'numeric'});
  return esc([day, address].filter(Boolean).join(' · '));
}

export async function post(path, body = {}){
  // keepalive: "Rank in Beli" leaves the page while this is in flight.
  const r = await fetch(path, {method:'POST', keepalive:true,
    headers:{'Content-Type':'application/json'}, body:JSON.stringify(body)});
  const answer = await r.json().catch(() => ({}));
  if(!r.ok) throw new Error(answer.detail || `error ${r.status}`);
  return answer;
}

// The page is plain http on a phone, where navigator.clipboard doesn't exist.
export function copy(text){
  const el = document.createElement('textarea');
  el.value = text; el.readOnly = true;
  el.style.cssText = 'position:fixed;left:-9999px;font-size:16px';
  document.body.append(el);
  el.select(); el.setSelectionRange(0, text.length);
  document.execCommand('copy');
  el.remove();
}
