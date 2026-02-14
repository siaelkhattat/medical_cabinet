const CACHE_NAME = 'medical-cabinet-v1';
const ASSETS = [
    '/',
    '/patients/',
    'https://cdn.tailwindcss.com',
    'https://unpkg.com/htmx.org@1.9.10'
];

self.addEventListener('install', event => {
    event.waitUntil(
        caches.open(CACHE_NAME)
            .then(cache => cache.addAll(ASSETS))
    );
});

self.addEventListener('fetch', event => {
    event.respondWith(
        caches.match(event.request)
            .then(response => response || fetch(event.request))
    );
});
