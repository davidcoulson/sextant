// Floors in the order a reader expects for each place they are shown.
import { test } from "node:test";
import assert from "node:assert/strict";
import { sortFloors } from "../../custom_components/sextant/frontend/sextant-floors.js";
import { readFileSync } from "node:fs";
import { runInNewContext } from "node:vm";
import { planKey } from "../../custom_components/sextant/frontend/sextant-shapes.js";

const FLOORS = [
  { name: "Ground Floor", level: 0 },
  { name: "Second Floor", level: 1 },
  { name: "Basement", level: -1 },
];

test("a list reads top-down: the top floor first", () => {
  assert.deepEqual(sortFloors(FLOORS).map((f) => f.name), ["Second Floor", "Ground Floor", "Basement"]);
});

test("tabs read bottom-up, left to right, like the building from the side", () => {
  assert.deepEqual(sortFloors(FLOORS, true).map((f) => f.name), ["Basement", "Ground Floor", "Second Floor"]);
});

test("floors on the same level keep their file order either way", () => {
  const twins = [{ name: "A", level: 0 }, { name: "B", level: 0 }];
  assert.deepEqual(sortFloors(twins).map((f) => f.name), ["A", "B"]);
  assert.deepEqual(sortFloors(twins, true).map((f) => f.name), ["A", "B"]);
});

const source = readFileSync(new URL("../../custom_components/sextant/frontend/sextant-edit.js", import.meta.url), "utf8");
const document = new EventTarget();
class Element extends EventTarget {
  constructor() { super(); this.children = []; this.attributes = {}; this.style = {}; this.valid = true; }
  append(...children) { for (const child of children) { this.children.push(child); child.parentNode = this; } }
  appendChild(child) { this.append(child); }
  setAttribute(key, value) { this.attributes[key] = value; }
  focus() { document.activeElement = this; }
  select() { this.selected = true; }
  reportValidity() { return this.valid; }
  remove() { this.parentNode.children.splice(this.parentNode.children.indexOf(this), 1); }
}
document.body = new Element();
document.createElement = () => new Element();
document.querySelector = () => document.body.children[0]?.children[0] || null;
const uiSource = readFileSync(new URL("../../custom_components/sextant/frontend/sextant-ui.js", import.meta.url), "utf8");
const confirmSource = uiSource.slice(uiSource.indexOf("export function confirmAsync"), uiSource.indexOf("export function slugLabel"));
const confirmAsync = runInNewContext(confirmSource.replace("export ", "") + "\nconfirmAsync;", { document });
const Editor = runInNewContext(source.replace(/^import .*;$/gm, "") + "\nSextantEdit;", {
  LitElement: class {}, css: () => "", sharedStyles: "", widgetStyles: "", mapOverlayStyles: "",
  customElements: { get: () => true }, planKey,
  document, confirmAsync,
  callWS: (host, hass, msg) => hass.callWS(msg), toast: () => {},
  CustomEvent: class { constructor(type, init) { this.type = type; this.detail = init?.detail; } },
});

function editorWith(reply) {
  const editor = Object.create(Editor.prototype);
  editor.data = { layout: { floor: [{ name: "Ground", scale: 100 }] }, maps: ["Ground.png"] };
  editor.floor = "Ground";
  editor._draft = structuredClone(editor.data.layout);
  editor._base = planKey(editor.data.layout);
  editor._dirty = false;
  editor._drawing = () => false;
  editor._pushFloor = () => {};
  editor.calls = [];
  editor.events = [];
  editor.hass = { callWS: async (msg) => { editor.calls.push(msg); return reply; } };
  editor.dispatchEvent = (e) => editor.events.push(e);
  return editor;
}

test("renaming selects the saved floor and refreshes the draft, map and undo history", async () => {
  const editor = editorWith({
    name: "Downstairs", changed: true, version: 3,
    layout: { floor: [{ name: "Downstairs", scale: 100, floor_id: "ha_ground" }] },
    maps: ["Downstairs.png", "Ground.png"],
  });
  editor._undo = ["old plan"];
  await editor._renameFloor(" Downstairs ");
  assert.equal(editor.calls.length, 1);
  assert.equal(editor.calls[0].floor, "Ground");
  assert.equal(editor.calls[0].name, "Downstairs");
  assert.equal(editor.calls[0].type, "sextant/floor/rename");
  assert.equal(editor.floor, "Downstairs");
  assert.equal(editor._floorObj().floor_id, "ha_ground");
  assert.equal(editor.data.maps[0], "Downstairs.png");
  assert.equal(editor._undo.length, 0);
  assert.equal(editor._dirty, false);
  assert.equal(editor._busy, false);
  assert.deepEqual(editor.events.map((e) => e.type), ["floor-changed", "layout-changed"]);
  assert.equal(editor.events[0].detail, "Downstairs");
});

test("a rename cannot discard unsaved edits or race another editor action", async () => {
  for (const blocked of ["dirty", "drawing", "busy", "same name"]) {
    const editor = editorWith({});
    editor._dirty = blocked === "dirty";
    editor._busy = blocked === "busy";
    editor._drawing = () => blocked === "drawing";
    await editor._renameFloor(blocked === "same name" ? " Ground " : "Downstairs");
    if (blocked !== "same name") await editor._renameFloorDialog();
    assert.equal(editor.calls.length, 0, blocked);
    assert.equal(document.querySelector(), null, blocked);
    assert.equal(editor.floor, "Ground", blocked);
  }
});

test("a rejected rename keeps the selected floor and editable draft", async () => {
  const editor = editorWith(null);
  const draft = editor._draft;
  await editor._renameFloor("Downstairs");
  assert.equal(editor.floor, "Ground");
  assert.equal(editor._draft, draft);
  assert.equal(editor._busy, false);
  assert.equal(editor.events.length, 0);
});

test("edits made while the rename is saving are kept under the new floor name", async () => {
  let finish;
  const editor = editorWith(new Promise((resolve) => { finish = resolve; }));
  const pending = editor._renameFloor("Downstairs");
  editor._draft.floor[0].scale = 120;
  editor._dirty = true;
  finish({ name: "Downstairs", changed: true, layout: { floor: [{ name: "Downstairs", scale: 100 }] }, maps: [] });
  await pending;
  assert.equal(editor._floorObj().name, "Downstairs");
  assert.equal(editor._floorObj().scale, 120);
  assert.equal(editor.data.layout.floor[0].scale, 100);
  assert.equal(editor._dirty, true);
  assert.equal(editor._base, planKey(editor.data.layout));
  editor.hass.callWS = async () => ({ layout: editor.data.layout });
  assert.equal(await editor._changedElsewhere(), false);
});

test("a rename keeps in-flight edits without accepting unrelated server changes as their baseline", async () => {
  let finish;
  const editor = editorWith(new Promise((resolve) => { finish = resolve; }));
  const pending = editor._renameFloor("Downstairs");
  editor._draft.floor[0].scale = 120;
  editor._dirty = true;
  finish({ name: "Downstairs", changed: true, layout: { floor: [{ name: "Downstairs", scale: 150 }] }, maps: [] });
  await pending;
  assert.equal(editor._floorObj().scale, 120);
  assert.equal(editor.data.layout.floor[0].scale, 150);
  editor.hass.callWS = async () => ({ layout: editor.data.layout });
  assert.equal(await editor._changedElsewhere(), true);
});

test("the rename modal starts with the current name, validates, traps focus and accepts Enter", async () => {
  const editor = editorWith(null);
  const previous = new Element();
  previous.focus();
  const pending = editor._renameFloorDialog();
  const box = document.querySelector();
  const [, input, row] = box.children;
  assert.equal(box.attributes["aria-modal"], "true");
  assert.equal(box.attributes["aria-label"], "Rename floor");
  assert.equal(input.attributes["aria-label"], "Floor name");
  assert.equal(input.value, "Ground");
  assert.equal(input.maxLength, 128);
  assert.equal(document.activeElement, input);
  assert.equal(input.selected, true);
  key("Tab");
  assert.equal(document.activeElement, row.children[0]);
  key("Tab", { shiftKey: true });
  assert.equal(document.activeElement, input);
  key("Tab", { shiftKey: true });
  assert.equal(document.activeElement, row.children[1]);
  input.valid = false;
  row.children[1].dispatchEvent(new Event("click"));
  assert.equal(document.querySelector(), box);
  assert.equal(editor.calls.length, 0);
  input.valid = true;
  input.value = "Downstairs";
  input.focus();
  key("Enter", { target: input });
  await pending;
  assert.equal(editor.calls[0].name, "Downstairs");
  assert.equal(document.querySelector(), null);
  assert.equal(document.activeElement, previous);
});

function key(name, extra = {}) {
  const e = new Event("keydown", { cancelable: true });
  Object.defineProperties(e, Object.fromEntries(Object.entries({ key: name, ...extra }).map(([k, value]) => [k, { value }])));
  document.dispatchEvent(e);
}

test("Cancel, Escape and clicking outside dismiss rename without a request", async () => {
  for (const action of ["cancel", "escape", "outside"]) {
    const editor = editorWith(null);
    const pending = editor._renameFloorDialog();
    const box = document.querySelector();
    if (action === "cancel") box.children[2].children[0].dispatchEvent(new Event("click"));
    else if (action === "escape") key("Escape");
    else document.body.children[0].dispatchEvent(new Event("click"));
    await pending;
    assert.equal(editor.calls.length, 0, action);
    assert.equal(document.querySelector(), null, action);
  }
});

test("an open rename modal prevents an idle editor from refreshing", async () => {
  const editor = editorWith(null);
  editor._tool = "select";
  editor._redo = [];
  assert.equal(editor.atRest, true);
  const pending = editor._renameFloorDialog();
  assert.equal(editor.atRest, false);
  key("Escape");
  await pending;
  assert.equal(editor.atRest, true);
});

test("existing confirmation dialogs still focus and cycle between their two buttons", async () => {
  const pending = confirmAsync("Confirm?");
  const row = document.querySelector().children[1];
  assert.equal(document.activeElement, row.children[1]);
  key("Tab");
  assert.equal(document.activeElement, row.children[0]);
  key("Tab", { shiftKey: true });
  assert.equal(document.activeElement, row.children[1]);
  key("Escape");
  assert.equal(await pending, false);
});
