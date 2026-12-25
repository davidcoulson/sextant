// The panel tabs an add-on registers (sextant-addons.js). Its picture resolvers are tested in where.test.mjs.
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import { tabs, panelTabs, allowed, shown, tabTag, said } from "../../custom_components/sextant/frontend/sextant-addons.js";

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
  assert.deepEqual(panelTabs(CORE).addon.get("calibration"), later);
});

test("a tab's fields are read once, into a plain copy that is the same one each time", () => {
  let reads = 0;
  const flaky = {};
  for (const [key, value] of Object.entries(tab({ label: "Once" }))) {
    let read = false;   // a getter that answers once and throws after that
    Object.defineProperty(flaky, key, { enumerable: true, get() { reads++; if (read) throw new Error(key); read = true; return value; } });
  }
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [flaky] };
  const [first] = tabs();
  assert.equal(first.label, "Once");
  assert.deepEqual(panelTabs(CORE).modes.at(-1), ["calibration", "Once", "mdi:new"]);
  assert.equal(tabs()[0], first);
  assert.equal(reads, 7);
  assert.ok(Object.isFrozen(first) && first !== flaky);
});

test("an admin-only tab in the place of Live is not what a user who is no administrator gets", () => {
  const tables = panelTabs(CORE, [tab({ id: "live", label: "Lab" })]);
  assert.deepEqual(allowed(tables, true).map(([id]) => id), ["live", "proxies", "calibration"]);
  assert.deepEqual(allowed(tables, false), []);
  assert.equal(shown("live", allowed(tables, true)), "live");
  assert.equal(shown("live", allowed(tables, false)), null);   // nothing this user may see: no page, not the tab

  const open = panelTabs({ ...CORE, modes: [...CORE.modes, ["occupancy", "Occupancy", "i4"]] }, [tab({ id: "live" })]);
  assert.equal(shown("live", allowed(open, false)), "occupancy");
  assert.equal(shown("calibration", allowed(open, false)), "occupancy");
  // With no add-on: the page asked for, or Live.
  assert.equal(shown("proxies", allowed(CORE, true)), "proxies");
  assert.equal(shown("proxies", allowed(CORE, false)), "live");
  assert.equal(shown("gone", allowed(CORE, true)), "live");
});

test("a tab that failed to load is asked again at its next opening, and one that loaded is not", async () => {
  const thrown = [Object.create(null), new Error("no network"), undefined];
  let asked = 0;
  const flaky = tab({ load: async () => { if (asked++ < thrown.length) throw thrown[asked - 1]; return "x-tab"; } });
  for (const err of thrown) {
    const got = await tabTag(flaky, {}, () => true).then(() => assert.fail("loaded"), (e) => e);
    assert.equal(got, err);
    assert.equal(typeof said(got), "string");
  }
  assert.equal(await tabTag(flaky, {}, () => true), "x-tab");
  assert.equal(await tabTag(flaky, {}, () => true), "x-tab");
  assert.equal(asked, 4);

  const undefinedYet = tab({ load: () => "x-later" });
  await assert.rejects(tabTag(undefinedYet, {}, () => false), /no element is defined as x-later/);
  assert.equal(await tabTag(undefinedYet, {}, () => true), "x-later");
  for (const answer of [5, "", null, Object.create(null)]) await assert.rejects(tabTag(tab({ load: () => answer }), {}, () => true));
});

test("an error is said as text whatever was thrown", () => {
  assert.equal(said(new Error("no network")), "no network");
  assert.equal(said("plain"), "plain");
  for (const odd of [Object.create(null), { get message() { throw new Error("x"); } }, undefined, Symbol("s")]) {
    assert.ok(said(odd).length > 0);
  }
});
