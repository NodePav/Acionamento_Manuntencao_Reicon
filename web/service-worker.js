const OFFLINE_CACHE = `reicon-indisponibilidade-v2:${self.registration.scope}`;
const OFFLINE_PAGE = new URL("offline.html", self.registration.scope).href;

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(OFFLINE_CACHE).then((cache) => cache.add(OFFLINE_PAGE)));
});

self.addEventListener("fetch", (event) => {
  if (event.request.mode !== "navigate") return;
  const url = new URL(event.request.url);
  const scope = new URL(self.registration.scope);
  if (url.origin !== scope.origin || ![scope.pathname, `${scope.pathname}index.html`].includes(url.pathname)) return;
  event.respondWith(
    fetch(event.request).catch(async () => {
      const page = await caches.match(OFFLINE_PAGE, { cacheName: OFFLINE_CACHE });
      return page || Response.error();
    })
  );
});
