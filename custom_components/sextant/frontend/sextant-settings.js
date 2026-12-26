// Pure: no Lit, so it loads in node tests. What the pages do with the thingsSections, thingOptions and roomOptions
// lists (sextant-addons.js). Nothing here throws for an add-on's mistake.
import { slot, guarded } from "./sextant-addons.js";

const forMe = (kind, isAdmin) => slot(kind).filter((r) => isAdmin || !r.admin);

/** What fn answers at once, or fallback when it throws or answers with a promise. */
const answer = (r, what, fn, fallback) => guarded(r, what, () => {
  const v = fn();
  if (typeof v?.then !== "function") return v;
  v.then(undefined, () => {});
  throw new Error("answered with a promise");
}, fallback);

/** Call what may be async: a rejection is reported too. */
const run = (r, what, fn) => guarded(r, what, () => {
  fn()?.then?.(undefined, (err) => guarded(r, what, () => { throw err; }));
});

const applies = (r, on) => !!answer(r, "applies", () => !r.applies || r.applies(on), false);

/** The Things page's sections: one instance for each registration drawn. Detaching the page only pauses them, so
 * that what was picked in one is still there when it is attached again. */
export class Sections {
  constructor(context) {
    this.context = context;
    this.made = new Map();
    this.ready = false;        // the page has loaded them: a section made from now on loads by itself
    this.stopped = false;      // the page is gone: nothing is made or loaded
    this.paused = new Set();   // those stop() was called on since their last load()
  }

  sync(isAdmin) {
    const wanted = forMe("thingsSections", isAdmin);
    if (this.stopped) return wanted;
    for (const r of [...this.made.keys()]) if (!wanted.includes(r)) this.drop(r);
    for (const r of wanted) {
      if (this.made.has(r)) continue;
      this.made.set(r, answer(r, "create", () => r.create(this.context()), null));
      if (this.ready) this.loadOne(r);
    }
    return wanted;
  }

  loadOne(r) {
    const section = this.made.get(r);
    this.paused.delete(r);
    if (section) run(r, "load", () => section.load());
  }

  /** Load or reload every section. */
  load(isAdmin) {
    if (this.stopped) return;
    const had = this.ready ? [...this.made.keys()] : null;   // once ready, sync has loaded the new ones
    for (const r of this.sync(isAdmin)) if (!had || had.includes(r)) this.loadOne(r);
    this.ready = true;
  }

  render(isAdmin) {
    return this.sync(isAdmin).map((r) => (this.made.get(r) ? answer(r, "render", () => this.made.get(r).render(), "") : ""));
  }

  pause(r) {
    const section = this.made.get(r);
    if (!section || this.paused.has(r)) return;
    this.paused.add(r);
    run(r, "stop", () => section.stop());
  }

  drop(r) {
    this.pause(r);
    this.paused.delete(r);
    this.made.delete(r);
  }

  stop() {
    for (const r of this.made.keys()) this.pause(r);
    this.stopped = true;
    this.ready = false;
  }

  /** The page is attached (again): the next load() is the sections' too. */
  attach() { this.stopped = false; }
}

const UNREAD = Symbol("unread");

/** An option's value in the dialog's draft, by id so a replaced option keeps it; read when first asked for. */
function valueOf(option, draft) {
  if (draft.values.has(option.id)) return draft.values.get(option.id);
  if (draft.unread.has(option)) return UNREAD;
  const value = answer(option, "read", () => option.read(draft.stored), UNREAD);
  if (value === UNREAD) draft.unread.add(option);
  else draft.values.set(option.id, value);
  return value;
}

// Where the layout keeps what sextant/thing/tune takes under each name; CLASS_STORES are by the thing's class.
const THING_STORES = {
  name: "thing_names", thing_class: "thing_classes", pronouns: "thing_pronouns", owner: "thing_owners",
  locates_owner: "thing_locates_owner", always_home: "thing_always_home", charging_entity: "thing_charging_entity",
  battery_entity: "thing_battery_entity", home_entity: "thing_home_entity", height: "thing_heights",
  ref_offset_db: "thing_ref_offsets", icon: "thing_icons", estimator: "thing_estimators", fp_weight: "thing_fp_weights",
  color: "thing_colors",
};
const CLASS_STORES = ["class_always_home", "class_habit_gain", "class_habit_floor_weight"];

/** The draft of a thing's options. read() gets its stored settings by the names Save sends. */
export function thingDraft(layout, slug, isAdmin, thingClass = layout?.thing_classes?.[slug]) {
  const stored = Object.fromEntries([
    ...Object.entries(THING_STORES).map(([name, key]) => [name, layout?.[key]?.[slug]]),
    ...CLASS_STORES.map((key) => [key, layout?.[key]?.[thingClass]]),
  ]);
  const draft = { stored, values: new Map(), unread: new WeakSet() };
  for (const o of forMe("thingOptions", isAdmin)) valueOf(o, draft);
  return draft;
}

// One whose value could not be read is neither drawn nor written: writing it could clear what is stored.
const usable = (draft, thing, isAdmin) => forMe("thingOptions", isAdmin).filter((o) => applies(o, thing) && valueOf(o, draft) !== UNREAD);

export function optionRows(draft, thing, isAdmin, args, changed) {
  return usable(draft, thing, isAdmin).map((o) => answer(o, "render", () => o.render({
    ...args, thing, value: draft.values.get(o.id), set: (v) => { draft.values.set(o.id, v); changed(); },
  }), ""));
}

/** Save's settings with the options' in them; the core's keys win, and type and entity are the command's own. */
export function saveSettings(core, draft, thing, isAdmin) {
  const added = {};
  for (const o of usable(draft, thing, isAdmin)) {
    const out = answer(o, "write", () => o.write(draft.values.get(o.id)), null);
    if (out && typeof out === "object") guarded(o, "write", () => Object.assign(added, { ...out }));
  }
  delete added.type; delete added.entity; delete added.id;
  return { ...added, ...core };
}

export function roomRows(isAdmin, args) {
  return forMe("roomOptions", isAdmin).filter((o) => applies(o, args.room)).map((o) => answer(o, "render", () => o.render(args), ""));
}
