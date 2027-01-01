const CACHE_NAME = "radar-conciertos-v6";
const SHELL_ASSETS = ["./", "./index.html", "./styles.css", "./app.js", "./manifest.webmanifest", "./icon.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_ASSETS)));
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(caches.keys().then((keys) => Promise.all(keys.filter((key) => key.startsWith("radar-conciertos-") && key !== CACHE_NAME).map((key) => caches.delete(key)))));
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  if (event.request.method !== "GET" || new URL(event.request.url).origin !== self.location.origin) return;
  const request = event.request;
  const url = new URL(request.url);
  const isData = url.pathname.includes("/data/");
  event.respondWith((async () => {
    if (isData) {
      try {
        const response = await fetch(request, { cache: "no-store" });
        if (response.ok) await (await caches.open(CACHE_NAME)).put(request, response.clone());
        return response;
      } catch (_) { return (await caches.match(request)) || Response.error(); }
    }
    try {
      const response = await fetch(request, { cache: "no-cache" });
      if (response.ok) await (await caches.open(CACHE_NAME)).put(request, response.clone());
      return response;
    } catch (_) { return (await caches.match(request)) || Response.error(); }
  })());
});
