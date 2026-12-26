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
//
// The other things Sextant's pages draw are lists too: layers, tools, thingsSections, thingOptions, roomOptions,
// liveBadges, liveDetails and cardBadges. Push into one as into tabs, making it first:
//   ((globalThis.sextantAddons ||= { interface: 1, pictures: [] }).layers ||= []).push(mine);
// A registration is an object (a plain one or a class instance) with
//   id       a non-empty string; of two with one id the later wins, in the earlier one's place, also over a built-in
//   order    optional number; when absent the replaced one's, else 100. Equal ones stay in registration order
//   admin    optional true or false (false when absent): for administrators only
// and these, which must be functions: layers draw; tools and thingsSections create; thingOptions render, read and
// write; roomOptions, liveBadges and cardBadges render; liveDetails rows. A registration without them, or with a wrong
// field, is skipped with a warning. Every field is read once, into a frozen copy: register a new object to change one.
//
// What a function throws, or a promise it answers that rejects, is warned about once for the registration and the
// function; the page and the other registrations carry on. Lit draws a template after the function that made it has
// returned, so each template (or other object) an add-on hands a page is drawn in an element of its own
// (sextant-addon-box.js): one that throws then leaves that place empty until a later answer draws. The element and the
// one inside it are display: contents and have no shadow root, so layout and the page's styles are as without them,
// except that child, sibling and :nth selectors see the two elements.
//
// The objects a page hands a function (m and its items, a tool's item and floor, a room option's room) are read-only:
// change the draft only through edit() or change().
//
// thingsSections, thingOptions and roomOptions (sextant-settings.js calls them; lit and ui are the panel's own). All of
// them are drawn, in order: sections after the Things page's own, option rows in a thing's dialog, room rows under the
// room's. render is asked at every render; read when the dialog opens, write at Save (of two that write one key, the
// later wins).
//   thingsSections  create({ lit, ui, host }) answers { load(), render(), stop() }, a section of the Things page. host
//             has hass, data, callWS(message), refresh() (draw again), busy(value) (holds the page's other buttons),
//             layoutChanged(), and renderRoot for ui.toast(host, ...). load() may be async, and is called when the page
//             loads. stop() ends timers and listeners: it is called when the page goes, after which load() may be
//             called again on the same section, and when another registration takes the id. A section stopped or
//             dropped while busy no longer holds the page; a stopped one's last busy() counts again at its load(),
//             a dropped one's later calls do nothing.
//   thingOptions    a row under More options in a thing's settings. read(settings) gives the dialog's value, from
//             the thing's stored settings by the names Save sends (frozen; a replaced option reads them
//             afresh); render({ lit, ui, value, set, thing, hass, data })
//             draws it; write(value) gives the settings Save adds: only those sextant/thing/tune takes of one thing
//             (no class_*), others are dropped with a warning. The core's keys win. applies(thing), optional.
//   roomOptions     rows under a room's More options: render({ lit, ui, room, edit, data, hass }), edit(field, value)
//             being one undo step; it writes only while the room it was drawn for is selected. applies(room), optional.
//
// A layer draws on the map at every redraw: { id, order, place, modes, draw(ctx, m) }. All are drawn, in order.
//   place   "plan" (the default): after the notes; "live": after every plan layer. Both under the advice scrim,
//           the things and the labels. Built-in orders: mmWave 10, access points 20, mmWave targets 30 to 32.
//   modes   ["live", "edit"]; both when absent
//   draw    is inside a save/restore pair. ctx is in floor pixels; divide screen sizes by m.k. Change nothing in m.
//   m       k (zoom), mode, floor, scale (floor pixels per metre), dark, options (the map's), thingRadius,
//           data (the host's last map.setLayerData(id, value)), items (a copy of floor[list], or []), selected(i),
//           hovered(i),
//           label(text, x, y, { px, alpha, prio }) (placed with the map's own; prio "focus", "thing", "place" or
//           "proxy"), css(name, fallback). glyph is a Path2D and px a finite number, else the label is left out.
// For points on the floor that can be pointed at, dragged and carried with a room, also:
//   list    the floor's key for them, each with cords {x, y}
//   kind    the name of a selected one; not thing, receiver, pin, remark, zone or subzone, nor another layer's
//   radius(item)  how close a pointer counts, in screen pixels
//   itemId(item)  its id
//   hit     "before": found before the notes, as access points are; else after them, as mmWave sensors are
// toggle: { option, label, tip, icon } gives it a switch in Live; there it is drawn and found only while on.
// A registered layer is not drawn in the 2.5D view.
//
// A tool is one of the editor's toolbar buttons: { id, order, admin, label, icon, tip, kind, noun, basic,
// create({ lit, ui, editor }) }. kind is a layer's, not one the map handles itself (as above; such a tool is left
// out): selecting one of its items shows this tool's card. noun names one
// in "Delete ...?". basic keeps the button in the toolbar; others are under More. The editor's own ids are refused.
// Built-in orders: 10 to 80, mmWave 85, Wi-Fi 90, Note 95.
// create is asked once per editor and registration, and answers an object; every method is optional:
//   start()              the editor's map was (re)built: load what the map shows
//   place(point)         a click on the plan while the tool is chosen (not one on an item of its kind)
//   renderPicker()       the strip over the map while the tool is chosen
//   renderSelection(item, floor)  the side card; without it, a name and Delete
//   placing()            true while something is in hand that a reload would lose
//   name(item)           its name in "Delete ...?"; nothing means delete without asking
//   renamedRoom(from, to, floor)  a room got a new name, within the same undo step
//   left()               another tool was chosen
//   stop(next)           the selection changed (next is the new one), or the tool or the editor goes: end polls
// editor: data, hass, floor(), floors(), selection(), edit(key, value), change(fn) (one undo step), select(kind, index),
// remove() (delete the selection), useSelect(), awaitTap(fn or null) (the next tap on the plan), message(text, ms),
// refresh() (render again), map.setLayerData(layerId, value). edit() and remove() act only while the selection is of
// the tool's kind. change(fn) that throws is undone and leaves no undo step; fn does its work at once, not in a promise. awaitTap is one tap (ask again for more),
// and is dropped when a tool other than the asking one is chosen. Once the registration is replaced or removed, or the
// editor is off the page, everything but the reading functions does nothing.
//
// liveBadges, liveDetails and cardBadges draw on a thing. They answer at once (a promise counts as nothing), are asked
// at every render, and are handed a frozen copy of the row. All of a slot's registrations are drawn, in order.
//   liveBadges   { render({ lit, ui, thing, hass, data }) }: drawn on the thing's picture in Live's list, after the
//                status badge; place it yourself.
//   liveDetails  { applies(thing), rows({ lit, ui, thing, hass, data }) -> [{ label, value }] }: rows of the selected
//                thing's details. applies is optional: without it, every thing.
//   cardBadges   { entities(entry) -> [ids], render({ lit, row, hass }) }: drawn over the lower left corner of each
//                picture on the where card. entities is optional and works as a picture resolver's.

export function addons() {
  return (globalThis.sextantAddons ||= { interface: 1, pictures: [], tabs: [] });
}

// Anyone can write the global, and a resolver is someone else's code: nothing here may throw into the card's render.
// A copy, so a resolver that registers another while it is asked does not make the walk longer.
const list = (kind) => {
  try { const p = addons()[kind]; return Array.isArray(p) ? [...p] : []; } catch { return []; }
};

const warned = new WeakMap();
/** Report a registration's first failure only, or its first under each `once`: a card asks for every row, at every
 * render. */
function warnOnce(r, what, err, once = "") {
  const seen = warned.get(r) ?? new Set();
  if (seen.has(once)) return;
  warned.set(r, seen.add(once));
  let id = "with an unreadable id";
  try { id = String(r.id); } catch { /* its id is a getter that throws */ }
  try { console.warn(`sextant add-on ${id}: ${what}`, err); } catch { /* an error that cannot be printed */ }
}

/** The first resolver's picture for a where-card entry, or null. A broken add-on is skipped, never the row. */
export function pictureFrom(entry, ctx) {
  for (const r of list("pictures")) {
    try {
      const url = r?.picture?.(entry, ctx);
      url?.then?.(null, (err) => warnOnce(r, "picture", err));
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
      ids?.then?.(null, (err) => warnOnce(r, "entities", err));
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

const REQUIRED = {
  layers: ["draw"],
  tools: ["create"],
  thingsSections: ["create"],
  thingOptions: ["render", "read", "write"],
  roomOptions: ["render"],
  liveBadges: ["render"],
  liveDetails: ["rows"],
  cardBadges: ["render"],
};
export const SLOTS = Object.keys(REQUIRED);

const builtins = Object.fromEntries(SLOTS.map((kind) => [kind, []]));
// One cache per kind: one object may be in two lists, which require different things of it.
const copies = Object.fromEntries(SLOTS.map((kind) => [kind, new WeakMap()]));

function known(kind) {
  if (!SLOTS.includes(kind)) throw new Error(`sextant has no list of add-on ${String(kind)}`);
  return kind;
}

// The kinds of thing the map handles itself.
const MAP_KINDS = ["thing", "receiver", "pin", "remark", "zone", "subzone"];

/** A layer's optional fields, each absent or of its type; toggle is read once, into its own frozen copy. */
function checkLayer(d) {
  const ok = (v, is) => v == null || is(v);
  if (!(ok(d.modes, Array.isArray) && ok(d.list, text) && ok(d.kind, text) && ok(d.radius, (v) => typeof v === "function")
    && ok(d.itemId, (v) => typeof v === "function") && ok(d.place, (v) => v === "plan" || v === "live") && ok(d.hit, (v) => v === "before"))) {
    throw new Error("a field is wrong");
  }
  if (d.toggle == null) return;
  const { option, label, tip, icon } = d.toggle;
  if (!(text(option) && text(label))) throw new Error("toggle needs an option and a label");
  d.toggle = Object.freeze({ option, label, tip, icon });
}

/** A checked, frozen copy of every field of one registration, or null. Methods stay bound to the object itself. */
function copy(kind, r) {
  if (!r || typeof r !== "object") return null;
  if (copies[kind].has(r)) return copies[kind].get(r);
  const must = ["id", "order", "admin", ...REQUIRED[kind]];
  try {
    const keys = new Set(must);
    for (let o = r; o && o !== Object.prototype; o = Object.getPrototypeOf(o)) Object.getOwnPropertyNames(o).forEach((k) => keys.add(k));
    keys.delete("constructor");
    const fields = [];
    for (const key of keys) {
      try {
        const v = r[key];
        fields.push([key, typeof v === "function" ? v.bind(r) : v]);
      } catch (err) {
        if (must.includes(key)) throw err;
        warnOnce(r, key, err);
      }
    }
    const d = Object.fromEntries(fields);
    d.order ??= undefined;   // slot() gives it one: that of the registration it replaces, or 100
    d.admin ??= false;
    if (!(text(d.id) && (d.order === undefined || (typeof d.order === "number" && !Number.isNaN(d.order))) && typeof d.admin === "boolean"
      && REQUIRED[kind].every((f) => typeof d[f] === "function"))) throw new Error("a field is missing or wrong");
    if (kind === "layers") checkLayer(d);
    copies[kind].set(r, Object.freeze(d));
    return d;
  } catch (err) {
    warnOnce(r, `left out of ${kind}`, err, "left out");
    return null;
  }
}

const core = new WeakSet();   // the built-ins' copies
let box = null;               // set by sextant-addon-box.js, which needs Lit: this file loads without it
export const boxWith = (fn) => { box = fn; };

/** What an add-on made for a page, ready to put in the page's template. An object (a template, a directive's result,
 * a node) is drawn in an element of its own; text and what a built-in made go in as they are. */
export const drawn = (registration, what, value) => (box && Object(value) === value && !core.has(registration) ? box({ registration, what, value }) : value);

/** A core file's own registration, ahead of the add-ons', so an add-on with its id replaces it. */
export function builtin(kind, registration) {
  builtins[known(kind)].push(registration);
}

const placed = new WeakMap();
/** A registration with its order; the same object for as long as the order stays the same. */
function at(r, order = 100) {
  if (r.order !== undefined) return r;
  let p = placed.get(r);
  if (p?.order !== order) {
    p = Object.freeze({ ...r, order });
    if (core.has(r)) core.add(p);
    placed.set(r, p);
  }
  return p;
}

/** What is registered of one kind, checked, in the order to use it. Admin-only ones too: the page leaves them out. */
export function slot(kind) {
  const mine = builtins[known(kind)].map((r) => copy(kind, r)).filter(Boolean);
  mine.forEach((r) => core.add(r));
  const all = [...mine, ...list(kind).map((r) => copy(kind, r)).filter(Boolean)];
  const byId = new Map();
  for (const r of all) byId.set(r.id, at(r, byId.get(r.id)?.order));
  const out = [...byId.values()].sort((a, b) => a.order - b.order);
  return kind === "layers" ? ownKinds(out) : kind === "tools" ? out.filter(toolKind) : out;
}

/** A tool may not take a kind the map handles itself: selecting a room would show its card, and Delete ask its way. */
function toolKind(t) {
  if (!MAP_KINDS.includes(t.kind)) return true;
  warnOnce(t, "left out of tools", new Error(`the kind ${t.kind} is taken`), "left out");
  return false;
}

/** Without the layers whose kind is the map's or another layer's: an item found by its kind must lead to one list.
 * A built-in's id has the first claim, then the order of the slot. */
function ownKinds(layers) {
  const core = new Set(builtins.layers.map((r) => r.id)), taken = new Set(MAP_KINDS), left = new Set();
  for (const l of [...layers.filter((l) => core.has(l.id)), ...layers.filter((l) => !core.has(l.id))]) {
    if (!l.kind) continue;
    if (!taken.has(l.kind)) { taken.add(l.kind); continue; }
    left.add(l);
    warnOnce(l, "left out of layers", new Error(`the kind ${l.kind} is taken`), "left out");
  }
  return layers.filter((l) => !left.has(l));
}

/** fn's answer, or fallback when it throws, which is reported once. */
export function guarded(registration, what, fn, fallback) {
  try { return fn(); } catch (err) {
    warnOnce(registration, what, err, what);
    return fallback;
  }
}

/** As guarded, for what must be answered at once: a promise counts as fallback, and its rejection is reported. */
export function answered(registration, what, fn, fallback) {
  return guarded(registration, what, () => {
    const got = fn();
    if (typeof got?.then !== "function") return got;
    got.then(null, (err) => guarded(registration, what, () => { throw err; }));
    return fallback;
  }, fallback);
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

// Tools that put no corners on the map: the map stays on "select" for every one but these.
const DRAWING = ["zone", "subzone", "circle", "nogo"];
export const mapTool = (tool) => (DRAWING.includes(tool) ? tool : "select");

/** The editor's toolbar: its own tools and the registered ones, in order. basic are those always shown. */
export function toolRows(builtIn, registered, { admin, basic }) {
  const own = new Set(builtIn.map((t) => t.id));
  const added = registered.filter((t) => !own.has(t.id) && (admin || !t.admin)).map((t) => {
    const label = text(t.label) ? t.label : t.id;
    return { id: t.id, order: t.order, label, icon: text(t.icon) ? t.icon : "mdi:puzzle", tip: text(t.tip) ? t.tip : label, basic: t.basic === true };
  });
  return [...builtIn.map((t) => ({ ...t, basic: basic.includes(t.id) })), ...added].sort((a, b) => a.order - b.order);
}
