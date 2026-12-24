"""sextant.record_cycles: the wiring of the recorder (sextant/cycle_recorder.py) to the engine and to Home Assistant."""
import asyncio
import json
import re
import sys
import threading
import time
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import sextant
from conftest import make_hass
from sextant import bermuda_source, cycle_log, cycle_recorder, diagnostics, storage, world
from test_bermuda_source import _install_bermuda_api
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
    import gzip
    return "\n".join(gzip.decompress(p.read_bytes()).decode() if p.suffix == ".gz" else p.read_text()
                     for folder in _folders(tmp_path) for p in sorted(folder.iterdir()))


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
            world.states(hass)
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
        _push(lambda hass: world.states(hass))(hass)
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
        _push(lambda hass: world.states(hass))(hass)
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
        _cycle(lambda hass: (world.states(hass), bermuda_source.async_get_tracked_devices(hass)))(hass)
        _run_held(hass)
        assert "h_" in _text(tmp_path) and _absent(tmp_path, _IRK)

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
        _cycle(lambda hass: (world.states(hass), bermuda_source.async_get_tracked_devices(hass)))(hass)
        assert len(set(re.findall(r"h_\w{16}", _text(tmp_path)))) == 2 and _absent(tmp_path, _ID, _IRK)

    asyncio.run(scenario())


@pytest.mark.parametrize("how", ["stop", "time", "fallback"])
def test_a_flush_without_the_cycles_read_asks_bermuda_first(tmp_path, bermuda, notes, monkeypatch, how):
    async def scenario():
        hass = await _open(tmp_path)
        hass.found = [_state("sensor.new", note=_ID)]
        _push(lambda hass: world.states(hass))(hass)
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
            _cycle(lambda hass: (world.states(hass), bermuda_source.async_get_tracked_devices(hass)))(hass)
            assert _absent(tmp_path, _ID) and _lines(tmp_path) == []   # None taught nothing, so nothing is written yet
            await recorder.async_close()
        else:
            _cycle(lambda hass: world.states(hass))(hass)
            if flush == "fallback":
                recorder.tick(99, "cycle", time.time(), time.monotonic() + 31)
            else:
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
        _cycle(lambda hass: world.states(hass))(hass)
        await hass.data[cycle_recorder.DATA].async_close()
        assert "device_tracker.bermuda_h_" in _text(tmp_path) and _absent(tmp_path, _ID)

    asyncio.run(scenario())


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
        assert window["max_mb"] == 2048 and abs(window["until"] - time.time() - 86400) < 5

    # Two recordings in one second would share a folder name.
    names = iter(f"rec{n}" for n in range(9))
    monkeypatch.setattr(cycle_recorder, "_folder_name", lambda started: next(names))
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


@pytest.mark.parametrize("waiting_for", ["window", "header"])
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
        if waiting_for == "header":
            hass.async_add_executor_job = lambda fn, *args: held(executor(fn, *args))
        opening = asyncio.create_task(cycle_recorder.async_open(hass, "1.2.3"))
        await reached.wait()
        await call(stop=True)
        gate.set()
        await opening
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
                               "tz", "lat", "lon", "started", "until", "max_mb"}
        assert header["format"] == 1 and header["contract"] == world.CONTRACT and header["sextant"] == "1.2.3"
        assert (header["tz"], header["lat"], header["lon"], header["max_mb"]) == ("UTC", 1.0, 2.0, 100)

    asyncio.run(scenario())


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
            monkeypatch.setattr(cycle_log.gzip, "compress", boom)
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
        assert _run_held(hass) == 1 and len(_lines(tmp_path)) == 6

    asyncio.run(scenario())


def test_diagnostics_never_mention_the_recordings(tmp_path, bermuda):
    async def scenario():
        hass = await _open(tmp_path)
        text = json.dumps(await diagnostics.async_get_config_entry_diagnostics(hass, None))
        assert "cycle_log" not in text and _folders(tmp_path)[0].name not in text

    asyncio.run(scenario())
