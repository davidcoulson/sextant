// The editor's tools as a list (sextant-addons.js "tools"), with the Wi-Fi and mmWave tools on it.
// Run: node --test tests/frontend
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";

globalThis.ResizeObserver = class { observe() {} disconnect() {} };
globalThis.requestAnimationFrame = () => 0;
globalThis.cancelAnimationFrame = () => {};
globalThis.window = globalThis.window || { devicePixelRatio: 1 };
const root = "../../custom_components/sextant/frontend/";
const addonsJs = await import(root + "sextant-addons.js");
const { slot, guarded, answered, said, toolRows, mapTool } = addonsJs;
await import(root + "sextant-tool-wifi.js");
await import(root + "sextant-tool-radar.js");

const said_ = [], asked = [];
const source = readFileSync(new URL(root + "sextant-edit.js", import.meta.url), "utf8");
const { SextantEdit, TOOLS, BASIC_TOOLS } = runInNewContext(source.replace(/^import .*;$/gm, "") + "\n({ SextantEdit, TOOLS, BASIC_TOOLS });", {
  LitElement: class { connectedCallback() {} disconnectedCallback() {} }, window: { addEventListener() {}, removeEventListener() {} }, clearTimeout, answered, css: () => "", sharedStyles: "", widgetStyles: "", mapOverlayStyles: "",
  customElements: { get: () => true }, performance, setTimeout, setInterval, clearInterval, slot, guarded, drawn: addonsJs.drawn, said, toolRows, mapTool, nothing: "",
  lit: { html: (s, ...v) => ({ s, v }), nothing: "" },
  ui: { uiButton: (o) => o }, html: (s, ...v) => ({ s, v }), uiButton: (o) => o, uiSelect: (o) => o, fmtLen: String,
  toast: (_el, text) => said_.push(text), confirmAsync: async (text) => { asked.push(text); return true; },
});

beforeEach(() => { globalThis.sextantAddons = undefined; said_.length = 0; asked.length = 0; });
const register = (kind, r) => ((globalThis.sextantAddons ||= { interface: 1, pictures: [] })[kind] ||= []).push(r);
const core = () => TOOLS.map(([id, label, icon, tip, order]) => ({ id, label, icon, tip, order }));
const rows = (opts = {}) => toolRows(core(), slot("tools"), { admin: true, basic: BASIC_TOOLS, ...opts });

function editor(floor) {
  const el = new SextantEdit();
  const map = { layers: {}, setSelection() {}, invalidate() {}, setTool(t) { this.tool = t; }, cancelDraft() {}, setLayerData(id, v) { this.layers[id] = v; }, destroy() {} };
  Object.assign(el, { _map: map, _draft: { floor: [floor] }, floor: floor.name, hass: { user: { is_admin: true }, areas: {}, callWS: async () => null }, data: {}, requestUpdate() {} });
  el._floorObj = () => floor;
  el._mapPoint = (e) => ({ x: e.x, y: e.y });
  return el;
}
const addonLayer = { id: "cams", list: "cameras", kind: "camera", radius: () => 10, itemId: (c) => c.id, draw() {} };

test("the toolbar order is today's", () => {
  assert.deepEqual(rows().map((t) => t.id), ["select", "receiver", "zone", "subzone", "circle", "nogo", "measure", "pin", "radar", "ap", "remark"]);
  assert.deepEqual(rows().filter((t) => t.basic).map((t) => t.id), ["select", "receiver", "zone", "subzone"]);
  assert.deepEqual(rows().filter((t) => t.id === "radar" || t.id === "ap").map((t) => [t.label, t.icon]), [["mmWave", "mdi:radar"], ["Wi-Fi", "mdi:wifi"]]);
  register("tools", { id: "cams", create: () => ({}) });
  assert.equal(rows().at(-1).id, "cams", "an add-on's tool with no order comes last");
});

test("an admin tool is left out for others", () => {
  register("tools", { id: "cams", admin: true, create: () => ({}) });
  assert.ok(rows().some((t) => t.id === "cams"));
  assert.ok(!rows({ admin: false }).some((t) => t.id === "cams"));
});

test("a tool that goes away while chosen falls back to select", () => {
  let stopped = 0;
  register("tools", { id: "cams", create: () => ({ stop: () => stopped++ }) });
  const el = editor({ name: "F" });
  el._startTools(true);
  el._setTool("cams");
  el._dirty = true;
  globalThis.sextantAddons.tools.length = 0;
  el._startTools(false);
  assert.equal(el._tool, "select");
  assert.equal(stopped, 1);
  assert.equal(el._dirty, true, "unsaved edits stay");
});

test("placement tools are the built-in ones plus every registered tool with place", () => {
  for (const id of ["select", "receiver", "measure", "pin", "remark", "radar", "ap", "cams"]) assert.equal(mapTool(id), "select", id);
  for (const id of ["zone", "subzone", "circle", "nogo"]) assert.equal(mapTool(id), id);
});

test("a later tool with the same id stops the old one first", () => {
  const log = [];
  const make = (name) => ({ id: "cams", create: () => (log.push(`create ${name}`), { stop: () => log.push(`stop ${name}`) }) });
  register("tools", make("a"));
  const el = editor({ name: "F" });
  el._startTools(true);
  el._startTools(true);
  register("tools", make("b"));
  el._startTools(false);
  assert.deepEqual(log, ["create a", "stop a", "create b"]);
});

test("Delete on an add-on's item leaves the spot at the same index", async () => {
  register("layers", addonLayer);
  const floor = { name: "F", subzones: [{ entity_id: "Couch" }], cameras: [{ id: "c1", name: "Door camera", cords: { x: 1, y: 1 } }] };
  const el = editor(floor);
  el._selection = { kind: "camera", index: 0 };
  const card = el._renderSelection(el._selection, floor);
  assert.ok(card.v.includes("Door camera"));
  await el._deleteSelection();
  assert.deepEqual([floor.cameras.length, floor.subzones.length], [0, 1]);
  assert.deepEqual(asked, ['Delete item "Door camera"?']);
  assert.equal(el._undo.length, 1);
});

test("a kind nobody knows gives an empty list, and Delete and edit do nothing", async () => {
  const floor = { name: "F", subzones: [{ entity_id: "Couch" }] };
  const el = editor(floor);
  el._selection = { kind: "camera", index: 0 };
  assert.equal(el._listFor("camera", floor).length, 0);
  await el._deleteSelection();
  el._edit("name", "x");
  assert.deepEqual(floor, { name: "F", subzones: [{ entity_id: "Couch" }] });
  assert.equal(el._undo.length, 0);
});

test("the Wi-Fi tool places the picked access point in one undo step, and drops the pick when left", async () => {
  const floor = { name: "F" };
  const el = editor(floor);
  el.data = { access_points: [{ mac: "aa", name: "Hall AP" }] };
  el._startTools(true);
  el._setTool("ap");
  const wifi = el._toolFor(slot("tools").find((t) => t.id === "ap"));
  el._onCanvasClick({ x: 1, y: 2 });
  assert.equal(floor.access_points, undefined, "nothing picked: nothing placed");
  wifi.mac = "aa";
  assert.equal(el.atRest, false);
  el._setTool("select");
  assert.equal(wifi.mac, null);
  el._setTool("ap");
  wifi.mac = "aa";
  el._onCanvasClick({ x: 1.00049, y: 2 });
  assert.deepEqual(floor.access_points.map(({ mac, name, cords }) => [mac, name, cords.x]), [["aa", "Hall AP", 1]]);
  assert.equal(el._undo.length, 1);
  assert.equal(el._selection.kind, "ap");
  await el._deleteSelection();
  assert.deepEqual(asked, ['Delete access point "Hall AP"?']);
});

test("a renamed room takes its mmWave sensor along, and a sensor is deleted without asking", async () => {
  const floor = { name: "F", zones: [{ entity_id: "Den" }], radars: [{ room: "Den" }] };
  const el = editor(floor);
  el._selection = { kind: "zone", index: 0 };
  el._edit("entity_id", "Study");
  assert.equal(floor.radars[0].room, "Study");
  el._selection = { kind: "radar", index: 0 };
  await el._deleteSelection();
  assert.deepEqual([floor.radars.length, asked.length], [0, 0]);
});

test("a tool that throws in place() shows a message and keeps the draft", async () => {
  register("tools", { id: "cams", label: "Cameras", create: ({ editor }) => ({ place: () => editor.change(() => { throw new Error("no"); }) }) });
  register("tools", { id: "slow", label: "Slow", create: () => ({ place: async () => { throw new Error("later"); } }) });
  const warn = console.warn; console.warn = () => {};
  try {
    const el = editor({ name: "F" });
    el._startTools(true);
    el._setTool("cams");
    el._onCanvasClick({ x: 1, y: 1 });
    el._setTool("slow");
    el._onCanvasClick({ x: 1, y: 1 });
    await new Promise((r) => setTimeout(r));
    assert.deepEqual(said_, ["Cameras: no", "Slow: later"]);
    assert.ok(el._draft);
  } finally { console.warn = warn; }
});

test("the mmWave tool places, polls and renders with only what it is handed, and stop() ends the poll", async () => {
  const floor = { name: "F", scale: 100, zones: [{ entity_id: "Den" }] }, sent = [];
  const el = editor(floor);
  el.hass.callWS = async (m) => (sent.push(m.type), m.type.endsWith("devices")
    ? { devices: [{ device_id: "d1", name: "R", range_m: 6, has_z: false }] }
    : { targets: [{ index: 1, cords: [1, 2] }], room: "Den" });
  const o = () => "";
  const radar = slot("tools").find((t) => t.id === "radar").create({
    lit: { html: (s, ...v) => ({ s, v }), nothing: "" },
    ui: { uiButton: o, uiIconButton: o, uiSelect: o, uiSwitch: o, uiField: o, fmtLen: o, lenUnit: o, toDisplayLen: () => 1, fromDisplayLen: o, isImperial: () => false },
    editor: el._editor(),
  });
  await radar.start();
  assert.ok(el._map.layers.radars.d1);
  radar.place({ x: 1, y: 2 });
  assert.equal(floor.radars.length, 1);
  assert.equal(el._undo.length, 1);
  floor.radars[0].device_id = "d1";
  assert.ok(radar.renderSelection(floor.radars[0]));
  await new Promise((r) => setTimeout(r));
  assert.equal(el._map.layers.radar_live.targets.length, 1);
  radar.calib = { stage: "done", result: { turn: 5, heading: 5, height: 2, reportedM: 3, actualM: 2 } };
  assert.ok(radar.renderSelection(floor.radars[0]));
  radar.stop();
  assert.deepEqual([radar.timer, radar.calib, el._map.layers.radar_live], [null, null, null]);
});

/** An editor with the mmWave tool made and its one sensor selected, a target in view. */
async function radarSelected() {
  const floor = { name: "F", scale: 1, radars: [{ radar_id: "r1", device_id: "d1", cords: { x: 1, y: 2 } }] };
  const el = editor(floor);
  el.hass.callWS = async (m) => m.type === "sextant/radar/targets" ? { targets: [{ index: 1, cords: [1, 1] }] } : { devices: [] };
  el._selection = { kind: "radar", index: 0 };
  const radar = el._toolFor(slot("tools").find((t) => t.id === "radar"));
  const render = () => el._renderLayerItem(el._selection, floor.radars[0], floor);
  render();
  await new Promise((r) => setTimeout(r));
  return { el, floor, radar, render };
}

test("no poll starts while the editor is off the page", async () => {
  const { el, radar, render } = await radarSelected();
  assert.ok(radar.timer);
  el.isConnected = false;
  el.disconnectedCallback();
  render();   // Lit still renders a detached element
  const timer = radar.timer;
  radar.stop();
  assert.equal(timer, null);
  el.isConnected = true;
  el.connectedCallback();
  render();
  assert.ok(radar.timer, "back on the page it polls again");
  radar.stop();
});

test("selecting the selected sensor again keeps its targets", async () => {
  const { el, radar, render } = await radarSelected();
  const old = el._selection;
  el._selection = { kind: "radar", index: 0 };
  el.willUpdate(new Map([["_selection", old]]));
  assert.equal(radar.live?.length, 1);
  assert.equal(el._map.layers.radar_live?.targets.length, 1);
  render();
  el._selection = null;
  el.willUpdate(new Map([["_selection", old]]));
  assert.deepEqual([radar.live, radar.timer, el._map.layers.radar_live], [null, null, null]);
});

test("a tap waited for ends with its tool", () => {
  let got = 0;
  const tool = (extra) => ({ id: "cams", create: ({ editor }) => ({ start: () => editor.awaitTap(() => got++), ...extra }) });
  for (const end of [
    (el) => { globalThis.sextantAddons.tools.length = 0; el._startTools(false); },
    (el) => { globalThis.sextantAddons.tools[0] = { id: "cams", create: () => ({}) }; el._startTools(false); },
    (el) => el.disconnectedCallback(),
  ]) {
    globalThis.sextantAddons = undefined;
    register("tools", tool());
    const el = editor({ name: "F" });
    el._startTools(true);
    assert.ok(el._waiting());
    end(el);
    assert.ok(!el._waiting());
    el._mapTap({ x: 0, y: 0 });
  }
  assert.equal(got, 0);
});

test("a tap that throws is reported and does not reach the map", () => {
  register("tools", { id: "cams", create: ({ editor }) => ({ start: () => editor.awaitTap(() => { throw new Error("boom"); }) }) });
  const el = editor({ name: "F" });
  el._startTools(true);
  assert.doesNotThrow(() => el._mapTap({ x: 0, y: 0 }));   // a throw here would leave the browser click to place something
});

test("delete still asks when the tool's name() fails, and not when it answers nothing", async () => {
  for (const [name, item, want] of [
    [() => { throw new Error("boom"); }, { name: "Porch" }, 'Delete camera "Porch"?'],
    [() => { throw new Error("boom"); }, {}, 'Delete camera "camera"?'],
    [async () => { throw new Error("boom"); }, { name: "Porch" }, 'Delete camera "Porch"?'],
    [() => "", { name: "Porch" }, null],
  ]) {
    globalThis.sextantAddons = undefined; asked.length = 0;
    register("layers", addonLayer);
    register("tools", { id: "cams", kind: "camera", noun: "camera", create: () => ({ name }) });
    const floor = { name: "F", cameras: [{ id: "c1", ...item }] };
    const el = editor(floor);
    el._selection = { kind: "camera", index: 0 };
    el._snapshot = () => {};
    await el._deleteSelection();
    assert.deepEqual(asked, want ? [want] : []);
  }
});
