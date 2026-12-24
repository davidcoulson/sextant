// Pure: no Lit, so it loads in node tests.
// The browser half of the core's add-on interface. An add-on registers without importing this:
//   (globalThis.sextantAddons ||= { interface: 1, pictures: [] }).pictures.push({ id, entities?, picture? });
//   window.dispatchEvent(new Event("sextant-addons"));
// entities(entry) names the extra entities picture reads; picture(entry, { states, st, away, spot }) answers a URL or null.

export function addons() {
  return (globalThis.sextantAddons ||= { interface: 1, pictures: [] });
}

// Anyone can write the global: a malformed one must not throw into the card's render.
const list = () => { const p = addons().pictures; return Array.isArray(p) ? p : []; };

/** The first resolver's picture for a where-card entry, or null. A broken add-on is skipped, never the row. */
export function pictureFrom(entry, ctx) {
  for (const r of list()) {
    try {
      const url = r.picture?.(entry, ctx);
      if (url && typeof url === "string") return url;
    } catch (err) { console.warn(`sextant add-on ${r?.id}: picture`, err); }
  }
  return null;
}

/** The entities the resolvers read for an entry, which a dashboard does not name. */
export function pictureEntities(entry) {
  return list().flatMap((r) => {
    try {
      const ids = r.entities?.(entry);
      return Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : [];
    } catch (err) { console.warn(`sextant add-on ${r?.id}: entities`, err); return []; }
  });
}
