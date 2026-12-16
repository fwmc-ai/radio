const CACHE_NAME = 'fwmc-ai-radio-cache-v1.4.16';
const urlsToCache = [
  './',
  './index.html',
  './manifest.json',
  './stream-recovery.js',
  './icon-192x192.png',
  './icon-512x512.png',
  // Add other essential assets (CSS, JS files, etc.)
];

self.addEventListener('install', (event) => {
  // CacheStorage must not pick up an older HTML response from the HTTP cache.
  // addAll replaces this set as one batch; a failed fetch leaves the old shell.
  const requests = urlsToCache.map(path =>
    new Request(new URL(path, self.registration.scope), {cache: 'reload'})
  );
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then(cache => cache.addAll(requests))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', (event) => {
  event.waitUntil(self.clients.claim());
});

self.addEventListener('fetch', (event) => {
  const url = new URL(event.request.url);
  const scope = new URL(self.registration.scope);
  const audioDir = new URL('./audio/', scope);
  if (event.request.method === 'GET' && url.origin === audioDir.origin &&
      url.pathname.startsWith(audioDir.pathname) &&
      url.searchParams.has('__fwmc_retry')) {
    // Media requests can be no-cors. Reapplying their headers in same-origin
    // mode preserves Range when overriding the HTTP cache policy.
    event.respondWith(fetch(event.request, {
      mode: 'same-origin',
      headers: new Headers(event.request.headers),
      cache: 'no-store',
    }));
    return;
  }

  // Serve the refreshed app shell for just the two player navigation paths.
  // Don't redirect: the document still owns its share or version query.
  const index = new URL('./index.html', scope);
  if (event.request.method === 'GET' && event.request.mode === 'navigate' &&
      url.origin === scope.origin &&
      (url.pathname === scope.pathname || url.pathname === index.pathname)) {
    event.respondWith(
      caches.match(index.href, {cacheName: CACHE_NAME})
        .then(response => response || fetch(index.href, {cache: 'reload'}))
    );
    return;
  }

  // Exclude DeviceID requests from caching
  if (event.request.url.includes('deviceId')) {
    return fetch(event.request);
  }

  event.respondWith(
    caches.match(event.request, {cacheName: CACHE_NAME})
      .then((response) => {
        if (response) {
          return response; // Cache hit - return from cache
        }
        // Cache miss - fetch from network
        return fetch(event.request).then(fetchResponse => {
          // Check if we received a valid response
          if (!fetchResponse || fetchResponse.status !== 200 || fetchResponse.type !== 'basic') {
            return fetchResponse;
          }

          // Clone the response as it can only be consumed once
          const responseToCache = fetchResponse.clone();

          caches.open(CACHE_NAME)
            .then(cache => {
              cache.put(event.request, responseToCache);
            });

          return fetchResponse;
        });
      })
  );
});
