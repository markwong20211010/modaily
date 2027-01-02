/* 澳門日報 · 即時新聞 PWA Service Worker
   - 跨域請求（讀取器、新聞圖片）一律不攔截
   - 程式碼／頁面（導航、app.js、sw 相關）用 network-first + cache:reload，確保部署後立刻拿到新版，
     不會出現「改了 app.js 卻一直跑舊版」；只有在離線時才退回快取
   - 其他同源資源（圖示、快照）用 stale-while-revalidate，先快後新
   - auth.json 永遠走網絡（改密碼後不能命中舊雜湊）
*/
const VERSION = 'modaily-v8';
const CACHE = VERSION;
const ASSETS = [
  './',
  './index.html',
  './app.js?v=20270102c',
  './manifest.json',
  './snapshot.json',
  './icon-192.png',
  './icon-512.png'
];

/* 需要「一定要新」的路徑 */
function isFreshPath(path) {
  return /(\/|^)(app\.js|sw\.js)$/.test(path) || path.endsWith('.html') || path.endsWith('/');
}

function networkFresh(request) {
  // cache: 'reload' 連 HTTP 快取都繞過，避免 CDN/瀏覽器快取回舊檔
  let req = request;
  try { req = new Request(request, { cache: 'reload' }); } catch (e) {}
  return fetch(req);
}

self.addEventListener('install', function (e) {
  e.waitUntil(
    caches.open(CACHE).then(function (c) {
      return Promise.all(ASSETS.map(function (u) {
        return c.add(new Request(u, { cache: 'reload' })).catch(function () {});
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
  if (url.origin !== self.location.origin) return;          // 跨域交給網絡
  if (url.pathname.endsWith('/auth.json')) return;          // 驗證配置永遠取新檔

  const fresh = isFreshPath(url.pathname) || req.mode === 'navigate';

  if (fresh) {
    e.respondWith(
      networkFresh(req).then(function (r) {
        if (r && r.status === 200) {
          const clone = r.clone();
          caches.open(CACHE).then(function (c) { c.put(req, clone).catch(function () {}); });
        }
        return r;
      }).catch(function () {
        return caches.match(req).then(function (hit) {
          return hit || (req.mode === 'navigate' ? caches.match('./index.html') : undefined);
        });
      })
    );
    return;
  }

  e.respondWith(
    caches.match(req).then(function (hit) {
      const refresh = networkFresh(req).then(function (r) {
        if (r && r.status === 200) {
          const clone = r.clone();
          caches.open(CACHE).then(function (c) { c.put(req, clone).catch(function () {}); });
        }
        return r;
      }).catch(function () { return hit; });
      return hit || refresh;
    })
  );
});
