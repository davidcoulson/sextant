// The "where is everyone" card's model, on the shapes Sextant's sensors really have.
import { test, afterEach } from "node:test";
import assert from "node:assert/strict";
import { confLevel, fmtStay, whereRows, groupRooms, roomMode, stripChips, withPerson, preciseWhere, petCompany, roomCompany, ownRoom, spotIn, joinNames, companyBadges, dropState, fmtDistance, balancedCols, floorColor } from "../../custom_components/sextant/frontend/sextant-where.js";
import { addons, pictureEntities } from "../../custom_components/sextant/frontend/sextant-addons.js";
import { entityOptions } from "../../custom_components/sextant/frontend/sextant-ha-editors.js";

const NOW = 1795775000;
const loc = (state, attrs) => ({ state, attributes: attrs });
const states = {
  "sensor.david_coulson_sextant_person_location": loc("Peninsula", { kind: "spot", room: "Kitchen", spot: "Peninsula", floor: "Ground Floor", conf: 0.575, since: NOW - 2520, via_class: "phone", source: "ble", presence: "here", friendly_name: "David Coulson Location" }),
  "person.david_coulson": loc("home", { friendly_name: "David Coulson", entity_picture: "/api/image/serve/x/512x512" }),
  "sensor.sherry_wayne_sextant_person_location": loc("away", { kind: "zone", room: "unknown", spot: null, floor: "unknown", zone: "not_home", presence: "away", via_class: null }),
  "sensor.meg_sextant_pet_location": loc("Meg's Cafe", { kind: "spot", room: "Catwalk", spot: "Meg's Cafe", floor: "Second Floor", conf: 0.9, since: NOW - 600, via_class: "cat", friendly_name: "Meg Location" }),
  "sensor.fry_sextant_pet_location": loc("Great Room", { kind: "room", room: "Great Room", floor: "Ground Floor", conf: 0.3, since: NOW - 7200, via_class: "cat" }),
  "sensor.leela_sextant_pet_location": loc("Couch", { kind: "spot", room: "Great Room", spot: "Couch", floor: "Ground Floor", conf: 0.8, since: NOW - 60, via_class: "cat" }),
  "binary_sensor.great_room_sextant_occupancy": loc("on", { room: "Great Room", mode: "TV" }),
};

test("confidence bands match the Occupancy page", () => {
  assert.equal(confLevel(0.7).key, "confident");
  assert.equal(confLevel(0.4).key, "likely");
  assert.equal(confLevel(0.39).key, "unsure");
  assert.equal(confLevel(undefined), null);
  assert.equal(confLevel(NaN), null);
});


test("stays read short", () => {
  assert.equal(fmtStay(30), "now");
  assert.equal(fmtStay(42 * 60), "42m");
  assert.equal(fmtStay(185 * 60), "3h 5m");
  assert.equal(fmtStay(185 * 60, true), "3h");
  assert.equal(fmtStay(52 * 3600), "2d 4h");
  assert.equal(fmtStay(null), "");
});

test("rows: room first, spot apart, name and picture from the person", () => {
  const [d, s, m] = whereRows(states, [
    { entity: "sensor.david_coulson_sextant_person_location", person: "person.david_coulson" },
    "sensor.sherry_wayne_sextant_person_location",
    { entity: "sensor.meg_sextant_pet_location", name: "Meg" },
  ], NOW);
  assert.deepEqual([d.name, d.room, d.spot, d.floor, d.stay, d.level.key, d.via, d.pet], ["David", "Kitchen", "Peninsula", "Ground Floor", 2520, "likely", "phone", false]);
  assert.equal(d.picture, "/api/image/serve/x/512x512");
  assert.deepEqual([s.name, s.where, s.away, s.room, s.floor, s.level], ["Sherry", "Away", true, null, null, null]);
  assert.deepEqual([m.name, m.pet, m.room, m.spot], ["Meg", true, "Catwalk", "Meg's Cafe"]);
});

test("a phone beside the worn watch reads as paired", () => {
  const st = { ...states, "sensor.x_sextant_person_location": { ...states["sensor.david_coulson_sextant_person_location"], attributes: { ...states["sensor.david_coulson_sextant_person_location"].attributes, with: "private_ble_device_david_s_watch" } } };
  const [d, p] = whereRows(st, ["sensor.david_coulson_sextant_person_location", "sensor.x_sextant_person_location"], NOW);
  assert.deepEqual([d.paired, p.paired], [false, true]);
});

test("a motion collar's activity: resting or moving at home, none away or from a held fix", () => {
  const st = (attrs, state = "Foyer") => ({ state, attributes: { kind: "room", room: "Foyer", ...attrs } });
  const rows = whereRows({
    "sensor.a_sextant_pet_location": st({ activity: "still", source: "ble" }),
    "sensor.b_sextant_pet_location": st({ activity: "moving", kind: "outside" }),
    "sensor.c_sextant_pet_location": st({ activity: "moving", kind: "zone", presence: "away" }, "not_home"),
    "sensor.d_sextant_pet_location": st({ activity: "still", source: "held" }),
    "sensor.e_sextant_pet_location": st({}),
  }, ["a", "b", "c", "d", "e"].map((x) => `sensor.${x}_sextant_pet_location`), NOW);
  assert.deepEqual(rows.map((r) => r.activity?.key ?? null), ["still", "moving", null, null, null]);
  assert.equal(rows[0].activity.label, "Resting");
});

test("an entry's moving_picture replaces the photo only while the collar says fast", () => {
  const st = (activity) => ({ state: "Foyer", attributes: { kind: "room", room: "Foyer", activity, source: "ble" } });
  const pics = (activity) => whereRows({ "sensor.l_sextant_pet_location": st(activity), "person.l": { state: "home", attributes: { entity_picture: "/api/image/l" } } },
    [{ entity: "sensor.l_sextant_pet_location", person: "person.l", moving_picture: "/local/fast.jpg" }, { entity: "sensor.l_sextant_pet_location", person: "person.l" }], NOW).map((r) => r.picture);
  assert.deepEqual(pics("shake"), ["/api/image/l", "/api/image/l"]);   // walking about: her own face
  assert.deepEqual(pics("fall"), ["/local/fast.jpg", "/api/image/l"]);
  assert.deepEqual(pics("moving"), ["/local/fast.jpg", "/api/image/l"]);
  assert.deepEqual(pics("still"), ["/api/image/l", "/api/image/l"]);
  assert.deepEqual(pics(undefined), ["/api/image/l", "/api/image/l"]);
  const rest = (activity) => whereRows({ "sensor.l_sextant_pet_location": st(activity), "person.l": { state: "home", attributes: { entity_picture: "/api/image/l" } } },
    [{ entity: "sensor.l_sextant_pet_location", person: "person.l", moving_picture: "/local/fast.jpg", resting_picture: "/local/sleepy.jpg" }], NOW)[0].picture;
  assert.deepEqual(["still", "shake", undefined].map(rest), ["/local/sleepy.jpg", "/api/image/l", "/api/image/l"]);
  const [held] = whereRows({ "sensor.l_sextant_pet_location": { state: "Foyer", attributes: { kind: "room", room: "Foyer", activity: "still", source: "held" } } },
    [{ entity: "sensor.l_sextant_pet_location", resting_picture: "/local/sleepy.jpg" }], NOW);
  assert.equal(held.picture, null);   // a held fix's activity is stale: no resting photo
});

test("a missing entity shows as unavailable rather than vanishing", () => {
  const [r] = whereRows({}, ["sensor.gone_sextant_person_location"], NOW);
  assert.equal(r.where, "Unavailable");
});

test("rooms group the household and carry the room's mode", () => {
  const rows = whereRows(states, ["sensor.fry_sextant_pet_location", "sensor.meg_sextant_pet_location", "sensor.leela_sextant_pet_location"], NOW);
  const g = groupRooms(rows, [states["binary_sensor.great_room_sextant_occupancy"]]);
  assert.deepEqual(g.map((x) => [x.room, x.rows.length, x.mode]), [["Great Room", 2, "TV"], ["Catwalk", 1, null]]);
});

test("rooms leave out away people: away is not a room", () => {
  const rows = whereRows(states, ["sensor.sherry_wayne_sextant_person_location", "sensor.meg_sextant_pet_location"], NOW);
  assert.deepEqual(groupRooms(rows).map((x) => x.room), ["Catwalk"]);
});

test("the strip folds same-class pets on a floor, people stay single", () => {
  const rows = whereRows(states, ["sensor.david_coulson_sextant_person_location", "sensor.fry_sextant_pet_location", "sensor.meg_sextant_pet_location", "sensor.leela_sextant_pet_location"], NOW);
  const chips = stripChips(rows);
  assert.deepEqual(chips.map((c) => c.kind === "one" ? c.row.name : `${c.rows.length} ${c.cls} ${c.floor}`), ["David", "2 cat Ground Floor", "Meg"]);
});

test("Strimmer: the model reads only the entities the config names", () => {
  // Behind Strimmer a dashboard gets just the entity ids its config names; an id the card
  // worked out for itself would read as missing. So no lookups beyond the config, and the holiday sensor,
  // which a card with holiday pictures asks Strimmer for.
  const read = new Set();
  const spy = new Proxy(states, { get: (t, k) => { read.add(k); return t[k]; }, ownKeys: () => { throw new Error("scanned hass.states"); } });
  const entities = [{ entity: "sensor.david_coulson_sextant_person_location", person: "person.david_coulson" }, "sensor.fry_sextant_pet_location"];
  groupRooms(whereRows(spy, entities, NOW), []);
  assert.deepEqual([...read].sort(), ["person.david_coulson", "sensor.david_coulson_sextant_person_location", "sensor.fry_sextant_pet_location", "sensor.sextant_holiday"]);
});

test("editor: a sensor picked in the editor brings its person, when there is one", () => {
  assert.deepEqual(withPerson(states, "sensor.david_coulson_sextant_person_location"), { entity: "sensor.david_coulson_sextant_person_location", person: "person.david_coulson" });
  assert.equal(withPerson(states, "sensor.meg_sextant_pet_location"), "sensor.meg_sextant_pet_location");
  assert.equal(withPerson(states, "sensor.other"), "sensor.other");
});

test("editor: options by label, and configured ids kept even when missing", () => {
  const opts = entityOptions(states, (id) => /_sextant_pet_location$/.test(id), (id, s) => s.attributes.friendly_name || id, ["sensor.gone_sextant_pet_location"]);
  assert.deepEqual(opts.map((o) => o.label), ["Meg Location", "sensor.fry_sextant_pet_location", "sensor.gone_sextant_pet_location", "sensor.leela_sextant_pet_location"]);
});

test("away: the phone's town, and what they're doing when on the move", () => {
  const away = loc("away", { kind: "zone", zone: "not_home", presence: "away", tracker: "device_tracker.mi_phone", source: "gps" });
  const st = {
    "sensor.mi_sextant_person_location": away,
    "sensor.mi_phone_activity": loc("Automotive", {}),
    "sensor.mi_phone_geocoded_location": loc("6800 Pearl Rd", { Locality: "Middleburg Heights", "Administrative Area": "OH" }),
    "sensor.work_sextant_person_location": loc("away", { kind: "zone", zone: "work", presence: "away" }),
  };
  const e = { entity: "sensor.mi_sextant_person_location", activity: "sensor.mi_phone_activity", place: "sensor.mi_phone_geocoded_location" };
  const [d, z] = whereRows(st, [e, { ...e, entity: "sensor.work_sextant_person_location" }], NOW);
  assert.deepEqual([d.where, d.moving.icon, d.zone], ["Driving near Middleburg Heights, OH", "mdi:car-hatchback", false]);
  assert.deepEqual([z.where, z.zone], ["Work", true]);  // a named zone wins over the town
  st["sensor.mi_phone_activity"] = loc("Stationary", {});
  assert.deepEqual(whereRows(st, [e], NOW).map((r) => [r.where, r.moving]), [["Middleburg Heights, OH", null]]);
  st["sensor.mi_phone_geocoded_location"] = loc("unavailable", { Locality: "Cleveland", "Administrative Area": "OH" });
  st["sensor.mi_phone_activity"] = loc("Walking", {});
  assert.equal(whereRows(st, [e], NOW)[0].where, "Walking");
  assert.equal(whereRows(st, ["sensor.mi_sextant_person_location"], NOW)[0].where, "Away");
});

test("editor: a picked person brings their phone's activity and town sensors", () => {
  const st = { ...states, "sensor.david_coulson_sextant_person_location": loc("x", { tracker: "device_tracker.d_phone" }) };
  const reg = { "device_tracker.d_phone": { device_id: "D" }, "sensor.d_phone_sleep_activity": { device_id: "D" }, "sensor.d_phone_activity": { device_id: "D" }, "sensor.d_phone_geocoded_location": { device_id: "D" }, "sensor.other_activity": { device_id: "E" } };
  assert.deepEqual(withPerson(st, "sensor.david_coulson_sextant_person_location", reg), {
    entity: "sensor.david_coulson_sextant_person_location", person: "person.david_coulson",
    activity: "sensor.d_phone_activity", place: "sensor.d_phone_geocoded_location",
  });
});

test("Life360: a tracker gives driving and its place or address", () => {
  const st = {
    "sensor.j_sextant_person_location": loc("away", { kind: "zone", zone: "not_home", presence: "away", tracker: "device_tracker.j" }),
    "device_tracker.j": loc("not_home", { driving: true, address: "Pearl Road, Ohio", place: null }),
  };
  const e = { entity: "sensor.j_sextant_person_location", activity: "device_tracker.j", place: "device_tracker.j" };
  assert.equal(whereRows(st, [e], NOW)[0].where, "Driving near Pearl Road, Ohio");
  st["device_tracker.j"] = loc("not_home", { driving: false, address: "Main St, Ohio", place: "School" });
  assert.deepEqual(whereRows(st, [e], NOW).map((r) => [r.where, r.moving]), [["School", null]]);
  // Life360 adds the circle's name; the card drops it.
  st["device_tracker.j"] = loc("not_home", { driving: false, address: "Main St, Ohio", place: "Nana & Papa's House (Bauer Coulson)" });
  assert.equal(whereRows(st, [e], NOW)[0].where, "Nana & Papa's House");
  // Only Life360's (it has a driving flag); a place that is not text falls back to the address.
  st["device_tracker.j"] = loc("not_home", { address: "Main St, Ohio", place: "Library (West Wing)" });
  assert.equal(whereRows(st, [e], NOW)[0].where, "Library (West Wing)");
  st["device_tracker.j"] = loc("not_home", { driving: false, address: "Main St, Ohio", place: 123 });
  assert.equal(whereRows(st, [e], NOW)[0].where, "Main St, Ohio");
  // The editor: no Companion app sensors on the Life360 device, so the tracker fills both keys.
  assert.deepEqual(withPerson(st, "sensor.j_sextant_person_location", { "device_tracker.j": { device_id: "L" } }),
    { entity: "sensor.j_sextant_person_location", activity: "device_tracker.j", place: "device_tracker.j" });
  // Life360 still at home while Sextant says away: the street, not the home place; a dead tracker's flag is stale.
  st["device_tracker.j"] = loc("home", { driving: false, address: "Silver Tree Trail, Ohio", place: "Home (Bauer Coulson)" });
  assert.equal(whereRows(st, [e], NOW)[0].where, "Silver Tree Trail, Ohio");
  st["device_tracker.j"] = loc("unavailable", { driving: true, address: "Pearl Road, Ohio" });
  assert.equal(whereRows(st, [e], NOW)[0].where, "Away");
});

test("precise: spot, else room, else floor, else Home; away and unavailable keep their line", () => {
  assert.equal(preciseWhere({ where: "Great Room", room: "Great Room", spot: "Couch", floor: "Ground Floor" }), "Couch");
  assert.equal(preciseWhere({ where: "Great Room", room: "Great Room", spot: null, floor: "Ground Floor" }), "Great Room");
  assert.equal(preciseWhere({ where: "Home", room: null, spot: null, floor: "Ground Floor" }), "Ground Floor");
  assert.equal(preciseWhere({ where: "Quiet", room: null, spot: null, floor: null }), "Home");
  assert.equal(preciseWhere({ where: "Driving near Avon, OH", away: true, room: null, spot: null, floor: null }), "Driving near Avon, OH");
  assert.equal(preciseWhere({ where: "Unavailable", room: null, spot: null, floor: null }), "Unavailable");
});

test("precise: a spot named for the row's own one drops the name, for anyone else it stays; an own room in their words", () => {
  const socks = { name: "Socks", where: "Catwalk", room: "Catwalk", spot: "Socks Basket", floor: "Second Floor" };
  assert.equal(preciseWhere(socks), "Basket");
  assert.equal(preciseWhere({ ...socks, name: "Meg" }), "Socks Basket");
  assert.equal(preciseWhere({ name: "Eilee", pronouns: "she", where: "Eilee's Room", room: "Eilee's Room", spot: null }), "Her Room");
});

test("the phone speaking for someone: in use or locked from its owner's phones; null for anything else", () => {
  const at = (attrs) => whereRows({ "sensor.d_sextant_person_location": { state: "Kitchen", attributes: { kind: "room", room: "Kitchen", via: "davids_iphone", ...attrs } } },
    ["sensor.d_sextant_person_location"], NOW)[0].in_use;
  assert.equal(at({ via_class: "phone", phones: { davids_iphone: true } }), true);
  assert.equal(at({ via_class: "phone", phones: { davids_iphone: false } }), false);
  assert.equal(at({ via_class: "phone", phones: {} }), null);
  assert.equal(at({ via_class: "watch", phones: { davids_iphone: true } }), null);
  assert.equal(at({ via_class: "watch", watches: { davids_iphone: true } }), true);
  assert.equal(at({ via_class: "watch", watches: { davids_iphone: false } }), false);
  assert.equal(at({ via_class: "cat", phones: { davids_iphone: true } }), null);
});

test("away: the town on its own for the tile headline, and time away from the sensor's last change", () => {
  const st = {
    "sensor.mi_sextant_person_location": { ...loc("away", { kind: "zone", zone: "not_home", presence: "away" }), last_changed: new Date((NOW - 3600) * 1000).toISOString() },
    "sensor.mi_phone_activity": loc("Walking", {}),
    "sensor.mi_phone_geocoded_location": loc("6800 Pearl Rd", { Locality: "Middleburg Heights", "Administrative Area": "OH" }),
    "sensor.work_sextant_person_location": loc("away", { kind: "zone", zone: "work", presence: "away" }),
  };
  const e = { entity: "sensor.mi_sextant_person_location", activity: "sensor.mi_phone_activity", place: "sensor.mi_phone_geocoded_location" };
  const [d, z] = whereRows(st, [e, { entity: "sensor.work_sextant_person_location" }], NOW);
  assert.deepEqual([d.place, d.where, d.stay], ["Middleburg Heights, OH", "Walking near Middleburg Heights, OH", 3600]);
  assert.deepEqual([z.place, z.stay], [null, null]);  // a zone is the place itself; no last_changed, no time
  st["sensor.mi_phone_geocoded_location"] = loc("unavailable", {});
  assert.equal(whereRows(st, [e], NOW)[0].place, null);
});

test("pets: a dog outside is home but in no room; away she has her collar's address and a distance", () => {
  const st = {
    "sensor.primrose_sextant_pet_location": { ...loc("Outside", { kind: "outside", room: "Outside", presence: "here", source: "gps", via_class: "dog", tracker: "device_tracker.primrose_tracker" }), last_changed: new Date((NOW - 900) * 1000).toISOString() },
    "sensor.primrose_current_place_address": loc("12 Elm St, Strongsville", {}),
  };
  const e = { entity: "sensor.primrose_sextant_pet_location", place: "sensor.primrose_current_place_address" };
  const [o] = whereRows(st, [e], NOW);
  assert.deepEqual([o.outside, o.away, o.room, o.where, o.stay, o.distance, o.via], [true, false, "Outside", "Outside", 900, null, "dog"]);
  // GPS only: no tag heard, so no via_class; the collar still makes her a dog card.
  st["sensor.primrose_sextant_pet_location"] = loc("away", { kind: "zone", zone: "not_home", presence: "away", source: "gps", via_class: null, tracker: "device_tracker.primrose_tracker", distance_m: 3200 });
  const [a] = whereRows(st, [e], NOW);
  assert.deepEqual([a.outside, a.away, a.room, a.place, a.distance, a.roams], [false, true, null, "12 Elm St, Strongsville", 3200, true]);
  st["sensor.primrose_current_place_address"] = loc("N/A", {});
  assert.equal(whereRows(st, [e], NOW)[0].where, "Away");
  // Unavailable keeps no room or spot from its last attributes.
  st["sensor.primrose_sextant_pet_location"] = loc("unavailable", { kind: "spot", room: "Foyer", spot: "Mat", via_class: "dog" });
  assert.deepEqual(whereRows(st, [e], NOW).map((r) => [r.where, r.room, r.spot]), [["Unavailable", null, null]]);
  // The editor finds the collar's address sensor on the tracker's device.
  const reg = { "device_tracker.primrose_tracker": { device_id: "P" }, "sensor.primrose_current_place_address": { device_id: "P" } };
  st["sensor.primrose_sextant_pet_location"] = loc("x", { tracker: "device_tracker.primrose_tracker" });
  assert.equal(withPerson(st, "sensor.primrose_sextant_pet_location", reg).place, "sensor.primrose_current_place_address");
});

test("pets: company is the people in the pet's room, never other pets or anyone away", () => {
  const rows = whereRows(states, [
    { entity: "sensor.david_coulson_sextant_person_location", person: "person.david_coulson" },
    "sensor.sherry_wayne_sextant_person_location", "sensor.meg_sextant_pet_location", "sensor.fry_sextant_pet_location", "sensor.leela_sextant_pet_location",
  ], NOW);
  rows.find((r) => r.name === "David").room = "Great Room";
  // Only a pet placed at least Likely has company: Leela at 80% is with David; Fry at 30% in the same room is not surely.
  const c = petCompany(rows);
  assert.deepEqual([...c.keys()], ["sensor.meg_sextant_pet_location", "sensor.fry_sextant_pet_location", "sensor.leela_sextant_pet_location"]);
  assert.deepEqual(c.get("sensor.leela_sextant_pet_location").map((r) => r.name), ["David"]);
  assert.deepEqual([c.get("sensor.fry_sextant_pet_location"), c.get("sensor.meg_sextant_pet_location")], [[], []]);
  // A long stay lifts the ring: the backend's settled_conf wins over the live conf, for the level and the company.
  const states2 = { ...states, "sensor.fry_sextant_pet_location": loc("Great Room", { ...states["sensor.fry_sextant_pet_location"].attributes, conf: 0.56, settled_conf: 0.78 }) };
  const rows2 = whereRows(states2, ["sensor.david_coulson_sextant_person_location", "sensor.fry_sextant_pet_location"], NOW);
  rows2[0].room = "Great Room";
  const fry2 = rows2.find((r) => r.id === "sensor.fry_sextant_pet_location");
  assert.deepEqual([fry2.conf, fry2.level.key], [0.78, "confident"]);
  assert.deepEqual(petCompany(rows2).get(fry2.id).map((r) => r.name), ["David"]);
  // ...but not for a held fix: its position is frozen, so the stay proves nothing.
  states2["sensor.fry_sextant_pet_location"].attributes.source = "held";
  const fry3 = whereRows(states2, ["sensor.fry_sextant_pet_location"], NOW)[0];
  assert.deepEqual([fry3.conf, fry3.level.key], [0.56, "likely"]);
  // A held fix keeps its old confidence: no company. Nor a room of the same name on another floor.
  const leela = rows.find((r) => r.id === "sensor.leela_sextant_pet_location");
  assert.deepEqual(petCompany(rows.map((r) => r === leela ? { ...r, source: "held" } : r)).get(leela.id), []);
  assert.deepEqual(petCompany(rows.map((r) => r === leela ? { ...r, floor: "Second Floor" } : r)).get(leela.id), []);
  // The same bar for the person: Leela is not with a red David, and an amber Leela is with an amber one.
  const david = rows.find((r) => r.name === "David");
  const redDavid = { ...david, conf: 0.3, level: confLevel(0.3) };
  assert.deepEqual(petCompany(rows.map((r) => r === david ? redDavid : r)).get(leela.id), []);
  assert.deepEqual(petCompany(rows.map((r) => r === leela ? { ...r, conf: 0.5, level: confLevel(0.5) } : r)).get(leela.id).map((r) => r.name), ["David"]);
  assert.deepEqual(petCompany(rows.map((r) => r === david ? { ...david, source: "held" } : r)).get(leela.id), []);
  // "Outside" is not a room to share: the garden is big.
  const fry = rows.find((r) => r.name === "Fry" || r.id === "sensor.fry_sextant_pet_location");
  Object.assign(fry, { outside: true, room: "Outside" });
  rows.find((r) => r.name === "David").room = "Outside";
  assert.deepEqual(petCompany(rows).get("sensor.fry_sextant_pet_location"), []);
  // Glance's company: people and dogs only, never themselves, and the same bar (a red, held or outside row has none).
  const grp = [{ id: "d", name: "David", room: "Kitchen", floor: "G", level: { key: "confident" } },
    { id: "m", name: "Michelle", room: "Kitchen", floor: "G", level: { key: "likely" } },
    { id: "p", name: "Primrose", pet: true, roams: true, room: "Kitchen", floor: "G", level: { key: "confident" } },
    { id: "c", name: "Socks", pet: true, room: "Kitchen", floor: "G", level: { key: "confident" } },
    { id: "j", name: "Jack", room: "Kitchen", floor: "G", level: { key: "unsure" } }];
  const rc = roomCompany(grp);
  assert.deepEqual([...rc.keys()], ["d", "m", "p", "j"]);
  assert.deepEqual(rc.get("d").map((r) => r.name), ["Michelle", "Primrose"]);
  assert.deepEqual(rc.get("j"), []);
  assert.equal(rows.find((r) => r.id === "sensor.meg_sextant_pet_location").roams, false);
  assert.deepEqual([joinNames(["David"]), joinNames(["David", "Michelle"]), joinNames(["David", "Michelle", "Eilee", "Jack"])], ["David", "David and Michelle", "David, Michelle, Eilee and Jack"]);
  // Only a trailing US state goes: a town after a street, or a named place's own comma, stays.
  assert.deepEqual(["Valley Parkway Connector, Ohio", "North Royalton, OH", "12 Elm St, Strongsville", "Library, West Wing", "Away", "Tysons, West Virginia"].map(dropState),
    ["Valley Parkway Connector", "North Royalton", "12 Elm St, Strongsville", "Library, West Wing", "Away", "Tysons"]);
  assert.deepEqual([fmtDistance(800), fmtDistance(3240), fmtDistance(41200)], ["800 m", "3.2 km", "41 km"]);
});

test("a ring shows the mode of the room its person is in, on that floor", () => {
  const rows = whereRows(states, ["sensor.fry_sextant_pet_location", "sensor.david_coulson_sextant_person_location", "sensor.sherry_wayne_sextant_person_location"], NOW);
  const kitchen = (floor) => loc("on", { room: "Kitchen", floor, mode: "Cooking" });
  const rooms = [states["binary_sensor.great_room_sextant_occupancy"], kitchen("Ground Floor"), undefined];
  assert.deepEqual(rows.map((r) => roomMode(r, rooms)), ["TV", "Cooking", null]);
  assert.equal(roomMode(rows[1], [kitchen("Basement")]), null);   // the same name on another floor
  assert.equal(roomMode(rows[1]), null);
});

test("glance and faces: a tag's battery when it reads, and the editor picks the sensor up", () => {
  const st = { ...states, "sensor.fry_sextant_battery": loc("12", {}), "sensor.meg_sextant_battery": loc("unavailable", {}), "sensor.leela_sextant_battery": loc("12 hours", {}) };
  assert.deepEqual(withPerson(st, "sensor.fry_sextant_pet_location"), { entity: "sensor.fry_sextant_pet_location", battery: "sensor.fry_sextant_battery" });
  const [f, m, l] = whereRows(st, [{ entity: "sensor.fry_sextant_pet_location", battery: "sensor.fry_sextant_battery" },
    { entity: "sensor.meg_sextant_pet_location", battery: "sensor.meg_sextant_battery" }, { entity: "sensor.leela_sextant_pet_location", battery: "sensor.leela_sextant_battery" }], NOW);
  assert.deepEqual([f.battery, m.battery, l.battery], [12, null, null]);
});

test("faces: the fewest rows the column limit allows, spread as evenly as they go", () => {
  assert.deepEqual([0, 1, 3, 4, 5, 6, 7, 10].map((n) => balancedCols(n, 3)), [1, 1, 3, 2, 3, 3, 3, 3]);
  assert.deepEqual([4, 5, 6].map((n) => balancedCols(n, 4)), [4, 3, 3]);
});

test("faces: a floor's colour from floor_colors, else the same pick for the same name", () => {
  assert.equal(floorColor("Basement", { Basement: "#ffa726" }), "#ffa726");
  assert.equal(floorColor(null), null);
  assert.match(floorColor("Ground Floor"), /^#[0-9a-f]{6}$/);
  assert.equal(floorColor("Ground Floor"), floorColor("Ground Floor", { Basement: "#000" }));
});

test("glance: a person's own room in their words, and a spot without what its room says", () => {
  assert.equal(ownRoom("Eilee's Room", "Eilee", "she"), "Her Room");
  assert.equal(ownRoom("eilee’s bedroom", "Eilee", "he"), "His bedroom");
  assert.equal(ownRoom("Eilee's Room", "Eilee", null), "Eilee's Room");  // no guess without pronouns
  assert.equal(ownRoom("Eilee's Room", "Jack", "he"), "Eilee's Room");
  assert.equal(ownRoom("Kitchen", "Eilee", "she"), "Kitchen");
  assert.equal(spotIn("Eilee Bedside Table", "Eilee's Room"), "Bedside Table");
  assert.equal(spotIn("Office Chair", "Morning Room"), "Office Chair");
  assert.equal(spotIn("Kitchen", "Kitchen"), null);
  assert.equal(spotIn("Room Divider", "Great Room"), "Room Divider");
  assert.equal(spotIn("Kitchen Island", "Kitchen"), "Island");
  assert.equal(ownRoom("O’Neil’s Room", "O'Neil", "they"), "Their Room");
  assert.equal(spotIn("Couch", null), "Couch");
  assert.equal(spotIn(null, "Kitchen"), null);
  // the glance line drops the person's name too, as the rings do
  assert.equal(spotIn(spotIn("David Bedside Table", "Master Bedroom"), "David"), "Bedside Table");
});

test("pets: company badges are a letter each for two, then a count of the rest", () => {
  const p = (...names) => names.map((name) => ({ name }));
  assert.deepEqual(companyBadges([]), []);
  assert.deepEqual(companyBadges(p("David", "michelle")), [{ text: "D", title: "David" }, { text: "M", title: "michelle" }]);
  assert.deepEqual(companyBadges(p("Al", "Bo", "Cy")).map((b) => b.text), ["A", "B", "+1"]);
  assert.deepEqual(companyBadges(p("Al", "Bo", "Cy", "Di", "Ed")).at(-1), { text: "+3", title: "Cy, Di and Ed" });
});

test("the cat board reads the activity sensor with each cat's picture", async () => {
  const { catBoard } = await import("../../custom_components/sextant/frontend/sextant-where.js");
  const states = {
    "sensor.sextant_cat_activity": { attributes: { day: [{ entity: "leela", name: "Leela", points: 17.6 }, { entity: "fry", name: "Fry", points: 0 }], week: [] } },
    "person.leela": { attributes: { entity_picture: "/l.jpg" } },
  };
  assert.deepEqual(catBoard(states, "sensor.sextant_cat_activity"), [
    { slug: "leela", name: "Leela", points: 17.6, person: "person.leela", location: "sensor.leela_sextant_pet_location", picture: "/l.jpg" },
    { slug: "fry", name: "Fry", points: 0, person: "person.fry", location: "sensor.fry_sextant_pet_location", picture: null },
  ]);
  assert.deepEqual(catBoard(states, "sensor.sextant_cat_activity", "week"), []);
  assert.deepEqual(catBoard({}, "sensor.sextant_cat_activity"), []);
});

test("holiday pictures: New Year beats everything, Christmas by the sensor or a spot named for it", async () => {
  const { catBoard, holidayPicture } = await import("../../custom_components/sextant/frontend/sextant-where.js");
  assert.equal(holidayPicture("none", "Couch", "/ny", "/xm"), null);
  assert.equal(holidayPicture("christmas", "Couch", "/ny", "/xm"), "/xm");
  assert.equal(holidayPicture("none", "Morning Room CHRISTMAS Tree", "/ny", "/xm"), "/xm");
  assert.equal(holidayPicture("new_year", "Morning Room Christmas Tree", "/ny", "/xm"), "/ny");   // New Year wins, at the tree too
  assert.equal(holidayPicture("new_year", "Morning Room Christmas Tree", null, "/xm"), "/xm");    // no New Year one: the tree still counts
  assert.equal(holidayPicture(undefined, "Couch", "/ny", "/xm"), null);                           // no sensor yet

  const states = (holiday) => ({
    "sensor.sextant_holiday": { state: holiday },
    "sensor.sextant_cat_activity": { attributes: { day: [{ entity: "leela", points: 3 }, { entity: "fry", points: 1 }] } },
    "person.leela": { attributes: { entity_picture: "/l.jpg" } },
    "person.fry": { attributes: { entity_picture: "/f.jpg" } },
    "sensor.leela_sextant_pet_location": { state: "Morning Room Christmas Tree", attributes: { spot: "Morning Room Christmas Tree" } },
    "sensor.fry_sextant_pet_location": { state: "Couch", attributes: { spot: "Couch" } },
  });
  const pictures = { christmas: { leela: "/lx.jpg", fry: "/fx.jpg" }, new_year: { leela: "/ln.jpg", fry: "/fn.jpg" } };
  const pics = (st, p = pictures) => catBoard(st, "sensor.sextant_cat_activity", "day", p).map((r) => r.picture);
  assert.deepEqual(pics(states("none")), ["/lx.jpg", "/f.jpg"]);   // only Leela is at the tree
  assert.deepEqual(pics(states("christmas")), ["/lx.jpg", "/fx.jpg"]);
  assert.deepEqual(pics(states("new_year")), ["/ln.jpg", "/fn.jpg"]);
  assert.deepEqual(pics(states("christmas"), {}), ["/l.jpg", "/f.jpg"]);   // no holiday pictures: their own photos
  // The map goes by the person's slug when the collar has another name; an inherited key is no picture.
  const tagged = { ...states("none"), "sensor.sextant_cat_activity": { attributes: { day: [{ entity: "leela_tag", person: "person.leela", points: 3 }] } } };
  assert.deepEqual(catBoard(tagged, "sensor.sextant_cat_activity", "day", pictures).map((r) => [r.slug, r.picture]), [["leela", "/lx.jpg"]]);
  assert.deepEqual(catBoard({ ...states("christmas"), "sensor.sextant_cat_activity": { attributes: { day: [{ entity: "constructor" }] } } },
    "sensor.sextant_cat_activity", "day", { christmas: {} }).map((r) => r.picture), [null]);
  // An unavailable sensor that kept the tree spot is no Christmas.
  const gone = { ...states("none"), "sensor.leela_sextant_pet_location": { state: "unavailable", attributes: { spot: "Morning Room Christmas Tree" } } };
  assert.deepEqual(pics(gone), ["/l.jpg", "/f.jpg"]);

  // The where card: an entry's holiday pictures beat its resting_picture; away, only the day counts.
  const pet = (attrs, holiday = "none") => ({ "sensor.sextant_holiday": { state: holiday },
    "sensor.p_sextant_pet_location": { state: "x", attributes: { kind: "spot", activity: "still", ...attrs } } });
  const entry = [{ entity: "sensor.p_sextant_pet_location", christmas_picture: "/local/p-xmas.jpg", new_year_picture: "/local/p-ny.jpg", resting_picture: "/local/p-sleepy.jpg" }];
  const T = 1_000_000;
  assert.equal(whereRows(pet({ spot: "Morning Room Christmas Tree" }), entry, T)[0].picture, "/local/p-xmas.jpg");
  assert.equal(whereRows(pet({ spot: "Couch" }), entry, T)[0].picture, "/local/p-sleepy.jpg");
  assert.equal(whereRows(pet({ spot: "Couch" }, "christmas"), entry, T)[0].picture, "/local/p-xmas.jpg");
  assert.equal(whereRows(pet({ spot: "Morning Room Christmas Tree" }, "new_year"), entry, T)[0].picture, "/local/p-ny.jpg");
  assert.equal(whereRows(pet({ kind: "zone", presence: "away", spot: "Morning Room Christmas Tree" }), entry, T)[0].picture, null);
  assert.equal(whereRows(pet({ kind: "zone", presence: "away" }, "new_year"), entry, T)[0].picture, "/local/p-ny.jpg");
  const stale = { "sensor.p_sextant_pet_location": { state: "unavailable", attributes: { spot: "Morning Room Christmas Tree" } } };
  assert.notEqual(whereRows(stale, entry, T)[0].picture, "/local/p-xmas.jpg");
});

test("away pictures: shown while away, over Christmas and resting, under New Year; not while unavailable", async () => {
  const { catBoard, holidayPicture } = await import("../../custom_components/sextant/frontend/sextant-where.js");
  assert.equal(holidayPicture("christmas", "Couch", "/ny", "/xm", "/aw"), "/aw");
  assert.equal(holidayPicture("new_year", null, "/ny", "/xm", "/aw"), "/ny");
  assert.equal(holidayPicture("new_year", null, null, "/xm", "/aw"), "/aw");
  assert.equal(holidayPicture("none", "Couch", "/ny", "/xm", null), null);

  const T = 1_000_000, loc = "sensor.p_sextant_pet_location";
  const pet = (state, attrs, holiday = "none") => ({ "sensor.sextant_holiday": { state: holiday }, [loc]: { state, attributes: attrs } });
  const entry = [{ entity: loc, away_picture: "/local/p-away.jpg", christmas_picture: "/local/p-xmas.jpg", new_year_picture: "/local/p-ny.jpg", resting_picture: "/local/p-sleepy.jpg" }];
  const gone = { kind: "zone", presence: "away", source: "none" };   // a collar nobody hears
  assert.equal(whereRows(pet("away", gone), entry, T)[0].picture, "/local/p-away.jpg");
  assert.equal(whereRows(pet("away", gone, "christmas"), entry, T)[0].picture, "/local/p-away.jpg");
  assert.equal(whereRows(pet("away", gone, "new_year"), entry, T)[0].picture, "/local/p-ny.jpg");
  assert.equal(whereRows(pet("Couch", { kind: "spot", spot: "Couch", activity: "still" }), entry, T)[0].picture, "/local/p-sleepy.jpg");   // home: never
  assert.equal(whereRows(pet("Outside", { kind: "outside" }), entry, T)[0].picture, null);   // in the garden is not away
  assert.notEqual(whereRows(pet("unavailable", gone), entry, T)[0].picture, "/local/p-away.jpg");   // a restart is not away
  assert.notEqual(whereRows(pet("unknown", gone), entry, T)[0].picture, "/local/p-away.jpg");       // nor a sensor that kept its last attributes
  assert.equal(whereRows(pet("away", { ...gone, activity: "still" }), entry, T)[0].picture, "/local/p-away.jpg");   // over the resting picture
  assert.equal(whereRows(pet("away", { presence: "away" }), entry, T)[0].picture, "/local/p-away.jpg");   // either attribute alone
  assert.equal(whereRows(pet("Work", { kind: "zone", zone: "work" }), entry, T)[0].picture, "/local/p-away.jpg");
  // A person's entry works the same way, over the person's photo.
  const human = { "person.q": { attributes: { entity_picture: "/q.jpg" } }, "sensor.q_sextant_person_location": { state: "away", attributes: gone } };
  assert.equal(whereRows(human, [{ entity: "sensor.q_sextant_person_location", person: "person.q", away_picture: "/q-away.jpg" }], T)[0].picture, "/q-away.jpg");
  assert.equal(whereRows(human, [{ entity: "sensor.q_sextant_person_location", person: "person.q" }], T)[0].picture, "/q.jpg");
  assert.equal(whereRows(pet("away", gone), [{ entity: loc }], T)[0].picture, null);   // no away picture: as before

  const board = (state, attrs, holiday = "none", pictures = { away: { p: "/pa.jpg" }, christmas: { p: "/px.jpg" }, new_year: { p: "/pn.jpg" } }) => catBoard({
    "sensor.sextant_holiday": { state: holiday }, "person.p": { attributes: { entity_picture: "/p.jpg" } }, [loc]: { state, attributes: attrs },
    "sensor.sextant_cat_activity": { attributes: { day: [{ entity: "p", points: 1 }] } },
  }, "sensor.sextant_cat_activity", "day", pictures)[0].picture;
  assert.equal(board("away", gone), "/pa.jpg");
  assert.equal(board("away", gone, "christmas"), "/pa.jpg");
  assert.equal(board("away", gone, "new_year"), "/pn.jpg");
  assert.equal(board("Couch", { kind: "spot", spot: "Couch" }), "/p.jpg");
  assert.equal(board("unavailable", gone), "/p.jpg");
  assert.equal(board("unknown", gone), "/p.jpg");
  assert.equal(board("Outside", { kind: "outside", presence: "away" }), "/p.jpg");   // outside is home, as on the where card
  assert.equal(whereRows(pet("Outside", { kind: "outside", presence: "away" }), entry, T)[0].picture, null);
  assert.equal(board("away", { presence: "away" }), "/pa.jpg");
  assert.equal(board("Vet", { kind: "zone", zone: "vet" }), "/pa.jpg");
  assert.equal(board("away", gone, "none", { away: {} }), "/p.jpg");   // no picture for this cat
});

test("daySpans: a dog's day by place, a dash indoors between trips out is one trip", async () => {
  const { daySpans, dayTrips, tripLine } = await import("../../custom_components/sextant/frontend/sextant-where.js");
  const T = 1_000_000, m = (x) => T + x * 60;
  const loc = [{ s: "Great Room", lu: m(0) }, { s: "Outside", lu: m(60) }, { s: "Kitchen", lu: m(70) }, { s: "Outside", lu: m(71) },
    { s: "unavailable", lu: m(80) }, { s: "Outside", lu: m(80.2) }, { s: "Foyer", lu: m(90) }, { s: "away", lu: m(120) }, { s: "Garage", lu: m(180) }];
  const floor = [{ s: "Ground Floor", lu: m(0) }, { s: "unknown", lu: m(120) }, { s: "Ground Floor", lu: m(180.01) }];
  const spans = daySpans(loc, floor, m(200), m(0));
  assert.deepEqual(spans.map((s) => [s.kind, Math.round((s.start - T) / 60), Math.round((s.end - T) / 60), s.floor]), [
    ["in", 0, 60, "Ground Floor"], ["out", 60, 90, null], ["in", 90, 120, "Ground Floor"], ["away", 120, 180, null], ["in", 180, 200, "Ground Floor"]]);
  const t = dayTrips(spans, m(30));
  assert.deepEqual([t.out.n, Math.round(t.out.secs / 60), t.away.n, Math.round(t.away.secs / 60)], [1, 30, 1, 60]);
  assert.equal(tripLine(t), "Out 1× · away 1× today");
  assert.equal(tripLine(dayTrips(spans.filter((s) => s.kind !== "away"), m(30))), "Out 1× today · 30m");
  assert.equal(tripLine(dayTrips([], m(30))), "Home all day");
  // A trip still under way runs to now; one that began before midnight counts its time from midnight.
  const now = daySpans([{ s: "Kitchen", lu: m(0) }, { s: "Outside", lu: m(50) }], [{ s: "Ground Floor", lu: m(0) }], m(54), m(0));
  assert.deepEqual(dayTrips(now, m(52)).out, { n: 1, secs: 120 });
  // A unknown that is still the state shows as unknown, not as the place before it.
  assert.equal(daySpans([{ s: "Kitchen", lu: m(0) }, { s: "unknown", lu: m(10) }], [{ s: "Ground Floor", lu: m(0) }], m(11), m(0)).at(-1).kind, null);
});

test("whereRows: a steps sensor's count, none when it is not a number", () => {
  const st = { ...states, "sensor.primrose_daily_steps": loc("11612", {}), "sensor.bad_steps": loc("unavailable", {}) };
  const [a, b] = whereRows(st, [{ entity: "sensor.meg_sextant_pet_location", steps: "sensor.primrose_daily_steps" }, { entity: "sensor.fry_sextant_pet_location", steps: "sensor.bad_steps" }], NOW);
  assert.equal(a.steps, 11612); assert.equal(b.steps, null);
});

test("daySpans: a dash indoors across two floors between trips out is still one trip", async () => {
  const { daySpans, dayTrips } = await import("../../custom_components/sextant/frontend/sextant-where.js");
  const T = 2_000_000, m = (x) => T + x * 60;
  const loc = [{ s: "Kitchen", lu: m(0) }, { s: "Outside", lu: m(10) }, { s: "Kitchen", lu: m(20) }, { s: "Landing", lu: m(21) }, { s: "Outside", lu: m(22) }, { s: "Kitchen", lu: m(30) }];
  const floor = [{ s: "Ground Floor", lu: m(0) }, { s: "Second Floor", lu: m(21) }, { s: "Ground Floor", lu: m(22) }];
  const spans = daySpans(loc, floor, m(40), m(0));
  assert.deepEqual(spans.map((s) => s.kind), ["in", "out", "in"]);
  assert.equal(dayTrips(spans, m(0)).out.n, 1);
});

// Picture resolvers: what an add-on registers to answer a row's picture.
afterEach(() => { delete globalThis.sextantAddons; });
const addonCfg = [{ entity: "sensor.socks_sextant_pet_location", person: "person.socks" }];
const addonStates = (state, attributes) => ({ "person.socks": loc("home", { entity_picture: "/person.jpg" }), "sensor.socks_sextant_pet_location": loc(state, attributes) });
const atHome = addonStates("Couch", { kind: "spot", room: "Great Room", spot: "Couch" });
const resolve = (...pictures) => { globalThis.sextantAddons = { interface: 1, pictures }; };
const pictureOf = (states) => whereRows(states, addonCfg, NOW)[0].picture;

test("a picture resolver is asked before the built-in pictures", () => {
  const seen = [];
  resolve({ id: "t", picture: (e, c) => { seen.push([e.entity, c.away, c.spot, c.st.state]); return c.away ? "/away.jpg" : null; } });
  assert.equal(pictureOf(addonStates("away", { presence: "away" })), "/away.jpg");
  assert.equal(pictureOf(atHome), "/person.jpg", "a resolver that answers null leaves today's choice");
  assert.deepEqual(seen, [["sensor.socks_sextant_pet_location", true, null, "away"], ["sensor.socks_sextant_pet_location", false, "Couch", "Couch"]]);
});

test("a resolver that throws does not cost the row its picture", () => {
  resolve({ id: "bad", picture: () => { throw new Error("x"); } }, { id: "none" }, { id: "number", picture: () => 7 });
  assert.equal(pictureOf(atHome), "/person.jpg");
  addons().pictures.push({ id: "good", picture: () => "/good.jpg" });
  assert.equal(pictureOf(atHome), "/good.jpg", "the ones after a bad one are still asked");
});

test("resolvers name the extra entities Strimmer must send", () => {
  resolve({ id: "bad", entities: () => { throw new Error("x"); } }, { id: "none" }, { id: "text", entities: () => "sensor.x" },
    { id: "t", entities: () => ["sensor.sextant_holiday"] });
  assert.deepEqual(pictureEntities({ entity: "sensor.x" }), ["sensor.sextant_holiday"]);
});

test("a resolver registered after the first call is used on the next one", () => {
  assert.equal(pictureOf(atHome), "/person.jpg");
  addons().pictures.push({ id: "late", picture: () => "/late.jpg" });
  assert.equal(pictureOf(atHome), "/late.jpg");
});

test("an add-on's global made first is not replaced", () => {
  const made = { interface: 1, pictures: [{ id: "first", picture: () => "/first.jpg" }] };
  globalThis.sextantAddons = made;
  assert.equal(pictureOf(atHome), "/first.jpg");
  assert.equal(addons(), made);
});

test("a malformed add-ons global costs no card its rows", () => {
  for (const made of [{ interface: 1 }, { interface: 1, pictures: {} }]) {
    globalThis.sextantAddons = made;
    assert.equal(pictureOf(atHome), "/person.jpg");
    assert.deepEqual(pictureEntities({ entity: "sensor.x" }), []);
    assert.equal(addons(), made);
  }
});

// What console.warn is given while fn runs.
const warnings = (fn) => {
  const said = [], real = console.warn;
  console.warn = (...args) => said.push(args);
  try { fn(); } finally { console.warn = real; }
  return said;
};

test("nothing the add-ons global does reaches the card", () => {
  const none = () => {
    assert.equal(pictureOf(atHome), "/person.jpg");
    assert.deepEqual(pictureEntities({ entity: "sensor.x" }), []);
  };
  globalThis.sextantAddons = { get pictures() { throw new Error("x"); } };
  none();
  const broken = [];
  broken[Symbol.iterator] = () => { throw new Error("x"); };
  for (const made of [{ pictures: broken }, { pictures: [null, 5, "x"] }, 5]) {
    globalThis.sextantAddons = made;
    assert.deepEqual(warnings(none), []);
  }
  Object.defineProperty(globalThis, "sextantAddons", { get() { throw new Error("x"); }, configurable: true });
  none();
});

test("a failing resolver whose id cannot be read is still only skipped", () => {
  const fail = () => { throw new Error("x"); };
  resolve({ id: Symbol("s"), picture: fail, entities: fail }, { get id() { throw new Error("y"); }, picture: fail, entities: fail },
    { id: "good", picture: () => "/good.jpg", entities: () => ["sensor.good"] });
  assert.equal(warnings(() => {
    assert.equal(pictureOf(atHome), "/good.jpg");
    assert.deepEqual(pictureEntities({ entity: "sensor.x" }), ["sensor.good"]);
  }).length, 2);
});

test("a resolver that adds resolvers while it is asked does not keep the card busy", () => {
  let calls = 0;
  const again = { id: "again", picture: () => { if (++calls < 50) addons().pictures.push(again); return null; },
    entities: () => { if (++calls < 50) addons().pictures.push(again); return []; } };
  resolve(again);
  assert.equal(pictureOf(atHome), "/person.jpg");
  assert.equal(calls, 1);
  pictureEntities({ entity: "sensor.x" });
  assert.equal(calls, 3, "the two there were when it was asked");
});

test("a failing resolver is reported once, not on every render", () => {
  const fail = () => { throw new Error("x"); };
  resolve({ id: "bad", picture: fail, entities: fail }, { id: "worse", picture: fail });
  const said = warnings(() => { for (let n = 0; n < 3; n++) { pictureOf(atHome); pictureEntities({ entity: "sensor.x" }); } });
  assert.deepEqual(said.map(([text]) => text), ["sextant add-on bad: picture", "sextant add-on worse: picture"]);
});
