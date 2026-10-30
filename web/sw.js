// AgroPilot: сервис-воркер. Оболочка интерфейса и шрифты — из кэша (мгновенный запуск),
// данные теплицы (/api/…) — всегда только из сети: устаревшие показания хуже, чем никаких.
const CACHE = "agropilot-v1";
const SHELL = ["/", "/manifest.webmanifest", "/fonts/Nunito.ttf", "/fonts/PlayfairDisplay.ttf",
               "/icons/icon-192.png", "/icons/icon-512.png", "/icons/favicon-32.png"];

self.addEventListener("install", e => {
  e.waitUntil(caches.open(CACHE).then(c => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", e => {
  e.waitUntil(caches.keys().then(keys => Promise.all(keys.filter(k => k !== CACHE).map(k => caches.delete(k))))
    .then(() => self.clients.claim()));
});

self.addEventListener("fetch", e => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin || url.pathname.startsWith("/api/")) return;
  if (url.pathname.startsWith("/fonts/") || url.pathname.startsWith("/icons/")) {
    e.respondWith(caches.match(e.request).then(r => r || fetch(e.request)));       // не меняются
    return;
  }
  // страница: сначала сеть (свежая версия интерфейса), без сети — сохранённая копия
  e.respondWith(fetch(e.request).then(r => {
    const copy = r.clone();
    caches.open(CACHE).then(c => c.put(url.pathname === "/index.html" ? "/" : e.request, copy));
    return r;
  }).catch(() => caches.match(url.pathname === "/" || url.pathname === "/index.html" ? "/" : e.request)));
});
