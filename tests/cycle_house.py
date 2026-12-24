"""A small scripted house for real engine passes with a recording open: a 10 m square floor with a proxy in
each corner, a phone and a tag that Bermuda tracks, the phone's owner, and the entities of a house around them."""
import math
import sys
import time
import types

import sextant
from sextant import cycle_recorder, sensor, storage, world
from conftest import make_hass
from test_bermuda_source import _install_bermuda_api
from test_cycle_recorder import _WINDOW, _state, _wire
from test_positioning import _reset_thing_state, _square_layout

# Made up: bytes counting up, so no real device can have them.
PHONE_ID = "".join(f"{n:02x}" for n in range(0x10, 0x20))
UNRELATED_KEY = "".join(f"{n:02x}" for n in range(0x30, 0x40))
CAMERA_KEY = "".join(f"{n:02x}" for n in range(0x70, 0x80))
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


def _snapshot(places):
    """Bermuda's answer with each thing heard by all four corners from where it is."""
    devices = {}
    for (slug, address), (x, y) in places.items():
        scanners = {}
        for receiver in _layout()["floor"][0]["receivers"]:
            d = math.hypot(receiver["cords"]["x"] / 100 - x, receiver["cords"]["y"] / 100 - y)
            scanners[receiver["address"]] = {"name": receiver["entity_id"], "slug": receiver["entity_id"], "address": receiver["address"],
                                             "unique_id": receiver["address"], "distance": d, "age": 0.5, "rssi": -60}
        devices[address] = {"name": slug, "slug": slug, "unique_id": address, "tracked": True, "scanners": scanners}
    return {"version": 1, "stamp": time.monotonic(), "devices": devices}


async def open_house(tmp_path, monkeypatch):
    """(hass, bermuda, asked) with a recording open. `bermuda(on)` puts Bermuda's API there or takes it away."""
    _reset_thing_state()
    for clock in ("_events_from", "_rooms_from"):   # the engine sets these at its first pass: put back for the other tests
        monkeypatch.setattr(sextant, clock, getattr(sextant, clock))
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

    def bermuda(on, x=2.0):
        if not on:
            for name in ("custom_components.bermuda", "custom_components.bermuda.api"):
                monkeypatch.setitem(sys.modules, name, None)
            sextant.bermuda_source.async_invalidate_cache(hass)
            return
        places = {("phone", PHONE_ID): (x, 3.0), ("tag", "02:00:00:00:03:01"): (8.0, 6.0)}
        api = _install_bermuda_api(monkeypatch, _snapshot(places),
                                   types.SimpleNamespace(async_add_listener=lambda cb: lambda: None))
        api.SNAPSHOT_FEATURES = ("tracked_devices",)
        api.async_get_tracked_devices = lambda hass: {address: {"slug": slug, "unique_id": address} for slug, address in places}
        sextant.bermuda_source.async_invalidate_cache(hass)

    bermuda(True)
    await cycle_recorder.async_open(hass, "1.2.3")
    asked = Asked(world._sink)
    world.record(asked)
    return hass, bermuda, asked


async def start(hass):
    """The start steps the first cycle needs: the layout, and the sensor platform."""
    await sextant._start_layout(hass)
    await sensor.async_setup_entry(hass, types.SimpleNamespace(entry_id="e", options={}, async_on_unload=lambda f: None), lambda *a, **k: None)
