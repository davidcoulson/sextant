"""A small scripted house for real engine passes with a recording open: a 10 m square floor with a proxy in
each corner, a phone and a tag that Bermuda tracks, the phone's owner, and the entities of a house around them."""
import asyncio
import copy
import functools
import math
import os
import sys
import time
import types
from datetime import datetime, timezone

import pytest

from conftest import make_hass  # first: run as a script, nothing else has put the engine on the path

import sextant
from sextant import cycle_recorder, sensor, storage, world
from test_bermuda_source import _install_bermuda_api
from test_cycle_recorder import _WINDOW, _state, _wire
from test_positioning import _reset_thing_state, _square_layout

# Made up: bytes counting up, so no real device can have them.
PHONE_ID = "".join(f"{n:02x}" for n in range(0x10, 0x20))
UNRELATED_KEY = "".join(f"{n:02x}" for n in range(0x30, 0x40))
CAMERA_KEY = "".join(f"{n:02x}" for n in range(0x70, 0x80))
TAG = "tag"   # the slug of the tag
PERSON, GPS = "person.robin", "device_tracker.robins_phone"
PHONE_WIFI = "device_tracker.robins_phone_wifi"


class Asked:
    """The recorder, and every read the engine made while it was open: (tick, name, arguments)."""

    def __init__(self, sink):
        self._sink, self.reads = sink, []

    def __getattr__(self, name):
        return getattr(self._sink, name)

    def skip(self, i, name, args):
        self.reads.append((i, name, args))
        return self._sink.skip(i, name, args)


def _layout():
    layout = _square_layout()
    for n, receiver in enumerate(layout["floor"][0]["receivers"]):
        receiver["address"] = f"02:00:00:00:00:0{n}"
    return {**layout, "thing_ids": {"phone": PHONE_ID}, "thing_owners": {"phone": PERSON}, "thing_classes": {"phone": "phone"},
            "person_trackers": {PERSON: [GPS]}, "tuning": {"person_log_hours": 0.0}}


def _evening_layout():
    """The house with a floor above, the same proxies on it three metres up, and a cat and a bunch of keys."""
    layout = _layout()
    up = copy.deepcopy(layout["floor"][0])
    up["name"] = "Up"
    for n, receiver in enumerate(up["receivers"]):
        receiver.update(entity_id=f"u{n}", address=f"02:00:00:00:01:1{n}")
    for zone, name in zip(up["zones"], ("Bedroom", "Study")):
        zone.update(zone_id=name.lower(), entity_id=name)
    layout["floor"][0]["level"], up["level"] = 0, 1
    layout["floor"].append(up)
    layout["thing_classes"].update(cat="cat", keys="tag")
    return layout


def _evening_places(n):
    """The cat goes upstairs just before the evening ends. The keys lie by the first proxy. Not on round numbers: a
    value the engine rounds must not be a tie."""
    return {("cat", "02:00:00:00:03:02"): (3.13, 7.07, 3.0 if n >= 28 else 0.0), ("keys", "02:00:00:00:03:03"): (0.31, 0.17)}


def _snapshot(places, stamp=None, layout=None):
    """Bermuda's answer with each thing heard by every proxy from where it is; the floors are three metres apart."""
    devices = {}
    receivers = [(receiver, 3.0 * level) for level, floor in enumerate((layout or _layout())["floor"]) for receiver in floor["receivers"]]
    for (slug, address), (x, y, *up) in places.items():
        scanners = {}
        for receiver, z in receivers:
            d = math.hypot(receiver["cords"]["x"] / 100 - x, receiver["cords"]["y"] / 100 - y, z - sum(up))
            scanners[receiver["address"]] = {"name": receiver["entity_id"], "slug": receiver["entity_id"], "address": receiver["address"],
                                             "unique_id": receiver["address"], "distance": d, "age": 0.5, "rssi": -60}
        devices[address] = {"name": slug, "slug": slug, "unique_id": address, "tracked": True, "scanners": scanners}
    return {"version": 1, "stamp": time.monotonic() if stamp is None else stamp, "devices": devices}


def set_bermuda(hass, monkeypatch, on, x=2.0, stamp=None, more=None, layout=None):
    """Put Bermuda's API there, with the phone at `x` and `more` places of things, or take it away."""
    if not on:
        for name in ("custom_components.bermuda", "custom_components.bermuda.api"):
            monkeypatch.setitem(sys.modules, name, None)
        sextant.bermuda_source.async_invalidate_cache(hass)
        return
    places = {("phone", PHONE_ID): (x, 3.0), (TAG, "02:00:00:00:03:01"): (8.0, 6.0), **(more or {})}
    api = _install_bermuda_api(monkeypatch, _snapshot(places, stamp, layout),
                               types.SimpleNamespace(async_add_listener=lambda cb: lambda: None))
    api.SNAPSHOT_FEATURES = ("tracked_devices",)
    api.async_get_tracked_devices = lambda hass: {address: {"slug": slug, "unique_id": address} for slug, address in places}
    sextant.bermuda_source.async_invalidate_cache(hass)


async def open_house(tmp_path, monkeypatch):
    """(hass, bermuda, asked) with a recording open. `bermuda(on)` puts Bermuda's API there or takes it away."""
    _reset_thing_state()
    for clock in ("_events_from", "_rooms_from"):   # the engine sets these at its first pass: put back for the other tests
        monkeypatch.setattr(sextant, clock, getattr(sextant, clock))
    for table in ("_last_seen", "_presence_published"):   # what the passes hear of the house's things: not for the other tests
        monkeypatch.setattr(sextant, table, {})
    hass = _wire(make_hass(tmp_path))
    hass.config.components = set()
    hass.services = types.SimpleNamespace(has_service=lambda *a: False)
    states = [
        _state(PERSON, "home"), _state("zone.home", "zoning", friendly_name="Home"),
        _state(GPS, "home", source_type="gps", latitude=1.0, longitude=2.0, gps_accuracy=10),
        _state(PHONE_WIFI, "home", source_type="router", mac="02:00:00:00:01:01", ap_mac="02:00:00:00:02:01", friendly_name="Robin's phone"),
        _state("sensor.vault", "locked", keys=[UNRELATED_KEY]),
        _state("camera.front", "idle", access_token=CAMERA_KEY, entity_picture=f"/api/camera_proxy/camera.front?token={CAMERA_KEY}"),
        *(_state(f"sensor.{thing}_distance_to_r{n}", "7.07", unit_of_measurement="m") for thing in ("phone", "tag") for n in range(4)),
        _state("sensor.desk_distance_to_detection_object", "1.2"), _state("sensor.phone_sextant_zone_sextant_zone", "Kitchen"),
    ]
    by_id = {st.entity_id: st for st in states}
    hass.states = types.SimpleNamespace(
        async_all=lambda domain=None: [st for st in states if domain is None or st.entity_id.startswith(f"{domain}.")],
        get=by_id.get, async_remove=lambda eid: None)
    registry = cycle_recorder.er.async_get(hass)
    for st in states:
        if st.entity_id.startswith(("sensor.phone_distance", "sensor.tag_distance")):
            registry.add(st.entity_id, platform="bermuda")
    hass._store_backing[storage.STORAGE_KEY_LAYOUT] = _layout()
    hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
    for clock in ("last_liveness", "last_selftest", "last_history_flush"):   # the slow jobs are not due
        monkeypatch.setattr(sextant.update_tracked_entities, clock, time.time(), raising=False)

    bermuda = functools.partial(set_bermuda, hass, monkeypatch)
    bermuda(True)
    await cycle_recorder.async_open(hass, "1.2.3")
    asked = Asked(world._sink)
    world.record(asked)
    return hass, bermuda, asked


async def start(hass):
    """The start steps the first cycle needs: the layout, and the sensor platform."""
    await sextant._start_layout(hass)
    await sensor.async_setup_entry(hass, types.SimpleNamespace(entry_id="e", options={}, async_on_unload=lambda f: None), lambda *a, **k: None)


# --- the same house on the runner's stand-in Home Assistant, for a process of its own --- #

DOOR = "binary_sensor.dining_door"
VACUUM = "vacuum.robo"
GUEST, GUEST_WIFI, ACCESS_POINT = "person.sam", "device_tracker.sams_phone_wifi", "02:00:00:00:02:02"


class _Registry:
    """One of the stand-in's registries, with something in it: `found` holds the answers of its methods and its tables."""

    def __init__(self, nothing, **found):
        self._nothing = nothing
        self.__dict__.update(found)

    def __getattr__(self, name):
        return getattr(self._nothing, name)


def _device(device_id, **more):
    return types.SimpleNamespace(**{"id": device_id, "name": None, "name_by_user": None, "area_id": None, "connections": (), **more})


def _fill_registries(hass, monkeypatch):
    """What the four readers of the registries look for, each found. Returns the devices, for the house to change."""
    devices = {"d1": _device("d1"), "d2": _device("d2", name="Attic AP", connections={("mac", ACCESS_POINT)})}
    entities = {"sensor.phone_area": types.SimpleNamespace(entity_id="sensor.phone_area", platform="bermuda", device_id="d1"),
                VACUUM: types.SimpleNamespace(entity_id=VACUUM, platform="roborock", device_id=None)}
    batteries = {("sensor", "sextant", f"sextant_battery_{TAG}"): f"sensor.{TAG}_sextant_battery"}
    hass.data["_test_entity_registry"] = _Registry(
        hass.data["_test_entity_registry"], async_get=entities.get, async_get_entity_id=lambda *asked: batteries.get(asked))
    hass.data["_test_device_registry"] = _Registry(hass.data["_test_device_registry"], async_get=devices.get, devices=devices)
    # Not in conftest, and without it no access point is looked up. This one's device is in no area.
    monkeypatch.setitem(sys.modules, "homeassistant.helpers.area_registry", types.SimpleNamespace(async_get=lambda hass: None))
    return devices


async def house(config_dir, monkeypatch, write, evening=False, saved=None):
    """(hass, drive): the house on tools/cycle_standin.py with a recording open and the engine started, step by step in
    the order Home Assistant starts it. `write` gets each line it publishes, numbered as the tick that published it.
    `await drive(ticks)` walks the phone from the Kitchen into the Dining room, whose door then shuts, and on the way
    the plan is saved from the panel, the phone's device is given a name, and an access point's another: a cycle every five seconds of a clock that stands still inside each.
    `evening` is the house of _evening_layout. `saved` is a runtime store it starts from, a minute after it was written."""
    import cycle_standin  # noqa: PLC0415 - tools/ is on the path of whoever calls this
    hass = cycle_standin.build(config_dir, lambda line: write({"i": world._newest, **line}))
    cycle_standin.install(hass)
    from sextant import binary_sensor, device_tracker, switch  # noqa: PLC0415 - the tracker platform only imports after that
    hass.clock.t, hass.clock.m = saved["saved_at"] + 60 if saved else 1_800_000_000.0, 1_000.0
    hass.clock.reach()   # before the recording opens: its header and its end are on this clock too

    by_id = {st.entity_id: st for st in (
        _state(PERSON, "home"), _state("zone.home", "zoning", friendly_name="Home"),
        _state(GPS, "home", source_type="gps", latitude=1.0, longitude=2.0, gps_accuracy=10),
        _state(PHONE_WIFI, "home", source_type="router", mac="02:00:00:00:01:01", ap_mac="02:00:00:00:02:01", friendly_name="Robin's phone"),
        _state(GUEST, "home"), _state(GUEST_WIFI, "home", source_type="router", mac="02:00:00:00:01:02", ap_mac=ACCESS_POINT),
        _state(DOOR, "on"))}
    devices = _fill_registries(hass, monkeypatch)
    # What the house holds, and beside it what the engine's own entities have written: at once, as in Home Assistant.
    machine = hass.states

    def all_states(domain=None):
        return [st for st in (*by_id.values(), *machine.own.values())
                if st is not None and (domain is None or st.entity_id.startswith(f"{domain}."))]

    hass.states = types.SimpleNamespace(get=lambda entity_id: by_id.get(entity_id) or machine.own.get(entity_id), async_all=all_states,
                                        write=machine.write, register=machine.register, async_remove=machine.async_remove)

    async def step(name, function, *args):
        await cycle_standin.step(hass, name, function, hass, *args)

    layout = _evening_layout() if evening else _layout()
    layout["floor"][0]["zones"][1]["door"] = DOOR
    layout["robots"] = {VACUUM: {"floor": "F", "fit": {"transform": {"scale": 1.0}}}}
    layout["thing_owners"]["sams_phone"], layout["person_wifi"] = GUEST, {GUEST: [GUEST_WIFI]}   # known by Wi-Fi alone
    hass._store_backing[storage.STORAGE_KEY_LAYOUT] = layout
    if saved:
        hass._store_backing[storage.STORAGE_KEY_RUNTIME] = saved
    hass._store_backing[_WINDOW] = {"until": hass.clock.t + 3600, "max_mb": 100}
    set_bermuda(hass, monkeypatch, True, stamp=hass.clock.m)
    await cycle_recorder.async_open(hass, "1.2.3")

    # The functions as the engine calls them: world.TICKS holds them without the numbering a recording needs.
    for name, start in (("start", sextant._start_engine), ("platform.sensor", sensor.async_setup_entry),
                        ("platform.binary_sensor", binary_sensor.async_setup_entry), ("platform.switch", switch.async_setup_entry),
                        ("platform.device_tracker", device_tracker.async_setup_entry), ("start.layout", sextant._start_layout)):
        await step(name, start, *((hass.entry, hass.add) if name.startswith("platform.") else ()))
    await step("bermuda_updated", sensor._bermuda_updated)

    async def drive(ticks, steps=None):
        """`steps` are the ticks to live, when not all: those from a later one on begin with the door as it is by then."""
        for n in steps or range(ticks):
            hass.clock.t += 5
            hass.clock.m += 5
            # A quarter of the time in the Kitchen, then half a metre a step to the far side of the Dining room.
            set_bermuda(hass, monkeypatch, True, min(8.0, max(2.0, 2.0 + 0.5 * (n - ticks // 4))), hass.clock.m,
                        *((_evening_places(n), layout) if evening else ()))
            if n == ticks // 3:   # the plan is saved from the panel, outside every tick: a replay has it only from the layout line
                edited = copy.deepcopy(storage.get_layout(hass))
                edited["tuning"]["zone_switch_secs"] = 40.0
                storage._bucket(hass)["layout"] = edited   # what storage.save_layout leaves in memory
                storage._bump_layout_version(hass)
            if n == ticks // 2:   # with a device more, which is what tells the engine to look the access points up again
                devices["d1"].name_by_user, devices["d2"].name_by_user = "Robin's new phone", "Loft AP"
                devices["d3"] = _device("d3")
            if n >= ticks * 3 // 4 and by_id[DOOR].state == "on":
                by_id[DOOR] = _state(DOOR, "off")   # shut. A new state, as Home Assistant makes one for every change
                if evening:   # stamped with now, so the shutting is seen; and anew after a restart
                    by_id[DOOR].last_changed = by_id[DOOR].last_updated = datetime.fromtimestamp(hass.clock.t, timezone.utc)
            await step("cycle", sextant._cycle_once)

    return hass, drive


async def live_evening(folder, saved=None):
    """40 cycles of the evening, or the 20 after them from the store `saved`: (the runtime store at the end, every state published)."""
    import cycle_standin  # noqa: PLC0415 - as in house
    lines = []
    hass, drive = await house(folder, pytest.MonkeyPatch(), lambda line: lines.append(copy.deepcopy(line)), evening=True, saved=saved)
    await drive(40, range(40, 60) if saved else None)
    await cycle_recorder.async_close(hass)
    await cycle_standin.step(hass, "unload", sextant._save_runtime, hass, True)
    assert not [line for line in lines if line["k"] == "error"], lines
    return hass._store_backing[storage.STORAGE_KEY_RUNTIME], [line for line in lines if line["k"] == "state"]


if __name__ == "__main__":   # cycle_house.py <folder> <ticks> [<the tag's slug>]: live the house there; live.jsonl is what it published
    sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), "tools"))
    import cycle_standin

    async def live(folder, ticks):
        with open(os.path.join(folder, "live.jsonl"), "w") as f:
            hass, drive = await house(folder, pytest.MonkeyPatch(), lambda line: f.write(cycle_standin.text(line) + "\n"))
            await drive(ticks)
            await cycle_recorder.async_close(hass)

    TAG = (*sys.argv, TAG)[3]
    asyncio.run(live(sys.argv[1], int(sys.argv[2])))
