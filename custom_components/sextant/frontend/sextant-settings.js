// Pure: no Lit, so it loads in node tests. What the pages do with the thingsSections, thingOptions and roomOptions
// lists (sextant-addons.js). Nothing here throws for an add-on's mistake.
import { slot, guarded, answered, drawn } from "./sextant-addons.js";

const forMe = (kind, isAdmin) => slot(kind).filter((r) => isAdmin || !r.admin);

const applies = (r, on) => !!answered(r, "applies", () => !r.applies || r.applies(on), false);

/** The Things page's sections: one instance for each registration drawn. Detaching the page only pauses them, so
 * that what was picked in one is still there when it is attached again. */
export class Sections {
  constructor(context) {
    this.context = context;
    this.made = new Map();
    this.ready = false;        // the page has loaded them: a section made from now on loads by itself
    this.stopped = false;      // the page is gone: nothing is made or loaded
    this.paused = new Set();   // those stop() was called on since their last load()
    this.holds = new Map();    // each section's own host.busy
  }

  sync(isAdmin) {
    const wanted = forMe("thingsSections", isAdmin);
    if (this.stopped) return wanted;
    for (const r of [...this.made.keys()]) if (!wanted.includes(r)) this.drop(r);
    for (const r of wanted) {
      if (this.made.has(r)) continue;
      const context = this.context();
      this.ownBusy(r, context?.host);
      this.made.set(r, answered(r, "create", () => r.create(context), null));
      if (this.ready) this.loadOne(r);
    }
    return wanted;
  }

  /** Give one section its own host.busy, so the page's buttons are not left held by a section that has gone or is
   * paused. What it says while paused counts again when it is loaded. */
  ownBusy(r, host) {
    const real = host?.busy;
    if (!real) return;
    const hold = { dropped: false, wanted: false, told: false, tell: (v) => { hold.told = v; real(v); } };
    host.busy = (v) => {
      if (hold.dropped) return;
      hold.wanted = v;
      if (!this.paused.has(r)) hold.tell(v);
    };
    this.holds.set(r, hold);
  }

  loadOne(r) {
    const section = this.made.get(r), hold = this.holds.get(r);
    this.paused.delete(r);
    if (hold?.wanted) hold.tell(hold.wanted);
    if (section) answered(r, "load", () => section.load());
  }

  /** Load or reload every section. */
  load(isAdmin) {
    if (this.stopped) return;
    const had = this.ready ? [...this.made.keys()] : null;   // once ready, sync has loaded the new ones
    for (const r of this.sync(isAdmin)) if (!had || had.includes(r)) this.loadOne(r);
    this.ready = true;
  }

  render(isAdmin) {
    return this.sync(isAdmin).map((r) => (this.made.get(r) ? drawn(r, "render", answered(r, "render", () => this.made.get(r).render(), "")) : ""));
  }

  pause(r) {
    if (this.paused.has(r)) return;
    this.paused.add(r);
    const section = this.made.get(r), hold = this.holds.get(r);
    if (section) answered(r, "stop", () => section.stop());
    if (hold?.told) hold.tell(null);
  }

  drop(r) {
    this.pause(r);
    this.paused.delete(r);
    this.made.delete(r);
    const hold = this.holds.get(r);
    if (hold) hold.dropped = true;
    this.holds.delete(r);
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

/** An option's value in the dialog's draft, read when first asked for. By registration: a replacement reads what is
 * stored, as the value one option holds could be wrong for another to write. */
function valueOf(option, draft) {
  if (!draft.values.has(option)) draft.values.set(option, answered(option, "read", () => option.read(draft.stored), UNREAD));
  return draft.values.get(option);
}

// Where the layout keeps what sextant/thing/tune takes of one thing under each name.
const THING_STORES = {
  name: "thing_names", thing_class: "thing_classes", pronouns: "thing_pronouns", owner: "thing_owners",
  locates_owner: "thing_locates_owner", always_home: "thing_always_home", charging_entity: "thing_charging_entity",
  battery_entity: "thing_battery_entity", home_entity: "thing_home_entity", height: "thing_heights",
  ref_offset_db: "thing_ref_offsets", icon: "thing_icons", estimator: "thing_estimators", fp_weight: "thing_fp_weights",
  color: "thing_colors",
};

/** The draft of a thing's options. read() gets its stored settings by the names Save sends. */
export function thingDraft(layout, slug, isAdmin) {
  // A new thing has no slug yet, and nothing stored. Frozen: every option reads the same object.
  const stored = Object.freeze(Object.fromEntries(Object.entries(THING_STORES)
    .map(([name, key]) => [name, slug == null ? undefined : layout?.[key]?.[slug]])));
  const draft = { stored, values: new Map() };
  for (const o of forMe("thingOptions", isAdmin)) valueOf(o, draft);
  return draft;
}

// One whose value could not be read is neither drawn nor written: writing it could clear what is stored.
const usable = (draft, thing, isAdmin) => forMe("thingOptions", isAdmin).filter((o) => applies(o, thing) && valueOf(o, draft) !== UNREAD);

export function optionRows(draft, thing, isAdmin, args, changed) {
  return usable(draft, thing, isAdmin).map((o) => drawn(o, "render", answered(o, "render", () => o.render({
    ...args, thing, value: draft.values.get(o), set: (v) => { draft.values.set(o, v); changed(); },
  }), "")));
}

/** Save's settings with the options' in them; the core's keys win. A name Sextant does not take is left out: the
 * command would refuse the whole Save. */
export function saveSettings(core, draft, thing, isAdmin) {
  const added = {};
  for (const o of usable(draft, thing, isAdmin)) {
    const out = answered(o, "write", () => o.write(draft.values.get(o)), null);
    if (out && typeof out === "object") guarded(o, "write", () => {
      const refused = [];
      for (const [name, v] of Object.entries(out)) Object.hasOwn(THING_STORES, name) ? (added[name] = v) : refused.push(name);
      if (refused.length) throw new Error(`Sextant takes no setting ${refused.join(", ")}`);
    });
  }
  return { ...added, ...core };
}

export function roomRows(isAdmin, args) {
  return forMe("roomOptions", isAdmin).filter((o) => applies(o, args.room)).map((o) => drawn(o, "render", answered(o, "render", () => o.render(args), "")));
}
