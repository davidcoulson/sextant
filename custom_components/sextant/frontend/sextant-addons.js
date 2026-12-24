// Pure: no Lit, so it loads in node tests.
// The browser half of the core's add-on interface. An add-on registers without importing this:
//   const { pictures } = (globalThis.sextantAddons ||= { interface: 1, pictures: [] });
//   const mine = { id: "sextant_my_add_on", entities, picture }, at = pictures.findIndex((r) => r?.id === mine.id);
//   at < 0 ? pictures.push(mine) : (pictures[at] = mine);
//   window.dispatchEvent(new Event("sextant-addons"));
// Register under your own id, and replace an earlier resolver with the same id as above: a page can load two
// versions of your module, and the card takes the first answer.
//   entities(entry), optional: the ids of the extra entities picture reads for this where-card entry.
//   picture(entry, { states, st, away, spot }): the picture's URL, or nothing to leave it to the card. It answers at
//     once: a promise counts as nothing. It is asked for every row at every render, so be quick, and change neither argument.
//       states  Home Assistant's states, by entity id
//       st      the state object of the entry's location sensor; undefined when there is none
//       away    true only while that sensor places it away; false while it is unknown, unavailable or missing
//       spot    the spot it is heard in at home, or null

export function addons() {
  return (globalThis.sextantAddons ||= { interface: 1, pictures: [] });
}

// Anyone can write the global, and a resolver is someone else's code: nothing here may throw into the card's render.
// A copy, so a resolver that registers another while it is asked does not make the walk longer.
const list = () => {
  try { const p = addons().pictures; return Array.isArray(p) ? [...p] : []; } catch { return []; }
};

const warned = new WeakSet();
/** Report a resolver's first failure only: a card asks it for every row, at every render. */
function warnOnce(r, what, err) {
  if (warned.has(r)) return;
  warned.add(r);
  let id = "with an unreadable id";
  try { id = String(r.id); } catch { /* its id is a getter that throws */ }
  try { console.warn(`sextant add-on ${id}: ${what}`, err); } catch { /* an error that cannot be printed */ }
}

/** The first resolver's picture for a where-card entry, or null. A broken add-on is skipped, never the row. */
export function pictureFrom(entry, ctx) {
  for (const r of list()) {
    try {
      const url = r?.picture?.(entry, ctx);
      if (url && typeof url === "string") return url;
    } catch (err) { warnOnce(r, "picture", err); }
  }
  return null;
}

/** The entities the resolvers read for an entry, which a dashboard does not name. */
export function pictureEntities(entry) {
  return list().flatMap((r) => {
    try {
      const ids = r?.entities?.(entry);
      return Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : [];
    } catch (err) { warnOnce(r, "entities", err); return []; }
  });
}
