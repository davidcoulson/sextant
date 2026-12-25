// The add-on's pictures and its cat board, alone and beside the core's own copies.
import { test, beforeEach } from "node:test";
import assert from "node:assert/strict";
import { registerHooks } from "node:module";
import { catBoard, holidayPicture, register, resolver } from "../../custom_components/sextant_pets_toybox/frontend/toybox-model.js";

const CORE = new URL("../../../../custom_components/sextant/frontend/", import.meta.url);
const CARD = "../../custom_components/sextant_pets_toybox/frontend/sextant-pets-toybox.js";
const core = await import(new URL("sextant-where.js", CORE));

// Enough of a browser for both cards; "/sextant/lit.js" is the file the core serves there.
registerHooks({ resolve: (name, context, next) => next(name === "/sextant/lit.js" ? new URL("lit.js", CORE).href : name, context) });
globalThis.HTMLElement = class {};
globalThis.document = { createTreeWalker: () => ({}), createComment: () => ({}) };
const defined = new Map();
globalThis.customElements = {
  get: (name) => defined.get(name),
  define(name, cls) { if (defined.has(name)) throw new Error(`${name} is already defined`); defined.set(name, cls); },
};
let told;
beforeEach(() => {
  delete globalThis.sextantAddons;
  told = 0;
  globalThis.window = new EventTarget();
  window.addEventListener("sextant-addons", () => { told++; });
});

const HOLIDAY = "sensor.sextant_holiday", BOARD = "sensor.sextant_cat_activity", LOC = "sensor.p_sextant_pet_location";
const gone = { kind: "zone", presence: "away", source: "none" };   // a collar nobody hears

test("the cat board reads the activity sensor with each cat's picture", () => {
  const states = {
    [BOARD]: { attributes: { day: [{ entity: "leela", name: "Leela", points: 17.6 }, { entity: "fry", name: "Fry", points: 0 }], week: [] } },
    "person.leela": { attributes: { entity_picture: "/l.jpg" } },
  };
  assert.deepEqual(catBoard(states, BOARD), [
    { slug: "leela", name: "Leela", points: 17.6, person: "person.leela", location: "sensor.leela_sextant_pet_location", picture: "/l.jpg" },
    { slug: "fry", name: "Fry", points: 0, person: "person.fry", location: "sensor.fry_sextant_pet_location", picture: null },
  ]);
  assert.deepEqual(catBoard(states, BOARD, "week"), []);
  assert.deepEqual(catBoard({}, BOARD), []);
});

test("holiday pictures: New Year beats everything, Christmas by the sensor or a spot named for it", () => {
  assert.equal(holidayPicture("none", "Couch", "/ny", "/xm"), null);
  assert.equal(holidayPicture("christmas", "Couch", "/ny", "/xm"), "/xm");
  assert.equal(holidayPicture("none", "Morning Room CHRISTMAS Tree", "/ny", "/xm"), "/xm");
  assert.equal(holidayPicture("new_year", "Morning Room Christmas Tree", "/ny", "/xm"), "/ny");   // New Year wins, at the tree too
  assert.equal(holidayPicture("new_year", "Morning Room Christmas Tree", null, "/xm"), "/xm");    // no New Year one: the tree still counts
  assert.equal(holidayPicture(undefined, "Couch", "/ny", "/xm"), null);                           // no sensor yet

  const states = (holiday) => ({
    [HOLIDAY]: { state: holiday },
    [BOARD]: { attributes: { day: [{ entity: "leela", points: 3 }, { entity: "fry", points: 1 }] } },
    "person.leela": { attributes: { entity_picture: "/l.jpg" } },
    "person.fry": { attributes: { entity_picture: "/f.jpg" } },
    "sensor.leela_sextant_pet_location": { state: "Morning Room Christmas Tree", attributes: { spot: "Morning Room Christmas Tree" } },
    "sensor.fry_sextant_pet_location": { state: "Couch", attributes: { spot: "Couch" } },
  });
  const pictures = { christmas: { leela: "/lx.jpg", fry: "/fx.jpg" }, new_year: { leela: "/ln.jpg", fry: "/fn.jpg" } };
  const pics = (st, p = pictures) => catBoard(st, BOARD, "day", p).map((r) => r.picture);
  assert.deepEqual(pics(states("none")), ["/lx.jpg", "/f.jpg"]);   // only Leela is at the tree
  assert.deepEqual(pics(states("christmas")), ["/lx.jpg", "/fx.jpg"]);
  assert.deepEqual(pics(states("new_year")), ["/ln.jpg", "/fn.jpg"]);
  assert.deepEqual(pics(states("christmas"), {}), ["/l.jpg", "/f.jpg"]);   // no holiday pictures: their own photos
  // The map goes by the person's slug when the collar has another name; an inherited key is no picture.
  const tagged = { ...states("none"), [BOARD]: { attributes: { day: [{ entity: "leela_tag", person: "person.leela", points: 3 }] } } };
  assert.deepEqual(catBoard(tagged, BOARD, "day", pictures).map((r) => [r.slug, r.picture]), [["leela", "/lx.jpg"]]);
  assert.deepEqual(pics({ ...states("christmas"), [BOARD]: { attributes: { day: [{ entity: "constructor" }] } } }, { christmas: {} }), [null]);
  // An unavailable sensor that kept the tree spot is no Christmas.
  assert.deepEqual(pics({ ...states("none"), "sensor.leela_sextant_pet_location": { state: "unavailable", attributes: { spot: "Morning Room Christmas Tree" } } }), ["/l.jpg", "/f.jpg"]);
});

test("away pictures: shown while away, over Christmas, under New Year; not while unavailable", () => {
  assert.equal(holidayPicture("christmas", "Couch", "/ny", "/xm", "/aw"), "/aw");
  assert.equal(holidayPicture("new_year", null, "/ny", "/xm", "/aw"), "/ny");
  assert.equal(holidayPicture("new_year", null, null, "/xm", "/aw"), "/aw");
  assert.equal(holidayPicture("none", "Couch", "/ny", "/xm", null), null);

  const board = (state, attributes, holiday = "none", pictures = { away: { p: "/pa.jpg" }, christmas: { p: "/px.jpg" }, new_year: { p: "/pn.jpg" } }) => catBoard({
    [HOLIDAY]: { state: holiday }, "person.p": { attributes: { entity_picture: "/p.jpg" } }, [LOC]: { state, attributes },
    [BOARD]: { attributes: { day: [{ entity: "p", points: 1 }] } },
  }, BOARD, "day", pictures)[0].picture;
  assert.equal(board("away", gone), "/pa.jpg");
  assert.equal(board("away", gone, "christmas"), "/pa.jpg");
  assert.equal(board("away", gone, "new_year"), "/pn.jpg");
  assert.equal(board("Couch", { kind: "spot", spot: "Couch" }), "/p.jpg");
  assert.equal(board("unavailable", gone), "/p.jpg");
  assert.equal(board("unknown", gone), "/p.jpg");
  assert.equal(board("Outside", { kind: "outside", presence: "away" }), "/p.jpg");   // outside is home, as on the where card
  assert.equal(board("away", { presence: "away" }), "/pa.jpg");
  assert.equal(board("Vet", { kind: "zone", zone: "vet" }), "/pa.jpg");
  assert.equal(board("away", gone, "none", { away: {} }), "/p.jpg");   // no picture for this cat
});

test("the resolver answers a where-card entry by the same order", () => {
  const entry = { entity: LOC, away_picture: "/a", christmas_picture: "/x", new_year_picture: "/n", resting_picture: "/r" };
  const pic = (holiday, ctx, e = entry) => resolver.picture(e, { states: { [HOLIDAY]: { state: holiday } }, st: undefined, away: false, spot: null, ...ctx });
  assert.equal(pic("none", { spot: "Couch" }), null);   // the resting picture is the card's
  assert.equal(pic("none", { spot: "Morning Room Christmas Tree" }), "/x");
  assert.equal(pic("christmas"), "/x");
  assert.equal(pic("christmas", { away: true }), "/a");
  assert.equal(pic("new_year", { away: true }), "/n");
  assert.equal(pic("none", { away: true }), "/a");
  assert.equal(pic("new_year", { away: true }, { entity: LOC }), null);
  assert.equal(resolver.picture(entry, { away: false, spot: null }), null);   // no states yet
});

test("the resolver asks for the holiday sensor only for an entry with a holiday picture", () => {
  assert.deepEqual(resolver.entities({ entity: LOC, christmas_picture: "/x" }), [HOLIDAY]);
  assert.deepEqual(resolver.entities({ entity: LOC, new_year_picture: "/n" }), [HOLIDAY]);
  assert.deepEqual(resolver.entities({ entity: LOC, away_picture: "/a" }), []);
});

test("registering twice leaves one resolver, the later one", () => {
  const before = { id: "before" }, after = { id: "after" }, again = { ...resolver };
  globalThis.sextantAddons = { interface: 1, pictures: [null, before] };
  register(resolver);
  globalThis.sextantAddons.pictures.push(after);
  register(again);
  const { pictures } = globalThis.sextantAddons;
  assert.equal(pictures.length, 4);
  [null, before, again, after].forEach((r, i) => assert.equal(pictures[i], r));
  assert.equal(told, 2);   // the cards redraw
});

test("a missing or malformed add-ons global does not throw", () => {
  register(resolver);
  assert.deepEqual(globalThis.sextantAddons, { interface: 1, pictures: [resolver] });
  for (const made of [{ interface: 1 }, { interface: 1, pictures: {} }, "text"]) {
    globalThis.sextantAddons = made;
    register(resolver);
    assert.equal(globalThis.sextantAddons, made);
  }
  const warn = console.warn, said = [];
  console.warn = (...args) => said.push(args);
  try {
    globalThis.sextantAddons = { get pictures() { throw new Error("x"); } };
    register(resolver);
  } finally { console.warn = warn; }
  assert.equal(said.length, 1);
});

// The core still has its own copies: the two must agree until it drops them (then this test goes with them).
test("the same answers as the core's own, for every awkward input", () => {
  let n = 0;
  const holidays = [undefined, { state: "none" }, { state: "christmas" }, { state: "new_year" }, { state: "unavailable" }, { state: "unknown" }];
  const tree = "Morning Room CHRISTMAS Tree";
  const places = [undefined, { state: "Couch" }, { state: "Couch", attributes: { kind: "spot", spot: "Couch", activity: "still" } },
    { state: tree, attributes: { kind: "spot", spot: tree } }, { state: "away", attributes: { ...gone, spot: tree } },
    { state: "away", attributes: { presence: "away" } }, { state: "away", attributes: { spot: tree } }, { state: "Vet", attributes: { kind: "zone", zone: "vet", spot: tree } },
    { state: "Outside", attributes: { kind: "outside", presence: "away", spot: tree } },
    ...["unknown", "unavailable", ""].map((state) => ({ state, attributes: { ...gone, spot: tree } }))];
  const keys = ["christmas", "new_year", "away"];
  const some = keys.reduce((all, k) => [...all, ...all.map((s) => [...s, k])], [[]]);   // each present or absent
  const maps = [...some.map((s) => Object.fromEntries(s.map((k) => [k, { p: `/${k}.jpg` }]))), undefined, null,
    { christmas: { p: 5 }, new_year: { other: "/o.jpg" }, away: null }];
  for (const holiday of holidays) for (const st of places) {
    const states = { [HOLIDAY]: holiday, [LOC]: st, "person.p": { attributes: { entity_picture: "/p.jpg" } },
      [BOARD]: { attributes: { day: [{ entity: "p", points: 3 }, { entity: "p_tag", person: "person.p", name: "P", points: "x" }, { entity: "constructor" }], week: "none" } } };
    for (const s of some) {
      const entry = { entity: LOC, person: "person.p", resting_picture: "/r.jpg", ...Object.fromEntries(s.map((k) => [`${k}_picture`, `/${k}.jpg`])) };
      delete globalThis.sextantAddons;
      const today = core.whereRows(states, [entry], 1e6);
      register(resolver);
      assert.deepEqual(core.whereRows(states, [entry], 1e6), today, JSON.stringify([holiday, st, entry]));
      // The core's fallback would hide a resolver that says nothing: with the three keys out of its sight, only the resolver answers.
      const hidden = { entity: LOC, person: "person.p", resting_picture: "/r.jpg" };
      globalThis.sextantAddons.pictures = [{ id: "t", picture: (_, ctx) => resolver.picture(entry, ctx) }];
      assert.deepEqual(core.whereRows(states, [hidden], 1e6), today, JSON.stringify([holiday, st, entry]));
      n++;
    }
    for (const pictures of maps) for (const span of ["day", "week", undefined]) {
      assert.deepEqual(catBoard(states, BOARD, span, pictures), core.catBoard(states, BOARD, span, pictures));
      n++;
    }
  }
  assert.ok(n > 2000);
  assert.deepEqual(catBoard(undefined, BOARD), core.catBoard(undefined, BOARD));
});

test("the core's copy of the card, loaded after, throws nothing and leaves Toybox's; both draw the same", async () => {
  await import(CARD);
  const mine = defined.get("sextant-cat-board");
  assert.ok(mine);
  assert.deepEqual(globalThis.sextantAddons.pictures, [resolver]);
  await import(`${CARD}?again`);   // a second dashboard, a reload of the integration
  assert.equal(globalThis.sextantAddons.pictures.length, 1);
  assert.deepEqual(window.customCards.map((c) => c.type), ["sextant-cat-board"]);
  await import(new URL("sextant-cat-board.js", CORE));
  assert.equal(defined.get("sextant-cat-board"), mine);
  assert.equal(window.customCards.length, 1);   // one entry in the card picker

  defined.delete("sextant-cat-board");
  await import(new URL("sextant-cat-board.js?alone", CORE));
  const theirs = defined.get("sextant-cat-board");
  assert.notEqual(theirs, mine);
  defined.set("sextant-cat-board", mine);
  assert.equal(mine.styles.cssText, theirs.styles.cssText);
  const cats = ["leela", "fry", "p", "meg", "socks"].map((entity, i) => ({ entity, name: entity, points: 40 - 10 * i }));
  const hass = { states: { [HOLIDAY]: { state: "christmas" }, [LOC]: { state: "away", attributes: gone }, [BOARD]: { attributes: { day: cats, week: [] } } } };
  // What a card draws, without its event handlers.
  const drawn = (Card, config) => { const c = Object.create(Card.prototype, { hass: { value: hass }, _config: { writable: true } }); c.setConfig(config); return JSON.stringify(c.render()); };
  for (const config of [{}, { style: "meter", title: "Zoomies" }, { span: "week" }, { christmas_pictures: { leela: "/lx.jpg" }, away_pictures: { p: "/pa.jpg" } }]) {
    assert.equal(drawn(mine, config), drawn(theirs, config));
  }
  assert.match(drawn(mine, { christmas_pictures: { leela: "/lx.jpg" } }), /\/lx\.jpg/);
  assert.equal(mine.prototype.getCardSize(), theirs.prototype.getCardSize());
  const refusal = (Card, config) => { try { Card.prototype.setConfig.call({}, config); } catch (err) { return err.message; } return null; };
  assert.equal(refusal(mine, { span: "month" }), "span: one of day, week");
  assert.equal(refusal(theirs, { span: "month" }), "span: one of day, week");
});

test("the board asks Strimmer once a connection, with the core's own list", async () => {
  await import(CARD);
  const sent = [], conn = { sendMessagePromise: async (m) => { sent.push(m); }, addEventListener() {} };
  const card = Object.create(defined.get("sextant-cat-board").prototype, { hass: { value: { connection: conn } }, _config: { value: { entity: BOARD } }, _askedOn: { writable: true } });
  card.updated(new Map([["hass"]]));
  card.updated(new Map([["hass"]]));
  const { STRIMMER_WANT } = await import(new URL("sextant-occupancy-data.js", CORE));
  assert.deepEqual(sent, [STRIMMER_WANT, [BOARD, HOLIDAY]].map((entity_ids) => ({ type: "strimmer/want", entity_ids })));
});

test("the board redraws when the holiday sensor changes, not for a sensor it does not show", async () => {
  await import(CARD);
  const was = { [HOLIDAY]: { state: "none" }, [BOARD]: { attributes: { day: [], week: [] } } };
  const redraws = (states) => Object.create(defined.get("sextant-cat-board").prototype, { hass: { value: { states } }, _config: { value: { entity: BOARD, span: "day" } } })
    .shouldUpdate(new Map([["hass", { states: was }]]));
  assert.equal(redraws({ ...was, [HOLIDAY]: { state: "christmas" } }), true);
  assert.equal(redraws({ ...was, "sensor.other": { state: "1" } }), false);
});
