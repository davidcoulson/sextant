"""hass.data["sextant"]["api"], what an add-on integration gets of Sextant (api.py)."""
import asyncio
import importlib.util
import json
import types

import pytest

import sextant
import cycle_house as house
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange, ConfigEntryState
from homeassistant.exceptions import Unauthorized
from sextant import api, calibration, cycle_recorder, ws
from sextant import storage as st
from sextant.const import (ADDON_CALIBRATION, ADDON_COMMANDS, ADDON_SERVICES, ADDON_TOYBOX, CALIBRATING_ENTITY_ID,
                           CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID)
from conftest import make_hass
from test_cycle_recorder import _always_off  # noqa: F401 - the fixture is used by being here
from test_services import _Call, _hass as _hass_with_services
from test_setup import _Entry, _full_hass
from test_ws import _Conn


def _with_layout(tmp_path, layout):
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {"layout": layout}
    hass.data["sextant"]["api"] = api.SextantApi(hass)
    return hass


def test_the_api_is_there_while_set_up_and_gone_when_unloaded(tmp_path, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    assert api.get(hass) is None

    async def scenario():
        for _ in range(2):   # a reload brings it back
            assert await sextant.async_setup_entry(hass, entry) is True
            assert api.get(hass) is hass.data["sextant"]["api"]
            assert api.get(hass).interface == api.INTERFACE == 1
            assert api.get(hass).release == sextant._CODE_VERSION
            assert "layout" in hass.data["sextant"]   # added to what was there
            assert await sextant.async_unload_entry(hass, entry) is True
            assert api.get(hass) is None and "layout" in hass.data["sextant"]

    asyncio.run(scenario())


def test_release_is_the_code_that_made_the_object(tmp_path, monkeypatch):
    monkeypatch.setattr(sextant, "_CODE_VERSION", "1.2.3")
    held = api.SextantApi(make_hass(tmp_path))
    monkeypatch.setattr(sextant, "_CODE_VERSION", "1.2.4")
    assert held.release == "1.2.3"


def test_pet_activity_is_a_copy_joined_with_class_and_owner(tmp_path, monkeypatch):
    layout = {"thing_classes": {"socks": "cat", "bag": "tag"}, "thing_owners": {"socks": "person.socks"}}
    hass = _with_layout(tmp_path, layout)
    monkeypatch.setattr(sextant, "_cat_activity", {"socks": {"3600": 2.5}, "forgotten": {"3600": 1.0}})
    got = api.get(hass).pet_activity()
    assert got["fast_weight"] == sextant.activity_mod.FAST_WEIGHT
    assert got["things"] == {"socks": {"class": "cat", "owner": "person.socks", "buckets": {"3600": 2.5}},
                             "bag": {"class": "tag", "owner": None, "buckets": {}}}
    got["things"]["socks"]["buckets"]["3600"] = 99
    got["things"]["bag"]["buckets"]["3600"] = 99
    assert sextant._cat_activity == {"socks": {"3600": 2.5}, "forgotten": {"3600": 1.0}}


@pytest.mark.parametrize("layout", [[], {}, [{"name": "a floor"}]])
def test_pet_activity_before_there_is_a_layout(tmp_path, layout):
    assert api.get(_with_layout(tmp_path, layout)).pet_activity()["things"] == {}


def test_pet_activity_never_carries_a_secret_device_id(tmp_path):
    made_up = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
    hass = _with_layout(tmp_path, {"thing_classes": {"socks": "cat"}, "thing_ids": {"socks": made_up}})
    text = json.dumps(api.get(hass).pet_activity())
    assert "socks" in text and made_up not in text


def test_after_cycle_callbacks_survive_a_core_reload_and_one_that_raises_is_contained(tmp_path):
    hass = _with_layout(tmp_path, {})
    calls = []

    def bad():
        raise ValueError("an add-on's bug")

    def cancelled():
        raise asyncio.CancelledError   # not an Exception: it would end the positioning loop

    api.get(hass).after_cycle(bad)
    api.get(hass).after_cycle(cancelled)
    remove = api.get(hass).after_cycle(lambda: calls.append("good"))
    api.run_after_cycle(hass)
    assert calls == ["good"]

    asyncio.run(sextant._reset_runtime_state(hass))   # what reload_code clears between the old code and the new
    assert api.get(hass) is None
    api.run_after_cycle(hass)   # the first pass after a reload can come before the core is all set up
    assert calls == ["good"]
    hass.data["sextant"] = {"api": api.SextantApi(hass)}
    api.run_after_cycle(hass)
    assert calls == ["good", "good"]

    remove()   # the remover from before the reload
    api.run_after_cycle(hass)
    assert calls == ["good", "good"]


def test_a_failing_callback_is_named_in_the_log_with_its_traceback(tmp_path, caplog):
    hass = _with_layout(tmp_path, {})

    def board_of_the_day():
        raise ValueError("an add-on's bug")

    api.get(hass).after_cycle(board_of_the_day)
    with caplog.at_level("DEBUG", logger=api.__name__):
        api.run_after_cycle(hass)
    assert "board_of_the_day" in caplog.records[-1].getMessage()
    assert caplog.records[-1].levelname == "DEBUG" and caplog.records[-1].exc_info[0] is ValueError


def test_a_remover_takes_out_only_its_own_registration(tmp_path):
    hass = _with_layout(tmp_path, {})
    calls = []

    def once():
        calls.append("once")
        remove_once()   # while the callbacks are being called

    def twice():
        calls.append("twice")

    remove_once = api.get(hass).after_cycle(once)
    remove_twice = api.get(hass).after_cycle(twice)
    api.get(hass).after_cycle(twice)
    remove_twice()
    remove_twice()   # a second call does nothing
    api.run_after_cycle(hass)
    api.run_after_cycle(hass)
    assert calls == ["once", "twice", "twice"]


def test_a_pass_calls_them_after_its_push(tmp_path, monkeypatch):
    async def scenario():
        hass, _bermuda, _asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        order = []

        def bad():
            order.append("bad")
            raise ValueError("an add-on's bug")

        sextant.async_dispatcher_connect(hass, sextant.SIGNAL_BPS_UPDATE, lambda _payload: order.append("push"))
        hass.data["sextant"]["api"] = api.SextantApi(hass)
        api.get(hass).after_cycle(bad)
        api.get(hass).after_cycle(lambda: order.append("good"))
        errors = sextant._cycle_error_at
        assert not await sextant._cycle_once(hass)
        assert order == ["push", "bad", "good"] and sextant._cycle_error_at == errors
        await cycle_recorder.async_close(hass)

    asyncio.run(scenario())


@pytest.mark.parametrize("tracked", [set(), {"phone"}], ids=["no devices", "too few readings"])
def test_a_pass_with_too_little_to_solve_calls_them_once_after_the_core_s_sensors(tmp_path, monkeypatch, tracked):
    async def scenario():
        hass, _bermuda, _asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        hass.data["sextant"]["api"] = api.SextantApi(hass)
        monkeypatch.setattr(sextant.bermuda_source, "async_get_readings", lambda hass, **_kw: {})
        monkeypatch.setattr(sextant.bermuda_source, "async_get_tracked_device_prefixes", lambda hass: tracked)
        order = []

        def noted(name, real):
            def call(*args):
                result = real(*args)
                order.append(name)
                return result
            return call

        async def slept(secs, result=None):
            order.append(secs)

        async def quiet_pass():
            order.clear()
            with monkeypatch.context() as quiet:
                quiet.setattr(sextant.asyncio, "sleep", slept)
                assert await sextant._cycle_once(hass) is True
            return list(order)

        for name in ("_update_people", "_maintain_dead_issues"):
            monkeypatch.setattr(sextant, name, noted(name, getattr(sextant, name)))
        sextant.async_dispatcher_connect(hass, sextant.SIGNAL_BPS_UPDATE, lambda _payload: order.append("push"))
        # With no add-on: as it always was.
        assert await quiet_pass() == ["_update_people", "_maintain_dead_issues", 10]
        api.get(hass).after_cycle(lambda: order.append("add-on"))
        assert await quiet_pass() == ["_update_people", "add-on", "_maintain_dead_issues", 10]
        await cycle_recorder.async_close(hass)

    asyncio.run(scenario())


class _Entries:
    """hass.config_entries with one core entry and the add-on's."""

    def __init__(self, *addon):
        self.by_domain = {"sextant": [types.SimpleNamespace(entry_id="core")], ADDON_TOYBOX: list(addon)}

    def async_entries(self, domain):
        return list(self.by_domain.get(domain, ()))


def _toybox(entry_id="toybox"):
    return types.SimpleNamespace(entry_id=entry_id)


@pytest.mark.parametrize("addon", [False, True])
def test_a_cycle_publishes_the_two_sensors_only_without_a_toybox_entry(tmp_path, monkeypatch, addon):
    async def scenario():
        hass, _bermuda, asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)   # no add-on yet, so the core has made both
        sensors = hass.data["sextant_sensors"]
        assert {CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID} <= set(sensors)
        hass.config_entries = _Entries(*([_toybox()] if addon else []))
        monkeypatch.setattr(sextant, "holiday", lambda day: "christmas")
        boards = []
        monkeypatch.setattr(sextant, "_cat_board", lambda *a: boards.append(a) or ("Leela", {"day": [], "week": []}))
        before = [sensors[e]._state for e in (HOLIDAY_ENTITY_ID, CAT_ACTIVITY_ENTITY_ID)]
        asked.reads.clear()
        assert not await sextant._cycle_once(hass)
        after = [sensors[e]._state for e in (HOLIDAY_ENTITY_ID, CAT_ACTIVITY_ENTITY_ID)]
        assert after == (before if addon else ["christmas", "Leela"])
        assert len(boards) == (0 if addon else 1)
        # Through the door, once a cycle.
        assert [args for _i, name, args in asked.reads if name == "entries.addon"] == [(ADDON_TOYBOX,)]
        await cycle_recorder.async_close(hass)

    asyncio.run(scenario())


def test_release_entities_unloads_the_two_sensors(tmp_path):
    hass = _with_layout(tmp_path, {})
    removed = []

    def sensor(name, added=True):
        async def async_remove():
            assert name not in hass.data["sextant_sensors"]   # a cycle meanwhile no longer finds it
            removed.append(name)

        return types.SimpleNamespace(hass=hass if added else None, async_remove=async_remove)

    ids = [CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID]
    hass.data["sextant_sensors"] = {e: sensor(e) for e in (*ids, "sensor.other")}
    asyncio.run(api.get(hass).release_entities([*ids, "sensor.unknown"]))
    assert removed == ids and set(hass.data["sextant_sensors"]) == {"sensor.other"}
    asyncio.run(api.get(hass).release_entities(ids))   # again: nothing left to do
    assert removed == ids

    # Disabled by the user, it was never added to Home Assistant, whose async_remove would raise.
    hass.data["sextant_sensors"][HOLIDAY_ENTITY_ID] = sensor(HOLIDAY_ENTITY_ID, added=False)
    asyncio.run(api.get(hass).release_entities(ids))
    assert removed == ids and set(hass.data["sextant_sensors"]) == {"sensor.other"}

    del hass.data["sextant_sensors"]   # the platform is not set up
    asyncio.run(api.get(hass).release_entities(ids))


def test_release_entities_keeps_the_one_that_would_not_go(tmp_path):
    hass = _with_layout(tmp_path, {})
    tried = []

    def sensor(name, failures=0):
        async def async_remove():
            tried.append(name)
            if tried.count(name) <= failures:
                raise RuntimeError(f"{name} {tried.count(name)}")

        return types.SimpleNamespace(hass=hass, async_remove=async_remove)

    hass.data["sextant_sensors"] = {"a": sensor("a", failures=1), "b": sensor("b", failures=2), "c": sensor("c")}
    with pytest.raises(RuntimeError, match="a 1"):   # the first error, after every one was tried
        asyncio.run(api.get(hass).release_entities(["a", "b", "c"]))
    assert tried == ["a", "b", "c"] and set(hass.data["sextant_sensors"]) == {"a", "b"}
    with pytest.raises(RuntimeError, match="b 2"):
        asyncio.run(api.get(hass).release_entities(["a", "b", "c"]))
    assert tried == ["a", "b", "c", "a", "b"] and set(hass.data["sextant_sensors"]) == {"b"}


def test_an_add_on_owns_its_sensors_while_it_has_an_entry(tmp_path):
    hass = _with_layout(tmp_path, {})
    hass.config_entries = entries = _Entries()
    assert api.addon_owns(hass, ADDON_TOYBOX) is False
    entries.by_domain[ADDON_TOYBOX] = [_toybox()]
    assert api.addon_owns(hass, ADDON_TOYBOX) is True
    entries.by_domain[ADDON_TOYBOX] = []   # Home Assistant unlists an entry before it calls async_remove_entry
    assert api.addon_owns(hass, ADDON_TOYBOX) is False


def test_the_core_takes_the_sensors_back_when_an_add_ons_entry_is_removed(tmp_path, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    reloads = []
    hass.config_entries.async_schedule_reload = reloads.append

    def changed(change, domain, state="NOT_LOADED"):
        sextant.async_dispatcher_send(hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange[change],
                                      types.SimpleNamespace(entry_id="toybox", domain=domain, state=ConfigEntryState[state]))

    asyncio.run(sextant.async_setup_entry(hass, entry))
    for state in ("UNLOAD_IN_PROGRESS", "NOT_LOADED", "SETUP_IN_PROGRESS", "LOADED"):   # a reload; a disable stops halfway
        changed("UPDATED", ADDON_TOYBOX, state)
    changed("ADDED", ADDON_TOYBOX)
    changed("REMOVED", "light")
    changed("REMOVED", "sextant")
    assert reloads == []
    changed("REMOVED", ADDON_TOYBOX)
    assert reloads == ["entry-1"]
    asyncio.run(sextant.async_unload_entry(hass, entry))
    for stop in entry.on_unload:
        stop()
    changed("REMOVED", ADDON_TOYBOX)
    assert reloads == ["entry-1"]


def test_an_add_on_removed_during_the_core_s_code_reload_schedules_nothing_yet(tmp_path, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    hass = _full_hass(tmp_path, entry := _Entry())
    reloads = []
    hass.config_entries.async_schedule_reload = reloads.append
    asyncio.run(sextant.async_setup_entry(hass, entry))
    hass.data["sextant_reloading"] = True
    sextant.async_dispatcher_send(hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.REMOVED,
                                  types.SimpleNamespace(entry_id="toybox", domain=ADDON_TOYBOX, state=ConfigEntryState.NOT_LOADED))
    assert reloads == []
    assert hass.data[sextant._RELOAD_OWED] is True   # reload_code schedules it when it is done
    asyncio.run(sextant.async_unload_entry(hass, entry))


def test_a_failing_callback_warns_once_until_it_works_again(tmp_path, caplog):
    hass = _with_layout(tmp_path, {})
    broken = [True]

    def board():
        if broken:
            raise ValueError("Socks moved 12 minutes")

    api.get(hass).after_cycle(board)
    api.get(hass).after_cycle(lambda: None)
    warnings = lambda: [r for r in caplog.records if r.levelname == "WARNING"]  # noqa: E731
    with caplog.at_level("INFO", logger=api.__name__):
        for _ in range(3):
            api.run_after_cycle(hass)
        assert len(warnings()) == 1
        assert __name__ in caplog.text and "Socks" not in caplog.text   # whose it is, and none of its values
        broken.clear()
        api.run_after_cycle(hass)
        broken.append(True)
        for _ in range(2):
            api.run_after_cycle(hass)
    assert len(warnings()) == 2


def test_the_interface_number_is_still_1():
    assert api.INTERFACE == 1, "Toybox 2026.12.25.1 ships INTERFACES = (1,) and refuses a higher core"


def _reloaded_api():
    """api.py as reload_code leaves it: the same file as a new module, with nothing of the old one's globals."""
    spec = importlib.util.spec_from_file_location(api.__name__, api.__file__)
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def test_a_registration_survives_a_core_reload_and_its_remover_takes_only_its_own(tmp_path):
    hass = _with_layout(tmp_path, {})
    started = []

    async def first(hass, msg):
        return {"n": 1}

    async def second(hass, msg):
        return {"n": 2}

    async def start(call):
        started.append(call)

    name = "sextant/calibration/status"
    remove_first = api.get(hass).register_command(name, first)
    remove_second = api.get(hass).register_command(name, second)
    remove_start = api.get(hass).register_service("start_calibration", start)
    remove_window = api.get(hass).range_window_source(lambda: {"r0|r1": [8.0]})
    remove_first()
    assert api.command(hass, name) is second
    asyncio.run(sextant._reset_runtime_state(hass))   # as reload_code does
    again = _reloaded_api()
    assert again is not api and again.get(hass) is None

    # Each of the three is still there for the new code, and answers when it calls it.
    assert asyncio.run(again.command(hass, name)(hass, {})) == {"n": 2}
    asyncio.run(again.service(hass, "start_calibration")("a call"))
    assert started == ["a call"] and again.range_window(hass) == {"r0|r1": [8.0]}

    hass.data["sextant"] = {"api": again.SextantApi(hass)}
    for remove in (remove_start, remove_second, remove_window):   # the removers from before the reload
        remove()
    assert again.service(hass, "start_calibration") is None and again.command(hass, name) is None
    assert again.range_window(hass) is None


def test_one_function_registered_twice_is_two_registrations(tmp_path):
    hass = _with_layout(tmp_path, {})
    a = api.get(hass)

    def same(*_args):
        return {}

    for register, registered in (
            (lambda: a.register_command("sextant/calibration/status", same), lambda: api.command(hass, "sextant/calibration/status")),
            (lambda: a.register_service("start_calibration", same), lambda: api.service(hass, "start_calibration"))):
        remove_first, remove_second = register(), register()
        remove_first()
        assert registered() is same
        remove_second()
        assert registered() is None

    remove_first, remove_second = a.range_window_source(same), a.range_window_source(same)
    remove_first()
    assert api.range_window(hass) == {}
    remove_second()
    assert api.range_window(hass) is None


def test_a_name_off_the_core_s_lists_is_refused(tmp_path):
    a = api.get(_with_layout(tmp_path, {}))
    with pytest.raises(ValueError):
        a.register_command("sextant/layout/save", None)
    with pytest.raises(ValueError):
        a.register_service("set_tuning", None)


def test_the_window_is_asked_each_time_and_one_that_fails_gives_no_samples(tmp_path, caplog):
    hass = _with_layout(tmp_path, {})
    assert api.range_window(hass) is None
    asked = []

    def window():
        asked.append(1)
        return {"r0|r1": [8.0]}

    def bad():
        raise ValueError("Socks was 8 m away")

    remove = api.get(hass).range_window_source(window)
    assert api.range_window(hass) == api.range_window(hass) == {"r0|r1": [8.0]} and len(asked) == 2

    remove_bad = api.get(hass).range_window_source(bad)   # the newest is the one asked
    with caplog.at_level("INFO", logger=api.__name__):
        assert api.range_window(hass) == api.range_window(hass) == {}
    assert [r.levelname for r in caplog.records] == ["WARNING"]
    assert __name__ in caplog.text and "Socks" not in caplog.text
    asyncio.run(sextant._reset_runtime_state(hass))
    assert api.range_window(hass) == {}, "it survives a reload of the core"
    remove_bad()
    assert api.range_window(hass) == {"r0|r1": [8.0]}
    remove()
    assert api.range_window(hass) is None


STATUS, ACTION = "sextant/calibration/status", "sextant/calibration/action"
CALLS = {"start_calibration": {"floor": "F"}, "cancel_calibration": {}, "apply_corrections": {"floor": "F"},
         "reset_corrections": {"floor": "F"}, "set_auto_calibration": {"enabled": True}}


def _with_calibration(tmp_path, *addon):
    """A core with a layout and its services, and these config entries of Sextant Calibration."""
    hass, services = _hass_with_services(tmp_path)
    hass.data["sextant"]["api"] = api.SextantApi(hass)
    hass.config_entries = entries = _Entries()
    entries.by_domain[ADDON_CALIBRATION] = list(addon)
    return hass, services


def _send(hass, **msg):
    conn = _Conn()
    handler = {STATUS: ws.ws_calibration_status, ACTION: ws.ws_calibration_action}[msg["type"]]
    asyncio.run(handler(hass, conn, {"id": 1, **msg}))
    return conn


def _core_calls(monkeypatch):
    """Record the core's own calibration work in place of doing it."""
    called = []

    def noted(name):
        async def call(*args):
            called.append(name)
            return {"core": True}
        return call

    for name in ("start_calibration", "async_cancel_calibration", "apply_corrections", "reset_corrections",
                 "set_auto_calibration", "save_calibration_state"):
        for module in (sextant, calibration):
            monkeypatch.setattr(module, name, noted(name))
    return called


def test_commands_and_services_go_to_the_add_on_or_refuse(tmp_path, monkeypatch):
    called = _core_calls(monkeypatch)
    hass, services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))
    assert set(CALLS) == ADDON_SERVICES and {STATUS, ACTION} == ADDON_COMMANDS

    # An entry that is not running.
    for conn in (_send(hass, type=STATUS), _send(hass, type=ACTION, action="start", floor="F")):
        assert conn.results == [] and conn.errors == [(1, "sextant_error", "Sextant Calibration is not running. See Repairs.")]
    for name, data in CALLS.items():
        with pytest.raises(sextant.HomeAssistantError, match="not running") as err:
            asyncio.run(services[name](_Call(**data)))
        assert err.value.translation_key == "calibration_not_running"

    # Running, with every handler registered.
    got = []

    async def status(_hass, msg):
        return {"state": "idle"}

    async def action(_hass, msg):
        if msg["action"] == "start":
            raise ValueError("no such floor")
        return {"asked": msg["action"]}

    def service(name):
        async def handler(call):
            await asyncio.sleep(0)
            got.append((name, call))
        return handler

    a = api.get(hass)
    a.register_command(STATUS, status)
    a.register_command(ACTION, action)
    for name in CALLS:
        a.register_service(name, service(name))
    assert _send(hass, type=STATUS).results == [(1, {"state": "idle"})]
    assert _send(hass, type=ACTION, action="cancel").results == [(1, {"asked": "cancel"})]
    refused = _send(hass, type=ACTION, action="start")
    assert refused.results == [] and refused.errors == [(1, "sextant_error", "no such floor")]
    calls = {name: _Call(**data) for name, data in CALLS.items()}
    for name, call in calls.items():
        asyncio.run(services[name](call))
    assert got == list(calls.items())
    assert called == []


def test_a_non_admin_call_never_reaches_an_add_on_s_handler(tmp_path):
    hass, services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))
    reached = []

    async def handler(*args):
        reached.append(args)
        return {}

    for name in ADDON_COMMANDS:
        api.get(hass).register_command(name, handler)
    for name in ADDON_SERVICES:
        api.get(hass).register_service(name, handler)
    commands = {STATUS: ws.ws_calibration_status, ACTION: ws.ws_calibration_action}

    async def ask(user):
        """How many of the seven calls were refused."""
        refused = 0
        conn = _Conn()
        conn.user = user
        for name, command in commands.items():
            try:
                await command(hass, conn, {"id": 1, "type": name, "action": "start"})
            except Unauthorized:
                refused += 1
        for name, data in CALLS.items():
            call = _Call(**data)
            call.user = user
            try:
                await services[name](call)
            except Unauthorized:
                refused += 1
        return refused

    assert asyncio.run(ask(types.SimpleNamespace(is_admin=False))) == 7 and reached == []
    assert asyncio.run(ask(types.SimpleNamespace(is_admin=True))) == 0 and len(reached) == 7


def test_releasing_the_sensor_ends_the_core_s_run_and_saves_its_window(tmp_path):
    hass, _services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))
    samples = {f"r{i}|r{j}": [8.0] * 12 for i in range(5) for j in range(5) if i != j}
    removed = []

    async def scenario():
        cal = calibration.get_calibration_state(hass)
        task = asyncio.create_task(asyncio.sleep(3600))
        cal.update({"state": "sampling", "mode": "auto", "samples": samples, "task": task})

        async def async_remove():
            assert cal["mode"] == "off" and task.cancelled(), "the run ends before its sensor goes"
            removed.append(1)

        hass.data["sextant_binary_sensors"] = {CALIBRATING_ENTITY_ID: types.SimpleNamespace(hass=hass, async_remove=async_remove)}
        await api.get(hass).release_entities([HOLIDAY_ENTITY_ID])
        assert cal["mode"] == "auto" and not task.done(), "another sensor's release leaves the run alone"
        await api.get(hass).release_entities([CALIBRATING_ENTITY_ID])
        assert cal["mode"] == "off" and task.cancelled()

        stored = hass._store_backing["sextant_calibration_state"]
        assert stored["samples"] == samples and len(samples) == 20
        assert removed == [1] and hass.data["sextant_binary_sensors"] == {}

        # The file is the add-on's now: the core's next stop or unload writes nothing old over it.
        hass._store_backing["sextant_calibration_state"] = {"samples": {"new|pair": [1.0]}}
        await calibration.async_shutdown_calibration(hass)
        assert hass._store_backing["sextant_calibration_state"] == {"samples": {"new|pair": [1.0]}}

    asyncio.run(scenario())


def test_an_entry_whose_setup_never_releases_still_ends_the_core_s_run(tmp_path, monkeypatch):
    async def nothing(*_args, **_kw):
        pass

    corrections = []

    async def correct(*_args):
        corrections.append(1)

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", nothing)
    monkeypatch.setattr(calibration, "_collect_samples", nothing)
    monkeypatch.setattr(calibration, "_auto_solve_and_apply", correct)
    monkeypatch.setattr(calibration, "_round_gap", lambda *_args: 0)
    for wait in ("AUTO_MIN_WINDOW", "AUTO_SOLVE_INTERVAL"):
        monkeypatch.setattr(calibration, wait, 0)
    hass = _full_hass(tmp_path, entry := _Entry())
    hass.data["sextant"] = {}
    samples = {"r0|r1": [8.0] * 12}

    async def turns():
        for _ in range(20):
            await asyncio.sleep(0)

    async def scenario():
        await calibration.save_layout(hass, {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []}], "tuning": {}})
        assert await sextant.async_setup_entry(hass, entry) is True
        for task in hass.tasks:
            task.cancel()
        background = []
        hass.async_create_task = asyncio.create_task
        entry.async_create_background_task = lambda _hass, coro, _name: background.append(asyncio.create_task(coro))

        def told(change, domain, state):
            sextant.async_dispatcher_send(hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange[change], types.SimpleNamespace(
                entry_id="new", domain=domain, state=ConfigEntryState[state], disabled_by=None))

        await calibration.set_auto_calibration(hass, True)
        cal = calibration.get_calibration_state(hass)
        cal["samples"] = dict(samples)
        task = cal["task"]
        told("ADDED", ADDON_TOYBOX, "NOT_LOADED")
        await turns()
        assert cal["mode"] == "auto" and not task.done() and corrections, "another add-on's entry leaves the run alone"

        entries = hass.config_entries.async_entries
        hass.config_entries.async_entries = lambda domain: (
            [types.SimpleNamespace(entry_id="new", state=ConfigEntryState.SETUP_ERROR, disabled_by=None)]
            if domain == ADDON_CALIBRATION else entries(domain))
        told("ADDED", ADDON_CALIBRATION, "NOT_LOADED")
        told("UPDATED", ADDON_CALIBRATION, "SETUP_ERROR")
        await turns()
        assert cal["mode"] == "off" and task.cancelled()
        assert hass._store_backing["sextant_calibration_state"]["samples"] == samples
        assert calibration.get_calibration_state(hass)["samples"] == {}, "and the core forgot its window"
        written = len(corrections)
        await turns()
        assert len(corrections) == written
        await asyncio.gather(*background)

    asyncio.run(scenario())


def test_the_entry_added_takes_the_core_s_calibrating_sensor_with_the_run(tmp_path, monkeypatch):
    async def nothing(*_args, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", nothing)
    hass = _full_hass(tmp_path, entry := _Entry())
    hass.data["sextant"] = {}
    removed = []

    async def async_remove():
        removed.append(1)

    async def scenario():
        assert await sextant.async_setup_entry(hass, entry) is True
        for task in hass.tasks:
            task.cancel()
        background = []
        entry.async_create_background_task = lambda _hass, coro, _name: background.append(asyncio.create_task(coro))
        hass.data["sextant_binary_sensors"] = {CALIBRATING_ENTITY_ID: types.SimpleNamespace(hass=hass, async_remove=async_remove)}
        entries = hass.config_entries.async_entries
        hass.config_entries.async_entries = lambda domain: (
            [types.SimpleNamespace(entry_id="new", state=ConfigEntryState.SETUP_ERROR, disabled_by=None)]
            if domain == ADDON_CALIBRATION else entries(domain))
        sextant.async_dispatcher_send(hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange.ADDED, types.SimpleNamespace(
            entry_id="new", domain=ADDON_CALIBRATION, state=ConfigEntryState.NOT_LOADED, disabled_by=None))
        await asyncio.gather(*background)
        # Not left loaded for a setup that fails before its release: its timer would make the core a state again.
        assert removed == [1] and hass.data["sextant_binary_sensors"] == {}
        await api.get(hass).release_entities([CALIBRATING_ENTITY_ID])   # the add-on's own, later: nothing left to do
        assert removed == [1] and "calibration" not in hass.data["sextant"]

    asyncio.run(scenario())


@pytest.mark.parametrize("raises", [True, False])   # Home Assistant's store only logs a write that fails
def test_a_window_that_could_not_be_saved_is_kept_and_the_release_fails(tmp_path, monkeypatch, raises):
    hass, _services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))
    removed = []

    async def async_remove():
        removed.append(1)

    async def failing(_hass, _payload):
        if raises:
            raise OSError("disk full")

    async def scenario():
        cal = calibration.get_calibration_state(hass)
        cal["samples"] = {"r0|r1": [8.0]}
        sensor = types.SimpleNamespace(hass=hass, async_remove=async_remove)
        hass.data["sextant_binary_sensors"] = {CALIBRATING_ENTITY_ID: sensor}
        hass._store_backing["sextant_calibration_state"] = {"saved_at": 1.0, "samples": {}}   # an earlier save
        with monkeypatch.context() as broken:
            broken.setattr(calibration, "save_calib_state", failing)
            with pytest.raises(RuntimeError, match="not saved"):
                await api.get(hass).release_entities([CALIBRATING_ENTITY_ID])
        assert calibration.get_calibration_state(hass) is cal and cal["samples"] == {"r0|r1": [8.0]}
        assert removed == [] and hass.data["sextant_binary_sensors"] == {CALIBRATING_ENTITY_ID: sensor}
        await api.get(hass).release_entities([CALIBRATING_ENTITY_ID])   # the add-on's next try
        assert hass._store_backing["sextant_calibration_state"]["samples"] == {"r0|r1": [8.0]}
        assert removed == [1] and hass.data["sextant_binary_sensors"] == {}

    asyncio.run(scenario())


def test_the_entry_added_and_the_release_at_once_save_the_window_once(tmp_path):
    hass, _services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))

    async def slow_to_end():
        try:
            await asyncio.sleep(3600)
        finally:
            for _ in range(20):
                await asyncio.sleep(0)

    async def scenario():
        calibration.get_calibration_state(hass).update({"mode": "auto", "samples": {"r0|r1": [8.0]}, "task": asyncio.create_task(slow_to_end())})
        await asyncio.sleep(0)
        added = asyncio.create_task(calibration.async_hand_over_calibration(hass))
        await asyncio.sleep(0)
        await api.get(hass).release_entities([CALIBRATING_ENTITY_ID])
        assert hass._store_backing["sextant_calibration_state"]["samples"] == {"r0|r1": [8.0]}
        await added
        assert [key for key, _data in hass._store_saves].count("sextant_calibration_state") == 1

    asyncio.run(scenario())


def _add_entry(hass):
    hass.config_entries.by_domain[ADDON_CALIBRATION] = [types.SimpleNamespace(entry_id="cal")]


async def _turns():
    for _ in range(20):
        await asyncio.sleep(0)


@pytest.mark.parametrize("action", [{"action": "auto", "enabled": True}, {"action": "apply", "floor": "F"},
                                    {"action": "reset", "floor": "F"}], ids=lambda a: a["action"])
def test_a_core_action_that_waited_through_the_hand_over_does_nothing(tmp_path, layout_lock, action):
    hass, _services = _with_calibration(tmp_path)
    samples = {"r0|r1": [8.0] * 12}

    async def scenario():
        cal = calibration.get_calibration_state(hass)
        cal["samples"] = dict(samples)
        cal["results"] = {"F": {"floor": "F", "receivers": {"r0": 0.8}, "pairs_used": 20,
                                "error_factor_before": 1.3, "error_factor_after": 1.1}}
        layout, version = st.get_layout_for_edit(hass), st.get_layout_version(hass)
        async with layout_lock:   # another writer
            waiting = asyncio.create_task(calibration.async_calibration_action(hass, action))
            await _turns()
            assert not waiting.done()
            _add_entry(hass)
            await calibration.async_hand_over_calibration(hass)
        with pytest.raises(ValueError, match="changed hands"):
            await waiting
        await _turns()
        assert cal["task"] is None and cal["mode"] == "off", "no run on the dropped state"
        assert (st.get_layout(hass), st.get_layout_version(hass)) == (layout, version)
        assert hass._store_backing["sextant_calibration_state"]["samples"] == samples
        assert "calibration" not in hass.data["sextant"]

    asyncio.run(scenario())


def test_a_manual_run_does_not_start_on_a_state_handed_over_while_the_old_task_ended(tmp_path):
    hass, _services = _with_calibration(tmp_path)

    async def slow_to_end():
        try:
            await asyncio.sleep(3600)
        finally:
            await _turns()

    async def scenario():
        cal = calibration.get_calibration_state(hass)
        cal.update({"state": "done", "task": asyncio.create_task(slow_to_end())})
        await asyncio.sleep(0)
        starting = asyncio.create_task(calibration.start_calibration(hass, "F", 60))
        await asyncio.sleep(0)
        _add_entry(hass)
        await calibration.async_hand_over_calibration(hass)
        with pytest.raises(ValueError, match="changed hands"):
            await starting
        assert cal["task"] is None and cal["state"] != "sampling"

    asyncio.run(scenario())


def test_a_state_the_core_dropped_is_never_saved_over_the_window(tmp_path):
    hass, _services = _with_calibration(tmp_path)
    old = calibration.get_calibration_state(hass)
    old["samples"] = {"r0|r1": [8.0]}
    theirs = {"samples": {"new|pair": [1.0]}}
    hass._store_backing["sextant_calibration_state"] = dict(theirs)

    async def scenario():
        hass.data["sextant"].pop("calibration")
        await calibration.save_calibration_state(hass)        # none to save: no empty one is made for it
        await calibration.save_calibration_state(hass, old)
        assert "calibration" not in hass.data["sextant"]
        calibration.get_calibration_state(hass)               # as a late reader makes one
        await calibration.save_calibration_state(hass, old)   # the periodic save of a run on the old one
        _add_entry(hass)
        await calibration.save_calibration_state(hass, calibration.get_calibration_state(hass))
        assert hass._store_backing["sextant_calibration_state"] == theirs
        await calibration.save_calibration_state(hass)        # the hand-over's own save still writes
        assert hass._store_backing["sextant_calibration_state"] != theirs

    asyncio.run(scenario())


@pytest.mark.parametrize("service, core", [("set_auto_calibration", "set_auto_calibration"), ("cancel_calibration", "async_cancel_calibration")])
def test_a_late_action_s_refusal_reaches_the_user_as_a_message(tmp_path, monkeypatch, service, core):
    hass, services = _with_calibration(tmp_path)

    async def late(*_args):
        raise ValueError("Calibration changed hands while this waited. Nothing was done.")

    monkeypatch.setattr(sextant, core, late)
    with pytest.raises(sextant.HomeAssistantError, match="changed hands"):
        asyncio.run(services[service](_Call(**CALLS[service])))


def test_the_calibrating_sensor_is_released_only_to_an_add_on_with_an_entry(tmp_path):
    hass, _services = _with_calibration(tmp_path)   # no entry
    removed = []

    def sensor(name):
        async def async_remove():
            removed.append(name)
        return types.SimpleNamespace(hass=hass, async_remove=async_remove)

    async def scenario():
        cal = calibration.get_calibration_state(hass)
        task = asyncio.create_task(asyncio.sleep(3600))
        cal.update({"state": "sampling", "mode": "auto", "samples": {"r0|r1": [8.0]}, "task": task})
        hass.data["sextant_binary_sensors"] = {CALIBRATING_ENTITY_ID: (calibrating := sensor("calibrating"))}
        hass.data["sextant_sensors"] = {"sensor.other": sensor("other")}
        for ids in ([CALIBRATING_ENTITY_ID, "sensor.other"], [CALIBRATING_ENTITY_ID]):
            with pytest.raises(ValueError, match="Sextant Calibration has no config entry"):
                await api.get(hass).release_entities(ids)
            assert calibration.get_calibration_state(hass) is cal and cal["mode"] == "auto" and not task.done()
            assert removed == ["other"] and hass.data["sextant_sensors"] == {}, "the others go as before"
            assert hass.data["sextant_binary_sensors"] in ({CALIBRATING_ENTITY_ID: calibrating}, {})
            hass.data["sextant_binary_sensors"].clear()   # the second time: with no sensor made either
        assert "sextant_calibration_state" not in hass._store_backing
        task.cancel()

    asyncio.run(scenario())


@pytest.mark.parametrize("answer", [None, "r0|r1", [("r0|r1", [8.0])], {1: [8.0]}, {"r0|r1": 8.0}, {"r0|r1": "8.0"},
                                    {"r0|r1": ["8"]}, {"r0|r1": [True]}, {"r0|r1": [float("nan")]}, {"r0|r1": [float("inf")]}])
def test_a_window_that_is_not_pairs_of_finite_numbers_counts_as_a_failing_source(tmp_path, caplog, answer):
    hass = _with_layout(tmp_path, {})
    api.get(hass).range_window_source(lambda: answer)
    with caplog.at_level("INFO", logger=api.__name__):
        assert api.range_window(hass) == api.range_window(hass) == {}
    assert [r.levelname for r in caplog.records] == ["WARNING"]


def test_the_window_is_copied_out_of_what_the_source_keeps(tmp_path):
    from collections import deque  # noqa: PLC0415

    hass = _with_layout(tmp_path, {})
    kept = {"r0|r1": deque([8.0, 9])}
    api.get(hass).range_window_source(lambda: kept)
    got = api.range_window(hass)
    kept["r0|r1"].append(1.0)
    kept["r2|r3"] = [2.0]
    assert got == {"r0|r1": [8.0, 9.0]} and type(got) is dict and type(got["r0|r1"]) is list


def test_the_self_test_reads_the_add_on_s_window(tmp_path, monkeypatch):
    hass, _services = _with_calibration(tmp_path, types.SimpleNamespace(entry_id="cal"))
    calibration.get_calibration_state(hass)["samples"] = {"r1|r0": [3.0]}   # the core's own is not read
    assert sextant._range_samples(hass) == {}
    api.get(hass).range_window_source(lambda: {"r0|r1": [8.0] * 5})
    assert sextant._range_samples(hass) == {"r0|r1": [8.0] * 5}

    # The readers: the self-test with and without samples given, and Advice.
    solved = []
    run_selftest = sextant.run_selftest

    def spy(hass, samples=None, *args):
        solved.append(samples)
        return run_selftest(hass, samples, *args)

    monkeypatch.setattr(sextant, "run_selftest", spy)
    asyncio.run(sextant.async_run_selftest(hass))
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_directory", lambda _h: {})
    conn = _Conn()
    asyncio.run(ws.ws_advice(hass, conn, {"id": 1, "type": "sextant/advice"}))
    assert not conn.errors and solved == [{"r0|r1": [8.0] * 5}] * 2
    asked = []
    monkeypatch.setattr(sextant, "_range_samples", lambda h: asked.append(h) or {})
    run_selftest(hass)
    assert asked == [hass]


@pytest.mark.parametrize("addon", [False, True])
def test_the_accuracy_sensor_s_self_test_reads_the_window_of_whoever_calibrates(tmp_path, monkeypatch, addon):
    async def scenario():
        hass, _bermuda, _asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        calibration.get_calibration_state(hass)["samples"] = {"a|b": calibration.SampleWindow([2.0])}
        hass.config_entries = entries = _Entries()
        if addon:
            entries.by_domain[ADDON_CALIBRATION] = [types.SimpleNamespace(entry_id="cal")]
            api._registered(hass, "window")[object()] = lambda: {"c|d": [4.0]}
        solved = []
        monkeypatch.setattr(sextant, "run_selftest", lambda _h, samples: solved.append(samples) or {})
        monkeypatch.setattr(sextant, "_sensor_is_live", lambda *_a: True)
        sextant.update_tracked_entities.last_selftest = 0.0
        await sextant._cycle_once(hass)
        assert solved == [{"c|d": [4.0]} if addon else {"a|b": [2.0]}]
        await cycle_recorder.async_close(hass)

    asyncio.run(scenario())


def test_without_an_entry_nothing_changes(tmp_path, monkeypatch):
    hass, services = _with_calibration(tmp_path)
    calibration.get_calibration_state(hass)["samples"] = {"r0|r1": calibration.SampleWindow([8.0, 9.0])}

    async def never(*_args):
        raise AssertionError("an add-on with no entry was asked")

    a = api.get(hass)
    for name in ADDON_COMMANDS:
        a.register_command(name, never)
    for name in ADDON_SERVICES:
        a.register_service(name, never)
    a.range_window_source(lambda: {"r9|r8": [1.0]})
    got = sextant._range_samples(hass)
    assert got == {"r0|r1": [8.0, 9.0]} and type(got["r0|r1"]) is list
    assert _send(hass, type=STATUS).results == [(1, calibration._status_payload(calibration.get_calibration_state(hass)))]
    assert "Nope" in _send(hass, type=ACTION, action="start", floor="Nope").errors[0][2]   # the core's own refusal
    called = _core_calls(monkeypatch)
    for name, data in CALLS.items():
        asyncio.run(services[name](_Call(**data)))
    assert called == ["start_calibration", "async_cancel_calibration", "apply_corrections", "save_calibration_state",
                      "reset_corrections", "save_calibration_state", "set_auto_calibration"]


def test_a_kind_of_registration_added_by_a_later_version_needs_no_restart(tmp_path):
    hass = _with_layout(tmp_path, {})
    hass.data[api.REGISTERED] = {"commands": {}}   # as a version before the other kinds left it
    assert api.service(hass, "start_calibration") is None and api.range_window(hass) is None
