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

/** The Things page's sections: one instance for each registration drawn. */
export class Sections {
  constructor(context) { this.context = context; this.made = new Map(); }

  sync(isAdmin) {
    const wanted = forMe("thingsSections", isAdmin);
    for (const r of [...this.made.keys()]) if (!wanted.includes(r)) this.drop(r);
    for (const r of wanted) {
      if (this.made.has(r)) continue;
      const section = answer(r, "create", () => r.create(this.context()), null);
      this.made.set(r, section);
      if (section) run(r, "load", () => section.load());
    }
    return wanted;
  }

  /** Reload every section; a new one loads as it is made. */
  load(isAdmin) {
    const had = [...this.made.keys()];
    const wanted = this.sync(isAdmin);
    for (const r of had) if (wanted.includes(r) && this.made.get(r)) run(r, "load", () => this.made.get(r).load());
  }

  render(isAdmin) {
    return this.sync(isAdmin).map((r) => (this.made.get(r) ? answer(r, "render", () => this.made.get(r).render(), "") : ""));
  }

  drop(r) {
    const section = this.made.get(r);
    this.made.delete(r);
    if (section) run(r, "stop", () => section.stop());
  }

  stop() { for (const r of [...this.made.keys()]) this.drop(r); }
}

const UNREAD = Symbol("unread");

/** An option's value in the dialog's draft, read when first asked for. */
function valueOf(option, draft) {
  if (!draft.values.has(option)) draft.values.set(option, answer(option, "read", () => option.read(draft.stored), UNREAD));
  return draft.values.get(option);
}

/** The draft of a thing's options. read() gets its stored settings by the names Save sends: the layout keeps each
 * as thing_<name>, by slug. */
export function thingDraft(layout, slug, isAdmin) {
  const stored = Object.fromEntries(Object.entries(layout || {})
    .filter(([key, map]) => key.startsWith("thing_") && map && typeof map === "object")
    .map(([key, map]) => [key.slice(6), map[slug]]));
  const draft = { stored, values: new Map() };
  for (const o of forMe("thingOptions", isAdmin)) valueOf(o, draft);
  return draft;
}

// One whose value could not be read is neither drawn nor written: writing it could clear what is stored.
const usable = (draft, thing, isAdmin) => forMe("thingOptions", isAdmin).filter((o) => applies(o, thing) && valueOf(o, draft) !== UNREAD);

export function optionRows(draft, thing, isAdmin, args, changed) {
  return usable(draft, thing, isAdmin).map((o) => answer(o, "render", () => o.render({
    ...args, thing, value: draft.values.get(o), set: (v) => { draft.values.set(o, v); changed(); },
  }), ""));
}

/** Save's settings with the options' in them; the core's keys win, and type and entity are the command's own. */
export function saveSettings(core, draft, thing, isAdmin) {
  const added = {};
  for (const o of usable(draft, thing, isAdmin)) {
    const out = answer(o, "write", () => o.write(draft.values.get(o)), null);
    if (out && typeof out === "object") guarded(o, "write", () => Object.assign(added, { ...out }));
  }
  delete added.type; delete added.entity; delete added.id;
  return { ...added, ...core };
}

export function roomRows(isAdmin, args) {
  return forMe("roomOptions", isAdmin).filter((o) => applies(o, args.room)).map((o) => answer(o, "render", () => o.render(args), ""));
}
