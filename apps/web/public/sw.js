// Shows a plain page when the phone has no connection. It stores that one page and its icon, and nothing about a business:
// orders, approvals and messages always come from the server, so an old one can never look current.
const CACHE = "gluons-offline-1";
const PAGE = "/offline.html";

self.addEventListener("install", event => {
  event.waitUntil(caches.open(CACHE).then(cache => cache.addAll([PAGE, "/icon-192.png"])).then(() => self.skipWaiting()));
});
self.addEventListener("activate", event => {
  event.waitUntil(caches.keys().then(names => Promise.all(names.filter(name => name !== CACHE).map(name => caches.delete(name)))).then(() => self.clients.claim()));
});
self.addEventListener("fetch", event => {
  if (event.request.mode === "navigate") event.respondWith(fetch(event.request).catch(() => caches.match(PAGE)));
  else if (new URL(event.request.url).pathname === "/icon-192.png") event.respondWith(fetch(event.request).catch(() => caches.match("/icon-192.png")));
});
