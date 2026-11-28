/* Modo app: instala Alpez en el teléfono y arranca aunque no haya señal.
   Nunca cachea /api/*: un precio o un stock viejo en caja es peor que un error. */
const CACHE = "alpez-shell-v2";
const SHELL = ["/", "/tienda", "/manifest.json", "/manifest-tienda.json", "/icon-192.png", "/icon-512.png"];

self.addEventListener("install", (e) => {
  e.waitUntil(
    caches.open(CACHE).then((c) => c.addAll(SHELL)).then(() => self.skipWaiting())
  );
});

self.addEventListener("activate", (e) => {
  e.waitUntil(
    caches.keys()
      .then((keys) => Promise.all(keys.filter((k) => k !== CACHE).map((k) => caches.delete(k))))
      .then(() => self.clients.claim())
  );
});

self.addEventListener("fetch", (e) => {
  const req = e.request;
  if (req.method !== "GET") return;
  const url = new URL(req.url);
  if (url.origin !== self.location.origin) return;
  if (url.pathname.startsWith("/api/")) return;

  e.respondWith(
    fetch(req)
      .then((res) => {
        if (res.ok) {
          const copy = res.clone();
          caches.open(CACHE).then((c) => c.put(req, copy));
        }
        return res;
      })
      .catch(() => {
        // Sin señal, la tienda no debe abrir el panel del mayor ni al revés.
        const respaldo = url.pathname.startsWith("/tienda") ? "/tienda" : "/";
        return caches.match(req).then((hit) => hit || (req.mode === "navigate" ? caches.match(respaldo) : undefined));
      })
  );
});
