// Open Up · offline service worker
// Bump VERSION when you ship a new build so old caches are dropped.
const VERSION = 'openup-v40';

const CORE = [
  './',
  './index.html',
  './manifest.json',
  './css/app.css',
  './js/confetti.browser.min.js',
  './fonts/lora-var.woff2',
  './fonts/lora-italic-var.woff2',
  './fonts/playfair-var.woff2',
  './fonts/blackletter.woff2',
  './icons/icon-192.png',
  './icons/icon-512.png',
  './icons/apple-touch-icon.png',
  './data/business.json',
  './data/dialogues.json',
  './data/editorial.json',
  './data/daily.json',
  './data/ielts.json',
  './data/trade.json',
  './data/global-office.json',
  './data/scmp.json',
  './data/paragraphs.json',
  './data/quotes.json',
  './data/dict.json',
  './data/phrases.json',
  './data/keywords.json',
  './data/sentences.json',
  './audio/index.json',
  './daily-news.json',
  './stickers/day1_puppy.png',
  './stickers/day3_coffee.png',
  './stickers/day7_cocktail.png',
  './stickers/day14_cat.png',
  './stickers/day21_chocolate.png',
  './stickers/day30_bunny.png',
  './stickers/icon_camera.png'
];

self.addEventListener('install', event => {
  event.waitUntil(
    caches.open(VERSION)
      .then(cache => Promise.all(CORE.map(url => cache.add(url).catch(() => null))))
      .then(() => self.skipWaiting())
  );
});

self.addEventListener('activate', event => {
  event.waitUntil(
    caches.keys()
      .then(keys => Promise.all(keys.filter(k => k !== VERSION).map(k => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

function putInCache(req, res) {
  if (!res || res.status !== 200) return;
  const copy = res.clone();
  caches.open(VERSION).then(cache => cache.put(req, copy));
}

self.addEventListener('fetch', event => {
  const req = event.request;
  if (req.method !== 'GET') return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;

  // Files that change when we deploy: always try the network first, fall back
  // to the cache only when offline. (Serving these from cache first is what
  // made new audio and new styles invisible after an update.)
  const volatile = url.pathname.endsWith('/daily-news.json')
    || url.pathname.endsWith('/audio/index.json')
    || url.pathname.endsWith('/css/app.css')
    || /\/data\/[^/]+\.json$/.test(url.pathname);
  if (volatile) {
    event.respondWith(
      fetch(req)
        .then(res => { putInCache(req, res); return res; })
        .catch(() => caches.match(req, { ignoreSearch: true }))
    );
    return;
  }

  // The app shell: network first so a deploy is picked up immediately.
  if (req.mode === 'navigate' || url.pathname.endsWith('/index.html') || url.pathname.endsWith('/')) {
    event.respondWith(
      fetch(req)
        .then(res => { putInCache(req, res); return res; })
        .catch(() => caches.match('./index.html'))
    );
    return;
  }

  // Media never changes once generated: cache first.
  if (/\/(audio|fonts|icons|img|stickers)\//.test(url.pathname)) {
    event.respondWith(
      caches.match(req).then(hit => hit || fetch(req).then(res => { putInCache(req, res); return res; }))
    );
    return;
  }

  // Everything else: serve fast, refresh in the background.
  event.respondWith(
    caches.match(req).then(hit => {
      const net = fetch(req)
        .then(res => { putInCache(req, res); return res; })
        .catch(() => hit);
      return hit || net;
    })
  );
});
