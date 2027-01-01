const CACHE_NAME = 'galaxyteam51-app-shell-v1';
const APP_ROOT_URL = new URL('./', self.location).href;
const CACHEABLE_PATHS = new Set([
  new URL('./manifest.json', self.location).pathname,
  new URL('./icon-192.png', self.location).pathname,
  new URL('./icon-512.png', self.location).pathname
]);

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll([
        APP_ROOT_URL,
        new URL('./manifest.json', self.location).href,
        new URL('./icon-192.png', self.location).href,
        new URL('./icon-512.png', self.location).href
      ]))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys
        .filter(key => key.startsWith('galaxyteam51-app-shell-') && key !== CACHE_NAME)
        .map(key => caches.delete(key))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener('fetch', event => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== 'GET' || url.origin !== self.location.origin) return;

  if (request.mode === 'navigate') {
    event.respondWith(
      fetch(request).then(response => {
        if (response.ok) {
          return caches.open(CACHE_NAME)
            .then(cache => cache.put(APP_ROOT_URL, response.clone()))
            .then(() => response);
        }
        return response;
      }).catch(() => caches.match(APP_ROOT_URL))
        .then(cached => cached || new Response(
          'Galaxy Team 51 Studio is unavailable offline.',
          { status: 503, headers: { 'Content-Type': 'text/plain; charset=utf-8' } }
        ))
    );
    return;
  }

  if (!CACHEABLE_PATHS.has(url.pathname)) return;
  event.respondWith(
    caches.match(request).then(cached => cached || fetch(request).then(response => {
      if (response.ok) {
        const clone = response.clone();
        return caches.open(CACHE_NAME)
          .then(cache => cache.put(request, clone))
          .then(() => response);
      }
      return response;
    }))
  );
});
