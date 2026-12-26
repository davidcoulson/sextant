// What add-ons put on Live and on the where card: badges on a thing's picture and rows in its details.
// The elements are built as they are and render() is read as text; nothing is committed to a DOM.
// Run: node --test tests/frontend/*.test.mjs
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";

const stub = new Proxy(function () {}, { get: (_, k) => (k === Symbol.toPrimitive ? () => "" : stub), apply: () => stub });
globalThis.HTMLElement = class {
  style = { getPropertyValue: () => "", setProperty() {}, removeProperty() {} };
  attachShadow() { return { appendChild() {} }; }
  dispatchEvent() {}
  setAttribute() {}
  getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 800 }; }
};
const elements = new Map();
globalThis.customElements = { get: (n) => elements.get(n), define: (n, c) => elements.set(n, c), whenDefined: () => new Promise(() => {}) };
const events = new EventTarget();
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
globalThis.window = Object.assign(globalThis.window ?? {}, {
  customCards: [],
  addEventListener: (...a) => events.addEventListener(...a), removeEventListener: (...a) => events.removeEventListener(...a),
});
globalThis.document = {
  createTreeWalker: () => ({}), createComment: () => ({}), createElement: () => stub,
  addEventListener() {}, removeEventListener() {}, head: stub, body: stub,
};
const FRONTEND = "../../custom_components/sextant/frontend/";
const { nothing } = await import(`${FRONTEND}lit.js`);
await import(`${FRONTEND}sextant-panel.js`);
await import(`${FRONTEND}sextant-where-card.js`);

const warnings = [];
console.warn = (...a) => warnings.push(a.join(" "));
afterEach(() => { delete globalThis.sextantAddons; warnings.length = 0; });
const register = (kind, ...r) => { (globalThis.sextantAddons ||= { interface: 1, pictures: [] })[kind] = r; };

/** A template as the text it would put on the page. */
function text(t) {
  if (t === nothing || t == null || typeof t === "function" || typeof t === "boolean") return "";
  if (Array.isArray(t)) return t.map(text).join("");
  if (t.strings?.[0].startsWith("<sextant-addon-box")) return text(t.values[0].value);   // an add-on's, in its box
  if (t.strings) return t.strings.reduce((out, s, i) => out + s + (i < t.values.length ? text(t.values[i]) : ""), "");
  return typeof t === "object" ? "" : String(t);
}
const flat = (t) => text(t).replace(/\s+/g, " ").replace(/> </g, "><");

const hass = (over = {}) => ({ states: {}, areas: {}, user: { is_admin: true }, config: { unit_system: { length: "m" } }, ...over });
function live({ row = {}, states = {}, layout = {}, selected = null, admin = true } = {}) {
  const el = new (elements.get("sextant-live"))();
  el.performUpdate = () => {};
  el.hass = hass({ states, user: { is_admin: admin } });
  el.data = { layout, floor: [] };
  el.floor = "Ground";
  el._selected = selected;
  el.positions = { positions: [{ ent: "phone", zone: "Office", floor: "Ground", updated: Date.now() / 1000, ...row }] };
  return el;
}
const rowOf = (el) => flat(el._renderRow(el.positions.positions[0]));
const battery = (v) => ({ "sensor.phone_sextant_battery": { state: String(v) } });

test("the battery badge comes out the same", () => {
  const low = rowOf(live({ states: battery(8) }));
  assert.match(low, /<span class="avslot" title=>.*<ha-icon class="batterybadge crit" icon=mdi:battery-alert-variant-outline title=Battery 8% - replace it soon; a dead tag reads exactly like one that has left><\/ha-icon><\/span><span class="name">/);
  assert.match(rowOf(live({ states: battery(19) })), /<ha-icon class="batterybadge " icon=mdi:battery-low title=Battery 19%><\/ha-icon><\/span>/);
  assert.doesNotMatch(rowOf(live({ states: battery(80) })), /avslot|batterybadge/);
  const pet = rowOf(live({ layout: { thing_classes: { phone: "cat" } } }));
  assert.match(pet, /<ha-icon class="batterybadge pet none" icon=\S+ title=No battery reading><\/ha-icon>/);
});

test("badges combine in order, after the state badge, and are handed a thing they cannot change", () => {
  const seen = [];
  register("liveBadges",
    { id: "b", order: 200, render: () => "[late]" },
    { id: "a", order: 1, render: ({ lit, ui, thing, hass, data }) => { seen.push({ lit, ui, thing, hass, data }); return lit.html`[early ${thing.ent}]`; } });
  const el = live({ states: battery(8), row: { away: true, floors: { Ground: 1 } } });
  assert.match(rowOf(el), /ghostbadge.*\[early phone\]<ha-icon class="batterybadge crit".*\[late\]<\/span>/);
  const [{ lit, ui, thing, data }] = seen;
  assert.equal(typeof lit.html, "function");
  assert.equal(typeof ui.fmtLen, "function");
  assert.equal(data, el.data);
  assert.notEqual(thing, el.positions.positions[0]);
  assert.ok(Object.isFrozen(thing));
  assert.notEqual(thing.floors, el.positions.positions[0].floors);
});

test("a badge that throws leaves the row and the other badges", async () => {
  register("liveBadges",
    { id: "bad", order: 1, render: () => { throw new Error("boom"); } },
    { id: "later", order: 2, render: async () => { throw new Error("later"); } },
    { id: "good", order: 3, render: () => "[good]" });
  const row = rowOf(live({ states: battery(8) }));
  assert.match(row, /\[good\]<ha-icon class="batterybadge crit".*<span class="name">/);
  assert.doesNotMatch(row, /object Promise/);
  await new Promise((r) => setTimeout(r));
  assert.equal(warnings.length, 2);
});

test("an admin-only badge or detail is not drawn for others", () => {
  register("liveBadges", { id: "x", admin: true, render: () => "[admin]" });
  register("liveDetails", { id: "y", admin: true, rows: () => [{ label: "Secret", value: 1 }] });
  assert.match(flat(live({ selected: "phone" }).render()), /\[admin\].*<dt>Secret<\/dt>/);
  assert.doesNotMatch(flat(live({ selected: "phone", admin: false }).render()), /\[admin\]|Secret/);
});

const PLACED = /<dt>Floor<\/dt><dd>Ground<\/dd><dt>Placed from<\/dt><dd>its own map <span class="muted small">\(docked; the map fits this floor to 0\.\d+ m\)<\/span><\/dd>/;

test("Placed from sits in the same place for a robot and is absent for others", () => {
  const robot = flat(live({ selected: "phone", row: { robot: "vacuum.r", rms_m: 0.2 }, states: { "vacuum.r": { state: "docked" } } }).render());
  assert.match(robot, PLACED);
  assert.doesNotMatch(robot, /<dt>Proxies<\/dt>/);
  const phone = flat(live({ selected: "phone" }).render());
  assert.match(phone, /<dt>Floor<\/dt><dd>Ground<\/dd><dt>Proxies<\/dt><dd>0 in the solve/);
  assert.doesNotMatch(phone, /Placed from/);
});

test("detail rows combine in order, and a broken registration is left out of them", async () => {
  register("liveDetails",
    { id: "two", order: 200, rows: () => [{ label: "Two", value: "2" }] },
    { id: "throws", order: 1, rows: () => { throw new Error("boom"); } },
    { id: "shape", order: 2, rows: () => [null, { get label() { throw new Error("x"); } }] },
    { id: "no", order: 3, applies: () => false, rows: () => [{ label: "No", value: "" }] },
    { id: "async", order: 5, rows: async () => { throw new Error("later"); } },
    { id: "one", order: 4, applies: (thing) => thing.ent === "phone", rows: () => [{ label: "One", value: "1" }] });
  const got = flat(live({ selected: "phone" }).render());
  assert.match(got, /<dd>Ground<\/dd><dt>One<\/dt><dd>1<\/dd><dt>Two<\/dt><dd>2<\/dd><dt>Proxies<\/dt>/);
  assert.doesNotMatch(got, /<dt>No<\/dt>/);
  await new Promise((r) => setTimeout(r));
  assert.ok(warnings.some((w) => w.includes("async: rows")));
});

test("Live redraws when an add-on arrives late, and stops listening when it goes", () => {
  const el = live();
  el._setup = () => {};
  let asked = 0;
  el.connectedCallback();
  el.requestUpdate = () => { asked++; };
  events.dispatchEvent(new Event("sextant-addons"));
  assert.equal(asked, 1);
  el.disconnectedCallback();
  events.dispatchEvent(new Event("sextant-addons"));
  assert.equal(asked, 1);
});

let asks = [];
function card(layout, { admin = true } = {}) {
  const el = new (elements.get("sextant-where-card"))();
  el.performUpdate = () => {};
  el.setConfig({ layout, entities: ["sensor.fry_sextant_pet_location"] });
  Object.defineProperty(el, "renderRoot", { value: { querySelectorAll: () => [], querySelector: () => null }, configurable: true });
  el.hass = hass({
    user: { is_admin: admin },
    states: { "sensor.fry_sextant_pet_location": { state: "Office", attributes: { room: "Office" }, last_changed: new Date().toISOString() } },
    connection: { sendMessagePromise: (m) => { asks.push(m); return Promise.resolve(); } },
  });
  el._fetchDays = () => {};
  return el;
}
const LAYOUTS = ["tiles", "rooms", "strip", "rings", "pets", "glance", "faces"];
const badge = { id: "c", entities: () => ["sensor.fry_extra", 5], render: ({ row }) => `[${row.name}]` };

test("a card badge is drawn over the picture in every layout, and the markup is unchanged with none", () => {
  for (const layout of LAYOUTS) {
    const bare = flat(card(layout).render());
    assert.doesNotMatch(bare, /class="cb"/, layout);
    register("cardBadges", { id: "quiet", render: () => nothing });
    assert.equal(flat(card(layout).render()), bare, layout);
    register("cardBadges", badge);
    assert.match(flat(card(layout).render()), /<span class="cb">\[Fry\]<\/span>/, layout);
    delete globalThis.sextantAddons;
  }
});

test("the card asks for a badge's entities", () => {
  asks = [];
  register("cardBadges", badge, { id: "bad", entities: () => { throw new Error("boom"); }, render: () => { throw new Error("boom"); } },
    { id: "admins", admin: true, entities: () => ["sensor.admins"], render: () => "[admins]" });
  const el = card("tiles", { admin: false });
  el.updated(new Map());
  assert.deepEqual(asks, [{ type: "strimmer/want", entity_ids: ["sensor.fry_extra"] }]);
  assert.match(flat(el.render()), /<span class="cb">\[Fry\]<\/span>/);
});

test("the card redraws when an add-on arrives late", () => {
  asks = [];
  const el = card("tiles");
  let asked = 0;
  el.connectedCallback();
  el.requestUpdate = () => { asked++; };
  el.updated(new Map());
  register("cardBadges", badge);
  events.dispatchEvent(new Event("sextant-addons"));
  assert.equal(asked, 1);
  el.updated(new Map());
  assert.match(flat(el.render()), /\[Fry\]/);
  assert.equal(asks.length, 1);
  el.disconnectedCallback();
});

test("the row is copied once, however many badges a thing or a card picture has", () => {
  const things = [], cards = [];
  const take = (to, key) => ({ render: (ctx) => (to.push(ctx[key]), "x") });
  register("liveBadges", { id: "a", ...take(things, "thing") }, { id: "b", ...take(things, "thing") });
  globalThis.sextantAddons.cardBadges = [{ id: "a", ...take(cards, "row") }, { id: "b", ...take(cards, "row") }];
  rowOf(live());
  new (elements.get("sextant-where-card"))()._badges({ id: "sensor.meg" });
  assert.equal(things[0], things[1]);
  assert.equal(cards[0], cards[1]);
});

test("Live's map follows a change of admin at once", () => {
  const el = live();
  let drawn = 0;
  el._map = { isAdmin: true, invalidate: () => drawn++, setAreas() {}, setWifiHeat() {} };
  const old = el.hass;
  el.hass = hass({ user: { is_admin: false }, areas: old.areas });
  el.updated(new Map([["hass", old]]));
  assert.deepEqual([el._map.isAdmin, drawn], [false, 1]);
  el.updated(new Map([["hass", old]]));
  assert.equal(drawn, 1);
});

await import(`${FRONTEND}sextant-map-card.js`);
function mapCard({ admin }) {
  const el = new (elements.get("sextant-map-card"))();
  el.performUpdate = () => {};
  el.hass = hass({ user: { is_admin: admin } });
  Object.assign(el, { _config: {}, _data: {}, _unsub: Promise.resolve(() => {}) });
  return el;
}

test("the map card's map follows a change of admin at once", () => {
  const el = mapCard({ admin: true });
  let drawn = 0;
  el._map = { isAdmin: true, invalidate: () => drawn++, setAreas() {} };
  const old = el.hass;
  el.hass = hass({ user: { is_admin: false }, areas: old.areas });
  el.updated(new Map([["hass", old]]));
  assert.deepEqual([el._map.isAdmin, drawn], [false, 1]);
});

test("an answer that comes after the map card was removed builds no map", () => {
  const el = mapCard({ admin: true });
  let asked = 0;
  Object.defineProperty(el, "renderRoot", { value: { querySelector: () => { asked++; return null; } }, configurable: true });
  el.isConnected = false;
  el.updated(new Map([["_data", null]]));
  assert.equal(asked, 0);
});

test("with no card badge no row is copied, and each list is looked up once per render", () => {
  const badges = () => new (elements.get("sextant-where-card"))()._badges({ id: "sensor.meg", f() {} });   // a function cannot be copied
  assert.doesNotThrow(badges);
  let asked = 0;
  const count = { id: "n", get admin() { return false; }, render: () => nothing };
  register("cardBadges", count);
  const el = card("tiles");
  el._cardBadges = ((inner) => () => (asked++, inner.call(el)))(el._cardBadges);
  el.hass = { ...el.hass, states: { ...el.hass.states, "sensor.meg_sextant_pet_location": el.hass.states["sensor.fry_sextant_pet_location"] } };
  el.setConfig({ layout: "tiles", entities: ["sensor.fry_sextant_pet_location", "sensor.meg_sextant_pet_location"] });
  flat(el.render());
  assert.equal(asked, 1);
  const panel = live();
  panel.positions.positions.push({ ...panel.positions.positions[0], ent: "tag" });
  let looked = 0;
  panel._slot = ((inner) => (kind) => (kind === "liveBadges" && looked++, inner.call(panel, kind)))(panel._slot);
  flat(panel.render());
  assert.equal(looked, 1);
});
