"""The one door for what the engine reads (sextant/world.py)."""
import asyncio
import importlib
import sys
import types
from datetime import datetime, timezone
from pathlib import Path

import pytest

import sextant
from sextant import binary_sensor, sensor, switch, world  # noqa: F401 - a platform names its tick on import


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


ENGINE_TICKS = world.TICKS   # as the engine's own imports filled it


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
