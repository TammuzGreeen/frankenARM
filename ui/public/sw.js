// App-shell cache for the UARM v0.4 UI. Scope: /ui/.
// Caches only the shell (HTML, hashed assets, manifest, icons). Everything else,
// including every /api/* request (hardware and job state), goes straight to the
// network and is never stored, so a cached drive or job state can't be shown as current.

const CACHE = 'uarm-shell-v1';
const SHELL = [
  '/ui/',
  '/ui/index.html',
  '/ui/manifest.webmanifest',
  '/ui/icon.svg',
  '/ui/icon-192.png',
  '/ui/icon-512.png',
  '/ui/icon-maskable-512.png',
];

self.addEventListener('install', (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => cache.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener('activate', (event) => {
  event.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((key) => key !== CACHE).map((key) => caches.delete(key))))
      .then(() => self.clients.claim()),
  );
});

function isShell(url) {
  return SHELL.includes(url.pathname) || url.pathname.startsWith('/ui/assets/');
}

self.addEventListener('fetch', (event) => {
  const request = event.request;
  if (request.method !== 'GET') return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith('/api/')) return;
  const navigation = request.mode === 'navigate' && url.pathname.startsWith('/ui');
  if (!navigation && !isShell(url)) return;

  event.respondWith((async () => {
    const cache = await caches.open(CACHE);
    try {
      const response = await fetch(request);
      if (response.ok && response.type === 'basic') {
        cache.put(navigation ? '/ui/index.html' : request, response.clone());
      }
      return response;
    } catch (error) {
      const cached = await cache.match(navigation ? '/ui/index.html' : request);
      if (cached) return cached;
      throw error;
    }
  })());
});
