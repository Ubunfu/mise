// Offline: show the app shell and the last pantry list read-only. Changes need the server.
const CACHE = "mise-v22";
const SHELL = ["/", "/static/app.js", "/static/styles.css", "/static/icon.svg", "/manifest.webmanifest"];

self.addEventListener("install", (e) => {
  // "reload" skips the browser's own cache, which may still hold the last version.
  const fresh = SHELL.map((u) => new Request(u, { cache: "reload" }));
  e.waitUntil(caches.open(CACHE).then((c) => c.addAll(fresh)).then(() => self.skipWaiting()));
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
  const page = e.request.mode === "navigate";
  if (SHELL.includes(url.pathname) || url.pathname === "/api/pantry" || page) {
    // The page asks for its files as app.js?v=…; keep one copy of each, whatever the version.
    const key = page ? "/" : url.pathname.startsWith("/static/") ? url.pathname : e.request;
    e.respondWith(
      fetch(e.request)
        .then((res) => {
          if (res.ok) {
            const copy = res.clone();
            caches.open(CACHE).then((c) => c.put(key, copy));
          }
          return res;
        })
        .catch(() => caches.match(key)),
    );
  }
});
