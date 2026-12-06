const PREFIX = "stocklab-static-";
const CACHE = `${PREFIX}v1`;
const PRECACHE = ["/manifest.json", "/icons/icon-192.png", "/icons/icon-512.png", "/icons/apple-touch-icon.png"];

function canStore(response) {
  return response.ok && response.type === "basic" && !response.redirected &&
    !/\b(no-store|private)\b/i.test(response.headers.get("Cache-Control") ?? "");
}

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE).then((cache) => Promise.all(PRECACHE.map(async (path) => {
    const request = new Request(new URL(path, self.location.origin), { credentials: "omit", redirect: "error" });
    const response = await fetch(request);
    if (canStore(response)) await cache.put(request, response);
  }))));
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((names) => Promise.all(names
    .filter((name) => name.startsWith(PREFIX) && name !== CACHE)
    .map((name) => caches.delete(name)))));
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  const url = new URL(request.url);
  if (request.method !== "GET" || url.origin !== self.location.origin || request.mode === "navigate" ||
      request.headers.has("authorization") || url.pathname.startsWith("/api/") ||
      url.pathname === "/login" || url.pathname.startsWith("/login/")) return;
  if (url.search || !(url.pathname === "/manifest.json" || /^\/(_next\/static|icons|market-board\/stocks)\//.test(url.pathname))) return;

  event.respondWith((async () => {
    const publicRequest = new Request(url, { credentials: "omit", redirect: "error" });
    const cache = await caches.open(CACHE).catch(() => null);
    const hit = await cache?.match(publicRequest);
    if (hit) return hit;
    const response = await fetch(publicRequest);
    if (cache && canStore(response)) await cache.put(publicRequest, response.clone()).catch(() => undefined);
    return response;
  })());
});
