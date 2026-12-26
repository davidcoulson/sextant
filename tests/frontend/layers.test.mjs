// The map draws, finds and drags access points and mmWave sensors through the layer list.
// Run: node --test tests/frontend/*.test.mjs
// fixtures/layer-calls.json holds the canvas calls of draw() from before that list existed
// (RECORD=1 writes it again).
import { test } from "node:test";
import assert from "node:assert/strict";
import { readFileSync, writeFileSync } from "node:fs";

globalThis.ResizeObserver = class { observe() {} disconnect() {} };
globalThis.requestAnimationFrame = () => 0;
globalThis.cancelAnimationFrame = () => {};
globalThis.window = globalThis.window || { devicePixelRatio: 1 };
globalThis.getComputedStyle = () => ({ getPropertyValue: () => "" });
const round = (v) => (typeof v === "number" ? Math.round(v * 1000) / 1000 : v);
let log = [];
globalThis.Path2D = class {
  constructor() { this.ops = []; for (const n of ["moveTo", "lineTo", "arc", "closePath", "rect"]) this[n] = (...a) => this.ops.push([n, ...a.map(round)]); }
};
const { SextantMap } = await import("../../custom_components/sextant/frontend/sextant-map.js");
const { slot } = await import("../../custom_components/sextant/frontend/sextant-addons.js");

const FIXTURE = new URL("./fixtures/layer-calls.json", import.meta.url);
const plain = (v) => (v instanceof globalThis.Path2D ? v.ops : Array.isArray(v) ? v.map(plain) : typeof v === "object" && v ? "object" : round(v));

/** A 2D context that writes down every call and property set into `log`. */
function recorder() {
  const state = { globalAlpha: 1 }, own = {};
  return new Proxy(own, {
    get: (_, name) => own[name] ?? (name in state ? state[name] : (own[name] = (...args) => {
      log.push([name, ...args.map(plain)]);
      return { width: String(args[0]).length * 6, addColorStop() {} };
    })),
    set: (_, name, v) => {
      if (typeof v === "function") own[name] = v;
      else { state[name] = v; log.push(["=", name, plain(v)]); }
      return true;
    },
  });
}

function canvas(ctx = recorder()) {
  return {
    style: {}, width: 800, height: 800, getContext: () => ctx, addEventListener() {}, removeEventListener() {}, setPointerCapture() {},
    getBoundingClientRect: () => ({ left: 0, top: 0, width: 800, height: 800 }),
  };
}
const ev = (type, x, y, extra = {}) => ({ type, pointerId: 1, clientX: x, clientY: y, button: 0, pointerType: "mouse", altKey: false, ...extra });
const rect = (x0, y0, x1, y1) => [{ x: x0, y: y0 }, { x: x1, y: y0 }, { x: x1, y: y1 }, { x: x0, y: y1 }];
const floorOf = () => ({
  name: "F", scale: 100,
  zones: [{ entity_id: "Office", zone_id: "z1", cords: rect(0, 0, 600, 600) }],
  subzones: [], receivers: [{ entity_id: "p1", cords: { x: 50, y: 50 } }],
  pins: [{ name: "pin", cords: { x: 500, y: 50 } }],
  remarks: [{ remark_id: "n1", text: "note", cords: { x: 400, y: 300 } }],
  radars: [
    { radar_id: "r0", device_id: "wall", heading: 90, height_m: 2, cords: { x: 100, y: 100 } },
    { radar_id: "r1", device_id: "ceil", mount: "ceiling", height_m: 3, cords: { x: 300, y: 100 } },
    { radar_id: "r2", heading: 0, room: "Office", cords: { x: 500, y: 100 } },
    { radar_id: "r3", device_id: "wall", room: "*", cords: { x: 500, y: 500 } },
    { radar_id: "r4" },
  ],
  access_points: [
    { mac: "aa", cords: { x: 100, y: 300 } }, { mac: "bb", cords: { x: 200, y: 300 } }, { mac: "cc", name: "Gone", cords: { x: 300, y: 300 } },
    { mac: "", cords: { x: 400, y: 400 } }, { mac: "dd", cords: { x: 500, y: 300 } }, { mac: "ee" },
  ],
});

function mapOf(mode, floor = floorOf(), ctx, host = {}) {
  const map = new SextantMap(canvas(ctx), host);
  map.floor = floor;
  map.view = { k: 1, tx: 0, ty: 0 };
  map._fitted = true;
  map.invalidate = () => {};
  map.setMode(mode);
  return map;
}

function scene(mode) {
  const map = mapOf(mode);
  map.setOptions({ access_points: true, labels: true });
  map.setAccessPoints([{ mac: "aa", name: "Hall AP", clients: 3, online: true }, { mac: "bb", online: false }, { mac: "dd", clients: 1 }]);
  map.setLayerData("radars", { wall: { name: "Wall one", range_m: 4, fov_deg: 100 }, ceil: { range_m: 5 } });
  map.setRadarTargets([
    { cords: [150, 450], state: "new" }, { cords: [250, 450], state: "held" }, { cords: [350, 450] }, { cords: [450, 450], thing: "phone" },
  ]);
  map.setLayerData("radar_live", { radar_id: "r0", targets: [{ index: 1, cords: [120, 160] }, { index: 2, cords: [140, 180], outside: true, heightLabel: "1.2 m" }] });
  map.setLayerData("radar_calib", { from: [100, 100], frozen: [200, 200], at: [220, 180] });
  map.suggestions = [{ x: 300, y: 550, label: "add a proxy here" }];
  return map;
}

/** The calls of draw(), without the save/restore the layer wrapper puts round each layer. */
function record(map) {
  const wrapped = [];
  const inner = map._drawLayer;
  if (inner) map._drawLayer = (...args) => { const from = log.length; inner.apply(map, args); wrapped.push([from, log.length]); };
  log = [];
  map.draw();
  for (const [from, to] of wrapped.reverse()) {
    assert.deepEqual([log[from], log[to - 1]], [["save"], ["restore"]]);
    log.splice(to - 1, 1);
    log.splice(from, 1);
  }
  return log;
}

function drawings() {
  const out = {};
  for (const [name, mode, selection, hover] of [
    ["live", "view", { kind: "ap", index: 0 }, { kind: "ap", index: 1 }],
    ["edit, a radar selected", "edit", { kind: "radar", index: 0 }, { kind: "radar", index: 1 }],
    ["edit, an access point selected", "edit", { kind: "ap", index: 2 }, { kind: "ap", index: 3 }],
  ]) {
    const map = scene(mode);
    map.selection = selection; map.hover = hover;
    out[name] = record(map);
  }
  return out;
}

test("the drawing calls match the recording", () => {
  const got = JSON.parse(JSON.stringify(drawings()));
  if (process.env.RECORD) writeFileSync(FIXTURE, `{\n${Object.entries(got).map(([k, v]) => `${JSON.stringify(k)}: [\n${v.map((c) => JSON.stringify(c)).join(",\n")}\n]`).join(",\n")}\n}\n`);
  assert.deepEqual(got, JSON.parse(readFileSync(FIXTURE, "utf8")));
});

test("hit order is unchanged where markers overlap", () => {
  const at = { x: 100, y: 100 };
  const floor = {
    ...floorOf(), access_points: [{ mac: "aa", cords: at }], remarks: [{ remark_id: "n1", cords: at }],
    radars: [{ radar_id: "r0", cords: at }, { radar_id: "r1", cords: at }], pins: [{ name: "p", cords: at }], receivers: [{ entity_id: "p1", cords: at }],
  };
  const kinds = (map) => {
    const out = [];
    for (;;) {
      const hit = map.hitTest(at);
      if (!hit || hit.kind === "zone") return out;
      out.push(`${hit.kind}:${hit.id}`);
      if (hit.kind === "thing") map.things = [];
      else map.floor[{ ap: "access_points", remark: "remarks", radar: "radars", pin: "pins", receiver: "receivers" }[hit.kind]].splice(hit.index, 1);
    }
  };
  assert.deepEqual(kinds(mapOf("edit", structuredClone(floor))), ["ap:aa", "remark:n1", "radar:r1", "radar:r0", "pin:p", "receiver:p1"]);
  const live = mapOf("view", structuredClone(floor));
  live.setOptions({ access_points: true });
  live.things = [{ ent: "t", cords: [100, 100] }];
  assert.deepEqual(kinds(live), ["thing:undefined", "ap:aa", "receiver:p1"]);
});

test("a layer's item drags, rounds to 3 decimals and reports its kind and index", () => {
  for (const [kind, list] of [["radar", "radars"], ["ap", "access_points"]]) {
    const changes = [];
    const map = mapOf("edit", floorOf(), undefined, { onChange: (k, i) => changes.push([k, i]) });
    const before = structuredClone(map.floor);
    const from = before[list][1].cords;
    map._down(ev("pointerdown", from.x, from.y));
    map._move(ev("pointermove", from.x + 20.12345, from.y + 10.98765));
    map._up(ev("pointerup", 0, 0));
    assert.deepEqual(map.floor[list][1].cords, { x: Math.round((from.x + 20.12345) * 1000) / 1000, y: Math.round((from.y + 10.98765) * 1000) / 1000 });
    before[list][1].cords = map.floor[list][1].cords;
    assert.deepEqual(map.floor, before);
    assert.deepEqual(changes, [[kind, 1]]);
    map._down(ev("pointerdown", from.x + 20, from.y + 11));
    map._move(ev("pointermove", 700, 700));
    map.cancelDrag();
    assert.deepEqual(map.floor, before, "Esc puts it back");
  }
});

test("a Shift room drag carries every layer's items and any unregistered point list", () => {
  const map = mapOf("edit");
  map.floor.beacons = [{ cords: { x: 20, y: 20 } }, { cords: { x: 900, y: 900 } }, { name: "nowhere" }];
  map.floor.walls = [{ cords: rect(0, 0, 10, 10) }];
  const carried = map._roomContents(0, true);
  assert.deepEqual([...new Set(carried.map((c) => c.list))], ["receivers", "radars", "access_points", "remarks", "beacons"]);
  assert.deepEqual(carried.filter((c) => c.list === "beacons").map((c) => c.index), [0]);
  assert.deepEqual(map._roomContents(0, false), []);
});

// Add-on layers. Each test takes its own out again.
function withLayers(layers, fn) {
  const addons = (globalThis.sextantAddons ||= { interface: 1, pictures: [] });
  addons.layers = layers;
  const warn = console.warn, warnings = [];
  console.warn = (...a) => warnings.push(a);
  try { fn(warnings); } finally { addons.layers = []; console.warn = warn; }
}
const dots = (extra) => ({
  id: "dots", list: "dots", kind: "dot", radius: () => 10, itemId: (d) => d.id,
  draw: (ctx, m) => m.items.forEach((d, i) => ctx.fillText(`${d.id}${m.selected(i) ? " selected" : ""}`, d.cords.x, d.cords.y)), ...extra,
});

test("a layer that throws leaves the canvas state clean and the next one draws", () => {
  let depth = 0, alpha = 1;
  const stack = [];
  const calls = [];
  const ctx = new Proxy({
    save() { depth++; stack.push(alpha); }, restore() { depth--; alpha = stack.pop(); },
    fillText(text) { calls.push([text, depth, alpha]); }, measureText: () => ({ width: 1 }),
  }, {
    get: (own, name) => own[name] ?? (name === "globalAlpha" ? alpha : () => ({ addColorStop() {} })),
    set: (own, name, v) => { if (name === "globalAlpha") alpha = v; else own[name] = v; return true; },
  });
  const save = ctx.save, restore = ctx.restore;
  withLayers([
    { id: "bad", order: 1, draw: (c) => { c.save(); c.globalAlpha = 0.1; c.save(); c.globalAlpha = 0.2; throw new Error("no"); } },
    { id: "over", order: 2, draw: (c) => { c.restore(); c.restore(); c.globalAlpha = 0.3; } },
    { id: "good", order: 3, draw: (c) => c.fillText("good", 0, 0) },
  ], (warnings) => {
    const map = mapOf("view", floorOf(), ctx);
    map.draw();
    map.draw();
    assert.deepEqual(calls.filter(([t]) => t === "good"), [["good", 2, 1], ["good", 2, 1]]);
    assert.equal(depth, 0);
    assert.equal(warnings.length, 1);
    assert.equal(ctx.save, save);
    assert.equal(ctx.restore, restore);
  });
});

test("a layer not for this mode is neither drawn nor hit", () => {
  const floor = { ...floorOf(), dots: [{ id: "d0", cords: { x: 200, y: 200 } }] };
  withLayers([dots({ modes: ["edit"] })], () => {
    for (const [mode, seen] of [["view", false], ["edit", true]]) {
      const map = mapOf(mode, structuredClone(floor));
      log = [];
      map.draw();
      assert.equal(log.some((c) => c[0] === "fillText" && c[1] === "d0"), seen, mode);
      assert.equal(map.hitTest({ x: 200, y: 200 }).kind, seen ? "dot" : "zone", mode);
    }
  });
});

test("a layer with a Live switch is drawn and hit in Live only while it is on", () => {
  withLayers([dots({ toggle: { option: "dots", label: "Dots" } })], () => {
    const map = mapOf("view", { ...floorOf(), dots: [{ id: "d0", cords: { x: 200, y: 200 } }] });
    assert.equal(map.hitTest({ x: 200, y: 200 }).kind, "zone");
    map.setOptions({ dots: true });
    assert.equal(map.hitTest({ x: 200, y: 200 }).kind, "dot");
    const selected = [];
    map.host.onSelect = (hit) => selected.push(hit.kind);
    map._down(ev("pointerdown", 200, 200));
    assert.equal(map.selection.kind, "dot", "a tap selects it, as an access point");
    assert.deepEqual(selected, ["dot"]);
    assert.equal(map._drag.planClick, null);
    assert.equal(map._wifiCellBlocked({ kind: "dot" }), true);
  });
});

test("an admin's layer is for administrators", () => {
  withLayers([dots({ admin: true })], () => {
    const map = mapOf("view", { ...floorOf(), dots: [{ id: "d0", cords: { x: 200, y: 200 } }] });
    assert.equal(map.hitTest({ x: 200, y: 200 }).kind, "zone");
    map.isAdmin = true;
    assert.equal(map.hitTest({ x: 200, y: 200 }).kind, "dot");
  });
});

test("a radius or itemId that throws does not stop hit testing", () => {
  withLayers([
    dots({ id: "a", list: "dots", radius: () => { throw new Error("no"); } }),
    dots({ id: "b", list: "other", kind: "other", itemId: () => { throw new Error("no"); } }),
  ], () => {
    const map = mapOf("edit", { ...floorOf(), dots: [{ cords: { x: 200, y: 200 } }], other: [{ cords: { x: 200, y: 500 } }] });
    assert.equal(map.hitTest({ x: 200, y: 200 }).kind, "zone");
    assert.deepEqual(map.hitTest({ x: 200, y: 500 }), { kind: "other", index: 0, id: undefined });
  });
});

test("a selection, a hover or a drag whose layer is gone does not throw, and writes nothing elsewhere", () => {
  const floor = { ...floorOf(), dots: [{ id: "d0", cords: { x: 200, y: 200 } }], subzones: [{ entity_id: "Desk", cords: rect(10, 10, 20, 20) }] };
  const changes = [];
  let map;
  withLayers([dots()], () => {
    map = mapOf("edit", floor, undefined, { onChange: (k) => changes.push(k) });
    map._down(ev("pointerdown", 200, 200));
    map._move(ev("pointermove", 250, 250));
    map.hover = map.selection;
  });
  const before = structuredClone(map.floor);
  map.draw();
  map._move(ev("pointermove", 300, 300));
  map._up(ev("pointerup", 300, 300));
  map.draw();
  map.hitTest({ x: 250, y: 250 });
  assert.deepEqual(map.floor.subzones, before.subzones);
  map._down(ev("pointerdown", 700, 700));
});

test("a layer whose kind is taken, by the map or by another layer, is left out and warned about once", () => {
  const floor = { ...floorOf(), mine: [{ id: "m0", cords: { x: 200, y: 200 } }] };
  withLayers([
    dots({ id: "mine", order: 15, kind: "ap", list: "mine" }), dots({ id: "core", kind: "pin", list: "mine" }),
    dots({ id: "late", order: 2, kind: "dot", list: "late" }), dots({ id: "early", order: 1, kind: "dot", list: "early" }),
  ], (warnings) => {
    const map = mapOf("edit", structuredClone(floor));
    map.draw();
    map.draw();
    assert.deepEqual(slot("layers").filter((l) => ["mine", "core", "late", "early"].includes(l.id)).map((l) => l.id), ["early"]);
    assert.equal(warnings.length, 3);
    const at = floor.access_points[0].cords;
    map._down(ev("pointerdown", at.x, at.y));
    map._move(ev("pointermove", at.x + 20, at.y));
    map._up(ev("pointerup", 0, 0));
    assert.equal(map.floor.access_points[0].cords.x, at.x + 20);
    assert.deepEqual(map.floor.mine, floor.mine);
  });
  withLayers([dots({ id: "access_points", kind: "ap", list: "mine" })], (warnings) => {
    assert.equal(mapOf("edit", structuredClone(floor))._pointList("ap"), "mine", "the same id replaces it");
    assert.equal(warnings.length, 0);
  });
});

test("a drag whose list the floor no longer has does not throw", () => {
  withLayers([dots()], () => {
    const map = mapOf("edit", { ...floorOf(), dots: [{ id: "d0", cords: { x: 200, y: 200 } }] });
    map._down(ev("pointerdown", 200, 200));
    map._move(ev("pointermove", 250, 250));
    delete map.floor.dots;
    map._move(ev("pointermove", 300, 300));
    map._up(ev("pointerup", 300, 300));
    map._drag = { kind: "item", hit: { kind: "dot", index: 0 }, moved: true, origin: [{ x: 1, y: 1 }] };
    map.cancelDrag();
    assert.deepEqual(map._itemPoints({ kind: "dot", index: 0 }), []);
  });
});

test("a layer with a field of the wrong type is left out and warned about once", () => {
  const throwing = () => { throw new Error("no"); };
  const wrong = [
    { modes: "edit" }, { list: 3 }, { kind: {} }, { hit: true }, { place: 1 }, { radius: 10 }, { itemId: "id" },
    { toggle: "dots" }, { toggle: { option: "dots" } }, { toggle: { label: "Dots" } }, { toggle: { get option() { return throwing(); }, label: "Dots" } },
  ];
  withLayers(wrong.map((w, i) => dots({ id: `w${i}`, kind: `w${i}`, ...w })), (warnings) => {
    const map = mapOf("view");
    map.draw();
    map.draw();
    assert.deepEqual(slot("layers").filter((l) => l.id.startsWith("w")), []);
    assert.equal(warnings.length, wrong.length);
  });
  const getters = ["modes", "list", "kind", "hit", "toggle", "place"].map((key, i) =>
    Object.defineProperty(dots({ id: `g${i}`, kind: `g${i}` }), key, { get: throwing, enumerable: true }));
  withLayers(getters, () => {
    const map = mapOf("view");
    map.draw();
    map.hitTest({ x: 1, y: 1 });
  });
});

test("a floor without an image is sized to every layer's points", () => {
  withLayers([dots()], () => {
    const map = mapOf("view", {
      name: "F", dots: [{ cords: { x: 2000, y: 1000 } }, { cords: { x: Infinity, y: 5 } }, { cords: { x: 9999 } }, null],
      radars: [{ cords: { x: 100, y: 100 } }],
    });
    assert.deepEqual(map._mapSize(), { w: 2100, h: 1050 });
  });
});

test("the map redraws when an add-on arrives, until it is destroyed", () => {
  const listeners = new Set();
  Object.assign(globalThis.window, { addEventListener: (t, f) => t === "sextant-addons" && listeners.add(f), removeEventListener: (t, f) => listeners.delete(f) });
  const map = new SextantMap(canvas(), {});
  let redraws = 0;
  map.invalidate = () => redraws++;
  listeners.forEach((f) => f());
  assert.equal(redraws, 1);
  map.destroy();
  assert.equal(listeners.size, 0);
});

/** An add-on layer on the list "cameras", on a floor with these items. */
function cameras(more, items = [{ id: "b", cords: { x: 200, y: 200 } }, { id: "a", cords: { x: 100, y: 200 } }]) {
  return (fn) => withLayers([{ id: "cams", list: "cameras", kind: "camera", radius: () => 10, itemId: (c) => c.id, draw() {}, ...more }],
    (warnings) => { const floor = { name: "F", scale: 100, zones: [], cameras: items }; fn(mapOf("edit", floor), floor, warnings); });
}

test("a layer that sorts or shortens its items does not reorder the draft", () => {
  cameras({ draw: (ctx, m) => { m.items.sort((a, b) => a.id.localeCompare(b.id)); m.items.shift(); } })((map, floor) => {
    map.draw();
    assert.deepEqual(floor.cameras.map((c) => c.id), ["b", "a"]);
  });
});

test("a radius that is no finite number finds nothing and stops nothing; a number as text counts", () => {
  const at = (radius, x) => { let hit; cameras({ radius })((map) => { hit = map.hitTest({ x, y: 200 }); }); return hit; };
  assert.equal(at(() => ({ valueOf() { throw new Error("boom"); } }), 200)?.kind, undefined);
  assert.equal(at(() => Infinity, 400)?.kind, undefined);
  assert.equal(at(() => "10", 205)?.kind, "camera");
});

test("a label with a wrong glyph or size is left out, and its text is made a string inside the guard", () => {
  const draw = (ctx, m) => {
    m.label("glyph", 1, 1, { glyph: "mdi:tag" });
    m.label("px", 1, 1, { px: "big" });
    m.label({ toString: () => "made" }, 1, 1);
    m.label("ok", 1, 1, { glyph: new globalThis.Path2D() });
    m.label({ toString() { throw new Error("boom"); } }, 1, 1);
  };
  cameras({ draw })((map, floor, warnings) => {
    const labels = [], inner = map._label.bind(map);
    map._label = (...a) => { labels.push(a[1]); inner(...a); };
    map.draw();
    assert.deepEqual(labels.filter((t) => ["glyph", "px", "made", "ok"].includes(t)), ["made", "ok"]);
    assert.equal(warnings.length, 1);
  });
});

test("the map has no setter that only a test calls", () => {
  for (const name of ["setRadarInfo", "setRadarLive", "setRadarCalib"]) assert.equal(mapOf("edit")[name], undefined, name);
});
