// Who gets a heading in the Live page's list (sextant-groups.js personGroups).
// Run: node --test tests/frontend
import { test } from "node:test";
import assert from "node:assert/strict";
import { personGroups, wifiPills } from "../../custom_components/sextant/frontend/sextant-groups.js";

const row = (ent) => ({ ent });
const rows = ["mika_phone", "emilie_watch", "spirit_tag", "suky_tag", "wallet", "vacuum"].map(row);

// The reference house: two people back from one phone each, named after them,
// two cats on their own tags, an unowned wallet and the vacuum.
const owners = { mika_phone: "person.mika", emilie_watch: "person.emilie", spirit_tag: "person.spirit", suky_tag: "person.suky" };
const classes = { mika_phone: "phone", emilie_watch: "watch", spirit_tag: "cat", suky_tag: "paw", vacuum: "robot" };

test("one thing is enough for a person's section, even named after them", () => {
  const { groups, pets, rest } = personGroups(rows, owners, classes);
  assert.deepEqual(groups.map((g) => g.person), ["person.mika", "person.emilie"]);
  assert.deepEqual(groups.map((g) => g.list.map((p) => p.ent)), [["mika_phone"], ["emilie_watch"]]);
  assert.deepEqual(pets.map((p) => p.ent), ["spirit_tag", "suky_tag"]);
  assert.deepEqual(rest.map((p) => p.ent), ["wallet", "vacuum"]);
});

test("a pet keeps no heading: their own tag is a plain row under Pets", () => {
  // Spirit owns only a cat tag - and would say nothing twice with a heading
  // over a row already reading "Spirit".
  const { groups, pets } = personGroups([row("spirit_tag")], { spirit_tag: "person.spirit" }, { spirit_tag: "cat" });
  assert.deepEqual(groups, []);
  assert.deepEqual(pets.map((p) => p.ent), ["spirit_tag"]);
});

test("a person with a pet-class thing and a phone keeps their section", () => {
  const mixed = [row("phone"), row("cat_tag")];
  const { groups, pets, rest } = personGroups(mixed, { phone: "person.mika", cat_tag: "person.mika" }, { phone: "phone", cat_tag: "cat" });
  assert.deepEqual(groups.map((g) => g.list.map((p) => p.ent)), [["phone", "cat_tag"]]);
  assert.deepEqual(pets, []);
  assert.deepEqual(rest, []);
});

test("with no owners at all everything is a plain row", () => {
  const { groups, pets, rest } = personGroups(rows, {}, classes);
  assert.deepEqual(groups, []);
  assert.deepEqual(pets.map((p) => p.ent), ["spirit_tag", "suky_tag"]);
  assert.deepEqual(rest.map((p) => p.ent), ["mika_phone", "emilie_watch", "wallet", "vacuum"]);
});

test("an owner that is not a person entity does not group", () => {
  const { groups, rest } = personGroups([row("a"), row("b")], { a: "person.x", b: "someting.else" }, {});
  assert.deepEqual(groups.map((g) => g.person), ["person.x"]);
  assert.deepEqual(rest.map((p) => p.ent), ["b"]);
});

test("a pet's battery badge: icon by the nearest ten, tone by band", async () => {
  const { petBattery } = await import("../../custom_components/sextant/frontend/sextant-groups.js");
  assert.deepEqual(petBattery(null), { icon: "mdi:battery-unknown", tone: "none" });
  assert.deepEqual(petBattery(100), { icon: "mdi:battery", tone: "ok" });
  assert.deepEqual(petBattery(51), { icon: "mdi:battery-50", tone: "ok" });
  assert.deepEqual(petBattery(50), { icon: "mdi:battery-50", tone: "mid" });
  assert.deepEqual(petBattery(31), { icon: "mdi:battery-30", tone: "mid" });
  assert.deepEqual(petBattery(30), { icon: "mdi:battery-30", tone: "low" });
  assert.deepEqual(petBattery(16), { icon: "mdi:battery-20", tone: "low" });
  assert.deepEqual(petBattery(15), { icon: "mdi:battery-20", tone: "crit" });
  assert.deepEqual(petBattery(3), { icon: "mdi:battery-outline", tone: "crit" });
});

test("Wi-Fi pills: hand picks come from the plan, and a removed or re-picked match is gone at once", () => {
  const wifi = { assigned: { "person.a": [{ entity: "device_tracker.mac", how: "name" }, { entity: "device_tracker.watch", how: "co-location" }, { entity: "device_tracker.old", how: "manual" }] } };
  const layout = { person_wifi: { "person.a": ["device_tracker.phone"], "person.b": ["device_tracker.watch"] }, wifi_ignored: ["device_tracker.mac"] };
  assert.deepEqual(wifiPills(layout, wifi, "person.a").map((w) => [w.entity, w.how]), [["device_tracker.phone", "manual"]]);
  assert.deepEqual(wifiPills({}, wifi, "person.a").map((w) => w.entity), ["device_tracker.mac", "device_tracker.watch"]);
  assert.deepEqual(wifiPills(undefined, undefined, "person.a"), []);
  // An old plan's single tracker as a string is still shown as the pick.
  assert.deepEqual(wifiPills({ person_wifi: { "person.a": "device_tracker.old" } }, wifi, "person.a").map((w) => [w.entity, w.how])[0], ["device_tracker.old", "manual"]);
});
