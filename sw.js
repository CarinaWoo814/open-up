// Open Up · offline service worker
// Bump VERSION when you ship a new build so old caches are dropped.
const VERSION = 'openup-v1';

const CORE = [
  './',
  './index.html',
  './manifest.json',
  './css/app.css',
  './js/confetti.browser.min.js',
  './fonts/lora-var.woff2',
  './fonts/lora-italic-var.woff2',
  './fonts/playfair-var.woff2',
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
  './audio/index.json',
  './daily-news.json'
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

  // Daily news: always try the network first, fall back to the last copy.
  if (url.pathname.endsWith('/daily-news.json')) {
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

  // Audio, fonts and icons never change once generated: cache first.
  if (/\/(audio|fonts|icons)\//.test(url.pathname)) {
    event.respondWith(
      caches.match(req).then(hit => hit || fetch(req).then(res => { putInCache(req, res); return res; }))
    );
    return;
  }

  // Data files and everything else: serve fast, refresh in the background.
  event.respondWith(
    caches.match(req).then(hit => {
      const net = fetch(req)
        .then(res => { putInCache(req, res); return res; })
        .catch(() => hit);
      return hit || net;
    })
  );
});
