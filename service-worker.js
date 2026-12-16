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
  event.waitUntil(
    caches.open(CACHE_NAME)
      .then((cache) => {
        console.log('Opened cache');
        return cache.addAll(urlsToCache);
      })
  );
  self.skipWaiting();
});

self.addEventListener('activate', (event) => {
  console.log('Service Worker activated');

  event.waitUntil(
    caches.keys().then(cacheNames => {
      return Promise.all(
        cacheNames.map(cacheName => {
          if (cacheName !== CACHE_NAME) {
            console.log('Deleting outdated cache:', cacheName);
            return caches.delete(cacheName);
          }
        })
      );
    })
  );

  clients.claim();
});

self.addEventListener('fetch', (event) => {
  const retryURL = new URL(event.request.url);
  const audioDir = new URL('./audio/', self.registration.scope);
  if (event.request.method === 'GET' && retryURL.origin === audioDir.origin &&
      retryURL.pathname.startsWith(audioDir.pathname) &&
      retryURL.searchParams.has('__fwmc_retry')) {
    // Media requests can be no-cors. Reapplying their headers in same-origin
    // mode preserves Range when overriding the HTTP cache policy.
    event.respondWith(fetch(event.request, {
      mode: 'same-origin',
      headers: new Headers(event.request.headers),
      cache: 'no-store',
    }));
    return;
  }

  // Exclude DeviceID requests from caching
  if (event.request.url.includes('deviceId')) {
    return fetch(event.request);
  }

  // Handle shared song links
  if (event.request.url.includes('?song=')) {
    event.respondWith(
      caches.match('./index.html')
        .then((response) => {
          return response || fetch('./index.html');
        })
    );
    return;
  }

  event.respondWith(
    caches.match(event.request)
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
