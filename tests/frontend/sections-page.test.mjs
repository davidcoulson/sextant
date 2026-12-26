// The Things page with its sections and thing options: a new thing, detaching and reattaching.
// Run: node --test tests/frontend/*.test.mjs
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import * as settings from "../../custom_components/sextant/frontend/sextant-settings.js";
import "../../custom_components/sextant/frontend/sextant-option-battery.js";
import "../../custom_components/sextant/frontend/sextant-section-robots.js";

const frontend = (file) => readFileSync(new URL(`../../custom_components/sextant/frontend/${file}`, import.meta.url), "utf8");
const html = (strings, ...values) => ({ strings, values });
const toasts = [];
const ui = {
  uiSelect: (o) => o, uiField: (o) => o, uiSwitch: (o) => o, uiButton: (o) => o,
  callWS: (host, hass, message) => hass.callWS(message), toast: (host, message) => toasts.push(message), fmtNum: String, confirmAsync: async () => true,
};
const Page = runInNewContext(frontend("sextant-devices.js").replace(/^import .*;$/gm, "") + "\nSextantDevices;", {
  ...ui, ...settings, lit: { html, nothing: "" }, ui, html, nothing: "", css: () => "",
  LitElement: class { connectedCallback() {} disconnectedCallback() {} }, customElements: { get: () => true, define() {} },
  window: { addEventListener() {}, removeEventListener() {} }, setInterval: () => 0, clearInterval() {}, setTimeout, clearTimeout,
  CustomEvent: class { constructor(type) { this.type = type; } },
  sharedStyles: "", widgetStyles: "", thingColor: () => "", classIcon: () => null, pronounKey: () => "it", lenUnit: () => "m",
  toDisplayLen: (v) => v ?? "", fromDisplayLen: Number, THING_CLASSES: [["tag", "Tag"]], PET_CLASSES: [],
});

/** Every string and every field label in what was rendered. */
const said = (t) => (Array.isArray(t) ? t.map(said).join(" ") : t?.strings ? t.strings.join(" ") + said(t.values) : typeof t === "string" ? t : t?.label ?? "");
const find = (t, label) => (Array.isArray(t) ? t.map((v) => find(v, label)).find(Boolean) : t?.strings ? find(t.values, label) : t?.label === label ? t : undefined);

test("a new thing opens, draws the option rows and Save sends the keys it always did", async () => {
  const page = Object.assign(new Page(), { hass: { user: { is_admin: true }, states: {} }, data: { layout: {} }, requestUpdate() {} });
  let sent;
  page._track = async () => true;
  page._startTrack({ config_value: "AA", address: "AA", kind: "tile", name: "T" });
  assert.match(said(page._renderWizard()), /Battery sensor/);
  const wizard = page._wizard;
  await page._saveWizard();
  sent = page._pendingTrack.settings;
  assert.ok(wizard.new);
  assert.deepEqual(Object.keys(sent).sort().join(), "always_home,battery_entity,charging_entity,color,estimator,height,home_entity,icon,locates_owner,name,owner,pronouns,ref_offset_db,thing_class");
  assert.equal(sent.battery_entity, null);
});

/** The page's robot section, with a robot list and a Line up that answers when told to. */
function robots() {
  const calls = [];
  let answer;
  const hass = { user: { is_admin: true }, states: {}, callWS: async (m) => {
    calls.push(m.type);
    if (m.type === "sextant/robot/list") return { action_available: true, robots: [{ vacuum: "v.r", name: "Rocky", provider: "ecovacs", map_id: 1, rooms: [{ id: 3, name: "Den" }] }], geometry_sensors: [] };
    return new Promise((resolve) => { answer = resolve; });
  } };
  const layout = { floor: [{ name: "Down", zones: [{ entity_id: "Office" }] }, { name: "Up", zones: [{ entity_id: "Office" }] }] };
  let changed = 0, draws = 0;
  const page = Object.assign(new Page(), { hass, data: { layout }, requestUpdate: () => { draws++; }, dispatchEvent: () => { changed++; }, _refresh() {} });
  const settle = () => new Promise((r) => setTimeout(r));
  const draw = () => page._sections.render(true)[0];
  return { page, calls, draw, settle, answer: (v) => answer(v), changed: () => changed };
}

test("detaching and reattaching keeps what was picked, and a Line up in progress finishes on the page", async () => {
  const { page, calls, draw, settle, answer, changed } = robots();
  page.connectedCallback();
  page._sections.load(true);
  await settle();
  find(draw(), "Floor").onChange("Up");
  find(draw(), "Map geometry sensor").onChange("sensor.map");
  find(draw(), "Match Den").onChange("Office");
  find(draw(), "Line up").onClick();
  page.disconnectedCallback();
  page.connectedCallback();
  assert.equal(find(draw(), "Floor").value, "Up");
  assert.equal(find(draw(), "Map geometry sensor").value, "sensor.map");
  assert.equal(find(draw(), "Match Den").value, "Office");
  assert.equal(find(draw(), "Reading its map…").disabled, true);
  answer({ name: "Rocky" });
  await settle();
  assert.ok(find(draw(), "Line up"));
  assert.equal(page._busy, null);
  assert.equal(changed(), 1);
  assert.deepEqual(calls, ["sextant/robot/list", "sextant/robot/align", "sextant/robot/list"]);
});

test("the first draw and the page's load make one robot list call", async () => {
  const { page, calls, draw, settle } = robots();
  page.connectedCallback();
  draw();
  page._sections.load(true);
  await settle();
  assert.deepEqual(calls, ["sextant/robot/list"]);
});
