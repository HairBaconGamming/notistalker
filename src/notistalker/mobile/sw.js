const CACHE_NAME = "notistalker-mobile-v12";
const SCOPE = self.registration.scope;
const SHELL = ["", "index.html", "app.js", "styles.css", "manifest.webmanifest", "icon.svg", "icon-192.png", "icon-512.png"];
const NETWORK_FIRST = new Set([new URL("app.js", SCOPE).pathname, new URL("styles.css", SCOPE).pathname]);
const INDEX_URL = new URL("index.html", SCOPE);

async function networkFirst(request, fallback = null) {
  let response;
  try {
    response = await fetch(request);
  } catch {
    const cached = await caches.match(request);
    if (cached) return cached;
    if (fallback) {
      const fallbackResponse = await caches.match(fallback);
      if (fallbackResponse) return fallbackResponse;
    }
    return Response.error();
  }
  if (response.ok) {
    try {
      const cache = await caches.open(CACHE_NAME);
      await cache.put(request, response.clone());
    } catch { /* Cache quota failures must not hide a fresh network response. */ }
  }
  return response;
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL.map((path) => new URL(path, SCOPE)))));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))),
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin || !url.pathname.startsWith(SCOPE)) return;
  const apiPath = new URL("api/", SCOPE).pathname;
  if (url.pathname.startsWith(apiPath) || url.pathname === apiPath.slice(0, -1)) return;
  if (request.mode === "navigate") {
    event.respondWith(networkFirst(request, INDEX_URL));
    return;
  }
  if (NETWORK_FIRST.has(url.pathname)) {
    event.respondWith(networkFirst(request, new URL(url.pathname.slice(SCOPE.length), SCOPE)));
    return;
  }
  event.respondWith(
    caches.match(request).then((cached) => cached || fetch(request).then((response) => {
      if (response.ok) {
        const copy = response.clone();
        event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.put(request, copy)));
      }
      return response;
    })),
  );
});
