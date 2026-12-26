// The lists that layers, tools, sections and the rest are drawn from (sextant-addons.js).
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { SLOTS, slot, builtin, guarded } from "../../custom_components/sextant/frontend/sextant-addons.js";

let warnings;
console.warn = (...a) => warnings.push(a);
beforeEach(() => { warnings = []; delete globalThis.sextantAddons; });

const add = (kind, ...rs) => ((globalThis.sextantAddons ||= { interface: 1, pictures: [] })[kind] ||= []).push(...rs);
const ids = (kind) => slot(kind).map((r) => r.id);
const layer = (id, more = {}) => ({ id, draw() {}, ...more });

test("an unknown kind throws", () => {
  for (const kind of ["tabs", "toString", undefined]) {
    assert.throws(() => slot(kind));
    assert.throws(() => builtin(kind, layer("x")));
  }
});

test("a missing list reads as empty", () => {
  for (const kind of SLOTS) assert.deepEqual(slot(kind), []);
  globalThis.sextantAddons = { interface: 1, pictures: [], layers: "not a list" };
  assert.deepEqual(slot("layers"), []);
});

test("a registration without its required function is skipped and warned once", () => {
  const required = { layers: ["draw"], tools: ["create"], thingsSections: ["create"], thingOptions: ["render", "read", "write"],
    roomOptions: ["render"], liveBadges: ["render"], liveDetails: ["rows"], cardBadges: ["render"] };
  assert.deepEqual(Object.keys(required), SLOTS);
  for (const [kind, fns] of Object.entries(required)) {
    const whole = { id: "whole", ...Object.fromEntries(fns.map((f) => [f, () => f])) };
    warnings = [];
    add(kind, ...fns.map((f) => ({ ...whole, id: `no-${f}`, [f]: "no" })), whole);
    assert.deepEqual(ids(kind), ["whole"]);
    slot(kind);
    assert.equal(warnings.length, fns.length);
  }
});

test("a wrong common field is skipped, and what is not an object is ignored", () => {
  add("layers", null, 7, "x", layer(""), layer(3), layer("o", { order: "1" }), layer("n", { order: NaN }), layer("a", { admin: "yes" }), layer("good"));
  assert.deepEqual(ids("layers"), ["good"]);
  assert.equal(warnings.length, 5);
});

test("the copy is frozen, has the defaults and keeps every field", () => {
  const mine = layer("a", { modes: ["live"], radius: () => 4 });
  add("layers", mine);
  const [r] = slot("layers");
  assert.ok(Object.isFrozen(r));
  assert.deepEqual([r.order, r.admin, r.modes, r.radius()], [100, false, ["live"], 4]);
  mine.order = 1;
  assert.equal(slot("layers")[0], r);
});

test("a class instance registers, and its functions keep their object", () => {
  class Layer {
    #drawn = "drawn";
    get id() { return "class"; }
    draw() { return this.#drawn; }
  }
  add("layers", new Layer(), { id: "plain", word: "mine", draw() { return this.word; } });
  assert.deepEqual(slot("layers").map((r) => r.draw()), ["drawn", "mine"]);
});

test("a later id replaces the earlier one in place", () => {
  add("layers", layer("a"), layer("b"), layer("a", { n: 2 }));
  assert.deepEqual(slot("layers").map((r) => [r.id, r.n]), [["a", 2], ["b", undefined]]);
});

test("order sorts, ties keep registration order", () => {
  add("layers", layer("c"), layer("d", { order: 100 }), layer("b", { order: 20 }), layer("a", { order: 10 }));
  assert.deepEqual(ids("layers"), ["a", "b", "c", "d"]);
});

test("a getter that throws does not stop the others", () => {
  const boom = { get() { throw new Error("boom"); }, enumerable: true };
  const broken = ["id", "draw", "order", "admin"].map((key) => Object.defineProperty(layer(key), key, boom));
  add("layers", ...broken, Object.defineProperty(layer("extra"), "toggle", boom), layer("good"));
  assert.deepEqual(ids("layers"), ["extra", "good"]);
  slot("layers");
  assert.equal(warnings.length, 5);
});

test("an add-on replaces a built-in of the same id", () => {
  builtin("tools", { id: "radar", order: 2, create: () => "core" });
  builtin("tools", { id: "ap", order: 1, create: () => "core" });
  add("tools", { id: "radar", order: 2, create: () => "add-on" });
  assert.deepEqual(slot("tools").map((r) => [r.id, r.create()]), [["ap", "core"], ["radar", "add-on"]]);
});

test("guarded returns the fallback and warns once", () => {
  add("layers", layer("a"));
  const [r] = slot("layers");
  const fail = () => { throw new Error("boom"); };
  assert.equal(guarded(r, "draw", () => 1, 2), 1);
  assert.equal(guarded(r, "draw", fail, 2), 2);
  assert.equal(guarded(r, "draw", fail, 3), 3);
  assert.equal(warnings.length, 1);
  guarded(r, "radius", fail);
  assert.equal(warnings.length, 2);
});

test("a replacement without an order keeps the earlier one's", () => {
  add("layers", layer("a", { order: 10 }), layer("b", { order: 20 }), layer("a", { n: 2 }), layer("a", { n: 3 }));
  assert.deepEqual(slot("layers").map((r) => [r.id, r.order, r.n]), [["a", 10, 3], ["b", 20, undefined]]);
  assert.equal(slot("layers")[0], slot("layers")[0], "one object for as long as nothing changes");
});

test("a tool whose kind is one of the editor's own selection kinds is left out and warned about", () => {
  add("tools", ...["receiver", "zone", "subzone", "pin", "remark"].map((kind) => ({ id: `t-${kind}`, kind, create() {} })), { id: "ok", kind: "camera", create() {} });
  assert.deepEqual(ids("tools"), ["ap", "radar", "ok"]);
  assert.deepEqual(ids("tools"), ["ap", "radar", "ok"]);
  assert.equal(warnings.length, 5);
});
