// The panel tabs an add-on registers (sextant-addons.js). Its picture resolvers are tested in where.test.mjs.
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import { tabs, panelTabs } from "../../custom_components/sextant/frontend/sextant-addons.js";

const CORE = { modes: [["live", "Live", "i1"], ["proxies", "Proxies", "i2"], ["calibration", "Calibration", "i3"]],
  setup: ["proxies", "calibration"], floors: new Set(["live", "calibration"]), admin: new Set(["proxies", "calibration"]) };
const tab = (over = {}) => ({ id: "calibration", label: "Calibration", icon: "mdi:new", admin: true, setup: true, floors: true, load: () => "x-tab", ...over });
const isCore = () => assert.deepEqual(panelTabs(CORE), { ...CORE, addon: new Map() });
afterEach(() => { delete globalThis.sextantAddons; });

test("an add-on's tab takes the place of the core's tab of that id", () => {
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [tab()] };
  const got = panelTabs(CORE);
  assert.deepEqual(got.modes, [["live", "Live", "i1"], ["proxies", "Proxies", "i2"], ["calibration", "Calibration", "mdi:new"]]);
  assert.equal(got.addon.get("calibration").load(), "x-tab");
});

test("a tab in a core tab's place says itself where it is and who sees it", () => {
  const got = panelTabs(CORE, [tab({ admin: false, setup: false, floors: false })]);
  assert.deepEqual([got.setup, got.floors, got.admin], [["proxies"], new Set(["live"]), new Set(["proxies"])]);
  isCore();   // and the core's own tables are left as they were
});

test("a new tab goes after the core's, behind Setup only when it says so", () => {
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [tab({ id: "lab", label: "Lab", setup: false, floors: false, admin: false })] };
  const got = panelTabs(CORE);
  assert.deepEqual(got.modes.map(([id]) => id), ["live", "proxies", "calibration", "lab"]);
  assert.ok(!got.setup.includes("lab") && !got.floors.has("lab") && !got.admin.has("lab"));
  const behind = panelTabs(CORE, [tab({ id: "lab" })]);
  assert.ok(behind.setup.includes("lab") && behind.floors.has("lab") && behind.admin.has("lab"));
});

test("with no tab, or the global an older add-on made, the tables are the core's", () => {
  isCore();
  globalThis.sextantAddons = { interface: 1, pictures: [] };
  isCore();
});

test("a malformed tab or global is skipped, never thrown", () => {
  const none = () => { assert.deepEqual(tabs(), []); isCore(); };
  const bad = [null, 5, { id: 1 }, { id: "a", label: "A" }, tab({ load: "no" }), tab({ id: "" }), tab({ admin: undefined }),
    { ...tab(), get label() { throw new Error("x"); } }];
  for (const made of [5, { tabs: "x" }, { tabs: {} }, { tabs: bad }, { get tabs() { throw new Error("x"); } }]) {
    globalThis.sextantAddons = made;
    none();
  }
  Object.defineProperty(globalThis, "sextantAddons", { get() { throw new Error("x"); }, configurable: true });
  none();
});

test("an add-on's tab cannot take the id of the Setup button", () => {
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [tab({ id: "setup" })] };
  assert.deepEqual(tabs(), []);
});

test("the later of two tabs with one id is the one used", () => {
  const later = tab({ label: "Later" });
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [tab(), later] };
  assert.deepEqual(tabs(), [later]);
  assert.equal(panelTabs(CORE).addon.get("calibration"), later);
});
