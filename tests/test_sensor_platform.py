"""The sensor platform: setup creates a room/floor/nearest-room/spot sensor per
tracked device plus the accuracy diagnostic, migrates pre-3.8 names, drops
legacy duplicated-name entities and stale entries, and picks up things that
appear later through the state bus or Bermuda's coordinator."""
import asyncio
import types

import pytest

import sextant  # noqa: F401
from sextant import sensor as sn
from sextant import storage as st
from sextant import world
from sextant.const import ACCURACY_ENTITY_ID, ADDON_TOYBOX, GLOBAL_ENTITY_IDS, TOYBOX_ENTITY_IDS, UNTRACKED_ENTITY_ID

from conftest import make_hass
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _States:
    def __init__(self):
        self.states = {}

    def async_all(self, domain=None):
        return [types.SimpleNamespace(entity_id=e) for e in self.states]

    def async_remove(self, entity_id):
        self.states.pop(entity_id, None)


class _Bus:
    def __init__(self):
        self.listeners = {}

    def async_listen(self, event, cb):
        self.listeners[event] = cb
        return lambda: self.listeners.pop(event, None)


def _hass(tmp_path, tracked=None):
    hass = make_hass(tmp_path)
    hass.states = _States()
    hass.bus = _Bus()
    hass._tracked = tracked
    return hass


def _patch_bermuda(monkeypatch, hass, subscribe=None):
    monkeypatch.setattr(sn.bermuda_source, "async_get_tracked_device_prefixes", lambda h: h._tracked)
    monkeypatch.setattr(sn.bermuda_source, "async_subscribe", subscribe or (lambda h, cb: None))


def _added():
    calls = []

    def add(entities, update_before_add=False):
        calls.extend(entities)
    return calls, add


def test_setup_creates_sensors_and_the_accuracy_diagnostic(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat", "watch"})
    _patch_bermuda(monkeypatch, hass)
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    ids = sorted(e.entity_id for e in added)
    assert ids == sorted(list(GLOBAL_ENTITY_IDS) + [f"sensor.{t}_{k}" for t in ("cat", "watch") for k, _ in sn.SENSOR_KINDS])
    cat_room = hass.data["sextant_sensors"]["sensor.cat_sextant_room"]
    assert cat_room.name == "cat Sextant Room" and cat_room.unique_id == "sextant_room_cat"
    assert cat_room.state == "unknown" and cat_room.extra_state_attributes == {"area_id": None}
    assert cat_room._attr_device_info["identifiers"] == {("sextant", "cat")}
    acc = hass.data["sextant_sensors"][ACCURACY_ENTITY_ID]
    assert acc.native_value is None and acc.extra_state_attributes == {}
    assert hass.data["sextant_add_entities"] is add
    # Second setup: nothing is created twice, the old listener is replaced.
    run(sn.async_setup_entry(hass, None, add))
    # One per kind per thing, plus the global sensors (accuracy, untracked
    # people). Derived rather than counted, so adding a kind does not fail here.
    assert len(added) == 2 * len(sn.SENSOR_KINDS) + len(GLOBAL_ENTITY_IDS) and "state_changed" in hass.bus.listeners
    unt = hass.data["sextant_sensors"][UNTRACKED_ENTITY_ID]
    assert unt.native_value is None and unt._attr_unique_id == "sextant_untracked_people"


def test_setup_nests_under_the_bermuda_device_when_it_can_find_one(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    dev = dr.async_get(hass).add({("other", "x"), ("bermuda", "aa:bb")})
    er.async_get(hass).add("sensor.cat_distance_to_kitchen", platform="bermuda", device_id=dev.id)
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert hass.data["sextant_sensors"]["sensor.cat_sextant_floor"]._attr_device_info["via_device_id"] == dev.id
    assert sn.find_bermuda_via_device(hass, "dog") is None


def test_robot_sensors_link_to_the_original_vacuum_at_setup_and_later(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    run(st.save_layout(hass, {"robots": {
        "vacuum.rocky": {"floor": "G", "fit": {"transform": {"scale": 1}}},
        "vacuum.missing": {"floor": "G", "fit": {"transform": {"scale": 1}}},
    }}))
    dev = dr.async_get(hass).add({("roborock", "rocky")})
    reg = er.async_get(hass)
    reg.add("vacuum.rocky", platform="roborock", device_id=dev.id)
    reg.add("sensor.vacuum_rocky_sextant_room", unique_id="sextant_room_vacuum_rocky")
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    sensors = hass.data["sextant_sensors"]
    assert "sensor.vacuum_rocky_sextant_room" in reg.entities
    assert all(sensors[f"sensor.vacuum_rocky_{kind}"]._attr_device_info["via_device_id"] == dev.id
               for kind, _ in sn.SENSOR_KINDS)
    assert "sensor.vacuum_missing_sextant_room" not in sensors, "a vacuum Home Assistant does not know gets none"
    assert "via_device_id" not in sensors["sensor.cat_sextant_room"]._attr_device_info

    for kind, _ in sn.SENSOR_KINDS:
        sensors.pop(f"sensor.vacuum_rocky_{kind}")
    sn.ensure_sensors_for_things(hass, ["vacuum_rocky"])
    assert sensors["sensor.vacuum_rocky_sextant_floor"]._attr_device_info["via_device_id"] == dev.id


def test_setup_migrates_renamed_kinds_and_removes_legacy_and_stale_entries(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    reg.add("sensor.cat_sextant_zone", unique_id="sextant_zone_cat")  # pre-3.8 name
    reg.add("sensor.cat_sextant_sub_zone", unique_id="sextant_sub_zone_cat")
    reg.add("sensor.cat_sextant_room", unique_id="sextant_room_cat")  # blocks the zone rename
    reg.add("sensor.cat_cat_sextant_floor")  # legacy duplicated-name id
    hass.states.states["sensor.cat_cat_sextant_floor"] = "x"
    reg.add("sensor.gone_sextant_floor", unique_id="sextant_floor_gone")  # no longer tracked
    reg.add("sensor.cat_sextant_floor_2", unique_id="sextant_floor_cat")  # wrong entity_id for its unique_id
    reg.add(ACCURACY_ENTITY_ID, unique_id="sextant_position_accuracy")
    reg.add("sensor.someone_else", platform="other", unique_id="sextant_zone_other")
    reg.add("binary_sensor.kitchen_sextant_occupancy", unique_id="sextant_room_occupancy_ground_floor_kitchen")  # a room's, not a thing's
    reg.add("device_tracker.alex_sextant", unique_id="sextant_person_tracker_alex")  # a person's tracker
    reg.add("switch.kitchen_sextant_force_occupied", unique_id="sextant_room_force_ground_floor_kitchen")  # a room's force switch
    reg.add("switch.stray_sextant", unique_id="sextant_room_occupancy_ground_floor_stray")  # a room prefix on a switch is not a room's sensor
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    ids = set(reg.entities)
    assert "binary_sensor.kitchen_sextant_occupancy" in ids and "device_tracker.alex_sextant" in ids
    assert "switch.kitchen_sextant_force_occupied" in ids and "switch.stray_sextant" not in ids
    assert "sensor.cat_sextant_spot" in ids and "sensor.cat_sextant_sub_zone" not in ids
    assert "sensor.cat_sextant_zone" not in ids  # rename blocked -> removed
    assert "sensor.cat_cat_sextant_floor" not in ids and "sensor.cat_cat_sextant_floor" not in hass.states.states
    assert "sensor.gone_sextant_floor" not in ids
    assert "sensor.cat_sextant_floor" in ids and "sensor.cat_sextant_floor_2" not in ids
    assert ACCURACY_ENTITY_ID in ids and "sensor.someone_else" in ids


def test_legacy_entity_id_detection():
    assert sn.is_legacy_sextant_entity_id("sensor.cat_cat_sextant_floor")
    assert sn.is_legacy_sextant_entity_id("sensor.my_watch_my_watch_sextant_zone")
    assert not sn.is_legacy_sextant_entity_id("sensor.cat_sextant_floor")
    assert not sn.is_legacy_sextant_entity_id("sensor.cat_dog_sextant_floor")
    assert not sn.is_legacy_sextant_entity_id("sensor.cat_cat_sextant_spot")
    assert not sn.is_legacy_sextant_entity_id("binary_sensor.cat_cat_sextant_floor")
    assert not sn.is_legacy_sextant_entity_id("sensor.cat_cat_other")


def test_filtered_entities_fall_back_to_bermuda_distance_states(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked=None)
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    reg.add("sensor.cat_distance_to_kitchen", platform="bermuda")
    reg.add("sensor.mmwave_distance_to_detection_object", platform="esphome")
    for e in ("sensor.cat_distance_to_kitchen", "sensor.cat_distance_to_hall", "sensor.mmwave_distance_to_detection_object", "sensor.unrelated"):
        hass.states.states[e] = "1"
    assert sn.get_filtered_entities(hass) == ["cat"]
    hass._tracked = {"b", "a"}
    assert sn.get_filtered_entities(hass) == ["a", "b"]


def test_new_distance_entity_and_bermuda_updates_create_sensors_later(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked=None)
    subs = []

    def subscribe(h, cb):
        subs.append(cb)
        return lambda: subs.clear()

    _patch_bermuda(monkeypatch, hass, subscribe)
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert sorted(e.entity_id for e in added) == sorted(GLOBAL_ENTITY_IDS)

    # A brand-new Bermuda distance entity appears on the state bus.
    er.async_get(hass).add("sensor.dog_distance_to_hall", platform="bermuda")
    hass.states.states["sensor.dog_distance_to_hall"] = "2"
    listener = hass.bus.listeners["state_changed"]
    listener(types.SimpleNamespace(data={"entity_id": "sensor.dog_distance_to_hall", "old_state": "1"}))  # an update: ignored
    assert len(added) == len(GLOBAL_ENTITY_IDS)
    listener(types.SimpleNamespace(data={"entity_id": "sensor.dog_distance_to_hall", "old_state": None}))
    assert sorted(e.entity_id for e in added if e.entity_id not in GLOBAL_ENTITY_IDS) == sorted(f"sensor.dog_{k}" for k, _ in sn.SENSOR_KINDS)

    # Bermuda's coordinator reports a new tracked set: only the change is acted on.
    hass._tracked = {"dog", "cat"}
    subs[0]()
    assert "sensor.cat_sextant_room" in hass.data["sextant_sensors"]
    n = len(added)
    subs[0]()  # same set: no registry walk, nothing added
    assert len(added) == n

    # Unloading: late events are ignored.
    hass.data["sextant_sensors"] = None
    listener(types.SimpleNamespace(data={"entity_id": "sensor.x_distance_to_y", "old_state": None}))
    subs[0]()
    assert len(added) == n


def test_subscribe_retries_until_bermuda_is_there(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked=set())
    attempts = []
    monkeypatch.setattr(sn.bermuda_source, "async_get_tracked_device_prefixes", lambda h: h._tracked)
    monkeypatch.setattr(sn.bermuda_source, "async_subscribe", lambda h, cb: attempts.append(cb) or (None if len(attempts) < 2 else (lambda: None)))
    scheduled = []
    monkeypatch.setattr(sn, "async_call_later", lambda h, delay, fn: scheduled.append((delay, fn)) or "unsub")
    run(sn.async_setup_entry(hass, None, lambda *a, **k: None))
    assert len(attempts) == 1 and scheduled and scheduled[0][0] == 30
    assert hass.data["sextant_bermuda_retry_unsub"] == "unsub"
    scheduled[0][1]()  # the retry lands: subscribed
    assert len(attempts) == 2 and callable(hass.data["sextant_bermuda_listener_unsub"])


def test_a_never_seen_thing_still_has_usable_location_attributes():
    """
    An entity that has never been published must not report missing attributes.

    A thing added but not yet heard - a FindMy tag with a flat battery, say -
    exists as entities from the moment it is tracked. An automation reading
    state_attr(..., "kind") on one should get the shape it will always get
    rather than None, which is indistinguishable from a bug in its own template.
    """
    loc = sn.CustomDistanceSensor("tag Sextant Location", "sextant_location_tag",
                                  "sensor.tag_sextant_location", "tag",
                                  attrs=sn.INITIAL_ATTRS["sextant_location"])
    assert loc.state == "unknown"
    assert loc.extra_state_attributes == {"kind": "room", "room": "unknown", "spot": None, "floor": "unknown",
                                          "area_id": None, "floor_id": None}

    # And the seeded dict must not be shared between sensors.
    other = sn.CustomDistanceSensor("x", "sextant_location_x", "sensor.x_sextant_location", "x",
                                    attrs=sn.INITIAL_ATTRS["sextant_location"])
    other._attrs["room"] = "Kitchen"
    assert loc.extra_state_attributes["room"] == "unknown"
    assert sn.INITIAL_ATTRS["sextant_location"]["room"] == "unknown"


def test_sextant_sensors_are_pushed_not_polled():
    """Polled, Home Assistant wrote each sensor's state every 30 s whatever
    the cycle had decided to write."""
    from sextant import sensor as sensor_mod

    for cls in (sensor_mod.CustomDistanceSensor, sensor_mod.SextantUntrackedSensor, sensor_mod.SextantAccuracySensor):
        assert cls._attr_should_poll is False


def test_location_sensor_restores_last_state_over_a_restart():
    """Leela read Unknown for 10 s after every HA restart: the sensor was
    added with its seed state and only the first cycle gave it a room."""

    loc = sn.CustomDistanceSensor("leela Sextant Location", "sextant_location_leela",
                                  "sensor.leela_sextant_location", "leela",
                                  attrs=sn.INITIAL_ATTRS["sextant_location"])
    loc._test_last_state = types.SimpleNamespace(state="Box Room", attributes={"kind": "room", "room": "Box Room"})
    asyncio.run(loc.async_added_to_hass())
    assert loc.state == "Box Room"
    assert loc.extra_state_attributes["room"] == "Box Room"

    # A cycle that ran before the add wins over the recorded value, even
    # when it found nothing; an unavailable record is not worth restoring.
    for found in ("Kitchen", "unknown"):
        fresh = sn.CustomDistanceSensor("x", "sextant_location_x", "sensor.x_sextant_location", "x",
                                        attrs=sn.INITIAL_ATTRS["sextant_location"])
        hass = types.SimpleNamespace(data={"sextant_sensors": {"sensor.x_sextant_location": fresh}})
        sextant.update_sextant_sensor_state(hass, "sensor.x_sextant_location", found)
        fresh._test_last_state = types.SimpleNamespace(state="Box Room", attributes={})
        asyncio.run(fresh.async_added_to_hass())
        assert fresh.state == found
    stale = sn.CustomDistanceSensor("y", "sextant_location_y", "sensor.y_sextant_location", "y")
    stale._test_last_state = types.SimpleNamespace(state="unavailable", attributes={})
    asyncio.run(stale.async_added_to_hass())
    assert stale.state == "unknown"


def test_only_an_empty_device_may_be_deleted_from_the_ui(tmp_path):
    hass = _hass(tmp_path, tracked=set())
    empty, used = dr.async_get(hass).add({("sextant", "gone")}), dr.async_get(hass).add({("sextant", "cat")})
    er.async_get(hass).add("sensor.cat_sextant_room", device_id=used.id)
    assert run(sextant.async_remove_config_entry_device(hass, None, empty)) is True
    assert run(sextant.async_remove_config_entry_device(hass, None, used)) is False


def test_person_and_thing_devices_are_named_without_sextant():
    """Neither a person nor a thing device carries "(Sextant)" in its name."""
    person = sn.CustomDistanceSensor("Meg Room", "sextant_person_room_meg", "sensor.meg_sextant_pet_room", "person_meg", device_name="Meg")
    thing = sn.CustomDistanceSensor("meg Sextant Room", "sextant_room_meg", "sensor.meg_sextant_room", "meg")
    assert person._attr_device_info["name"] == "Meg" and thing._attr_device_info["name"] == "meg"


def test_setup_brings_back_a_battery_sensor_made_before_and_drops_an_untracked_ones(tmp_path, monkeypatch):
    """Made at once, so it restores its last level: a dead collar never sends the advert that would make it."""
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    reg.add("sensor.cat_sextant_battery", unique_id="sextant_battery_cat")
    reg.add("sensor.gone_sextant_battery", unique_id="sextant_battery_gone")
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert "sensor.cat_sextant_battery" in {e.entity_id for e in added}
    assert reg.async_get("sensor.gone_sextant_battery") is None
    assert "sensor.dog_sextant_battery" not in hass.data["sextant_sensors"]


@pytest.mark.parametrize("live, replayed", [(True, False), (False, True)])
def test_a_robot_has_sensors_while_home_assistant_has_the_vacuum_and_a_replay_does_as_recorded(tmp_path, monkeypatch, live, replayed):
    def setup():
        hass = _hass(tmp_path, tracked={"cat"})
        _patch_bermuda(monkeypatch, hass)
        run(st.save_layout(hass, {"robots": {"vacuum.robo": {"floor": "G", "fit": {"transform": {"scale": 1}}}}}))
        if live:
            er.async_get(hass).add("vacuum.robo", platform="roborock")
        run(sn.async_setup_entry(hass, None, _added()[1]))
        return "sensor.vacuum_robo_sextant_room" in hass.data["sextant_sensors"]
    assert setup() is live
    monkeypatch.setattr(world, "mode", "replay")
    monkeypatch.setattr(world, "_source", types.SimpleNamespace(
        answer=lambda i, name, args, default: replayed if (name, args) == ("registry.has", ("vacuum.robo",)) else default))
    assert setup() is replayed


def test_a_list_layout_and_a_deleted_vacuum_do_not_break_robot_sensors(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    run(st.save_layout(hass, {"robots": {"vacuum.gone": {"floor": "G", "fit": {"transform": {"scale": 1}}}}}))
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert "sensor.vacuum_gone_sextant_room" not in hass.data["sextant_sensors"], "no sensors for a vacuum HA no longer has"
    st._bucket(hass)["layout"] = [{"floor": []}]            # a legacy list layout
    sn.ensure_sensors_for_entity(hass, "dog", {}, [])        # must not raise


def test_the_battery_sensors_made_before_come_back_in_the_registrys_order_and_in_a_replay_as_recorded(tmp_path, monkeypatch):
    def setup(*things):
        hass = _hass(tmp_path, tracked={"ann", "cat", "dog"})
        _patch_bermuda(monkeypatch, hass)
        for thing in things:
            er.async_get(hass).add(f"sensor.{thing}_sextant_battery", unique_id=f"sextant_battery_{thing}")
        added, add = _added()
        run(sn.async_setup_entry(hass, None, add))
        return [e.entity_id for e in added if e.entity_id.endswith("_sextant_battery")]
    made = ["sensor.dog_sextant_battery", "sensor.ann_sextant_battery"]
    assert setup("dog", "ann") == made
    asked = []
    world.record(types.SimpleNamespace(tick=lambda *a: None, read=lambda i, name, args, answer: asked.append((name, args, answer))))
    try:
        assert setup("dog", "ann") == made
        assert [a for a in asked if a[0] == "registry.battery"] == [
            ("registry.battery", (thing,), entity_id) for thing, entity_id in (("ann", made[1]), ("cat", None), ("dog", made[0]))]
        world.replay(types.SimpleNamespace(
            answer=lambda i, name, args, default: "sensor.cat_sextant_battery" if (name, args) == ("registry.battery", ("cat",)) else default))
        assert setup() == ["sensor.cat_sextant_battery"]
    finally:
        world.off()


@pytest.mark.parametrize("entries", [[], [types.SimpleNamespace(entry_id="toybox", disabled_by=None)]])
def test_the_core_no_longer_creates_either_toybox_sensor_and_never_deletes_its_registry_entry(tmp_path, monkeypatch, entries):
    """Sextant Pets Toybox makes them now, and takes the core's old registry entries over with their history
    (its handover.py finds them on platform sextant), also when it is installed after this core."""
    assert len(TOYBOX_ENTITY_IDS) == 2 and not TOYBOX_ENTITY_IDS & GLOBAL_ENTITY_IDS
    hass = _hass(tmp_path, tracked={"cat"})   # something tracked, so the clean-up runs
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: list(entries) if domain == ADDON_TOYBOX else [])
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    # Renamed since the old core last set up, which gave a renamed one its fixed id back each time: so does this one,
    # or the add-on would take it over under a name its cards do not read.
    renamed = reg.add("sensor.my_cats", unique_id="sextant_cat_activity")
    renamed.name, renamed.area_id = "Mine", "den"
    blocked = reg.add("sensor.my_holiday", unique_id="sextant_holiday")
    theirs = reg.add("sensor.sextant_holiday", platform=ADDON_TOYBOX, unique_id="sextant_holiday")   # the fixed id is taken
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    made = {e.entity_id for e in added}
    assert not TOYBOX_ENTITY_IDS & made and GLOBAL_ENTITY_IDS <= made
    assert reg.async_get("sensor.sextant_cat_activity") is renamed and (renamed.name, renamed.area_id) == ("Mine", "den")
    assert reg.async_get("sensor.my_cats") is None
    assert reg.async_get("sensor.my_holiday") is blocked and reg.async_get("sensor.sextant_holiday") is theirs, "never deleted to make room"
    # Nor are they a thing's sensors, for the prune of things no longer tracked (asked twice: it waits for a second look).
    assert [sn.prune_sensors_for_untracked(hass, {"cat"}) for _ in range(2)] == [0, 0]
    assert all(reg.entities.get(e.entity_id) is e for e in (renamed, blocked, theirs))


def test_a_toybox_sensor_stays_renamed_while_a_state_without_an_entry_has_its_fixed_id(tmp_path, monkeypatch):
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    renamed = reg.add("sensor.my_cats", unique_id="sextant_cat_activity")
    reg.states["sensor.sextant_cat_activity"] = {}
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert reg.async_get("sensor.my_cats") is renamed and reg.async_get("sensor.sextant_cat_activity") is None
    assert GLOBAL_ENTITY_IDS <= {e.entity_id for e in added}, "and the setup goes on"


def test_the_legacy_clean_up_takes_only_the_core_s_own_old_entries(tmp_path, monkeypatch):
    """It goes by the entity id alone (sensor.<name>_<name>_sextant_room): one of the two sensors renamed to such an
    id, or another integration's entity, was deleted with them."""
    hass = _hass(tmp_path, tracked={"cat"})
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    legacy = reg.add("sensor.cat_cat_sextant_room", unique_id="cat_cat_sextant_room")
    ours = reg.add("sensor.den_den_sextant_room", unique_id="sextant_holiday")
    theirs = reg.add("sensor.cats_cats_sextant_floor", platform=ADDON_TOYBOX, unique_id="sextant_cat_activity")
    other = reg.add("sensor.a_a_sextant_zone", platform="template", unique_id="x")
    hass.states.states.update(dict.fromkeys(["sensor.cat_cat_sextant_room", "sensor.gone_gone_sextant_room",
                                             "sensor.cats_cats_sextant_floor", "sensor.a_a_sextant_zone"], "x"))
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert legacy not in reg.entities.values()
    # The states go with the entries removed, and where there is no entry at all; never the state of one that is kept.
    assert {e for e in hass.states.states if e.endswith(("_room", "_floor", "_zone"))} == {"sensor.cats_cats_sextant_floor", "sensor.a_a_sextant_zone"}
    assert reg.async_get("sensor.sextant_holiday") is ours, "kept, and given its fixed id back"
    assert reg.async_get("sensor.cats_cats_sextant_floor") is theirs and reg.async_get("sensor.a_a_sextant_zone") is other


@pytest.mark.parametrize("tracked", [set(), {"cat"}])
def test_a_global_sensor_the_user_renamed_gets_its_id_back_and_keeps_its_registry_entry(tmp_path, monkeypatch, tracked):
    """Swept instead, the user's name, icon and area for it were gone, and its history with them."""
    hass = _hass(tmp_path, tracked=tracked)
    _patch_bermuda(monkeypatch, hass)
    reg = er.async_get(hass)
    renamed = {}
    for fixed in GLOBAL_ENTITY_IDS:
        entry = reg.add(fixed.replace("sensor.sextant_", "sensor.my_"), unique_id=fixed.removeprefix("sensor."))
        entry.name, entry.icon, entry.area_id = "Mine", "mdi:cat", "den"
        renamed[fixed] = entry
    legacy = reg.add("sensor.gone_sextant_room", unique_id="sextant_room_gone")
    alike = reg.add("binary_sensor.old", unique_id="sextant_people_home")   # only a sensor is one of the five
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    for fixed, entry in renamed.items():
        assert reg.async_get(fixed) is entry and (entry.name, entry.icon, entry.area_id) == ("Mine", "mdi:cat", "den")
    if tracked:   # with nothing tracked the clean-up does not run
        assert legacy not in reg.entities.values() and alike not in reg.entities.values()


def test_every_global_sensors_unique_id_is_its_fixed_id(tmp_path, monkeypatch):
    """The clean-up knows them by that."""
    hass = _hass(tmp_path, tracked=set())
    _patch_bermuda(monkeypatch, hass)
    added, add = _added()
    run(sn.async_setup_entry(hass, None, add))
    assert {f"sensor.{e.unique_id}" for e in added} == GLOBAL_ENTITY_IDS
