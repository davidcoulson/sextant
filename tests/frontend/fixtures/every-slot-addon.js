// A test add-on with something in every place on Sextant's pages: one good registration in each, and for each of its
// functions a second one that is good in all but that function. It registers as a real add-on does, without imports.
//   register()                every function of a bad one throws
//   register("rejects")       ... answers with a promise that rejects
//   register("draws")         the functions that draw answer with what throws only while Lit draws it
const boom = (name) => () => { throw new Error(name); };
const reject = (name) => () => Promise.reject(new Error(name));

export const DRAWS = ["tools.renderPicker", "tools.renderSelection", "thingsSections.render", "thingOptions.render",
  "roomOptions.render", "liveBadges.render", "liveDetails.rows", "cardBadges.render"];
export const BAD = [];   // "slot.function" of every bad registration of the last register()

export function register(how = "throws") {
  const all = (globalThis.sextantAddons ||= { interface: 1, pictures: [], tabs: [] });
  const add = (kind, item) => {
    const list = (all[kind] ||= []), at = list.findIndex((r) => r?.id === item.id);
    at < 0 ? list.push(item) : (list[at] = item);
  };
  BAD.length = 0;
  // A function of a bad registration.
  const fail = (name) => (how === "rejects" ? reject(name)
    : how === "draws" ? (ctx) => ctx.lit.directive(class extends ctx.lit.Directive { render() { throw new Error(name); } })()
      : boom(name));
  /** One for each of these functions with only that one failing, then the good one. */
  const each = (kind, functions, make) => {
    for (const f of functions) {
      const name = `${kind}.${f}`;
      if (how === "draws" && !DRAWS.includes(name)) continue;
      BAD.push(name);
      add(kind, make(`bad-${f}`, { [f]: fail(name) }));
    }
    add(kind, make("good", {}));   // last: a bad one before it is asked first
  };

  let lit;   // what the pages hand out, kept for the functions that are handed none
  const keep = (ctx) => { lit = ctx.lit || lit; return lit; };

  each("pictures", ["picture", "entities"], (id, bad) => ({
    id: `every-${id}`, picture: () => (id === "good" ? "/local/good.png" : null), entities: () => [`sensor.every_${id}`], ...bad,
  }));

  each("layers", ["draw", "radius", "itemId"], (id, bad) => ({
    id: `every-${id}`, list: `every_${id}`, kind: `every-${id}`, toggle: { option: `every_${id}`, label: `Every ${id}` },
    draw: (ctx) => ctx.fillText(`drawn by ${id}`, 0, 0), radius: () => 10, itemId: (item) => item.id, ...bad,
  }));

  // A tool is what its create() answers: the good one, and one for each method that fails. Each bad one has a layer
  // of its own, so that an item of its kind can be selected.
  const methods = ["start", "place", "renderPicker", "renderSelection", "placing", "name", "renamedRoom", "left", "stop"];
  each("tools", ["create", ...methods], (id, bad) => {
    const f = id.slice(4), kind = `tool-${id}`;
    add("layers", { id: kind, list: `tool_${id}`, kind, draw() {}, radius: () => 0, itemId: (item) => item.id });
    return {
      id: `every-${id}`, label: `Every ${id}`, kind,
      create: bad.create || ((ctx) => {
        const made = {
          start() {}, place() {}, renderPicker: () => keep(ctx).html`<p>picker of ${id}</p>`,
          renderSelection: () => keep(ctx).html`<p>card of ${id}</p>`, placing: () => false, name: () => `item of ${id}`,
          renamedRoom() {}, left() {}, stop() {},
        };
        if (bad[f]) made[f] = how === "draws" ? () => bad[f](ctx) : bad[f];
        return made;
      }),
    };
  });

  each("thingsSections", ["create", "load", "render", "stop"], (id, bad) => ({
    id: `every-${id}`,
    create: bad.create || ((ctx) => {
      const made = { load() {}, render: () => ctx.lit.html`<section>section of ${id}</section>`, stop() {} };
      for (const f of Object.keys(bad)) made[f] = how === "draws" ? () => bad[f](ctx) : bad[f];
      return made;
    }),
  }));

  each("thingOptions", ["applies", "read", "write", "render"], (id, bad) => ({
    id: `every-${id}`, applies: () => true, read: () => id,
    render: ({ lit: { html } }) => html`<div>option of ${id}</div>`, write: (v) => ({ [id === "good" ? "color" : "icon"]: v }), ...bad,   // only names Sextant takes are sent
  }));

  each("roomOptions", ["applies", "render"], (id, bad) => ({
    id: `every-${id}`, applies: () => true, render: ({ lit: { html } }) => html`<div>room option of ${id}</div>`, ...bad,
  }));

  each("liveBadges", ["render"], (id, bad) => ({ id: `every-${id}`, render: ({ lit: { html } }) => html`<i>badge of ${id}</i>`, ...bad }));

  each("liveDetails", ["applies", "rows"], (id, bad) => {
    const rows = ({ lit: { html } }) => [{ label: `Detail ${id}`, value: html`<i>value of ${id}</i>` }];
    // A row whose value throws only while drawn: the rows themselves are fine.
    if (how === "draws" && bad.rows) bad = { rows: (ctx) => [{ label: "Broken", value: fail("liveDetails.rows")(ctx) }] };
    return { id: `every-${id}`, applies: () => true, rows, ...bad };
  });

  each("cardBadges", ["entities", "render"], (id, bad) => ({
    id: `every-${id}`, entities: () => [`sensor.card_${id}`], render: ({ lit: { html } }) => html`<i>card badge of ${id}</i>`, ...bad,
  }));

  each("tabs", ["load"], (id, bad) => ({
    id: `every-${id}`, label: `Every ${id}`, icon: "mdi:puzzle", admin: false, setup: false, floors: false,
    load: async () => "every-tab", ...bad,
  }));

  window.dispatchEvent(new Event("sextant-addons"));
}
