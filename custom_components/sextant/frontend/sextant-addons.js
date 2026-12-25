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
//
// An add-on can also give Sextant's panel a tab, registered by id in the same way. An add-on from before tabs may
// have made the global without them, so:
//   const tabs = ((globalThis.sextantAddons ||= { interface: 1, pictures: [], tabs: [] }).tabs ||= []);
// A tab is { id, label, icon, admin, setup, floors, load }, every one of them required:
//   id      your own, or the id of one of the panel's tabs to take its place; "setup" is the Setup button's, and refused
//   label, icon  the tab's text, and its icon ("mdi:...")
//   admin, setup, floors  true or false: only administrators see it; it is behind Setup; it has the floor picker
//   load({ lit, ui })  define the tab's element and answer its tag name, or a promise of it. Asked once, when the tab
//     is first opened (again only after a failure). lit and ui are the panel's own lit.js and sextant-ui.js: use
//     them rather than import a second copy.
// The panel reads a tab's fields once: to change a tab, register a new object under its id.
// The panel sets hass, data (the answer of sextant/layout/get), floor, expert and narrow on the element, before it is
// shown and at every change. The element fires "layout-changed", bubbling and composed, after it changes the layout.

export function addons() {
  return (globalThis.sextantAddons ||= { interface: 1, pictures: [], tabs: [] });
}

// Anyone can write the global, and a resolver is someone else's code: nothing here may throw into the card's render.
// A copy, so a resolver that registers another while it is asked does not make the walk longer.
const list = (kind) => {
  try { const p = addons()[kind]; return Array.isArray(p) ? [...p] : []; } catch { return []; }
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
  for (const r of list("pictures")) {
    try {
      const url = r?.picture?.(entry, ctx);
      if (url && typeof url === "string") return url;
    } catch (err) { warnOnce(r, "picture", err); }
  }
  return null;
}

/** The entities the resolvers read for an entry, which a dashboard does not name. */
export function pictureEntities(entry) {
  return list("pictures").flatMap((r) => {
    try {
      const ids = r?.entities?.(entry);
      return Array.isArray(ids) ? ids.filter((id) => typeof id === "string") : [];
    } catch (err) { warnOnce(r, "entities", err); return []; }
  });
}

const text = (v) => typeof v === "string" && v !== "";
// A registered tab is someone else's object, and a field of it may be a getter: each is read once, here, into a plain
// frozen copy, which is all the panel uses. One copy per registered object, so the panel knows a tab it has opened.
const described = new WeakMap();
const describe = (t) => {
  try {
    if (described.has(t)) return described.get(t);
    const d = Object.freeze({ id: t.id, label: t.label, icon: t.icon, admin: t.admin, setup: t.setup, floors: t.floors, load: t.load });
    if (!(text(d.id) && d.id !== "setup" && text(d.label) && text(d.icon) && typeof d.load === "function"
      && [d.admin, d.setup, d.floors].every((v) => typeof v === "boolean"))) return null;
    described.set(t, d);
    return d;
  } catch { return null; }
};

/** The well-formed tabs as plain copies, the later of two with one id. */
export function tabs() {
  return [...new Map(list("tabs").map(describe).filter(Boolean).map((t) => [t.id, t])).values()];
}

/** The panel's tables of its tabs ({ modes, setup, floors, admin }) with the add-ons' tabs in them, and those by id. */
export function panelTabs(core, added = tabs()) {
  const modes = [...core.modes], addon = new Map(added.map((t) => [t.id, t]));
  for (const { id, label, icon } of added) {
    const at = modes.findIndex(([core]) => core === id);
    at < 0 ? modes.push([id, label, icon]) : (modes[at] = [id, label, icon]);
  }
  // An add-on's tab says for itself which of these it is in, also in the place of one of the core's.
  const which = (ids, key) => [...[...ids].filter((id) => !addon.has(id)), ...added.filter((t) => t[key]).map((t) => t.id)];
  return { modes, setup: which(core.setup, "setup"), floors: new Set(which(core.floors, "floors")), admin: new Set(which(core.admin, "admin")), addon };
}

/** The modes of panelTabs' tables that this user may open. */
export const allowed = ({ modes, admin }, isAdmin) => (isAdmin ? modes : modes.filter(([id]) => !admin.has(id)));

/** This mode when it is one of these, else the one to show in its place: Live, the first when Live is not one of
 * them (an add-on's tab for administrators took its place), or null when there is none. */
export const shown = (mode, modes) => [mode, "live", modes[0]?.[0]].find((want) => modes.some(([id]) => id === want)) ?? null;

/** An error as text for the page, whatever was thrown. */
export function said(err) {
  try { return String(err?.message || err); } catch { return "an error that cannot be shown"; }
}

// Each tab's tag name, as a promise: kept for the page, as an element is defined only once.
const tags = new WeakMap();

/** The tag name of a tab's element (tabs() gives the tab), loaded once for the page. A load that failed is forgotten,
 * so the next opening of the tab tries again. */
export function tabTag(tab, ctx, defined = (tag) => customElements.get(tag)) {
  if (!tags.has(tab)) {
    const asked = (async () => {
      const tag = await tab.load(ctx);
      if (!text(tag) || !defined(tag)) throw new Error(`no element is defined as ${said(tag)}`);
      return tag;
    })();
    tags.set(tab, asked);
    asked.catch(() => { if (tags.get(tab) === asked) tags.delete(tab); });
  }
  return tags.get(tab);
}
