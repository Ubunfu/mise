// Offline: show the app shell and the last pantry list read-only. Changes need the server.
const CACHE = "mise-v10";
const SHELL = ["/", "/static/app.js", "/static/styles.css", "/static/icon.svg", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting()));
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys().then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim()),
  );
});

self.addEventListener("fetch", (e) => {
  const url = new URL(e.request.url);
  if (e.request.method !== "GET" || url.origin !== location.origin) return;
  // The API explorer (/api/docs) is its own page, not the app shell; don't cache it as "/".
  if (url.pathname === "/api" || (url.pathname.startsWith("/api/") && url.pathname !== "/api/pantry")) return;
  // Network first, falling back to the last copy, for both the shell and GET /api/pantry.
  if (SHELL.includes(url.pathname) || url.pathname === "/api/pantry" || e.request.mode === "navigate") {
    e.respondWith(
      fetch(e.request)
        .then((res) => {
          if (res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(e.request.mode === "navigate" ? "/" : e.request, copy));
          }
          return res;
        })
        .catch(() => caches.match(e.request.mode === "navigate" ? "/" : e.request)),
    );
  }
});
