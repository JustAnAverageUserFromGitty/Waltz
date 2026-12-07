// Lets Tunes open instantly (and with no internet): the app opens from the copy saved
// on the phone, and quietly fetches the newest version for next time.
const SHELL = 'tunes-shell-v3';
const FILES = ['/', '/manifest.json', '/icon.png'];
self.addEventListener('install', e => { e.waitUntil(caches.open(SHELL).then(c => c.addAll(FILES))); self.skipWaiting(); });
self.addEventListener('activate', e => e.waitUntil(
  caches.keys().then(ks => Promise.all(ks.filter(k => k !== SHELL).map(k => caches.delete(k)))).then(() => self.clients.claim())));
self.addEventListener('fetch', e => {
  const url = new URL(e.request.url);
  if (e.request.method !== 'GET' || url.origin !== location.origin || url.pathname.startsWith('/api/')) return;
  const key = e.request.mode === 'navigate' ? '/' : e.request;
  const fresh = fetch(e.request).then(r => {
    if (r.ok) { const c = r.clone(); caches.open(SHELL).then(s => s.put(key, c)); }
    return r;
  });
  e.respondWith(caches.match(key).then(hit => {
    if (hit) { e.waitUntil(fresh.catch(() => {})); return hit; }   // saved copy now, update in the background
    return fresh.catch(() => caches.match('/'));
  }));
});
