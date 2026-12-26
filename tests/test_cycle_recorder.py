"""sextant.record_cycles: the wiring of the recorder (sextant/cycle_recorder.py) to the engine and to Home Assistant."""
import asyncio
import json
import re
import subprocess
import sys
import threading
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import sextant
from conftest import make_hass
from sextant import bermuda_source, cycle_log, cycle_recorder, diagnostics, sensor, storage, world, ws
from test_bermuda_source import _install_bermuda_api
from test_cycle_log import unpacked
from test_setup import _Entry, _full_hass

# Made up: bytes counting up, so no real device can have them.
_ID = "".join(f"{n:02x}" for n in range(0xA0, 0xB0))
_OTHER = "".join(f"{n:02x}" for n in range(0xC0, 0xD0))
_IRK = "".join(f"{n:02x}" for n in range(0x50, 0x60))
_WINDOW = "sextant_cycle_log"


class _Bus:
    def __init__(self):
        self.listeners, self.fired = [], []

    def async_listen(self, event, cb):
        self.listeners.append((event, cb))
        return lambda: self.listeners.remove((event, cb))

    async_listen_once = async_listen

    def async_fire(self, event, data=None, context=None):
        self.fired.append(event)
        return [out for name, cb in list(self.listeners) if name == event
                for out in [cb(types.SimpleNamespace(event_type=event, data=data or {}))] if asyncio.iscoroutine(out)]

    async def fire_and_wait(self, event, data=None):
        for out in self.async_fire(event, data):
            await out


def _wire(hass):
    """What the recorder needs of Home Assistant. With `hass.held` a list, executor jobs wait in it."""
    hass.bus, hass.held, hass.loop = _Bus(), None, asyncio.get_running_loop()
    hass.config.time_zone, hass.config.latitude, hass.config.longitude = "UTC", 1.0, 2.0
    hass.found = []
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: hass.found, get=lambda eid: None, async_remove=lambda eid: None)
    hass.async_create_task = hass.loop.create_task

    def executor(fn, *args):
        done = hass.loop.create_future()
        if hass.held is not None:
            hass.held.append((fn, args))
        else:
            try:
                done.set_result(fn(*args))
            except Exception as err:  # noqa: BLE001
                done.set_exception(err)
        return done

    hass.async_add_executor_job = executor
    return hass


def _run_held(hass):
    jobs, hass.held = hass.held, []
    for fn, args in jobs:
        fn(*args)
    return len(jobs)


@pytest.fixture(autouse=True)
def _always_off(monkeypatch):
    monkeypatch.setattr(sys.modules["homeassistant.util"], "dt",
                        types.SimpleNamespace(get_default_time_zone=lambda: timezone.utc), raising=False)
    yield
    world.off()


@pytest.fixture
def notes(monkeypatch):
    out = []
    monkeypatch.setattr(cycle_recorder.persistent_notification, "async_create",
                        lambda hass, message, title=None, notification_id=None: out.append(message))
    return out


@pytest.fixture
def bermuda(monkeypatch):
    """The devices Bermuda tracks, for the test to fill."""
    devices = {}
    api = _install_bermuda_api(monkeypatch, {"version": 1, "devices": {}})
    api.SNAPSHOT_FEATURES = ("tracked_devices",)
    api.async_get_tracked_devices = lambda hass: devices
    return devices


async def _open(tmp_path, *, hours=1, max_mb=100, layout=None):
    hass = _wire(make_hass(tmp_path))
    hass._store_backing[_WINDOW] = {"until": time.time() + hours * 3600, "max_mb": max_mb}
    if layout is not None:
        hass._store_backing[storage.STORAGE_KEY_LAYOUT] = layout
    await cycle_recorder.async_open(hass, "1.2.3")
    return hass


async def _settle():
    for _ in range(10):
        await asyncio.sleep(0)


def _cycle(work):
    return world._numbered(work, lambda sink, i, args, t, m: sink.tick(i, "cycle", t, m))


def _push(work):
    return world._numbered(work, lambda sink, i, args, t, m: sink.push(i, "exit_door", (), t, m))


def _state(entity_id, state="on", **attributes):
    now = datetime(2026, 1, 2, tzinfo=timezone.utc)
    return types.SimpleNamespace(entity_id=entity_id, state=state, attributes=attributes, last_changed=now, last_updated=now)


def _folders(tmp_path):
    root = tmp_path / "sextant_cycle_log"
    return sorted(root.iterdir()) if root.exists() else []


def _text(tmp_path):
    return "\n".join(unpacked(p) for folder in _folders(tmp_path) for p in sorted(folder.iterdir()))


def _lines(tmp_path):
    return [line for line in map(json.loads, filter(None, _text(tmp_path).splitlines())) if "k" in line]


def _absent(tmp_path, *ids):
    bare = re.sub(r"[^0-9a-z]", "", _text(tmp_path).lower())
    return not any(device_id in bare for device_id in ids)


# --- secret ids never reach the disk ----------------------------------------- #


def test_a_device_first_heard_in_the_middle_of_a_tick_never_reaches_the_disk(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []

        def work(hass):
            hass.found = [_state("sensor.new", note=f"heard {_ID.upper()}_area today")]
            world.states(hass, "sensor")
            bermuda[_ID] = {"slug": "new", "unique_id": _ID}
            bermuda_source.async_get_tracked_devices(hass)

        _cycle(work)(hass)
        assert _run_held(hass) == 1
        assert "heard h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_an_id_seen_before_the_read_that_teaches_it_waits_for_that_read(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        hass.found = [_state("sensor.new", note=f"x{_ID}x")]
        _push(lambda hass: world.states(hass, "sensor"))(hass)
        assert hass.held == []   # nothing may be written yet
        bermuda[_ID] = {"slug": "new", "unique_id": _ID}
        _cycle(bermuda_source.async_get_tracked_devices)(hass)
        assert _run_held(hass) == 1
        assert [line["k"] for line in _lines(tmp_path)] == ["push", "read", "tick", "read"]
        assert _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_a_flush_leaves_what_was_queued_after_the_read_it_belongs_to(tmp_path, bermuda):
    """The executor may be late: by then an answer with an id nobody has taught yet can be queued."""
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        _cycle(bermuda_source.async_get_tracked_devices)(hass)
        hass.found = [_state("sensor.new", note=_ID)]
        _push(lambda hass: world.states(hass, "sensor"))(hass)
        _run_held(hass)
        assert [line["k"] for line in _lines(tmp_path)] == ["tick", "read"] and _absent(tmp_path, _ID)
        bermuda[_ID] = {"slug": "new", "unique_id": _ID}
        _cycle(bermuda_source.async_get_tracked_devices)(hass)
        _run_held(hass)
        assert len(_lines(tmp_path)) == 6 and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_a_private_ble_device_registered_while_recording_is_scrubbed(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        registry = cycle_recorder.er.async_get(hass)
        registry.add("sensor.watch_distance", platform="private_ble_device", unique_id=f"{_IRK}_estimated_distance")
        hass.bus.async_fire("entity_registry_updated", {"action": "create", "entity_id": "sensor.watch_distance"})
        hass.found = [_state("sensor.any", note=_IRK)]
        _cycle(lambda hass: (world.states(hass, "sensor"), bermuda_source.async_get_tracked_devices(hass)))(hass)
        _run_held(hass)
        assert "h_" in _text(tmp_path) and _absent(tmp_path, _IRK)

    asyncio.run(scenario())


def _ask_the_registry(hass, slug, name):
    """The four readers of the registries, for a thing that has all they look for."""
    ent_reg, dev_reg = sextant.er.async_get(hass), sextant.dr.async_get(hass)
    device = dev_reg.add({("bermuda", slug)}, device_id=f"device-{slug}")
    device.name_by_user = name
    ent_reg.add(f"sensor.{slug}_area", platform="bermuda", device_id=device.id)
    ent_reg.add(f"sensor.{slug}_sextant_battery", unique_id=f"sextant_battery_{slug}")
    _cycle(lambda hass: [ws._typed_device_name(hass, slug), world.in_registry(ent_reg, f"sensor.{slug}_area"),
                         sensor._registered_battery(hass, slug), sextant._device_count(hass)])(hass)


_REGISTRY_READERS = {"registry.device_name", "registry.has", "registry.battery", "registry.device_count"}


@pytest.mark.parametrize("form", [
    _ID, _ID.upper(), ":".join(re.findall("..", _ID)), "_".join(re.findall("..", _ID)), f"findmy_{_ID}", f"{_ID}_101_20202",
    f"{_ID[:8]}-{_ID[8:12]}-{_ID[12:16]}-{_ID[16:20]}-{_ID[20:]}", f"{_ID[:8]}_{_ID[8:12]}_{_ID[12:16]}_{_ID[16:20]}_{_ID[20:]}".upper()])
def test_an_id_in_a_slug_reaches_the_disk_by_none_of_the_registrys_readers(tmp_path, bermuda, form):
    async def scenario():
        bermuda[_ID] = {"slug": "phone", "name": "Phone", "unique_id": _ID}
        hass = await _open(tmp_path)
        _ask_the_registry(hass, form, f"The {form} one")
        await cycle_recorder.async_close(hass)
        read = {line["n"]: line for line in _lines(tmp_path) if line["k"] == "read"}
        assert _REGISTRY_READERS <= set(read) and _absent(tmp_path, _ID)
        assert all("h_" in json.dumps(read[name]) for name in _REGISTRY_READERS - {"registry.device_count"})
        assert "device-" not in _text(tmp_path)

    asyncio.run(scenario())


def test_an_id_only_a_typed_name_holds_is_learned_from_it(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        _ask_the_registry(hass, "keys", f"Keys {_OTHER}")
        await cycle_recorder.async_close(hass)
        assert "Keys h_" in _text(tmp_path) and _absent(tmp_path, _OTHER)

    asyncio.run(scenario())


def test_the_seeds_are_the_layouts_ids_and_the_private_ble_devices(tmp_path, bermuda):
    """At a restart and after reload_code no layout is cached yet, so its ids come from the store."""
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        hass._store_backing[storage.STORAGE_KEY_LAYOUT] = {"thing_ids": {"phone": _ID}}
        cycle_recorder.er.async_get(hass).add("device_tracker.w", platform="private_ble_device", unique_id=_IRK)
        await cycle_recorder.async_open(hass, "1.2.3")
        hass.found = [_state("sensor.any", a=_ID, b=_IRK)]
        _cycle(lambda hass: (world.states(hass, "sensor"), bermuda_source.async_get_tracked_devices(hass)))(hass)
        assert len(set(re.findall(r"h_\w{16}", _text(tmp_path)))) == 2 and _absent(tmp_path, _ID, _IRK)

    asyncio.run(scenario())


@pytest.mark.parametrize("how", ["stop", "time", "fallback"])
def test_a_flush_without_the_cycles_read_asks_bermuda_first(tmp_path, bermuda, notes, monkeypatch, how):
    async def scenario():
        hass = await _open(tmp_path)
        hass.found = [_state("sensor.new", note=_ID)]
        _push(lambda hass: world.states(hass, "sensor"))(hass)
        assert _lines(tmp_path) == []
        bermuda[_ID] = {"slug": "new", "unique_id": _ID}
        recorder = hass.data[cycle_recorder.DATA]
        if how == "stop":
            await recorder.async_close()
        elif how == "time":
            recorder.tick(99, "cycle", time.time() + 7200, time.monotonic())
            recorder.read(99, "bermuda.async_get_tracked_devices", (), None)   # the tick goes on: no flush of its own
            assert _lines(tmp_path) == []
            await _settle()
        else:
            recorder.tick(99, "cycle", time.time(), time.monotonic() + 29)
            assert _lines(tmp_path) == []
            recorder.tick(100, "cycle", time.time(), time.monotonic() + 31)
        assert [line["k"] for line in _lines(tmp_path)][:2] == ["push", "read"] and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def _bermuda_that_teaches_nothing(monkeypatch, how):
    if how == "API absent":
        monkeypatch.setitem(sys.modules, "custom_components.bermuda", None)   # importing it fails
        return
    api = _install_bermuda_api(monkeypatch, {"version": 1, "devices": {}})
    api.SNAPSHOT_FEATURES = ("tracked_devices",) if how == "answers None" else ()
    api.async_get_tracked_devices = lambda hass: None


@pytest.mark.parametrize("flush", ["after the read", "fallback", "stop"])
@pytest.mark.parametrize("how", ["API absent", "answers None", "no feature"])
def test_a_restored_bermuda_entity_is_scrubbed_when_bermuda_teaches_nothing(tmp_path, monkeypatch, how, flush):
    """Before Bermuda is ready the engine reads every state, and an unnamed device's id is in its entity's id."""
    _bermuda_that_teaches_nothing(monkeypatch, how)

    async def scenario():
        hass = _wire(make_hass(tmp_path))
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        entity_id = f"device_tracker.bermuda_{_ID}_bermuda_tracker"
        cycle_recorder.er.async_get(hass).add(entity_id, platform="bermuda", unique_id=_ID)
        await cycle_recorder.async_open(hass, "1.2.3")
        recorder = hass.data[cycle_recorder.DATA]
        hass.found = [_state(entity_id, "home")]
        if flush == "after the read":
            _cycle(lambda hass: (world.states(hass, "sensor"), bermuda_source.async_get_tracked_devices(hass)))(hass)
            assert _absent(tmp_path, _ID) and _lines(tmp_path) == []   # None taught nothing, so nothing is written yet
        else:
            _cycle(lambda hass: world.states(hass, "sensor"))(hass)
            if flush == "fallback":
                recorder.tick(99, "cycle", time.time(), time.monotonic() + 31)
                assert _lines(tmp_path) == []   # nor by the fallback
        _bermuda_answers(monkeypatch)   # it does not list the device: the registry has taught its id
        await recorder.async_close()
        assert "device_tracker.bermuda_h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_a_bermuda_tracker_registered_while_recording_is_scrubbed(tmp_path, monkeypatch):
    _bermuda_that_teaches_nothing(monkeypatch, "answers None")

    async def scenario():
        hass = await _open(tmp_path)
        entity_id = f"device_tracker.bermuda_{_ID}_bermuda_tracker"
        cycle_recorder.er.async_get(hass).add(entity_id, platform="bermuda", unique_id=_ID)
        hass.bus.async_fire("entity_registry_updated", {"action": "create", "entity_id": entity_id})
        hass.found = [_state(entity_id, "home")]
        _cycle(lambda hass: world.states(hass, "sensor"))(hass)
        _bermuda_answers(monkeypatch)
        await hass.data[cycle_recorder.DATA].async_close()
        assert "device_tracker.bermuda_h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


@pytest.mark.parametrize("first", [True, False])
def test_an_hour_in_which_bermuda_does_not_answer_has_no_file_and_nothing_is_lost(tmp_path, monkeypatch, notes, first):
    clock, now = [0], time.time
    monkeypatch.setattr(time, "time", lambda: now() + clock[0])

    async def scenario():
        hass = await _open(tmp_path, hours=6)
        hours = [False, False, True, True] if first else [True, False, False, True]
        # The numbers go on from the recording before it in this process: only its start says that nothing came before.
        world._numbered(lambda hass: None, lambda sink, i, args, t, m: sink.tick(i, "start", t, m))(hass)
        for hour, answers in enumerate(hours):
            clock[0] = hour * 3600 + 60
            _bermuda_answers(monkeypatch) if answers else _bermuda_that_teaches_nothing(monkeypatch, "answers None")
            for _ in range(3):
                _cycle(lambda hass: None)(hass)
                _push(lambda hass: None)(hass)
                await _settle()
        await hass.data[cycle_recorder.DATA].async_close()

    asyncio.run(scenario())
    (folder,) = _folders(tmp_path)
    assert [path.name[:4] for path in sorted(folder.glob("*.jsonl.*"))] == (["0002", "0003"] if first else ["0000", "0003"])
    reader = cycle_log.Reader(str(folder))
    assert len(list(reader.ticks())) == 25 and reader.damage() == []


# --- the service ------------------------------------------------------------- #


async def _service(tmp_path, monkeypatch):
    hass = _wire(make_hass(tmp_path))
    handlers, reloads = {}, []
    hass.services = types.SimpleNamespace(async_register=lambda domain, name, handler, **_kw: handlers.__setitem__(name, handler))
    sextant._register_calibration_services(hass)

    async def reload(_hass, context=None):
        reloads.append(context)
        await cycle_recorder.async_open(_hass, "1.2.3")

    monkeypatch.setattr(sextant, "reload_code", reload)

    async def call(**data):
        await handlers["record_cycles"](types.SimpleNamespace(data=data, context="ctx"))
        await _settle()

    return hass, call, reloads


def test_only_an_admin_can_start_it(tmp_path, monkeypatch):
    async def scenario():
        hass, _call, _reloads = await _service(tmp_path, monkeypatch)
        assert "record_cycles" in hass.data["_admin_services"]

    asyncio.run(scenario())


def test_starting_saves_the_window_and_reloads(tmp_path, monkeypatch):
    async def scenario():
        hass, call, reloads = await _service(tmp_path, monkeypatch)
        await call(hours=2, max_mb=64)
        window = hass._store_backing[_WINDOW]
        assert window["max_mb"] == 64 and abs(window["until"] - time.time() - 7200) < 5
        assert reloads == ["ctx"] and world.mode == "record"
        with pytest.raises(sextant.HomeAssistantError, match=r"already.*until \d{4}-"):
            await call()
        await call(stop=True)
        await call()   # the defaults
        window = hass._store_backing[_WINDOW]
        assert window["max_mb"] == 4096 and abs(window["until"] - time.time() - 86400) < 5

    asyncio.run(scenario())


def test_a_reload_that_fails_leaves_no_window_behind(tmp_path, monkeypatch):
    async def scenario():
        hass, call, _reloads = await _service(tmp_path, monkeypatch)

        async def broken(_hass, context=None):
            raise sextant.HomeAssistantError("no")

        monkeypatch.setattr(sextant, "reload_code", broken)
        await call()
        assert not hass._store_backing[_WINDOW]
        hass.data["sextant_reloading"] = True
        with pytest.raises(sextant.HomeAssistantError, match="reload"):
            await call()

    asyncio.run(scenario())


def test_it_refuses_to_start_when_the_folder_is_over_8192_mb(tmp_path, monkeypatch, notes):
    async def scenario():
        hass, call, reloads = await _service(tmp_path, monkeypatch)
        monkeypatch.setattr(cycle_log, "folder_mb", lambda root: 8193.0)
        with pytest.raises(sextant.HomeAssistantError, match=r"sextant_cycle_log.*8193 MB"):
            await call()
        assert reloads == [] and _WINDOW not in hass._store_backing
        # Nor does a restart inside a window add to a full folder.
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        await cycle_recorder.async_open(hass, "1.2.3")
        assert world.mode == "off" and not hass._store_backing[_WINDOW] and len(notes) == 1

    asyncio.run(scenario())


def test_stop_closes_the_recording_without_a_reload(tmp_path, monkeypatch, bermuda):
    async def scenario():
        hass, call, reloads = await _service(tmp_path, monkeypatch)
        await call(stop=True)   # nothing open: no error
        await call()
        _cycle(lambda hass: None)(hass)
        await call(stop=True)
        assert len(reloads) == 1 and world.mode == "off" and hass.bus.listeners == []
        assert not hass._store_backing[_WINDOW] and cycle_recorder.DATA not in hass.data
        assert [line["k"] for line in _lines(tmp_path)] == ["tick"]

    asyncio.run(scenario())


@pytest.mark.parametrize("waiting_for", ["window", "readers", "header"])
def test_a_stop_while_the_recording_is_opening_leaves_nothing_recording(tmp_path, monkeypatch, bermuda, waiting_for):
    async def scenario():
        hass, call, _reloads = await _service(tmp_path, monkeypatch)
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        gate, reached = asyncio.Event(), asyncio.Event()
        load, executor = cycle_recorder.Store.async_load, hass.async_add_executor_job

        async def held(answer):
            reached.set()
            await gate.wait()
            return await answer

        async def slow_load(store):
            answer = await load(store)   # what was saved before the stop
            if waiting_for == "window" and store._key == _WINDOW:
                reached.set()
                await gate.wait()
            return answer

        monkeypatch.setattr(cycle_recorder.Store, "async_load", slow_load)
        attached, record = [], world.record
        monkeypatch.setattr(world, "record", lambda sink: (attached.append(sink), record(sink)))
        job = {"readers": "_readers", "header": "_create"}.get(waiting_for)
        hass.async_add_executor_job = lambda fn, *args: held(executor(fn, *args)) if fn.__name__ == job else executor(fn, *args)
        opening = asyncio.create_task(cycle_recorder.async_open(hass, "1.2.3"))
        await reached.wait()
        stopping = asyncio.create_task(call(stop=True))   # it waits for the opening to notice it
        await _settle()
        gate.set()
        await opening
        await stopping
        assert attached == []   # not even until the queued stop got the lock
        assert world.mode == "off" and cycle_recorder.DATA not in hass.data and hass.bus.listeners == []
        assert not hass._store_backing[_WINDOW]
        # And the stop is spent: the next start records.
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        monkeypatch.setattr(cycle_recorder, "_folder_name", lambda started: "next")
        await cycle_recorder.async_open(hass, "1.2.3")
        assert world.mode == "record"

    asyncio.run(scenario())


# --- Home Assistant's lifecycle ---------------------------------------------- #


def _house(tmp_path, running):
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    entries = hass.config_entries
    _wire(hass)
    hass.config_entries, hass.is_running = entries, running
    hass.config_entries.async_loaded_entries = lambda domain: []

    def forget(coro):   # the loops themselves are not run
        coro.close()
        return types.SimpleNamespace(cancel=lambda: None)

    hass.async_create_task = forget
    hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
    return hass, entry


def _ticks(folder):
    return [line["n"] for line in cycle_log.Reader(str(folder)).ticks() if line["k"] == "tick"]


def test_a_restart_inside_the_window_starts_a_new_recording(tmp_path, monkeypatch, bermuda):
    names = iter(("rec1", "rec2"))
    monkeypatch.setattr(cycle_recorder, "_folder_name", lambda started: next(names))

    async def scenario():
        hass, entry = _house(tmp_path, running=False)
        # As Home Assistant starts: the component, the entry, and once everything is up the rest.
        await sextant.async_setup(hass, {})
        await sextant.async_setup_entry(hass, entry)
        await hass.bus.fire_and_wait("homeassistant_started")
        assert world.mode == "record"
        await hass.bus.fire_and_wait("homeassistant_stop")
        assert world.mode == "off" and hass._store_backing[_WINDOW]["max_mb"] == 100   # the window stays
        assert _ticks(tmp_path / "sextant_cycle_log" / "rec1")[:2] == ["start", "start.layout"]

        hass, entry = _house(tmp_path, running=False)   # and up again
        await sextant.async_setup(hass, {})
        assert world.mode == "record" and len(_folders(tmp_path)) == 2

    asyncio.run(scenario())


def test_a_code_reload_opens_before_the_engine_starts_and_an_unload_closes(tmp_path, bermuda):
    async def scenario():
        hass, entry = _house(tmp_path, running=True)
        await sextant.async_setup_entry(hass, entry)   # all that reload_code calls: async_setup runs inside it
        listeners = len(hass.bus.listeners)
        assert await sextant.async_unload_entry(hass, entry) is True
        assert world.mode == "off" and hass._store_backing[_WINDOW] and len(hass.bus.listeners) < listeners
        (folder,) = _folders(tmp_path)
        assert _ticks(folder)[:2] == ["start", "start.layout"]

    asyncio.run(scenario())


def test_a_component_set_up_while_running_records_the_layout_step_too(tmp_path, bermuda):
    async def scenario():
        hass, entry = _house(tmp_path, running=True)
        await sextant.async_setup(hass, {})
        await sextant.async_setup_entry(hass, entry)
        await hass.data[cycle_recorder.DATA].async_close()
        (folder,) = _folders(tmp_path)
        assert _ticks(folder)[:2] == ["start.layout", "start"]

    asyncio.run(scenario())


def test_a_setup_that_failed_does_not_leave_its_recording_open(tmp_path, monkeypatch, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        await sextant._reset_runtime_state(hass)   # as the rollback of a reload does
        assert world.mode == "off" and hass.bus.listeners == [] and cycle_recorder.DATA not in hass.data

    asyncio.run(scenario())


def test_nothing_opens_without_a_window_or_in_a_replay(tmp_path):
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        await cycle_recorder.async_open(hass, "1.2.3")
        assert world.mode == "off"
        hass._store_backing[_WINDOW] = {"until": time.time() - 1, "max_mb": 100}
        await cycle_recorder.async_open(hass, "1.2.3")
        assert world.mode == "off" and not hass._store_backing[_WINDOW]
        hass._store_backing[_WINDOW] = {"until": time.time() + 99, "max_mb": 100}
        world.replay(object())
        await cycle_recorder.async_open(hass, "1.2.3")
        assert world.mode == "replay" and _folders(tmp_path) == [] and hass.bus.listeners == []

    asyncio.run(scenario())


def test_a_recording_that_cannot_open_says_so_and_setup_goes_on(tmp_path, notes, caplog):
    async def scenario():
        (tmp_path / "sextant_cycle_log").write_text("in the way")
        hass = await _open(tmp_path)   # must not raise
        assert world.mode == "off" and hass.bus.listeners == [] and not hass._store_backing[_WINDOW]
        assert len(notes) == 1 and len([r for r in caplog.records if r.levelname == "ERROR"]) == 1

    asyncio.run(scenario())


# --- what it writes ---------------------------------------------------------- #


def test_the_header(tmp_path):
    async def scenario():
        await _open(tmp_path)
        header = json.loads((_folders(tmp_path)[0] / "header.json").read_text())
        assert set(header) == {"format", "contract", "sextant", "python", "numpy", "shapely", "homeassistant",
                               "tz", "lat", "lon", "started", "until", "max_mb", "readers"}
        assert header["readers"] == sorted(world.READERS)
        assert header["format"] == (2 if cycle_log.zstd else 1) and header["contract"] == world.CONTRACT and header["sextant"] == "1.2.3"
        assert (header["tz"], header["lat"], header["lon"], header["max_mb"]) == ("UTC", 1.0, 2.0, 100)

    asyncio.run(scenario())


def test_the_header_names_the_readers_of_modules_the_start_has_not_imported_yet():
    # In a process of its own: here every module is imported by now.
    asked = "import conftest; from sextant import cycle_recorder; print(*cycle_recorder._readers())"
    done = subprocess.run([sys.executable, "-c", asked], cwd=Path(__file__).parent, capture_output=True, text=True, timeout=60)
    engine = Path(__file__).parents[1] / "custom_components" / "sextant"
    held = {name for path in engine.glob("*.py") for name in re.findall(r'^@(?:world\.)?reads\("([^"]+)"', path.read_text(), re.MULTILINE)}
    assert len(held) >= 48 and done.stdout.split() == sorted(held), done.stderr


def test_a_layout_line_for_each_version(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        cycle, push = _cycle(lambda hass: None), _push(lambda hass: None)
        cycle(hass)   # none loaded yet
        for work, name in ((cycle, "A"), (cycle, "A"), (push, "B")):
            if storage.get_layout(hass) != {"name": name}:
                storage._bucket(hass)["layout"] = {"name": name}
                storage._bump_layout_version(hass)
            work(hass)
        await hass.data[cycle_recorder.DATA].async_close()
        assert [line["k"] for line in _lines(tmp_path)] == ["tick", "tick", "layout", "tick", "push", "layout"]
        assert [line["v"] for line in _lines(tmp_path) if line["k"] == "layout"] == [{"name": "A"}, {"name": "B"}]

    asyncio.run(scenario())


def test_what_sextant_publishes_is_written(tmp_path, bermuda):
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        registry = cycle_recorder.er.async_get(hass)
        registry.add("sensor.socks_room")
        registry.add("sensor.other", platform="other")
        await cycle_recorder.async_open(hass, "1.2.3")

        def change(entity_id, new):
            hass.bus.async_fire("state_changed", {"entity_id": entity_id, "new_state": new})

        when = datetime(2026, 1, 2, tzinfo=timezone.utc)
        change("sensor.socks_room", _state("sensor.socks_room", "Kitchen", since=when))   # not JSON: must not stop it
        change("sensor.other", _state("sensor.other"))
        registry.add("sensor.new_room")
        hass.bus.async_fire("entity_registry_updated", {"action": "create", "entity_id": "sensor.new_room"})
        change("sensor.new_room", _state("sensor.new_room", "Office"))
        registry.async_update_entity("sensor.new_room", new_entity_id="sensor.renamed")
        hass.bus.async_fire("entity_registry_updated",
                            {"action": "update", "entity_id": "sensor.renamed", "old_entity_id": "sensor.new_room"})
        change("sensor.new_room", _state("sensor.new_room", "no longer ours"))
        change("sensor.renamed", None)
        hass.bus.async_fire("sextant_person_left", {"person": "ann"})
        await hass.data[cycle_recorder.DATA].async_close()
        change("sensor.socks_room", _state("sensor.socks_room", "late"))
        assert [(line.get("e") or line["ev"], line.get("s")) for line in _lines(tmp_path)] == [
            ("sensor.socks_room", "Kitchen"), ("sensor.new_room", "Office"), ("sensor.renamed", None), ("sextant_person_left", None)]
        assert _lines(tmp_path)[-1]["d"] == {"person": "ann"}

    asyncio.run(scenario())


def test_every_event_the_engine_fires_has_a_listener():
    source = "".join(p.read_text() for p in Path(sextant.__file__).parent.glob("*.py") if p.name != "cycle_recorder.py")
    named = set(re.findall(r'"(sextant_\w+_(?:arrived|left|changed))"', source))
    assert named == set(cycle_recorder.EVENTS)
    # A new place that fires one must be looked at here: the names above are found by how they end.
    assert len(re.findall(r"bus\.async_fire\(", source)) == 6


# --- it ends by itself, and an error stays inside ----------------------------- #


def test_the_end_of_the_window_closes_it_and_says_so(tmp_path, notes, bermuda, caplog):
    caplog.set_level("INFO")

    async def scenario():
        hass = await _open(tmp_path)
        _cycle(lambda hass: None)(hass)
        hass.data[cycle_recorder.DATA].tick(9, "cycle", time.time() + 7200, time.monotonic())
        await _settle()
        folder = str(_folders(tmp_path)[0])
        assert world.mode == "off" and hass.bus.listeners == [] and not hass._store_backing[_WINDOW]
        assert cycle_recorder.DATA not in hass.data and [line["k"] for line in _lines(tmp_path)] == ["tick"]
        assert len(notes) == 1 and folder in notes[0] and "MB" in notes[0]
        assert len([r for r in caplog.records if r.levelname == "INFO" and folder in r.getMessage()]) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("reason", ["overload", "size", "error", "time"])
def test_an_end_nobody_asked_for_is_a_warning_that_names_the_readers_and_no_value(tmp_path, notes, bermuda, caplog, monkeypatch, reason):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        hass.held = []   # nothing is written, so all of it is queued at the end

        async def work(hass):
            hass.found = [_state("sensor.secret_place", note="where " + "y" * 900)]
            world.states(hass, "sensor")
            world.entity_ids(hass, "sensor", "secret")
            hass.found = [types.SimpleNamespace(entity_id="zone.secret_place", name="secret " + "z" * 300)]
            world.zones(hass)
            hass.found = []
            world.state(hass, "sensor.secret_place")
            waiting = recorder.recording.waiting
            if reason == "overload":
                monkeypatch.setattr(cycle_log, "_MAX_QUEUED", waiting)
                world.entity_ids(hass, "sensor", "another")
            else:
                recorder.recording.close(reason)
            return waiting

        waiting = await _cycle(work)(hass)
        _run_held(hass)
        hass.held = None
        await _settle()
        warnings = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        if reason == "time":
            assert warnings == [] and len(notes) == 1
            return
        [said] = warnings
        assert reason in said and str(_folders(tmp_path)[0]) in said and len(notes) == 1
        assert re.search(r"states, zones, entity_ids\b", said), "the three that queued the most, most first"
        queued = int(re.search(r"([\d,]+) characters", said)[1].replace(",", ""))
        assert waiting <= queued <= waiting + 100
        assert "secret" not in said and "yyy" not in said and "sensor" not in said

    asyncio.run(scenario())


def test_a_close_from_an_executor_thread_is_handled_on_the_loop(tmp_path, notes, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        seen = []
        real = recorder._detach
        recorder._detach = lambda: (seen.append(threading.current_thread()), real())
        thread = threading.Thread(target=recorder.recording.close, args=("size",))
        thread.start()
        thread.join()
        assert seen == []
        await _settle()
        assert seen == [threading.current_thread()] and "size" in notes[0] and world.mode == "off"

    asyncio.run(scenario())


@pytest.mark.parametrize("broken", ["layout", "flush", "event"])
def test_an_error_in_the_recorder_never_reaches_the_engine(tmp_path, notes, bermuda, monkeypatch, caplog, broken):
    def boom(*_args, **_kw):
        raise RuntimeError("boom")

    async def scenario():
        hass = await _open(tmp_path)
        if broken == "layout":
            monkeypatch.setattr(cycle_recorder, "get_layout_version", boom)
        elif broken == "flush":
            monkeypatch.setattr(cycle_log.Recording, "_pack", boom)
        else:
            monkeypatch.setattr(hass.data[cycle_recorder.DATA].recording, "published", boom)
            hass.bus.async_fire("sextant_person_left", {})
        cycle = _cycle(lambda hass: (bermuda_source.async_get_tracked_devices(hass), "ran")[1])
        assert [cycle(hass), cycle(hass)] == ["ran", "ran"]
        await _settle()
        assert world.mode == "off" and hass.bus.listeners == [] and len(notes) == 1 and not hass._store_backing[_WINDOW]
        assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1

    asyncio.run(scenario())


def test_a_slow_disk_never_holds_more_than_one_executor_thread(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        cycle = _cycle(bermuda_source.async_get_tracked_devices)
        cycle(hass), cycle(hass)
        assert len(hass.held) == 1
        _run_held(hass)
        cycle(hass)
        assert _run_held(hass) == 1 and len(_lines(tmp_path)) == (4 if cycle_log.zstd else 6)   # the two repeats have no line in format 2

    asyncio.run(scenario())


def test_diagnostics_never_mention_the_recordings(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        text = json.dumps(await diagnostics.async_get_config_entry_diagnostics(hass, None))
        assert "cycle_log" not in text and _folders(tmp_path)[0].name not in text

    asyncio.run(scenario())


# --- one write per cycle, at its end ------------------------------------------ #


_ask = bermuda_source.async_get_tracked_devices


def _tick(name, work):
    return world._numbered(work, lambda sink, i, args, t, m: sink.tick(i, name, t, m))


def _read_sensors(hass, note):
    hass.found = [_state("sensor.new", note=note)]
    world.states(hass, "sensor")


def _bermuda_stops_answering(monkeypatch, how):
    if how != "raises":
        return _bermuda_that_teaches_nothing(monkeypatch, how)
    api = _install_bermuda_api(monkeypatch, {"version": 1, "devices": {}})
    api.SNAPSHOT_FEATURES = ("tracked_devices",)

    def boom(hass):
        raise RuntimeError("not now")

    api.async_get_tracked_devices = boom


_SILENT = pytest.mark.parametrize("how", ["API absent", "answers None", "no feature", "raises"])


def test_a_cycles_job_writes_all_it_queued_when_bermuda_answers_at_its_end(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []

        def work(hass):
            _ask(hass)
            _read_sensors(hass, f"heard {_ID.upper()}_area today")   # no read of the engine's has taught this id
            bermuda[_ID] = {"slug": "new", "unique_id": _ID}
            assert hass.held == []

        _cycle(work)(hass)
        queued = hass.data[cycle_recorder.DATA].recording.queued
        assert [args for _fn, args in hass.held] == [(queued,)]
        _run_held(hass)
        assert len(_lines(tmp_path)) == queued and "heard h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


@_SILENT
def test_a_cycles_job_stops_at_the_last_read_when_bermuda_does_not_answer_at_its_end(tmp_path, bermuda, monkeypatch, how):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        recorder, at_read = hass.data[cycle_recorder.DATA], []

        def work(hass):
            _ask(hass)
            _read_sensors(hass, "between")
            _push(_ask)(hass)
            at_read.append(recorder.recording.queued)
            assert hass.held == []
            world.states(hass, "sensor", _ID)
            _bermuda_stops_answering(monkeypatch, how)

        _cycle(work)(hass)
        assert [args for _fn, args in hass.held] == [(at_read[0],)]   # the later of the two reads, though a push made it
        _run_held(hass)
        assert "between" in _text(tmp_path) and _lines(tmp_path)[-1]["k"] == ("push" if cycle_log.zstd else "read")   # in format 2 the same answer has no line
        assert _absent(tmp_path, _ID) and recorder.recording.closed is None

        _cycle(lambda hass: None)(hass)
        assert hass.held == []   # nothing new is safe

    asyncio.run(scenario())


@_SILENT
def test_a_cycle_that_bermuda_never_answered_sends_no_job(tmp_path, bermuda, monkeypatch, how):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        _bermuda_stops_answering(monkeypatch, how)
        _cycle(lambda hass: _read_sensors(hass, _ID))(hass)
        assert hass.held == [] and hass.data[cycle_recorder.DATA].recording.closed is None

    asyncio.run(scenario())


def test_a_quiet_cycle_sends_its_job_too(tmp_path, bermuda):
    """It reads no tracked devices of its own."""
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        _cycle(lambda hass: _read_sensors(hass, "quiet"))(hass)
        assert _run_held(hass) == 1 and "quiet" in _text(tmp_path)

    asyncio.run(scenario())


def test_a_push_inside_a_cycle_sends_no_job(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        read, go_on = asyncio.Event(), asyncio.Event()

        async def work(hass):
            _ask(hass)
            read.set()
            await go_on.wait()

        cycle = asyncio.create_task(_cycle(work)(hass))
        await read.wait()
        _push(_ask)(hass)
        assert hass.held == []
        go_on.set()
        await cycle
        assert [args for _fn, args in hass.held] == [(hass.data[cycle_recorder.DATA].recording.queued,)]

    asyncio.run(scenario())


@pytest.mark.parametrize("asker", [_push(_ask), _tick("radar", _ask), _tick("robot", _ask), _ask], ids=["push", "radar", "robot", "outside"])
def test_what_is_read_between_cycles_waits_for_the_next_cycles_end(tmp_path, bermuda, asker):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        asker(hass)
        assert hass.held == []
        _cycle(lambda hass: None)(hass)
        assert _run_held(hass) == 1 and "tracked_devices" in _text(tmp_path)

    asyncio.run(scenario())


@pytest.mark.parametrize("asked", [False, True])
def test_with_no_cycle_the_fallback_writes_after_30_seconds(tmp_path, bermuda, asked):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        recorder = hass.data[cycle_recorder.DATA]
        _push(_ask if asked else lambda hass: _read_sensors(hass, "x"))(hass)
        queued = recorder.recording.queued
        recorder.tick(98, "radar", time.time(), recorder._flushed + 29)
        assert hass.held == []
        recorder.tick(99, "radar", time.time(), recorder._flushed + 31)   # not 30: see _end_it
        assert [args for _fn, args in hass.held] == [(queued + 1,)]

    asyncio.run(scenario())


@pytest.mark.parametrize("how", ["raises", "is cancelled"])
def test_a_cycle_that_does_not_end_well_still_sends_its_job(tmp_path, bermuda, how):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        error = ValueError("the engine's own")

        async def work(hass):
            _read_sensors(hass, "x")
            if how == "raises":
                raise error
            await asyncio.Event().wait()

        task = asyncio.create_task(_cycle(work)(hass))
        await _settle()
        if how == "raises":
            assert task.exception() is error
        else:
            task.cancel()
            with pytest.raises(asyncio.CancelledError):
                await task
        assert len(hass.held) == 1

    asyncio.run(scenario())


@pytest.mark.parametrize("how", ["stop", "time", "overload", "error"])
def test_a_recording_that_closes_during_the_cycle_sends_no_job_at_its_end(tmp_path, bermuda, notes, caplog, how):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        sent = []
        flush = recorder._flush
        recorder._flush = lambda *args: (sent.append(args), flush(*args))

        async def work(hass):
            _ask(hass)
            if how == "stop":
                await cycle_recorder.async_close(hass)
            else:
                recorder.recording.close(how)
            return "ran"

        assert await _cycle(work)(hass) == "ran"
        await _settle()
        assert sent == [] and world.mode == "off"
        assert not [r for r in caplog.records if r.levelname == "ERROR"]

    asyncio.run(scenario())


def _read_another(hass, k, chars=300):
    """A read no earlier one of the tick answers, of some 100 characters more than `chars`."""
    hass.found = [_state(f"sensor.n{k}", note="x" * chars)]
    world.states(hass, "sensor", f"n{k}")


def test_a_queue_that_grows_while_no_cycle_ends_is_written_before_it_is_too_long(tmp_path, bermuda, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)
        recording = hass.data[cycle_recorder.DATA].recording
        monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 4000)
        hass.held = []
        jobs = []

        def work(hass):
            for k in range(40):   # 16,000 characters, and the cycle does not end
                _read_another(hass, k)
                if hass.held:
                    assert 1000 <= recording.waiting < 1500, "at the read that passed the quarter, not later"
                    assert [args for _fn, args in hass.held] == [(recording.queued,)]
                    jobs.append(_run_held(hass))
                    assert recording.waiting == 0

        _cycle(work)(hass)
        assert recording.closed is None, "it ended as overload"
        assert len(jobs) >= 10 and set(jobs) == {1}
        _run_held(hass)
        assert sum(line["k"] == "read" for line in _lines(tmp_path)) == 40

    asyncio.run(scenario())


def test_a_long_queue_asks_a_silent_bermuda_once_a_quarter_not_at_every_read(tmp_path, monkeypatch, notes):
    async def scenario():
        asked = []
        api = _install_bermuda_api(monkeypatch, {"version": 1, "devices": {}})
        api.SNAPSHOT_FEATURES = ("tracked_devices",)
        hass = await _open(tmp_path)
        recording = hass.data[cycle_recorder.DATA].recording
        api.async_get_tracked_devices = lambda hass: asked.append(recording.waiting)   # answers None: nothing may be written
        monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 4000)
        hass.held = []
        _cycle(lambda hass: [_read_another(hass, k) for k in range(40)])(hass)
        assert recording.closed == "overload"
        assert [waiting // 500 for waiting in asked] == [2, 4, 6], "at each quarter passed"
        assert [args for _fn, args in hass.held] == [], "and no job: Bermuda has answered for no line"
        hass.held = None
        await _settle()
        assert not [line for line in _lines(tmp_path) if line["k"] == "read"]

    asyncio.run(scenario())


def test_a_queue_written_empty_asks_again_at_the_next_quarter_whatever_fills_it(tmp_path, bermuda, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 4000)

        def work(hass):
            _read_another(hass, 1, 1100)   # past the quarter: written at once
            assert recorder.recording.waiting == 0
            hass.held = []
            _read_another(hass, 2, 1100)   # one read, and past it again
            assert len(hass.held) == 1
            _run_held(hass)
            recorder._ours.add("sensor.ours")   # and what Sextant publishes fills it like any read
            hass.bus.async_fire("state_changed", {"entity_id": "sensor.ours", "new_state": _state("sensor.ours", note="p" * 1100)})
            assert len(hass.held) == 1

        _cycle(work)(hass)

    asyncio.run(scenario())


def _three_readers(hass):
    """Reads of three readers, the largest first, with a made-up place in their arguments and answers."""
    hass.found = [_state("sensor.secret_place", note="where " + "y" * 900)]
    world.states(hass, "sensor")
    world.entity_ids(hass, "sensor", "secret")
    hass.found = [types.SimpleNamespace(entity_id="zone.secret_place", name="secret " + "z" * 300)]
    world.zones(hass)
    hass.found = []


def test_a_write_that_fails_still_names_the_readers_of_what_it_had_taken(tmp_path, notes, bermuda, caplog, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)

        def full(self, data):
            raise OSError("no space left")

        monkeypatch.setattr(cycle_log.Recording, "_append", full)
        _cycle(_three_readers)(hass)   # its end writes all of it
        await _settle()
        [said] = [r.getMessage() for r in caplog.records if r.levelname == "WARNING"]
        assert "(error)" in said and "states, zones, entity_ids" in said and "secret" not in said
        assert int(re.search(r"([\d,]+) characters", said)[1].replace(",", "")) > 1300

    asyncio.run(scenario())


def test_an_unload_that_gets_in_first_does_not_take_the_warning_away(tmp_path, notes, bermuda, caplog):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        _cycle(_three_readers)(hass)
        recorder.recording.close("overload")   # it has asked the loop to end it
        recorder._forget()   # but an unload, waiting on a slow disk, is done first
        await _settle()
        assert len([r for r in caplog.records if r.levelname == "WARNING" and "(overload)" in r.getMessage()]) == 1

    asyncio.run(scenario())


def test_a_job_due_while_one_is_running_is_skipped_and_the_next_takes_its_lines(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        for note in ("first", "second"):
            _cycle(lambda hass, note=note: _read_sensors(hass, note))(hass)
        assert _run_held(hass) == 1
        assert "first" in _text(tmp_path) and "second" not in _text(tmp_path)
        _cycle(lambda hass: _read_sensors(hass, "third"))(hass)
        assert _run_held(hass) == 1 and "second" in _text(tmp_path) and "third" in _text(tmp_path)

    asyncio.run(scenario())


# --- no write goes past what Bermuda has answered for -------------------------- #


def _bermuda_answers(monkeypatch, *ids):
    api = _install_bermuda_api(monkeypatch, {"version": 1, "devices": {}})
    api.SNAPSHOT_FEATURES = ("tracked_devices",)
    api.async_get_tracked_devices = lambda hass: {i: {"slug": "new", "unique_id": i} for i in ids}
    return api


async def _end_it(hass, by):
    recorder = hass.data[cycle_recorder.DATA]
    if by == "fallback":
        recorder.tick(99, "radar", time.time(), recorder._flushed + 31)   # not 30: a sum of floats can come out just under it
    elif by == "stop":
        await cycle_recorder.async_close(hass)
    elif by == "unload":
        await sextant.async_unload_entry(hass, _Entry())
    elif by == "shutdown":
        await hass.bus.fire_and_wait("homeassistant_stop")
    else:
        recorder.recording._end("time")
        await _settle()
    return recorder


def _ended(tmp_path):
    """Whether the file was ended; one with no line in it does not exist."""
    path = _folders(tmp_path)[0] / "0000.jsonl.zst"
    if cycle_log.zstd is None or not path.exists():
        return True
    frame = cycle_log.zstd.ZstdDecompressor()
    frame.decompress(path.read_bytes())
    return frame.eof


_ENDS = ["stop", "time", "unload", "shutdown"]


@_SILENT
@pytest.mark.parametrize("prefix", [False, True], ids=["nothing safe", "a safe prefix"])
@pytest.mark.parametrize("by", ["fallback", *_ENDS])
def test_a_silent_bermuda_keeps_what_it_has_not_answered_for_off_the_disk(tmp_path, bermuda, monkeypatch, notes, caplog, how, prefix, by):
    """The id is in no layout, no registry entry and no answer."""
    async def scenario():
        hass = await _open(tmp_path)
        if prefix:
            _push(_ask)(hass)
        _push(lambda hass: _read_sensors(hass, f"heard {_ID.upper()} today"))(hass)
        _bermuda_stops_answering(monkeypatch, how)
        recorder = await _end_it(hass, by)
        assert _absent(tmp_path, _ID) and "sensor.new" not in _text(tmp_path)
        assert [line["k"] for line in _lines(tmp_path)] == (["push", "read"] if prefix else [])
        told = [r.getMessage() for r in caplog.records if r.levelno >= 30 and r.name == cycle_recorder.__name__]
        if by == "fallback":
            assert recorder.recording.closed is None and told == []
            _bermuda_answers(monkeypatch, _ID)
            _cycle(lambda hass: None)(hass)
            assert "heard h_" in _text(tmp_path) and _absent(tmp_path, _ID)
        else:
            assert recorder.recording.closed == ("time" if by == "time" else "stopped") and _ended(tmp_path)
            assert len(told) == 1 and told[0].startswith("2 lines ")

    asyncio.run(scenario())


def test_a_fallback_that_bermuda_does_not_answer_waits_30_seconds_to_ask_again(tmp_path, bermuda, monkeypatch):
    async def scenario():
        hass, now, asked = await _open(tmp_path), time.monotonic() + 100, []
        recorder = hass.data[cycle_recorder.DATA]
        monkeypatch.setattr(cycle_recorder, "time", types.SimpleNamespace(monotonic=lambda: now, time=time.time))
        bermuda_source._bermuda_api().async_get_tracked_devices = asked.append   # None: no answer
        for now, times in ((now, 1), (now + 1, 1), (now + 29, 1), (now + 31, 2)):
            recorder.tick(99, "radar", time.time(), now)
            assert len(asked) == times

    asyncio.run(scenario())


@pytest.mark.parametrize("by", ["fallback", *_ENDS])
def test_an_id_that_bermuda_lists_at_the_end_is_scrubbed_and_nothing_is_missing(tmp_path, monkeypatch, notes, caplog, by):
    async def scenario():
        _bermuda_answers(monkeypatch)
        hass = await _open(tmp_path)
        _push(lambda hass: _read_sensors(hass, f"heard {_ID.upper()} today"))(hass)
        _bermuda_answers(monkeypatch, _ID)
        await _end_it(hass, by)
        assert "heard h_" in _text(tmp_path) and _absent(tmp_path, _ID)
        assert not [r for r in caplog.records if r.levelno >= 30 and r.name == cycle_recorder.__name__]

    asyncio.run(scenario())


def test_a_stop_inside_a_cycle_writes_the_safe_prefix_though_bermuda_raises(tmp_path, bermuda, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]

        async def work(hass):
            _ask(hass)
            _bermuda_stops_answering(monkeypatch, "raises")
            await cycle_recorder.async_close(hass)

        await _cycle(work)(hass)
        assert [line["k"] for line in _lines(tmp_path)] == ["tick", "read"] and _ended(tmp_path)
        assert recorder.recording.closed == "stopped"

    asyncio.run(scenario())


@pytest.mark.parametrize("sent", [True, False], ids=["its job has not run", "its job was skipped"])
def test_a_stop_writes_what_a_cycles_end_was_answered_for(tmp_path, bermuda, monkeypatch, sent):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        if not sent:
            _cycle(lambda hass: None)(hass)
        _cycle(lambda hass: _read_sensors(hass, "covered"))(hass)
        waiting, hass.held = hass.held, None
        assert len(waiting) == 1
        _bermuda_stops_answering(monkeypatch, "answers None")
        await cycle_recorder.async_close(hass)
        assert "covered" in _text(tmp_path)
        for fn, args in waiting:
            fn(*args)
        assert _ended(tmp_path)

    asyncio.run(scenario())


@pytest.mark.parametrize("by", ["cycle", "fallback"])
def test_a_line_queued_while_bermuda_answers_waits_for_the_next_job(tmp_path, monkeypatch, by):
    async def scenario():
        api = _bermuda_answers(monkeypatch)
        hass = await _open(tmp_path)

        def answer(hass):
            hass.bus.async_fire("sextant_person_left", {"note": _ID})
            return {}

        api.async_get_tracked_devices = answer
        if by == "cycle":
            _cycle(lambda hass: _read_sensors(hass, "before"))(hass)
        else:
            _push(lambda hass: _read_sensors(hass, "before"))(hass)
            await _end_it(hass, by)
        assert "before" in _text(tmp_path) and "sextant_person_left" not in _text(tmp_path)

    asyncio.run(scenario())


@pytest.mark.parametrize("by", ["cycle", "fallback", "stop"])
def test_an_id_that_cannot_be_learned_ends_the_recording_with_nothing_more_written(tmp_path, bermuda, monkeypatch, notes, by):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        add = recorder._scrubber.add

        def fails(secrets):
            if _ID in (secrets := list(secrets)):
                raise UnicodeError("made up")
            add(secrets)

        monkeypatch.setattr(recorder._scrubber, "add", fails)
        _push(_ask)(hass)
        bermuda[_ID] = {"slug": "new", "unique_id": _ID}
        if by == "cycle":
            _cycle(lambda hass: None)(hass)
        else:
            await _end_it(hass, by)
        await _settle()
        assert recorder.recording._discard and recorder.recording.closed == ("stopped" if by == "stop" else "error")
        assert _lines(tmp_path) == []

    asyncio.run(scenario())


def test_a_layout_saved_after_the_cycles_read_is_known_to_its_job(tmp_path, bermuda):
    """Bermuda does not list this id: only what a cycle's end learns of the layout keeps it off the disk."""
    async def scenario():
        hass = await _open(tmp_path, layout={"thing_ids": {}})

        def work(hass):
            _ask(hass)
            storage._bucket(hass)["layout"] = {"thing_ids": {"phone": _ID}}
            storage._bump_layout_version(hass)
            hass.bus.async_fire("sextant_layout_changed", {"thing": _ID, "note": f"added {_ID.upper()}_area"})

        _cycle(work)(hass)
        assert "sextant_layout_changed" in _text(tmp_path) and "added h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_a_skipped_job_leaves_its_lines_to_the_next_though_bermuda_is_silent_then(tmp_path, bermuda, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        _cycle(lambda hass: None)(hass)

        def work(hass):
            _read_sensors(hass, "known")
            _ask(hass)
            _bermuda_stops_answering(monkeypatch, "answers None")

        _cycle(work)(hass)
        assert _run_held(hass) == 1 and "known" not in _text(tmp_path)
        _cycle(lambda hass: _read_sensors(hass, _ID))(hass)
        assert _run_held(hass) == 1 and "known" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_no_cycles_number_is_kept_once_it_or_the_recording_has_ended(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        _cycle(lambda hass: None)(hass)
        assert recorder._cycles == set()

        async def work(hass):
            assert len(recorder._cycles) == 1
            await cycle_recorder.async_close(hass)

        await _cycle(work)(hass)
        assert recorder._cycles == set()

    asyncio.run(scenario())


def test_a_job_and_a_skipped_one_are_logged_for_debugging(tmp_path, bermuda, caplog):
    caplog.set_level("DEBUG", logger=cycle_recorder.__name__)

    async def scenario():
        hass = await _open(tmp_path)
        hass.held = []
        cycle = _cycle(lambda hass: _read_sensors(hass, "private"))
        cycle(hass), cycle(hass)
        _run_held(hass)
        skipped, written = [r.getMessage() for r in caplog.records if r.levelname == "DEBUG"]
        assert "skipped" in skipped and re.search(r"\b2 lines in \d+ ms", written) and "private" not in caplog.text

    asyncio.run(scenario())


# --- what a flush knows, and how it is taken down ----------------------------- #


@pytest.mark.parametrize("unique_id", [f"{_ID[:8]}_{_ID[8:]}_device_tracker", f"{_IRK}_device_tracker", f"{_IRK}_estimated_distance"])
def test_a_private_ble_id_is_known_whole(tmp_path, bermuda, unique_id):
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        cycle_recorder.er.async_get(hass).add("device_tracker.w", platform="private_ble_device", unique_id=unique_id)
        await cycle_recorder.async_open(hass, "1.2.3")
        hass.found = [_state("sensor.any", a=f"{_ID[:8]}_{_ID[8:]}", b=_ID, c=_IRK, d=unique_id)]
        _cycle(lambda hass: (world.states(hass, "sensor"), bermuda_source.async_get_tracked_devices(hass)))(hass)
        assert "sensor.any" in _text(tmp_path) and _absent(tmp_path, _ID[8:] if _ID[:8] in unique_id else _IRK)

    asyncio.run(scenario())


@pytest.mark.parametrize("how", ["fallback", "stop", "home assistant stops", "time"])
def test_a_layout_saved_since_the_last_tick_is_known_to_every_flush(tmp_path, bermuda, notes, how):
    async def scenario():
        hass = await _open(tmp_path, layout={"thing_ids": {}})
        recorder = hass.data[cycle_recorder.DATA]
        hass.found = [_state("sensor.new", note=_ID)]
        _push(lambda hass: world.states(hass, "sensor"))(hass)
        storage._bucket(hass)["layout"] = {"thing_ids": {"phone": _ID}}
        storage._bump_layout_version(hass)
        if how == "fallback":
            recorder.tick(99, "cycle", time.time(), time.monotonic() + 31)
        elif how == "stop":
            await cycle_recorder.async_close(hass)
        elif how == "time":
            recorder.recording._end("time")
            await _settle()
        else:
            await hass.bus.fire_and_wait("homeassistant_stop")
        assert "sensor.new" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


@pytest.mark.parametrize("inside", [True, False], ids=["in a tick", "outside a tick"])
def test_a_layout_saved_before_the_cycles_read_is_known_to_its_flush(tmp_path, bermuda, inside):
    """Bermuda does not know the new thing yet, so only the layout can teach its id."""
    async def scenario():
        hass = await _open(tmp_path, layout={"thing_ids": {}})

        def work(hass):
            storage._bucket(hass)["layout"] = {"thing_ids": {"phone": _ID}}
            storage._bump_layout_version(hass)
            hass.bus.async_fire("sextant_layout_changed", {"thing": _ID, "note": f"added {_ID.upper()}_area"})
            bermuda_source.async_get_tracked_devices(hass)

        (_cycle(work) if inside else work)(hass)
        if not inside:
            _cycle(lambda hass: None)(hass)   # nothing is sent before a cycle's end
        assert "sextant_layout_changed" in _text(tmp_path) and "added h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


def test_the_engines_end_does_not_wait_for_a_stuck_disk(tmp_path, bermuda, monkeypatch, caplog):
    monkeypatch.setattr(cycle_recorder, "LAST_SECS", 0.01)

    async def scenario():
        hass = await _open(tmp_path)
        _cycle(lambda hass: None)(hass)
        hass.held = []
        await asyncio.wait_for(cycle_recorder.async_close(hass), 1)
        assert "still be being finished" in caplog.text and cycle_recorder.DATA not in hass.data and world.mode == "off"
        _run_held(hass)
        assert [line["k"] for line in _lines(tmp_path)] == ["tick"]

    asyncio.run(scenario())


def test_a_disk_that_does_not_keep_up_is_said(tmp_path, bermuda, notes, monkeypatch):
    async def scenario():
        hass = await _open(tmp_path)
        monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 1)
        _cycle(lambda hass: None)(hass)
        await _settle()
        assert world.mode == "off" and hass.bus.listeners == [] and "keep up, or Bermuda did not answer" in notes[0]

    asyncio.run(scenario())


def test_it_ends_on_time_without_a_tick(tmp_path, bermuda, notes):
    async def scenario():
        hass = await _open(tmp_path, hours=0.05 / 3600)
        assert world.mode == "record"
        await asyncio.sleep(0.1)
        assert world.mode == "off" and hass.bus.listeners == [] and "time is over" in notes[0]
        assert not hass._store_backing[_WINDOW] and cycle_recorder.DATA not in hass.data

    asyncio.run(scenario())


def test_an_error_in_world_takes_the_recorder_down(tmp_path, bermuda, notes):
    async def scenario():
        hass = await _open(tmp_path)
        hass.found = [types.SimpleNamespace(entity_id="sensor.odd")]   # no state to make plain
        assert _cycle(lambda hass: len(world.states(hass, "sensor")))(hass) == 1
        await _settle()
        assert world.mode == "off" and hass.bus.listeners == [] and len(notes) == 1
        assert not hass._store_backing[_WINDOW] and cycle_recorder.DATA not in hass.data

    asyncio.run(scenario())


def test_two_starts_at_once_make_one_recording(tmp_path, monkeypatch, bermuda):
    async def scenario():
        hass, call, reloads = await _service(tmp_path, monkeypatch)
        done = await asyncio.gather(call(hours=1), call(hours=2), return_exceptions=True)
        assert [type(out).__name__ for out in done] == ["NoneType", "HomeAssistantError"]
        assert len(reloads) == 1 and len(_folders(tmp_path)) == 1
        # And two entries set up at once open one between them.
        await call(stop=True)
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        await asyncio.gather(*(cycle_recorder.async_open(hass, "1.2.3") for _ in range(2)))
        assert len(_folders(tmp_path)) == 2 and world.mode == "record"

    asyncio.run(scenario())


def test_the_lock_and_the_stop_count_outlive_a_reload(tmp_path):
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        lock = cycle_recorder._lock(hass)
        hass.data[cycle_recorder.STOPS] = 3
        await sextant._reset_runtime_state(hass)
        assert cycle_recorder._lock(hass) is lock and hass.data[cycle_recorder.STOPS] == 3

    asyncio.run(scenario())


def test_a_listener_that_cannot_be_added_leaves_none_behind(tmp_path, notes):
    async def scenario():
        hass = _wire(make_hass(tmp_path))
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        listen = hass.bus.async_listen

        def third_fails(event, cb):
            if len(hass.bus.listeners) == 2:
                raise RuntimeError("no more")
            return listen(event, cb)
        hass.bus.async_listen = third_fails
        await cycle_recorder.async_open(hass, "1.2.3")
        assert hass.bus.listeners == [] and world.mode == "off" and cycle_recorder.DATA not in hass.data

    asyncio.run(scenario())


def test_a_listener_that_will_not_go_does_not_keep_the_others(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        recorder._unsubs.insert(3, lambda: 1 / 0)
        await recorder.async_close()
        assert hass.bus.listeners == [] and recorder._unsubs == [] and recorder.recording.closed == "stopped"

    asyncio.run(scenario())


def test_recordings_of_one_second_get_folders_of_their_own(tmp_path, monkeypatch, bermuda):
    monkeypatch.setattr(cycle_recorder, "_folder_name", lambda started: "now")

    async def scenario():
        hass = await _open(tmp_path)
        for _ in range(2):
            await cycle_recorder.async_close(hass)
            await cycle_recorder.async_open(hass, "1.2.3")
        assert [folder.name for folder in _folders(tmp_path)] == ["now", "now-2", "now-3"]

    asyncio.run(scenario())


def test_starting_says_it_loads_an_installed_update():
    package = Path(sextant.__file__).parent
    said = json.loads((package / "translations" / "en.json").read_text())["services"]["record_cycles"]["description"]
    assert "installed update" in said and "from disk" in said
    assert " ".join((package / "services.yaml").read_text().split()).count(said) == 1


def test_a_start_and_a_stop_by_hand_are_logged(tmp_path, monkeypatch, bermuda, caplog):
    caplog.set_level("INFO")

    async def scenario():
        _hass, call, _reloads = await _service(tmp_path, monkeypatch)
        await call(stop=True)   # nothing to stop: nothing to say
        await call()
        await call(stop=True)

    asyncio.run(scenario())
    assert [r.getMessage().partition(".")[0] for r in caplog.records if r.levelname == "INFO" and "cycle recording" in r.getMessage()] == [
        "A cycle recording has started", "The cycle recording was stopped by hand"]


def test_the_end_says_backups_hold_it(tmp_path, bermuda, notes):
    async def scenario():
        hass = await _open(tmp_path)
        hass.data[cycle_recorder.DATA].recording._end("time")
        await _settle()
        assert "backups" in notes[0]

    asyncio.run(scenario())


@pytest.mark.skipif(cycle_log.zstd is None, reason="only a zstd file has an end")
@pytest.mark.parametrize("busy", [False, True])
def test_a_recording_that_ends_by_overload_is_whole_once_it_says_so(tmp_path, monkeypatch, notes, bermuda, busy):
    async def go():
        hass = await _open(tmp_path)
        hass.async_add_executor_job = lambda fn, *args: hass.loop.run_in_executor(None, fn, *args)
        recorder = hass.data[cycle_recorder.DATA]
        recording = recorder.recording
        recorder.tick(1, "cycle", time.time(), time.monotonic())
        await hass.async_add_executor_job(recording.flush)
        path = _folders(tmp_path)[0] / "0000.jsonl.zst"
        writing, go_on, pack = threading.Event(), threading.Event(), cycle_log.Recording._pack

        def slow(self, data):
            writing.set()
            assert go_on.wait(5)
            return pack(self, data)

        if busy:
            monkeypatch.setattr(cycle_log.Recording, "_pack", slow)
            recorder.tick(2, "cycle", time.time(), time.monotonic())
            recorder._flush()
            await asyncio.to_thread(writing.wait, 5)
        monkeypatch.setattr(cycle_log, "_MAX_QUEUED", 0)
        recorder.tick(3, "cycle", time.time(), time.monotonic())
        assert recording.closed == "overload"
        await asyncio.sleep(0.05)
        assert not (busy and notes)   # the writer is not done
        go_on.set()
        for _ in range(500):
            if notes:
                break
            await asyncio.sleep(0.01)
        size = path.stat().st_size
        with cycle_log.zstd.open(path, "rb") as f:
            assert f.read().count(b"\n") == (2 if busy else 1)
        await asyncio.sleep(0.05)
        await hass.async_add_executor_job(recording.flush)
        assert notes and path.stat().st_size == size and recording._frame is None

    asyncio.run(go())


@pytest.mark.skipif(cycle_log.zstd is None, reason="only a zstd file has an end")
@pytest.mark.parametrize("by", ["the clock", "hand"])
def test_a_file_is_ended_though_the_last_ids_could_not_be_learned(tmp_path, monkeypatch, notes, by):
    """The lines still queued may hold such an id, so they stay off the disk."""
    async def go():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        recorder.tick(1, "cycle", time.time(), time.monotonic())
        recorder.recording.flush()
        recorder.tick(2, "cycle", time.time(), time.monotonic())

        def boom():
            raise ValueError
        monkeypatch.setattr(recorder, "_learn", boom)
        if by == "hand":
            await recorder.async_close()
        else:
            recorder.recording.close("time")
            await _settle()
        with cycle_log.zstd.open(_folders(tmp_path)[0] / "0000.jsonl.zst", "rb") as f:
            assert f.read().count(b"\n") == 1

    asyncio.run(go())


def test_the_header_names_the_contract_the_readings_are_recorded_under(tmp_path, notes):
    async def go():
        await _open(tmp_path)
        assert json.loads((_folders(tmp_path)[0] / "header.json").read_text())["contract"] == world.CONTRACT == 2

    asyncio.run(go())


def test_an_id_the_recorder_learns_has_an_unchanged_state_recorded_again(tmp_path, notes):
    async def go():
        hass = await _open(tmp_path)
        recorder = hass.data[cycle_recorder.DATA]
        secret = "".join(f"{n:02x}" for n in range(0xA0, 0xB0))   # made up
        name = f"sensor.{secret}"
        states = types.SimpleNamespace(states=types.SimpleNamespace(get=lambda _name, st=_state(name): st))
        read = _cycle(lambda _hass: world.state(states, name))
        read(None)
        recorder.recording.flush()
        recorder._scrubber.add([secret])
        read(None)
        recorder.recording.flush()
        stand_in = json.loads(recorder._scrubber.scrub(json.dumps(name)))
        r = cycle_log.Reader(str(_folders(tmp_path)[0]))
        assert stand_in != name
        assert [bool(r.answer(line["i"], "state", (stand_in,), None)) for line in r.ticks()] == [False, True]
        await recorder.async_close()

    asyncio.run(go())


def test_the_readers_are_imported_off_the_loop(tmp_path, bermuda, monkeypatch):
    """Their modules may be read from disk then: in Home Assistant's own start the platforms are not loaded yet."""
    asked, readers = [], cycle_recorder._readers
    monkeypatch.setattr(cycle_recorder, "_readers", lambda: asked.append(threading.current_thread()) or readers())

    async def main():
        hass = _wire(make_hass(tmp_path))
        hass.async_add_executor_job = lambda fn, *args: hass.loop.run_in_executor(None, fn, *args)
        hass._store_backing[_WINDOW] = {"until": time.time() + 3600, "max_mb": 100}
        await cycle_recorder.async_open(hass, "1.2.3")
        assert len(asked) == 1 and asked[0] is not threading.main_thread()
        await cycle_recorder.async_close(hass)

    asyncio.run(main())
