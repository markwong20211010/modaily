/* 澳門日報 · 即時新聞 PWA Service Worker
   - 只托管同源外殼（index.html / app.js / 圖示），跨域請求（讀取器、新聞圖片）一律不攔截
   - 同源資源用 stale-while-revalidate：先給快取，同時背景更新，避免改了 app.js 卻一直拿到舊版
   - 導航請求 network-first，失敗才回快取（離線仍可打開）
*/
const VERSION = 'modaily-v4';
const CACHE = VERSION;
const ASSETS = [
  './',
  './index.html',
  './app.js',
  './manifest.json',
  './snapshot.json',
  './icon-192.png',
  './icon-512.png'
];

self.addEventListener('install', function (e) {
  e.waitUntil(
    caches.open(CACHE).then(function (c) {
      return Promise.all(ASSETS.map(function (u) {
        return c.add(u).catch(function () {});
      }));
    }).then(function () { return self.skipWaiting(); })
  );
});

self.addEventListener('activate', function (e) {
  e.waitUntil(
    caches.keys().then(function (keys) {
      return Promise.all(keys.filter(function (k) { return k !== CACHE; })
        .map(function (k) { return caches.delete(k); }));
    }).then(function () { return self.clients.claim(); })
  );
});

self.addEventListener('fetch', function (e) {
  const req = e.request;
  if (req.method !== 'GET') return;

  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;   // 跨域交給網絡，不插手
  // 驗證配置必須每次取新檔，否則改密碼後舊雜湊還會留在快取裡
  if (url.pathname.endsWith('/auth.json')) return;

  if (req.mode === 'navigate') {
    e.respondWith(
      fetch(req).then(function (r) {
        const clone = r.clone();
        caches.open(CACHE).then(function (c) { c.put(req, clone).catch(function () {}); });
        return r;
      }).catch(function () {
        return caches.match(req).then(function (r) { return r || caches.match('./index.html'); });
      })
    );
    return;
  }

  e.respondWith(
    caches.match(req).then(function (hit) {
      const network = fetch(req).then(function (r) {
        if (r && r.status === 200) {
          const clone = r.clone();
          caches.open(CACHE).then(function (c) { c.put(req, clone).catch(function () {}); });
        }
        return r;
      }).catch(function () { return hit; });
      return hit || network;
    })
  );
});
