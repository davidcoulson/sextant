"""The one door for what the engine reads (sextant/world.py)."""
import asyncio
import importlib
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import sextant
from sextant import binary_sensor, sensor, switch, watch_adverts, world  # noqa: F401 - a platform names its tick on import


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# As the engine's own imports filled them.
ENGINE_READERS, ENGINE_TICKS, ENGINE_PUSHES = world.READERS, world.TICKS, world.PUSHES

EXPECTED_READERS = {
    "state", "states", "last_state",
    "bermuda.hold", "bermuda.async_api_available", "bermuda.async_get_snapshot_distance_pairs",
    "bermuda.async_get_tracked_device_prefixes", "bermuda.async_get_scanner_ages", "bermuda.async_get_readings",
    "bermuda.async_get_scanner_ranging", "bermuda.async_get_tracked_devices", "bermuda.async_get_findmy_accessories",
    "bermuda.async_get_scanner_directory", "bermuda.async_get_readings_by_address", "bermuda.dump",
    "adverts.worn_now", "adverts.in_use_now", "tags.levels_now", "tags.beacons_now",
    "registry.radars", "registry.robot_map", "registry.wifi", "registry.access_points", "registry.phones",
    "entries.unifi", "entries.mobile_app", "entries.roborock", "entries.options",
    "service.roborock.get_vacuum_current_position", "service.ecovacs.raw_get_positions",
    "history.last_charge",
    "store.layout", "store.truth", "store.fp_gains", "store.fp_refs", "store.wifi_heat", "store.habits", "store.runtime",
}


@pytest.fixture(autouse=True)
def _clean(monkeypatch):
    # The registries are module-wide: give each test its own, empty, so its made-up names cannot meet the engine's.
    for name in ("READERS", "TICKS", "PUSHES"):
        monkeypatch.setattr(world, name, {})
    yield
    world.off()


class Sink:
    def __init__(self):
        self.calls = []

    def tick(self, *a):
        self.calls.append(("tick", *a))

    def push(self, *a):
        self.calls.append(("push", *a))

    def read(self, *a):
        self.calls.append(("read", *a))


class Source:
    def __init__(self, answers):
        self.answers = answers
        self.asked = []

    def answer(self, i, name, args, default):
        self.asked.append((i, name, args))
        return self.answers.get(name, default)


def _state(entity_id, value="on"):
    when = datetime(2025, 12, 24, tzinfo=timezone.utc)
    return types.SimpleNamespace(entity_id=entity_id, state=value, attributes={"friendly_name": "Door"}, last_changed=when, last_updated=when)


def _hass(*states):
    by_id = {s.entity_id: s for s in states}
    return types.SimpleNamespace(states=types.SimpleNamespace(
        get=by_id.get, async_all=lambda domain=None: [s for s in states if domain in (None, s.entity_id.split(".")[0])]))


def _no_hass():
    """A hass that must not be asked."""
    return types.SimpleNamespace()


def test_off_a_reader_is_the_function_itself_in_effect():
    @world.reads("x")
    def f(hass, a):
        return a + 1

    assert world.mode == "off"
    assert f(None, 2) == 3
    assert world.READERS["x"] is f.__wrapped__


def test_recording_hands_each_answer_to_the_sink_with_the_tick_it_happened_in():
    @world.reads("a")
    def a(hass):
        return 1

    @world.reads("b")
    def b(hass, x, y=0):
        return x + y

    @world.tick("cycle")
    async def cycle(hass):
        a(hass)
        b(hass, 2, y=3)

    sink = Sink()
    world.record(sink)
    run(cycle(None))
    a(None)
    i = sink.calls[0][1]
    assert sink.calls[0][:3] == ("tick", i, "cycle") and len(sink.calls[0]) == 5
    assert sink.calls[1:] == [("read", i, "a", (), 1), ("read", i, "b", (2, (("y", 3),)), 5), ("read", None, "a", (), 1)]
    assert world.current.get() is None


def test_a_push_inside_a_tick_gets_its_own_number_and_gives_the_ticks_back():
    @world.reads("a")
    def a(hass):
        return 1

    @world.pushes("seen")
    def seen(hass, thing):
        a(hass)

    @world.pushes("heard")
    async def heard(hass, thing):
        await asyncio.sleep(0)
        a(hass)

    @world.tick("cycle")
    async def cycle(hass):
        seen(hass, "t1")
        await heard(hass, "t2")
        a(hass)

    sink = Sink()
    world.record(sink)
    run(cycle(None))
    i = sink.calls[0][1]
    push1, read1, push2, read2, after = sink.calls[1:]
    assert push1[:4] == ("push", read1[1], "seen", ("t1",)) and push2[:4] == ("push", read2[1], "heard", ("t2",))
    assert len({i, read1[1], read2[1]}) == 3 and after[1] == i


def test_a_task_started_inside_a_tick_reads_under_that_tick():
    @world.reads("a")
    def a(hass):
        return 1

    @world.tick("cycle")
    async def cycle(hass):
        async def later():
            a(hass)
        await asyncio.create_task(later())

    sink = Sink()
    world.record(sink)
    run(cycle(None))
    assert sink.calls[1][:2] == ("read", sink.calls[0][1])


def test_off_ticks_and_pushes_only_call_the_function():
    @world.tick("cycle")
    async def cycle(hass):
        return world.current.get()

    @world.pushes("seen")
    def seen(hass):
        return world.current.get()

    assert run(cycle(None)) is None and seen(None) is None


def test_replay_never_calls_the_real_function():
    @world.reads("x")
    def f(hass, a):
        raise AssertionError("the real function ran")

    @world.tick("cycle")
    async def cycle(hass):
        return f(hass, 2)

    source = Source({"x": 7})
    world.replay(source)
    world.current.set(41)  # the runner sets it from the recording
    try:
        assert f(None, 2) == 7
        assert run(cycle(None)) == 7
    finally:
        world.current.set(None)
    assert source.asked == [(41, "x", (2,)), (41, "x", (2,))]


@pytest.mark.parametrize("method", ["read", "tick", "push"])
def test_a_sink_that_raises_stops_the_recording_and_the_reader_still_answers(caplog, method):
    @world.reads("x")
    def f(hass, a):
        return a * 10

    @world.pushes("seen")
    def seen(hass):
        return f(hass, 2)

    @world.tick("cycle")
    async def cycle(hass):
        return seen(hass)

    def boom(*a):
        raise OSError("disk full")

    sink = Sink()
    setattr(sink, method, boom)
    world.record(sink)
    assert run(cycle(None)) == 20
    assert world.mode == "off"
    assert len([r for r in caplog.records if r.levelname == "ERROR"]) == 1


def test_a_state_the_recorder_cannot_copy_stops_the_recording_and_is_still_returned():
    odd = types.SimpleNamespace(entity_id="binary_sensor.odd", state="on")  # no attributes, no times
    world.record(Sink())
    assert world.state(_hass(odd), "binary_sensor.odd") is odd
    assert world.mode == "off"


def test_async_readers_work_the_same():
    calls = []

    @world.reads("x", default=0)
    async def f(hass, a):
        calls.append(a)
        return a + 1

    assert run(f(None, 1)) == 2
    sink = Sink()
    world.record(sink)
    assert run(f(None, 2)) == 3
    assert sink.calls == [("read", None, "x", (2,), 3)]
    world.replay(Source({}))
    assert run(f(None, 5)) == 0 and calls == [1, 2]


def test_states_are_recorded_as_plain_data_and_replayed():
    door = _state("binary_sensor.door")
    hass = _hass(door, _state("sensor.other"))

    class Entity:
        entity_id = "sensor.restored"

        async def async_get_last_state(self):
            return _state(self.entity_id, "5")

    assert world.state(hass, "binary_sensor.door") is door
    assert world.states(hass, "binary_sensor") == [door]
    sink = Sink()
    world.record(sink)
    assert world.state(hass, "binary_sensor.door") is door
    assert world.state(hass, "binary_sensor.gone") is None
    assert len(world.states(hass)) == 2
    assert world.states(hass, "binary_sensor") == [door]
    assert run(world.last_state(Entity())).state == "5"

    at = door.last_changed.timestamp()
    plain = {"s": "on", "a": {"friendly_name": "Door"}, "lc": at, "lu": at}
    reads = [c[2:] for c in sink.calls]
    assert reads[0] == ("state", ("binary_sensor.door",), plain)
    assert reads[1] == ("state", ("binary_sensor.gone",), None)
    assert reads[2][:2] == ("states", (None,)) and reads[3] == ("states", ("binary_sensor",), [{"e": "binary_sensor.door", **plain}])
    assert reads[4] == ("last_state", ("sensor.restored",), {**plain, "s": "5"})

    answers = {"state": plain, "states": reads[3][2], "last_state": {**plain, "s": "5"}}
    world.replay(Source(answers))
    st = world.state(_no_hass(), "binary_sensor.door")
    assert (st.entity_id, st.state, st.last_updated) == ("binary_sensor.door", "on", door.last_updated)
    assert [s.entity_id for s in world.states(_no_hass(), "binary_sensor")] == ["binary_sensor.door"]
    assert run(world.last_state(types.SimpleNamespace(entity_id="sensor.restored"))).state == "5"
    world.replay(Source({}))
    assert world.state(_no_hass(), "binary_sensor.door") is None
    assert world.states(_no_hass()) == []
    assert run(world.last_state(Entity())) is None


def test_a_recorded_state_reads_like_a_state():
    st = world.RecordedState("binary_sensor.door", {"s": "on", "a": {"friendly_name": "Door"}, "lc": 1766600000.0, "lu": 1766600005.0})
    assert st.state == "on" and st.attributes["friendly_name"] == "Door" and st.name == "Door"
    assert st.last_changed.timestamp() == 1766600000.0 and st.last_changed.tzinfo is not None
    assert world.RecordedState("sensor.hall_temp", {"s": "1", "a": {}, "lc": 0, "lu": 0}).name == "hall_temp"


def test_a_name_belongs_to_one_function():
    def one(hass):
        return 1

    def two(hass):
        return 2

    for deco, name in ((world.reads, "x"), (world.tick, "x"), (world.pushes, "x")):
        deco(name)(one)
        deco(name)(one)
        with pytest.raises(ValueError, match="'x'"):
            deco(name)(two)


def test_the_engine_names_its_ticks(monkeypatch):
    monkeypatch.setattr(world, "TICKS", dict(ENGINE_TICKS))
    # Home Assistant's device_tracker is not in conftest: stubbed for this import alone, as test_device_tracker does.
    monkeypatch.setitem(sys.modules, "homeassistant.components.device_tracker",
                        types.SimpleNamespace(SourceType=None, TrackerEntity=object))
    monkeypatch.setattr(sys.modules["homeassistant.helpers.device_registry"], "DeviceInfo", dict, raising=False)
    monkeypatch.delitem(sys.modules, "sextant.device_tracker", raising=False)
    importlib.import_module("sextant.device_tracker")
    sys.modules.pop("sextant.device_tracker")
    assert {"start", "start.layout", "cycle", "radar", "robot", "platform.sensor", "platform.binary_sensor",
            "platform.device_tracker", "platform.switch"} <= set(world.TICKS)
    # On the right function too: one inserted under a decorator takes the tick for itself.
    on = {name: (f.__module__, f.__qualname__) for name, f in world.TICKS.items()}
    assert on == {
        "start": ("sextant", "_start_engine"), "start.layout": ("sextant", "_start_layout"),
        "cycle": ("sextant", "_cycle_once"), "radar": ("sextant", "_radar_once"), "robot": ("sextant", "_robot_once"),
        **{f"platform.{p}": (f"sextant.{p}", "async_setup_entry") for p in ("sensor", "binary_sensor", "device_tracker", "switch")}}


@pytest.mark.parametrize("already_waited, waits", [(True, 0), (None, 1)])
def test_the_loop_waits_only_after_a_pass_that_did_not(monkeypatch, already_waited, waits):
    passes, waited = [already_waited], []

    async def once(hass):
        if not passes:
            raise asyncio.CancelledError
        return passes.pop()

    async def wait():
        waited.append(1)

    monkeypatch.setattr(sextant, "_cycle_once", once)
    monkeypatch.setattr(sextant, "_wait_for_next_cycle", wait)
    with pytest.raises(asyncio.CancelledError):
        run(sextant.update_tracked_entities(None))
    assert len(waited) == waits


ENGINE = ["__init__.py", "sensor.py", "binary_sensor.py", "device_tracker.py", "switch.py",
          "persons.py", "radars.py", "robots.py", "rooms.py", "wifi.py"]


def test_every_outside_read_and_listener_is_registered():
    assert EXPECTED_READERS - set(ENGINE_READERS) == set()
    assert {"exit_door", "ecovacs", "bermuda_updated"} - set(ENGINE_PUSHES) == set()


def test_no_engine_module_reads_states_behind_the_door_s_back():
    package = Path(world.__file__).parent
    for name in ENGINE:
        text = (package / name).read_text()
        for read in ("hass.states.get", "hass.states.async_all"):
            assert read not in text, f"{name}: {read}"
    # The one read through a local name for hass.states.
    assert "states.get(entity_id)" not in (package / "sensor.py").read_text()


def test_states_calls_home_assistant_as_the_engine_did():
    bare = types.SimpleNamespace(states=types.SimpleNamespace(async_all=lambda: []))
    assert world.states(bare) == []
    asked = []
    hass = types.SimpleNamespace(states=types.SimpleNamespace(async_all=lambda domain: asked.append(domain) or []))
    assert world.states(hass, "sensor") == [] and asked == ["sensor"]


# The reads split out of a larger function that no other test runs, or whose key must hold no id or time.

def _registries(monkeypatch, entities, devices=None):
    """er and dr answering from {entity_id: entry} and {device_id: device}."""
    monkeypatch.setattr(sextant.er, "async_get", lambda h: types.SimpleNamespace(async_get=entities.get))
    monkeypatch.setattr(sextant.er, "async_entries_for_device", lambda reg, d: [e for e in entities.values() if e.device_id == d], raising=False)
    monkeypatch.setattr(sextant.dr, "async_get", lambda h: types.SimpleNamespace(async_get=(devices or {}).get))


def _entry(entity_id, platform="mobile_app", device_id="d1", **more):
    return types.SimpleNamespace(entity_id=entity_id, domain=entity_id.split(".")[0], platform=platform, device_id=device_id, **more)


def _service(answer):
    async def async_call(*_a, **_k):
        if isinstance(answer, Exception):
            raise answer
        return answer
    return types.SimpleNamespace(services=types.SimpleNamespace(async_call=async_call))


def test_the_dump_is_recorded_without_its_device_ids():
    dump = {"made-up-id-1": {"name": "Attic Proxy", "last_seen": 90.0, "_is_scanner": True, "address": "made-up-id-1"},
            "made-up-id-2": {"name": "made-up-id-2", "last_seen": 100.0}, "odd": "not a device"}
    sink, dom = Sink(), {}
    world.record(sink)
    sextant._refresh_dump_ages(None, dom, run(sextant._dump_devices(_service(dump))))
    assert [round(age) for age in dom["rl_ages"].values()] == [10]
    assert len(sink.calls) == 1 and "made-up-id" not in repr(sink.calls)
    assert run(sextant._dump_devices(_service(RuntimeError("no such action")))) is None


def test_a_things_id_is_no_part_of_the_in_use_key(monkeypatch):
    asked = []
    monkeypatch.setattr(watch_adverts, "_latest", lambda hass, ent, max_age, irk=None: asked.append(irk))
    sink = Sink()
    world.record(sink)
    assert watch_adverts.in_use_now(None, "laptop", 60, "made-up-id") is None
    assert asked == ["made-up-id"]
    assert sink.calls == [("read", None, "adverts.in_use_now", ("laptop", 60), None)]


def test_a_failed_robot_read_is_recorded_and_fails_again_in_replay(monkeypatch):
    monkeypatch.setattr(sextant, "_robot_state", {})
    sink = Sink()
    world.record(sink)
    run(sextant._robot_poll(_service(RuntimeError("map fetch failed")), "vacuum.robo"))
    live = dict(sextant._robot_state["vacuum.robo"])
    assert live["fails"] == 1 and live["last_error"] == "map fetch failed"
    [(_, _, name, args, answer)] = sink.calls
    assert args == ("vacuum.robo",) and answer == (None, "map fetch failed")

    sextant._robot_state.clear()
    world.replay(Source({name: answer}))
    run(sextant._robot_poll(_no_hass(), "vacuum.robo"))
    assert sextant._robot_state["vacuum.robo"] == live


def test_the_last_charge_is_asked_of_the_recorder_once_and_again_after_a_failure(monkeypatch):
    found = {"sensor.w": []}

    async def executor(f):
        return f()
    history = types.SimpleNamespace(state_changes_during_period=lambda *a, **k: found)
    recorder = types.SimpleNamespace(get_instance=lambda h: types.SimpleNamespace(async_add_executor_job=executor), history=history)
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder", recorder)
    monkeypatch.setattr(sextant.persons_mod, "last_charge_began", lambda states: 50.0)
    monkeypatch.setattr(sextant, "_charging_asked", set())
    monkeypatch.setattr(sextant, "_last_charging", {})
    monkeypatch.setattr(sextant, "get_layout", lambda h: {"thing_charging_entity": {"watch": "sensor.w"}})
    hass = types.SimpleNamespace(config=types.SimpleNamespace(components={"recorder"}), async_create_task=run)
    sink = Sink()
    world.record(sink)
    sextant._ask_last_charge(hass, "watch", "sensor.w", 1e9)
    assert sextant._last_charging == {"watch": 50.0} and sextant._charging_asked == {("watch", "sensor.w")}
    assert sink.calls == [("read", None, "history.last_charge", ("sensor.w",), (50.0, None, True))]

    sextant._charging_asked.clear()
    recorder.get_instance = lambda h: 1 / 0
    sextant._ask_last_charge(hass, "watch", "sensor.w", 1e9)
    assert sextant._charging_asked == set()


def test_unifi_trackers_say_which_are_the_networks_own(monkeypatch):
    _registries(monkeypatch, {
        "device_tracker.phone": _entry("device_tracker.phone", "unifi", "d1"),
        "device_tracker.ap": _entry("device_tracker.ap", "unifi", "d2"),
        "device_tracker.other": _entry("device_tracker.other", "ping", "d1"),
    }, {"d1": types.SimpleNamespace(manufacturer="Apple"), "d2": types.SimpleNamespace(manufacturer="Ubiquiti Networks")})
    states = [(e, "home", {"source_type": "router"}) for e in ("device_tracker.phone", "device_tracker.ap", "device_tracker.other", "device_tracker.unknown")]
    states.append(("device_tracker.phone", "home", {"source_type": "gps"}))
    assert sextant._unifi_trackers((None, states)) == {"device_tracker.phone": False, "device_tracker.ap": True}


def test_a_companion_phone_s_notifier_and_network_sensors(monkeypatch):
    phone = _entry("device_tracker.phone", config_entry_id="e1")
    _registries(monkeypatch, {e.entity_id: e for e in (
        phone, _entry("sensor.phone_ssid"), _entry("sensor.phone_battery"), _entry("device_tracker.gps", "life360", "d2"))})
    monkeypatch.setattr(sextant, "slugify", lambda text: text.lower().replace(" ", "_"))
    sent = []
    up = {"mobile_app_my_phone"}

    async def async_call(domain, name, data, blocking):
        sent.append((domain, name, data["message"]))
    hass = _hass(_state("sensor.phone_ssid", "home-net"))
    hass.config_entries = types.SimpleNamespace(async_get_entry=lambda i: types.SimpleNamespace(data={"device_name": "My Phone"}))
    hass.services = types.SimpleNamespace(has_service=lambda domain, name: name in up, async_call=async_call)
    hass.async_create_task = run
    monkeypatch.setattr(sextant.persons_mod, "gps_sources", lambda layout, person: ["device_tracker.phone", "device_tracker.gps", "device_tracker.gone"])
    assert [ssid for ssid, _at in sextant._phone_ssids(hass, {}, "person.a")] == ["home-net"]
    assert sextant._ask_phones_for_location(hass, {}, "person.a") is True
    assert sent == [("notify", "mobile_app_my_phone", "request_location_update")]
    up.clear()
    assert sextant._ask_phones_for_location(hass, {}, "person.a") is False


def test_only_an_outside_door_s_own_change_is_a_push(monkeypatch):
    monkeypatch.setattr(sextant, "_exit_doors", frozenset({"binary_sensor.front"}))
    monkeypatch.setattr(sextant, "_exit_door_opened", {})
    sink = Sink()
    world.record(sink)
    sextant.note_exit_door("sensor.temperature", _state("sensor.temperature", "21"))
    assert sink.calls == []
    sextant.note_exit_door("binary_sensor.front", _state("binary_sensor.front", "on"))
    [push] = sink.calls
    assert push[0] == "push" and push[2:4] == ("exit_door", ("binary_sensor.front", "on"))
    assert "binary_sensor.front" in sextant._exit_door_opened


# With the recorder off, an error reaches the handler it always reached.

def test_no_entity_registry_still_raises_out_of_the_location_request(monkeypatch):
    def gone(_hass):
        raise KeyError("entity_registry")
    monkeypatch.setattr(sextant.er, "async_get", gone)
    monkeypatch.setattr(sextant.persons_mod, "gps_sources", lambda layout, person: ["device_tracker.phone"])
    with pytest.raises(KeyError, match="entity_registry"):
        sextant._ask_phones_for_location(_no_hass(), {}, "person.a")


def test_a_layout_error_after_the_charge_history_is_still_a_history_failure(monkeypatch, caplog):
    async def executor(f):
        return f()
    recorder = types.SimpleNamespace(
        get_instance=lambda h: types.SimpleNamespace(async_add_executor_job=executor),
        history=types.SimpleNamespace(state_changes_during_period=lambda *a, **k: {}))
    monkeypatch.setitem(sys.modules, "homeassistant.components.recorder", recorder)
    monkeypatch.setattr(sextant.persons_mod, "last_charge_began", lambda states: 50.0)
    monkeypatch.setattr(sextant, "_charging_asked", set())
    monkeypatch.setattr(sextant, "_last_charging", {})

    def broken(_hass):
        raise RuntimeError("no layout")
    monkeypatch.setattr(sextant, "get_layout", broken)
    hass = types.SimpleNamespace(config=types.SimpleNamespace(components={"recorder"}), async_create_task=run)
    with caplog.at_level("DEBUG"):
        sextant._ask_last_charge(hass, "watch", "sensor.w", 1e9)
    assert "Charge history for sensor.w not read: no layout" in caplog.text
    assert sextant._charging_asked == set() and sextant._last_charging == {}


def test_a_trackers_unreadable_mac_does_not_stop_the_wifi_view(monkeypatch):
    class Unreadable:
        def __str__(self):
            raise RuntimeError("no text")
    _registries(monkeypatch, {"device_tracker.odd": _entry("device_tracker.odd", "unifi", "d1")}, {"d1": types.SimpleNamespace(manufacturer="Apple")})
    monkeypatch.setitem(sextant._wifi_store, "clients", {})
    st = _state("device_tracker.odd", "home")
    st.attributes = {"source_type": "router", "mac": Unreadable()}
    assert sextant._wifi_cycle(_hass(st), {}, {})["candidates"] == {}


def _unifi_hass(*raws):
    clients = {i: types.SimpleNamespace(raw=raw) for i, raw in enumerate(raws)}
    entry = types.SimpleNamespace(runtime_data=types.SimpleNamespace(api=types.SimpleNamespace(clients=clients)))
    return types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda domain: [entry]))


def test_the_unifi_answer_holds_only_the_asked_clients_and_the_fields_the_engine_reads(monkeypatch):
    phone = {"ap_mac": "aa:bb:cc:00:01:01", "signal": -61, "last_seen": 1000.0, "radio": "na", "channel": 36, "idletime": 3, "uptime": 60}
    hass = _unifi_hass({"mac": "AA-BB-CC-00-04-91", "hostname": "made-up-phone", "ip": "192.0.2.1", "tx_bytes": 5, **phone},
                       {"mac": "aa:bb:cc:00:05:b4", "hostname": "made-up-visitor", **phone},
                       {"mac": "aa:bb:cc:00:06:c1", "is_wired": True, **phone},
                       {"mac": "aa:bb:cc:00:02:78", "signal": -48})
    monkeypatch.setattr(sextant, "_wifi_now", {
        "assigned": {"person.a": [{"entity": "device_tracker.phone"}]},
        "candidates": {"device_tracker.phone": {"mac": "aa:bb:cc:00:04:91"}, "device_tracker.visitor": {"mac": "aa:bb:cc:00:05:b4"}}})
    sink = Sink()
    world.record(sink)
    assert sextant._unifi_clients(hass) == {"aa:bb:cc:00:04:91": phone}   # the ones matched to people
    asked = {"aa:bb:cc:00:04:91", "aa:bb:cc:00:02:78", "aa:bb:cc:00:06:c1"}
    assert sextant._unifi_clients(hass, asked) == {"aa:bb:cc:00:04:91": phone, "aa:bb:cc:00:02:78": {"signal": -48}}
    assert [c[3] for c in sink.calls] == [(("aa:bb:cc:00:04:91",),), (tuple(sorted(asked)),)]
    assert "made-up" not in repr(sink.calls)
    assert sextant._unifi_clients(types.SimpleNamespace(config_entries=types.SimpleNamespace(async_entries=lambda domain: []))) is None


def test_a_bermuda_update_is_a_push_and_no_tick(monkeypatch):
    monkeypatch.setattr(sensor.bermuda_source, "async_get_tracked_device_prefixes", lambda hass: {"phone"})
    sink = Sink()
    world.record(sink)
    sensor._bermuda_updated(types.SimpleNamespace(data={"sextant_sensors": {}, "sextant_known_things": {"phone"}}))
    assert [(c[0], c[2]) for c in sink.calls] == [("push", "bermuda_updated")]
