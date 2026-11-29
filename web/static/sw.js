"use strict";
// Pi Monitor service worker. Served at /sw.js (scope "/") by web.py, which fills in VERSION.
// Only registered over HTTPS (the public address); over plain http on the home network it isn't used.
//
// What it does:
//  - keeps a copy of the app shell (page, CSS, JS, Chart.js, icons, manifest) so the page can
//    still open, and say "Pi unreachable", when the Pi can't be reached;
//  - always tries the network first, so what's shown online is exactly what the Pi serves;
//  - never touches readings (/api/...) or anything that isn't a plain GET: those always go
//    straight to the network, so old numbers are never shown as current.
//
// Sections: 1 settings, 2 install/activate, 3 fetch (app shell), 4 push (not used yet).

// ===== 1. Settings =====
// VERSION is a fingerprint of the shell files, made by web.py; a new one means a new cache.
const VERSION = "__SHELL_VERSION__";
const CACHE_PREFIX = "pi-monitor-shell-";
const CACHE = CACHE_PREFIX + VERSION;
const SHELL = [
  "/",
  "/static/style.css",
  "/static/app.js",
  "/static/theme.js",
  "/static/world-110m.json",
  "/vendor/chart.js",
  "/manifest.webmanifest",
  "/favicon.ico?v=2",
  "/favicon.svg?v=2",
  "/apple-touch-icon.png?v=2",
  "/icon-192.png",
  "/icon-512.png",
  "/icon-maskable-512.png",
];
// The tab addresses all get the same page as "/".
const PAGES = new Set(["/", "/overview", "/system", "/network", "/events"]);

// ===== 2. Install / activate =====
self.addEventListener("install", (event) => {
  event.waitUntil((async () => {
    const cache = await caches.open(CACHE);
    await cache.addAll(SHELL.map((u) => new Request(u, { cache: "reload" })));
    await self.skipWaiting(); // a new version takes over straight away, from the next page load
  })());
});

self.addEventListener("activate", (event) => {
  event.waitUntil((async () => {
    for (const key of await caches.keys()) {
      if (key.startsWith(CACHE_PREFIX) && key !== CACHE) await caches.delete(key);
    }
    await self.clients.claim();
  })());
});

// ===== 3. Fetch: app shell only =====
function shellKey(url) {
  if (url.origin !== self.location.origin) return null;
  if (PAGES.has(url.pathname)) return "/";
  const key = url.pathname + url.search;
  return SHELL.includes(key) ? key : (SHELL.includes(url.pathname) ? url.pathname : null);
}

// Shown only if the Pi can't be reached and no copy of the page was saved yet.
const OFFLINE_HTML = `<!doctype html><html lang="en"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><meta name="robots" content="noindex, nofollow">
<title>Pi unreachable</title><style>body{margin:0;font-family:system-ui,sans-serif;background:#0f172a;color:#e6e9ef;
display:grid;place-items:center;min-height:100vh;text-align:center}p{color:#98a2b3}</style></head>
<body><div><h1>Pi unreachable</h1><p id="t"></p><p>This page will load again once the Pi is back.</p></div>
<script>try{const t=localStorage.getItem("pimon.lastOk");document.getElementById("t").textContent=t?
"Last successful update: "+new Date(+t).toLocaleString():"No successful update saved on this device yet."}catch(e){}
setTimeout(()=>location.reload(),30000)</script></body></html>`;

async function networkFirst(request, key) {
  const cache = await caches.open(CACHE);
  try {
    const resp = await fetch(request);
    if (resp.ok) await cache.put(key, resp.clone());
    // 502/503/504: Caddy is up but pi-monitor isn't answering. Treat it like no network.
    if (resp.status >= 502 && resp.status <= 504) throw new Error(`HTTP ${resp.status}`);
    return resp;
  } catch (err) {
    const copy = await cache.match(key);
    if (copy) return copy;
    if (request.mode === "navigate") {
      return new Response(OFFLINE_HTML, { status: 503, headers: { "Content-Type": "text/html; charset=utf-8" } });
    }
    throw err;
  }
}

self.addEventListener("fetch", (event) => {
  const request = event.request;
  if (request.method !== "GET") return; // controls and anything else that changes something: network only
  const url = new URL(request.url);
  if (url.pathname.startsWith("/api/")) return; // readings: network only, never cached
  const key = shellKey(url);
  if (!key) return; // not part of the shell: leave it to the browser
  event.respondWith(networkFirst(request, key));
});

// ===== 4. Push notifications (not used yet) =====
// Alerts (e.g. speed drops, Pi restarted) are planned for a later phase. They'd go here as
// "push" and "notificationclick" handlers, plus a subscribe step in app.js and a sender on the Pi.
// Nothing here asks for notification permission today.
