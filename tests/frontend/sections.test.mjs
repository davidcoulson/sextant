// The Things page's sections and thing settings, and a room's options, taken from the add-on lists.
// Run: node --test tests/frontend/*.test.mjs
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { builtin } from "../../custom_components/sextant/frontend/sextant-addons.js";
import { Sections, thingDraft, optionRows, saveSettings, roomRows } from "../../custom_components/sextant/frontend/sextant-settings.js";
import "../../custom_components/sextant/frontend/sextant-option-battery.js";
import "../../custom_components/sextant/frontend/sextant-room-mmwave.js";

const warnings = [];
console.warn = (...a) => warnings.push(a.join(" "));
const added = () => (globalThis.sextantAddons = { interface: 1, pictures: [] });
beforeEach(added);

const lit = { html: (strings, ...values) => ({ strings, values }), nothing: "" };
const ui = { uiSelect: (o) => o, uiField: (o) => o };
const layout = { thing_height: 1, thing_battery_entity: { tag: "sensor.tag_battery" } };
const thing = { slug: "tag" };
const hass = { states: {} };

test("the settings Save sends are the same with the battery option registered as before", () => {
  const draft = thingDraft(layout, "tag", true);
  assert.deepEqual(saveSettings({ name: null }, draft, thing, true), { name: null, battery_entity: "sensor.tag_battery" });
  assert.deepEqual(saveSettings({}, thingDraft(layout, "other", true), thing, true), { battery_entity: null });
  const [row] = optionRows(draft, thing, true, { lit, ui, hass }, () => {});
  const select = row.values[0];
  assert.equal(select.label, "Battery sensor");
  assert.equal(select.value, "sensor.tag_battery");
  select.onChange("");
  assert.deepEqual(saveSettings({}, draft, thing, true), { battery_entity: null });
});

test("the core's keys win over an option's, and an option cannot change what is saved or how", () => {
  added().thingOptions = [{ id: "a", render: () => "", read: () => 1, write: () => ({ name: "mine", type: "x", entity: "y", extra: 2 }) }];
  const sent = saveSettings({ name: "core" }, thingDraft({}, "tag", true), thing, true);
  assert.deepEqual(sent, { name: "core", extra: 2, battery_entity: null });
});

test("an option that throws in write is left out and Save still sends the rest", () => {
  added().thingOptions = [
    { id: "bad", render: () => "", read: () => 1, write: () => { throw new Error("no"); } },
    { id: "unread", render: () => "", read: () => { throw new Error("no"); }, write: () => ({ unread: 1 }) },
    { id: "promise", render: () => "", read: () => 1, write: () => Promise.reject(new Error("no")) },
    { id: "good", render: () => "", read: () => 1, write: (v) => ({ good: v }) },
  ];
  assert.deepEqual(saveSettings({ name: "n" }, thingDraft(layout, "tag", true), thing, true), { name: "n", good: 1, battery_entity: "sensor.tag_battery" });
});

test("an option that does not apply is not drawn and writes nothing; one for admins not for others", () => {
  const no = { id: "no", applies: () => false, render: () => "drawn", read: () => 1, write: () => ({ no: 1 }) };
  added().thingOptions = [no, { ...no, id: "admins", applies: undefined, admin: true }];
  const draft = thingDraft({}, "tag", false);
  assert.equal(optionRows(draft, thing, false, { lit, ui, hass }, () => {}).length, 1);   // the battery row
  assert.deepEqual(saveSettings({}, draft, thing, false), { battery_entity: null });
});

test("a section for admins is not drawn for others; a replaced one is stopped", () => {
  const log = [];
  const section = (name) => () => ({ load: () => log.push(`load ${name}`), render: () => name, stop: () => log.push(`stop ${name}`) });
  added().thingsSections = [{ id: "a", admin: true, create: section("admin") }, { id: "b", create: section("all") }];
  const user = new Sections(() => ({}));
  assert.deepEqual(user.render(false), ["all"]);
  assert.deepEqual(log, []);   // the page's own load does it
  user.load(false);
  user.load(false);
  assert.deepEqual(log, ["load all", "load all"]);
  globalThis.sextantAddons.thingsSections.push({ id: "b", create: section("new") });
  assert.deepEqual(user.render(false), ["new"]);
  assert.deepEqual(log.slice(2), ["stop all", "load new"]);
  user.stop();
  assert.equal(log.at(-1), "stop new");
});

test("a section that fails is reported and the others still draw", async () => {
  warnings.length = 0;
  added().thingsSections = [
    { id: "broken", create: () => { throw new Error("no"); } },
    { id: "rejects", create: () => ({ load: async () => { throw new Error("no"); }, render: () => { throw new Error("no"); }, stop() {} }) },
    { id: "good", create: () => ({ load() {}, render: () => "good", stop() {} }) },
  ];
  const sections = new Sections(() => ({}));
  sections.load(true);
  assert.deepEqual(sections.render(true), ["", "", "good"]);
  await new Promise((r) => setTimeout(r));
  assert.equal(warnings.length, 3);
});

test("after stop nothing is made or loaded until the page is attached again", () => {
  const log = [];
  const section = (name) => () => { log.push(`create ${name}`); return { load: () => log.push(`load ${name}`), render: () => name, stop: () => log.push(`stop ${name}`) }; };
  added().thingsSections = [{ id: "a", create: section("a") }];
  const sections = new Sections(() => ({}));
  sections.load(false);
  sections.stop();
  globalThis.sextantAddons.thingsSections.push({ id: "b", create: section("b") });
  sections.load(false);
  assert.deepEqual(sections.render(false), ["a", ""]);
  assert.deepEqual(log, ["create a", "load a", "stop a"]);
  sections.attach();
  sections.load(false);
  assert.deepEqual(log.slice(3), ["create b", "load a", "load b"]);
});

test("a paused section that was replaced is not stopped twice", () => {
  const log = [];
  const section = (name) => () => ({ load() {}, render: () => name, stop: () => log.push(`stop ${name}`) });
  added().thingsSections = [{ id: "a", create: section("old") }];
  const sections = new Sections(() => ({}));
  sections.load(false);
  sections.stop();
  globalThis.sextantAddons.thingsSections.push({ id: "a", create: section("new") });
  sections.attach();
  sections.load(false);
  assert.deepEqual(log, ["stop old"]);
});

// ws_thing_tune is what Save sends to: read() must find each of its settings under the name it takes them by.
test("read() gets every per-thing setting by the name Save sends", () => {
  const ws = readFileSync(new URL("../../custom_components/sextant/ws.py", import.meta.url), "utf8");
  const schema = ws.slice(ws.indexOf('"sextant/thing/tune"'), ws.indexOf("async def ws_thing_tune"));
  const names = [...schema.matchAll(/vol\.(?:Optional|Required)\("(\w+)"\)/g)].map((m) => m[1]).filter((n) => !["type", "entity"].includes(n));
  const stores = { ref_offset_db: "thing_ref_offsets", height: "thing_heights", color: "thing_colors", icon: "thing_icons", fp_weight: "thing_fp_weights",
    estimator: "thing_estimators", name: "thing_names", thing_class: "thing_classes", pronouns: "thing_pronouns", owner: "thing_owners",
    locates_owner: "thing_locates_owner", always_home: "thing_always_home", home_entity: "thing_home_entity", charging_entity: "thing_charging_entity",
    battery_entity: "thing_battery_entity", class_always_home: "class_always_home", class_habit_gain: "class_habit_gain", class_habit_floor_weight: "class_habit_floor_weight" };
  assert.deepEqual(Object.keys(stores).sort(), [...names].sort());
  const layout = Object.fromEntries(names.map((n) => [stores[n], { [n.startsWith("class_") ? "dog" : "tag"]: `the ${n}` }]));
  layout.thing_classes = { tag: "dog" };
  const { stored } = thingDraft(layout, "tag", true);
  for (const n of names) assert.equal(stored[n], n === "thing_class" ? "dog" : `the ${n}`, n);
});

test("an option replaced while the dialog is open keeps the unsaved value", () => {
  added();
  const draft = thingDraft(layout, "tag", true);
  optionRows(draft, thing, true, { lit, ui, hass }, () => {})[0].values[0].onChange("sensor.other");
  globalThis.sextantAddons.thingOptions = [{ id: "battery", render: () => "", read: (s) => s.battery_entity, write: (v) => ({ battery_entity: v }) }];
  assert.deepEqual(saveSettings({}, draft, thing, true), { battery_entity: "sensor.other" });
});

test("the mmWave rows edit hold_s and presence_entity", () => {
  const edits = [];
  const [rows] = roomRows(true, { lit, ui, room: { hold_s: 30 }, edit: (...a) => edits.push(a), data: {}, hass });
  const [hold, sensor] = rows.values;
  assert.equal(hold.label, "Stays occupied for (s)");
  assert.equal(hold.value, 30);
  assert.equal(sensor.label, "Presence sensor");
  hold.onChange("60");
  sensor.onChange("binary_sensor.x");
  sensor.onChange("");
  assert.deepEqual(edits, [["hold_s", "60"], ["presence_entity", "binary_sensor.x"], ["presence_entity", undefined]]);
});
