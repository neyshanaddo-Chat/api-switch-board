// Switch Board service worker (its own address, scope ./). Keeps a copy of the app for offline use and
// always prefers the newest version. Live data (api/...) is never cached.
const CACHE = 'switchboard-v7';
const FILES = ['./', 'index.html', 'app.js', 'theme.js', 'manifest.webmanifest',
  'icons/icon-192.png', 'icons/icon-512.png', 'icons/apple-touch-icon.png',
  'workflows/canvas.css', 'workflows/graph.js', 'workflows/canvas.js', 'workflows/inspector.js', 'workflows/editor.js', 'workflows/screen.js'];

self.addEventListener('install', (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(FILES)));
  self.skipWaiting();
});
self.addEventListener('activate', (e) => {
  // Only this app's old caches: the AI-TOS app on the same address keeps its own.
  e.waitUntil(caches.keys()
    .then((keys) => Promise.all(keys.filter((k) => k.startsWith('switchboard-') && k !== CACHE).map((k) => caches.delete(k))))
    .then(() => self.clients.claim()));
});
self.addEventListener('fetch', (e) => {
  const req = e.request;
  const url = new URL(req.url);
  if (req.method !== 'GET' || !req.url.startsWith(self.registration.scope)) return;
  if (url.pathname.includes('/api/') || url.pathname.endsWith('version.json')) return;
  e.respondWith(
    fetch(new Request(req.url, { cache: 'no-cache', credentials: 'same-origin' }))
      .then((res) => { const copy = res.clone(); caches.open(CACHE).then((c) => c.put(req, copy)); return res; })
      .catch(() => caches.match(req).then((r) => r || caches.match('index.html')))
  );
});
