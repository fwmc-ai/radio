// FWMC-AI Radio moved (Mu's move plan, 12/21). This file replaces the old radio's worker at the old address, and its
// whole job is to step aside: take over at once, remove the old radio's saved copy of itself, and unregister, so the
// old address is just a page again. It answers no request, so nothing is ever served from a cache here again.
// Only the old radio's own caches go ("fwmc-ai-radio-cache-…"): other things share this site's storage.
self.addEventListener("install", () => self.skipWaiting());
self.addEventListener("activate", (event) => event.waitUntil((async () => {
  for (const name of await caches.keys()) if (name.startsWith("fwmc-ai-radio-cache-")) await caches.delete(name);
  await self.registration.unregister();
})()));
