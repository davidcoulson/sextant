// The Calibration tab: how it registers, and its page, alone and beside the core's own.
import { test, beforeEach, mock } from "node:test";
import assert from "node:assert/strict";
import { readFileSync } from "node:fs";
import { pageState, register, tab, worse } from "../../custom_components/sextant_calibration/frontend/calibration-model.js";

const CORE = new URL("../../../../custom_components/sextant/frontend/", import.meta.url);
const MINE = new URL("../../custom_components/sextant_calibration/frontend/", import.meta.url);

// Enough of a browser to define the elements and call their methods: nothing is drawn.
globalThis.HTMLElement = class extends EventTarget {};
globalThis.document = Object.assign(new EventTarget(), { createTreeWalker: () => ({}), createComment: () => ({}), visibilityState: "visible" });
globalThis.window = new EventTarget();
const defined = new Map();
globalThis.customElements = {
  get: (name) => defined.get(name),
  define(name, cls) { if (defined.has(name)) throw new Error(`${name} is already defined`); defined.set(name, cls); },
};
const lit = await import(new URL("lit.js", CORE)), ui = await import(new URL("sextant-ui.js", CORE));
const { panelTabs, tabTag, tabs } = await import(new URL("sextant-addons.js", CORE));

let told;
beforeEach(() => {
  delete globalThis.sextantAddons;
  told = 0;
  globalThis.window = new EventTarget();
  window.addEventListener("sextant-addons", () => { told++; });
});

test("a solve the self-test does not confirm is worse", () => {
  assert.equal(worse({ selftest: { none_m: 1.0, current_m: 0.8, new_m: 0.9 } }), true);
  assert.equal(worse({ selftest: { none_m: 1.0, current_m: null, new_m: 0.9 } }), false);
  assert.equal(worse({ selftest: { none_m: 1.0, current_m: null, new_m: 0.9 }, error_factor_before: 1.2, error_factor_after: 1.3 }), false);
  assert.equal(worse({ error_factor_before: 1.2, error_factor_after: 1.3 }), true);
  assert.equal(worse({ error_factor_before: 1.3, error_factor_after: 1.2 }), false);
  assert.equal(worse(undefined), false);
});

test("what the page holds outlives its element, and an answer that comes late reaches the element shown by then", () => {
  const kept = pageState(), first = {}, second = {};
  kept.show(first);
  assert.deepEqual(first, { _cal: null, _busy: null, _calDuration: 600, _down: null });
  kept.set(first, { _calDuration: 1800 });
  kept.set(first, { _busy: "solve" });
  kept.hide(first);
  kept.show(second);
  assert.deepEqual(second, { _cal: null, _busy: "solve", _calDuration: 1800, _down: null });
  kept.set(first, { _busy: null, _cal: IDLE });   // the first one's solve is done
  assert.deepEqual(second, { _cal: IDLE, _busy: null, _calDuration: 1800, _down: null });
  kept.set(second, { _calDuration: 60 });
  assert.equal(first._calDuration, 1800);
});

test("a poll's answer is dropped once a later request's is shown, and a failed one is said until the next that succeeds", () => {
  const kept = pageState(), closed = {}, el = {}, later = { ...IDLE, mode: "auto" };
  kept.show(el);
  const poll = kept.ask(), act = kept.ask();   // the poll was sent by an element that has closed since
  kept.answer(el, act, later);
  kept.answer(closed, poll, IDLE, true);
  kept.down(closed, poll, "too late to matter");
  assert.deepEqual([el._cal, el._down], [later, null]);
  const first = kept.ask(), second = kept.ask();
  kept.answer(el, first, IDLE);   // an action's own answer is the state when it ended: never dropped
  assert.equal(el._cal, IDLE);
  kept.down(el, second, "Sextant Calibration is not running");
  assert.deepEqual([el._cal, el._down], [IDLE, "Sextant Calibration is not running"]);
  kept.answer(el, kept.ask(), later, true);
  assert.deepEqual([el._cal, el._down], [later, null]);
  const older = kept.ask(), newer = kept.ask();
  kept.down(el, newer, "refused now");
  kept.answer(el, older, IDLE, true);   // sent before the refused one: it does not say all is well
  assert.deepEqual([el._cal, el._down], [later, "refused now"]);
});

test("the buttons stay busy until every action sent has ended", () => {
  const kept = pageState(), el = {};
  kept.show(el);
  kept.busy(el, "solve");
  kept.busy(el, "auto");
  kept.idle(el);
  assert.equal(el._busy, "auto");
  kept.idle(el);
  assert.equal(el._busy, null);
});

test("what an action has to tell goes through its element, else the one shown now, else the next one shown", () => {
  const kept = pageState(), first = {}, second = {}, told = [];
  const tell = (what) => (el) => told.push([what, el]);
  kept.show(first);
  kept.tell(first, tell("a"));
  kept.hide(first);
  kept.tell(first, tell("b"));   // nobody to tell: kept
  kept.tell(first, tell("c"));
  assert.deepEqual(told, [["a", first]]);
  kept.show(second);
  kept.tell(first, tell("d"));
  kept.hide(second);
  kept.show(first);   // nothing is told twice
  assert.deepEqual(told, [["a", first], ["b", second], ["c", second], ["d", second]]);
});

test("a row stays as it was put, until picking a floor opens or closes it", () => {
  const { isOpen, putRow } = pageState();
  assert.deepEqual([isOpen("Ground", true), isOpen("Second", false)], [true, false]);
  putRow("Ground", true, false);
  putRow("Second", false, true);
  assert.deepEqual([isOpen("Ground", true), isOpen("Second", false)], [false, true]);
  assert.deepEqual([isOpen("Ground", false), isOpen("Second", true)], [false, true]);   // Second is picked
  assert.deepEqual([isOpen("Ground", true), isOpen("Second", false)], [false, true]);   // and Ground again
});

test("registering twice leaves one tab, the later one", () => {
  const before = { id: "before" }, after = { id: "after" }, again = { ...tab };
  globalThis.sextantAddons = { interface: 1, pictures: [], tabs: [null, before] };
  register(tab);
  globalThis.sextantAddons.tabs.push(after);
  register(again);
  const made = globalThis.sextantAddons.tabs;
  assert.equal(made.length, 4);
  [null, before, again, after].forEach((t, i) => assert.equal(made[i], t));
  assert.equal(told, 2);   // the panel looks again
});

test("a missing or malformed add-ons global does not throw", () => {
  register(tab);
  assert.deepEqual(globalThis.sextantAddons, { interface: 1, pictures: [], tabs: [tab] });
  const older = globalThis.sextantAddons = { interface: 1, pictures: [] };   // made by an add-on from before tabs
  register(tab);
  assert.deepEqual(older, { interface: 1, pictures: [], tabs: [tab] });
  const odd = globalThis.sextantAddons = { tabs: {} };
  register(tab);
  assert.deepEqual(odd, { tabs: {} });
  const warn = mock.method(console, "warn", () => {});
  try {
    globalThis.sextantAddons = "text";
    register(tab);
    assert.equal(globalThis.sextantAddons, "text");
    assert.equal(warn.mock.callCount(), 1);
  } finally { warn.mock.restore(); }
});

test("the tab says where it goes", () => {
  assert.deepEqual([tab.id, tab.admin, tab.setup, tab.floors], ["calibration", true, true, true]);
  assert.deepEqual([tab.label, tab.icon], ["Calibration", "mdi:tune-vertical"]);
});

test("every page loads only the entry and the model, and the page's code takes nothing from the core itself", async () => {
  const imports = (name) => [...readFileSync(new URL(name, MINE), "utf8").matchAll(/^import .*from "(.*)";$|\bimport\("(.*)"\)|^import "(.*)";$/gm)].map((m) => m[1] ?? m[2] ?? m[3]);
  assert.deepEqual(imports("sextant-calibration.js"), ["./calibration-model.js"]);
  assert.deepEqual(imports("calibration-model.js"), ["./calibration-tab.js"]);   // in load, when the tab is opened
  assert.deepEqual(imports("calibration-tab.js"), ["./calibration-model.js"]);
  await import(new URL("sextant-calibration.js", MINE));
  assert.deepEqual(globalThis.sextantAddons.tabs, [tab]);
  assert.equal(defined.has("sextant-calibration-tab"), false);
});

test("the core's panel shows it in place of its own, and loads its element once", async () => {
  register(tab);
  const core = { modes: [["live", "Live", "i"], ["calibration", "Core's", "i"]], setup: ["calibration"], floors: new Set(), admin: new Set() };
  const shown = panelTabs(core);
  assert.deepEqual(shown.modes, [["live", "Live", "i"], ["calibration", "Calibration", "mdi:tune-vertical"]]);
  assert.ok(shown.floors.has("calibration") && shown.admin.has("calibration") && shown.setup.includes("calibration"));
  assert.equal(await tabTag(tabs()[0], { lit, ui }), "sextant-calibration-tab");
  const element = defined.get("sextant-calibration-tab");
  assert.equal(await tab.load({ lit, ui }), "sextant-calibration-tab");   // a second version of the module on the page
  assert.equal(defined.get("sextant-calibration-tab"), element);
});

const DATA = { layout: { floor: [{ name: "Ground", receivers: [] }, { name: "Second", receivers: [] }] } };
const RESULT = { pairs_used: 20, error_factor_before: 1.3, error_factor_after: 1.1, receivers: { a: 0.9, b: 1.4 }, rx_bias_db_equident: { a: 1, b: -2 },
  low_confidence: ["b"], missing_no_data: ["c"], missing_unmatched: ["d"] };
const BAD = { ...RESULT, error_factor_after: 1.5, selftest: { none_m: 1, current_m: 0.8, new_m: 0.9, truth: { marks: 4, none_m: 2, current_m: 1, new_m: 1.5 } } };
const SOLVED = (result) => ({ ...IDLE, results: { Ground: result }, appliable: ["Ground"] });
const IDLE = { state: "idle", mode: "off", pair_counts: { "a|b": 3 }, receiver_count: 2, results: {}, floor: "Second" };

/** A page with stand-ins for what draws or asks: its buttons by label, what it sent and said, and the answers to give. */
async function page({ cal = IDLE, floor = "Ground", answer = {}, confirmed = true } = {}) {
  const { define } = await import(new URL("calibration-tab.js", MINE));
  const seen = { sent: [], said: [], asked: [], events: [] };
  let buttons = {};
  defined.delete("sextant-calibration-tab");
  const Page = defined.get(define({ lit, ui: {
    ...ui,
    uiButton: (b) => { buttons[b.label] = b; return ""; },
    uiSwitch: (b) => { buttons[b.label] = b; return ""; },
    uiField: (b) => { buttons[b.label] = b; return ""; },
    toast: (host, text) => seen.said.push(text),
    confirmAsync: async (text) => { seen.asked.push(text); return confirmed; },
  } }));
  Page.prototype.createRenderRoot = () => ({ querySelector: () => null });
  Page.prototype.performUpdate = () => {};
  const make = () => Object.assign(new Page(), { data: DATA, floor, hass: { callWS: async (m) => { seen.sent.push(m); return m.type.endsWith("/status") ? cal : { ...cal, ...answer }; } } });
  const el = make();
  el.addEventListener("layout-changed", (e) => seen.events.push([e.bubbles, e.composed]));
  Object.assign(seen, { el, make });
  seen.buttons = () => { buttons = {}; seen.el.render(); return buttons; };
  return seen;
}
/** What a render draws, as text: no event handlers, and no indentation. */
const drawnText = (v) => (Array.isArray(v) ? v.map(drawnText).join("") : v?.strings ? v.strings.map((s, i) => s + drawnText(v.values[i])).join("")
  : ["undefined", "function"].includes(typeof v) ? "" : String(v)).replace(/ @\w+=/g, "").replace(/\s+/g, " ");
/** The first floor's row, as a render draws it: whether it is open, and the user's own click on it. */
const row = (el) => {
  const find = (v) => (Array.isArray(v) ? v.map(find).find(Boolean) : v?.strings?.[0].startsWith("<details") ? v : v?.values && find(v.values));
  const [open, toggled] = find(el.render()).values;
  return { open, put: (to) => toggled({ target: { open: to } }) };
};
/** Run with the page open, as the panel shows it: what an action says goes through an element that is shown. */
async function opened(p, run) {
  mock.timers.enable({ apis: ["setInterval"] });
  try {
    p.el.connectedCallback();
    await settle();
    await run();
  } finally { p.el.disconnectedCallback(); mock.timers.reset(); }
}
const settle = () => new Promise((done) => { setImmediate(done); });
const STATUS = { type: "sextant/calibration/status" };
const action = (name, extra) => ({ type: "sextant/calibration/action", action: name, ...extra });

test("the status is asked when the page opens, then every 10 s while it is visible, until it closes", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  try {
    const { el, sent } = await page();
    el.connectedCallback();
    await settle();
    assert.deepEqual(sent, [STATUS]);
    assert.match(drawnText(el.render()), /pairs sampled/);
    mock.timers.tick(10000);
    assert.equal(sent.length, 2);
    document.visibilityState = "hidden";
    mock.timers.tick(20000);
    document.dispatchEvent(new Event("visibilitychange"));
    assert.equal(sent.length, 2);
    document.visibilityState = "visible";
    document.dispatchEvent(new Event("visibilitychange"));
    assert.equal(sent.length, 3);
    await settle();
    el.hass = { callWS: async () => { throw new Error("gone"); } };
    mock.timers.tick(10000);
    await settle();
    assert.match(drawnText(el.render()), /pairs sampled/);   // a poll that fails keeps what is shown
    el.hass = { callWS: async (m) => { sent.push(m); } };
    el.disconnectedCallback();
    mock.timers.tick(20000);
    document.dispatchEvent(new Event("visibilitychange"));
    assert.equal(sent.length, 3);
  } finally { mock.timers.reset(); document.visibilityState = "visible"; }
});

test("each control sends its action for the floor picked in the header", async () => {
  const p = await page({ cal: SOLVED(RESULT), answer: { applied: 2, reset: 3 } });
  await opened(p, async () => {
  p.sent.length = 0;
  p.buttons()["Duration (s)"].onChange("120");
  for (const label of ["Start run", "Cancel", "Solve now", "Apply corrections", "Reset"]) { p.buttons()[label].onClick(); await settle(); }
  p.buttons()["Auto calibration"].onChange(true);
  await settle();
  assert.deepEqual(p.sent, [action("start", { floor: "Ground", duration: 120 }), action("cancel"), action("solve", { floor: "Ground" }),
    action("apply", { floor: "Ground" }), action("reset", { floor: "Ground" }), action("auto", { enabled: true })]);
  assert.deepEqual(p.said, ["Applied corrections to 2 proxy(ies)", "Reset 3 proxy(ies)"]);
  assert.deepEqual(p.asked, ["Reset corrections on Ground?"]);
  assert.deepEqual(p.events, [[true, true], [true, true]]);   // out of the panel's wrapper, for the apply and the reset only
  });
});

test("coming back to the tab finds it as it was left: the duration, a solve still running, the status, the rows", async () => {
  mock.timers.enable({ apis: ["setInterval"] });
  try {
    const p = await page({ cal: { ...IDLE, results: { Ground: RESULT } } });
    p.el.connectedCallback();
    await settle();
    p.buttons()["Duration (s)"].onChange("1800");
    let solved;
    p.el.hass = { callWS: () => new Promise((done) => { solved = done; }) };
    p.buttons()["Solve now"].onClick();
    p.el.disconnectedCallback();
    const old = p.el;
    p.el = p.make();
    p.el.connectedCallback();
    assert.match(drawnText(p.el.render()), /pairs sampled/);   // before its first poll is answered
    assert.equal(p.buttons()["Duration (s)"].value, 1800);
    assert.equal(p.buttons()["Start run"].disabled, true);
    await settle();
    assert.equal(p.buttons()["Solve now"].disabled, true);
    row(old).put(false);
    assert.equal(row(p.el).open, false);
    solved({ ...IDLE, results: { Ground: BAD } });
    await settle();
    assert.equal(p.buttons()["Start run"].disabled, false);
    assert.ok(p.buttons()["Apply anyway"]);   // the solve's own answer
    p.sent.length = 0;
    p.buttons()["Start run"].onClick();
    await settle();
    assert.deepEqual(p.sent, [action("start", { floor: "Ground", duration: 1800 })]);
    p.el.disconnectedCallback();
  } finally { mock.timers.reset(); }
});

test("a refused action is said, changes nothing, and frees the buttons", async () => {
  const p = await page({ cal: SOLVED(RESULT) });
  await opened(p, async () => {
  p.el.hass = { callWS: async () => { throw new Error("no such floor"); } };
  p.buttons()["Apply corrections"].onClick();
  assert.equal(p.buttons()["Apply corrections"].disabled, true);
  await settle();
  assert.deepEqual([p.said, p.events], [["no such floor"], []]);
  assert.equal(p.buttons()["Apply corrections"].disabled, false);
  // The switch moved by itself at the click, and the status did not: it is put back.
  const drawn = { checked: true };
  p.el.renderRoot = { querySelector: () => drawn };
  p.buttons()["Auto calibration"].onChange(true);
  await settle();
  assert.equal(drawn.checked, false);
  });
});

test("only a result the status offers can be applied", async () => {
  const p = await page({ cal: { ...SOLVED(RESULT), appliable: [] } });
  await p.el._poll();
  const apply = p.buttons()["Apply corrections"];
  assert.equal(apply.disabled, true);
  assert.match(apply.title, /applied already.*Solve again/);
  assert.match(drawnText(p.el.render()), /Ground: 20 pairs/);   // still shown
});

test("a status that does not say which results can be applied leaves Apply to the result alone", async () => {
  const { appliable, ...older } = SOLVED(RESULT);   // an older add-on's, or the core's own once the add-on is removed
  const p = await page({ cal: older });
  await p.el._poll();
  assert.deepEqual([appliable, p.buttons()["Apply corrections"].disabled], [["Ground"], false]);
});

test("an apply that ends after the tab was left still says so and still tells the panel", async () => {
  for (const back of ["before", "after"]) {
    const p = await page({ cal: SOLVED(RESULT) });
    p.el.connectedCallback();
    await settle();
    let applied;
    p.el.hass = { callWS: () => new Promise((done) => { applied = done; }) };
    p.buttons()["Apply corrections"].onClick();
    p.el.disconnectedCallback();
    const old = p.el, events = [];
    const open = () => {
      p.el = p.make();
      p.el.addEventListener("layout-changed", () => events.push(p.el));
      p.el.connectedCallback();
    };
    if (back === "before") open();
    applied({ ...IDLE, applied: 2 });
    await settle();
    if (back === "after") { assert.deepEqual([p.said, events], [[], []]); open(); }
    assert.deepEqual(p.said, ["Applied corrections to 2 proxy(ies)"]);
    assert.deepEqual([events, p.events], [[p.el], []]);   // through the element that is shown, not the one that closed
    assert.equal(old._cal.applied, 2);
    p.el.disconnectedCallback();
  }
});

test("a poll answered late, from a tab that was closed, does not put the old status back", async () => {
  const p = await page();
  let polled;
  p.el.hass = { callWS: () => new Promise((done) => { polled = done; }) };
  p.el.connectedCallback();
  p.el.disconnectedCallback();
  p.el = p.make();   // its own poll and a solve are answered first
  p.el.connectedCallback();
  await settle();
  p.buttons()["Solve now"].onClick();
  await settle();
  polled({ ...IDLE, error: "from before" });
  await settle();
  assert.doesNotMatch(drawnText(p.el.render()), /from before/);
  p.el.disconnectedCallback();
});

test("a status that is refused says not available and why, disables the controls, and the next one that succeeds recovers", async () => {
  const p = await page({ cal: SOLVED(RESULT) });
  const works = p.el.hass;
  p.el.hass = { callWS: async () => { throw new Error("Sextant Calibration is not running"); } };
  await p.el._poll();
  assert.match(drawnText(p.el.render()), /Calibration is not available: Sextant Calibration is not running/);
  assert.doesNotMatch(drawnText(p.el.render()), /Loading/);
  p.el.hass = works;
  await p.el._poll();
  const labels = ["Start run", "Cancel", "Solve now", "Apply corrections", "Reset", "Auto calibration"];
  assert.deepEqual(labels.map((l) => p.buttons()[l].disabled), [false, false, false, false, false, false]);
  p.el.hass = { callWS: async () => { throw new Error("Sextant Calibration is not running"); } };
  await p.el._poll();
  assert.match(drawnText(p.el.render()), /Calibration is not available: Sextant Calibration is not running.*pairs sampled/);
  assert.deepEqual(labels.map((l) => p.buttons()[l].disabled), [true, true, true, true, true, true]);
  p.el.hass = works;
  await p.el._poll();
  assert.doesNotMatch(drawnText(p.el.render()), /not available/);
  assert.equal(p.buttons()["Start run"].disabled, false);
});

test("a solve that is worse is applied only after a yes, and a reset too", async () => {
  for (const confirmed of [false, true]) {
    const p = await page({ cal: SOLVED(BAD), confirmed });
    await p.el._poll();
    p.sent.length = 0;
    p.buttons()["Apply anyway"].onClick();
    await settle();
    p.buttons().Reset.onClick();
    await settle();
    assert.equal(p.asked.length, 2);
    assert.deepEqual(p.sent.map((m) => m.action), confirmed ? ["apply", "reset"] : []);
  }
});

test("without a floor picked it is the run's floor, else the layout's first", async () => {
  const p = await page({ floor: null });
  p.buttons();
  assert.equal(p.el._calFloor, "Ground");
  await p.el._poll();
  assert.equal(p.el._calFloor, "Second");
});

// The core still has its own page: the two must agree until it drops it (then this test goes with it).
test("the page is the core's own, in every state", async () => {
  await import(new URL("sextant-health.js", CORE));
  const theirs = defined.get("sextant-health");
  defined.delete("sextant-calibration-tab");
  const mine = defined.get(await tab.load({ lit, ui }));
  const now = Date.now() / 1000;
  mock.timers.enable({ apis: ["Date"], now: now * 1000 });
  try {
    const drawn = (Page, cal, floor, busy) => drawnText(Object.assign(Object.create(Page.prototype, Object.fromEntries(
      ["hass", "data", "floor", "section", "_cal", "_busy", "_calDuration"].map((k) => [k, { writable: true }]))),
    { hass: {}, data: DATA, floor, section: "calibration", _cal: cal, _busy: busy, _calDuration: 600 }).render());
    const decided = (action) => ({ auto_decisions: { Ground: { action, reason: "why" } } });
    const states = [null, IDLE, { ...IDLE, error: "it broke" }, { ...IDLE, state: "sampling", seconds_left: 90 },
      { ...IDLE, mode: "auto", state: "sampling", started_at: now - 60, first_solve_after: 600 },
      { ...IDLE, mode: "auto", started_at: now - 9000, last_solved_at: now - 60, results: { Ground: BAD, Second: RESULT }, ...decided("apply") },
      { ...IDLE, results: { Ground: RESULT }, ...decided("revert") }, { ...IDLE, results: { Ground: BAD }, ...decided("hold") }];
    for (const cal of states) for (const floor of ["Ground", "Second", null]) for (const busy of [null, "solve"]) {
      // The add-on's own: it offers Apply only for the results its status lists. The core's page offers it for any.
      assert.equal(drawn(mine, cal && { ...cal, appliable: Object.keys(cal.results) }, floor, busy), drawn(theirs, cal, floor, busy));
    }
    assert.match(drawn(mine, states[5], "Ground", null), /would not help/);
  } finally { mock.timers.reset(); }
});
