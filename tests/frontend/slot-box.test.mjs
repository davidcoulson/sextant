// The element an add-on's templates are drawn in (sextant-addon-box.js): what throws while Lit draws it stays inside.
// Run: node --test tests/frontend/*.test.mjs
import { elements, Node } from "./fixtures/fake-dom.js";
import { test } from "node:test";
import assert from "node:assert/strict";

const FRONTEND = "../../custom_components/sextant/frontend/";
const lit = await import(`${FRONTEND}lit.js`);
const { builtin, slot, drawn } = await import(`${FRONTEND}sextant-addons.js`);
await import(`${FRONTEND}sextant-addon-box.js`);

const warnings = [];
console.warn = (...a) => warnings.push(a.join(" "));

const boom = lit.directive(class extends lit.Directive { render() { throw new Error("while drawn"); } });
const registration = { id: "mine", render() {} };
const box = () => new (elements.get("sextant-addon-box"))();
const give = (el, value) => { el.draw = { registration, what: "render", value }; };

test("what throws while Lit draws it is caught and reported once, and the next good answer is drawn", () => {
  const el = box();
  give(el, ["one"]);
  assert.equal(el.textContent, "one");
  assert.doesNotThrow(() => give(el, ["half", boom()]));
  assert.equal(el.textContent, "", "nothing half drawn is left");
  give(el, boom());
  assert.equal(warnings.length, 1);
  assert.match(warnings[0], /mine: render/);
  give(el, ["two"]);
  assert.equal(el.textContent, "two");
});

test("good answers are drawn into the same nodes, so focus and what was typed stay", () => {
  const el = box(), typed = new Node("typed");
  give(el, typed);
  const [content] = el.childNodes;
  give(el, typed);
  assert.equal(el.childNodes[0], content);
  assert.equal(typed.parentNode, content);
  assert.equal(el.style.display, "contents");
  assert.equal(content.style.display, "contents");
});

test("only an add-on's object goes in a box: text, nothing and a built-in's go in as they are", () => {
  builtin("roomOptions", { id: "core", render() {} });
  globalThis.sextantAddons = { interface: 1, pictures: [], roomOptions: [{ id: "added", render() {} }] };
  const [core, added] = slot("roomOptions");
  const template = lit.html`x`;
  assert.equal(drawn(core, "render", template), template);
  for (const value of ["text", 3, null, undefined, false, lit.nothing]) assert.equal(drawn(added, "render", value), value);
  const boxed = drawn(added, "render", template);
  assert.notEqual(boxed, template);
  assert.equal(boxed.values[0].value, template);
});
