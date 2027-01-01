const CACHE_NAME = "radar-conciertos-v16";
const SHELL_ASSETS = ["./", "./index.html", "./styles.css", "./app.js", "./manifest.webmanifest", "./icon.svg", "./push-config.js"];

self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE_NAME);
    await cache.addAll(SHELL_ASSETS);
  })());
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    const keys = await caches.keys();
    await Promise.all(keys
      .filter((key) => key.startsWith("radar-conciertos-") && key !== CACHE_NAME)
      .map((key) => caches.delete(key)));
    await self.clients.claim();
  })());
});

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;

  const isData = url.pathname.includes("/data/");
  event.respondWith((async () => {
    try {
      // Network-first keeps the radar fresh; cache writes must never turn a
      // successful network response into an apparent fetch failure.
      const response = await fetch(request, { cache: isData ? "no-store" : "no-cache" });
      if (response.ok) {
        try {
          const cache = await caches.open(CACHE_NAME);
          await cache.put(request, response.clone());
        } catch (cacheError) {
          // Quota/private-mode failures affect offline persistence only.
          console.warn("Radar cache write failed:", cacheError);
        }
      }
      return response;
    } catch (networkError) {
      const cached = await caches.match(request);
      if (cached) return cached;
      // Navigation requests may differ by query string; serve the cached shell.
      if (request.mode === "navigate") {
        const shell = await caches.match("./index.html");
        if (shell) return shell;
      }
      return new Response("Sin conexión y sin copia local disponible.", {
        status: 503,
        statusText: "Offline",
        headers: { "Content-Type": "text/plain; charset=utf-8" }
      });
    }
  })());
});


self.addEventListener("push", (event) => {
  event.waitUntil((async () => {
    let payload = {};
    try { payload = event.data ? event.data.json() : {}; } catch (_) {
      payload = { body: event.data ? event.data.text() : "" };
    }
    const title = String(payload.title || "Radar de Conciertos").slice(0, 120);
    const options = {
      body: String(payload.body || "Hay novedades en tus artistas.").slice(0, 240),
      icon: "./icon.svg",
      badge: "./icon.svg",
      tag: String(payload.tag || "radar-update").slice(0, 80),
      renotify: false,
      data: { url: payload.url || "https://postalgd.github.io/ConcertRadar/" }
    };
    await self.registration.showNotification(title, options);
  })());
});
self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const target = new URL(event.notification.data?.url || "https://postalgd.github.io/ConcertRadar/");
  event.waitUntil((async () => {
    const clientsList = await self.clients.matchAll({ type: "window", includeUncontrolled: true });
    for (const client of clientsList) {
      if (new URL(client.url).origin === target.origin) {
        await client.navigate(target.href);
        return client.focus();
      }
    }
    return self.clients.openWindow(target.href);
  })());
});
