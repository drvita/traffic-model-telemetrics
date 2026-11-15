const CACHE_NAME = "reccam-pwa-shell-v1";
const SHELL_URLS = ["/manifest.webmanifest", "/icon-192.svg", "/icon-512.svg"];

self.addEventListener("install", (event) => {
  event.waitUntil(
    caches.open(CACHE_NAME).then((cache) => cache.addAll(SHELL_URLS)).catch(() => undefined)
  );
  self.skipWaiting();
});

self.addEventListener("activate", (event) => {
  event.waitUntil(
    caches
      .keys()
      .then((keys) =>
        Promise.all(keys.filter((key) => key !== CACHE_NAME).map((key) => caches.delete(key)))
      )
  );
  self.clients.claim();
});

self.addEventListener("fetch", (event) => {
  const { request } = event;
  if (request.method !== "GET") return;
  const url = new URL(request.url);
  if (url.origin !== self.location.origin) return;
  if (
    url.pathname.startsWith("/api/") ||
    url.pathname.startsWith("/ws/") ||
    url.pathname === "/health"
  ) {
    return;
  }

  event.respondWith(
    fetch(request).catch(() => caches.match(request).then((cached) => cached || Response.error()))
  );
});

self.addEventListener("notificationclick", (event) => {
  event.notification.close();
  const rawEventId =
    event.notification && event.notification.data ? event.notification.data.eventId : null;
  const safeEventId =
    typeof rawEventId === "string" && /^[a-zA-Z0-9_-]+$/.test(rawEventId) ? rawEventId : null;
  const targetPath = safeEventId
    ? `/monitor?eventId=${encodeURIComponent(safeEventId)}`
    : "/monitor";

  event.waitUntil(
    self.clients
      .matchAll({ type: "window", includeUncontrolled: true })
      .then(async (windowClients) => {
        const sameOrigin = windowClients.filter((client) => {
          try {
            return new URL(client.url).origin === self.location.origin;
          } catch {
            return false;
          }
        });

        const monitorClient = sameOrigin.find((client) => {
          try {
            return new URL(client.url).pathname.startsWith("/monitor");
          } catch {
            return false;
          }
        });
        if (monitorClient) {
          if (safeEventId) {
            monitorClient.postMessage({ type: "RECCAM_OPEN_EVENT", eventId: safeEventId });
          }
          if ("focus" in monitorClient) {
            return monitorClient.focus();
          }
          return undefined;
        }

        const fallbackClient = sameOrigin[0];
        if (fallbackClient && "navigate" in fallbackClient) {
          const navigated = await fallbackClient.navigate(targetPath);
          if (navigated && "focus" in navigated) {
            return navigated.focus();
          }
        }

        if (self.clients.openWindow) {
          return self.clients.openWindow(targetPath);
        }
        return undefined;
      })
  );
});
