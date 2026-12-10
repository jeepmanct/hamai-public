// Offline support: network first, falling back to the last copy this device saw. Same file for the owner site and share links;
// the scope is wherever it is registered from, so a share link only ever caches its own pages and data.
const V = 'hub-v2';
const scope = self.registration.scope;
const NEVER = /\/api\/(share|admin|export|feedinfo|searches|discover|email_story|add_url|untrack|reader|note|widget|signal|learning)/;   // private or write endpoints: never stored

self.addEventListener('install', e => { e.waitUntil((async () => {   // keep a designed offline page; a missing file must never fail the install
  try { const r = await fetch(scope + 'offline.html'); if (r.ok) await (await caches.open(V)).put(scope + 'offline.html', r); } catch (err) {}
  self.skipWaiting();
})()); });
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k !== V).map(k => caches.delete(k)))).then(() => self.clients.claim())));

self.addEventListener('fetch', e => {
  const r = e.request;
  if (r.method !== 'GET' || !r.url.startsWith(scope) || NEVER.test(r.url)) return;
  e.respondWith((async () => {
    try {
      const res = await fetch(r);
      if (res.ok && res.type === 'basic') {
        const c = await caches.open(V);
        await c.put(r, res.clone());
        const keys = await c.keys();
        if (keys.length > 160) await c.delete(keys[0]);   // keep the cache small
      }
      return res;
    } catch (err) {
      const hit = (await caches.match(r)) || (r.mode === 'navigate' ? (await caches.match(scope)) || (await caches.match(scope + 'offline.html')) : null);
      if (hit) return hit;
      throw err;
    }
  })());
});
