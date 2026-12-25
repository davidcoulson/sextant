"""What setup registers with the core, and what an unload takes back."""
import asyncio
import time
import types

import pytest

import sextant
import sextant_calibration as addon
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from house import layout
from sextant import api
from sextant import storage as st
from sextant_calibration import calibration
from sextant_calibration.const import DOMAIN, MIN_SEXTANT, STORE_KEY
from test_auto import _background, _runs
from sextant_calibration.const import ENTITY_ID
from test_handover import SAMPLES, _with_sensor
from test_setup import _house

COMMANDS = ("sextant/calibration/status", "sextant/calibration/action")
SERVICES = ("start_calibration", "cancel_calibration", "apply_corrections", "reset_corrections", "set_auto_calibration")
run = asyncio.run


def _placed(tmp_path, *, auto=False, make=_house):
    """A house whose core has a layout, and in which a run is a real task that is never done by itself."""
    house = make(tmp_path)
    hass = house.hass
    run(st.save_layout(hass, {**layout(), "auto_calibration": auto}))
    _background(hass)

    async def nothing():
        return {"source": "ranging", "pairs": {}, "matched": []}

    house.api.proxy_ranges = nothing
    return house


async def _set_up(house):
    assert await addon.async_setup_entry(house.hass, house.entry) is True
    await asyncio.sleep(0)   # a run that was started is on its way
    return calibration.get_state(house.hass)


async def _unload(house):
    assert await addon.async_unload_entry(house.hass, house.entry) is True
    _drop(house)


def _drop(house):
    """As Home Assistant does after an unload or a failed setup."""
    while house.entry.on_unload:
        house.entry.on_unload.pop()()


def _solved(house, cal):
    """A result for F that can be applied: r2 reads long."""
    cal["results"]["F"] = {"floor": "F", "receivers": {"r2": 0.8}, "pairs_used": 20,
                           "error_factor_before": 1.3, "error_factor_after": 1.1}
    cal["appliable"] = {"F": house.api.proxies()["version"]}


def _registered(hass):
    return [name for name in COMMANDS if api.command(hass, name)] + [name for name in SERVICES if api.service(hass, name)]


def _call(hass, name, **data):
    return api.service(hass, name)(types.SimpleNamespace(data=data))


def test_setup_answers_both_commands_all_five_services_and_the_window(tmp_path):
    house = _placed(tmp_path)
    hass = house.hass

    async def scenario():
        cal = await _set_up(house)
        assert _registered(hass) == [*COMMANDS, *SERVICES] and _runs() == []
        cal["samples"]["r0|r1"] = calibration.SampleWindow([8.0])
        given = api.range_window(hass)
        assert given == calibration.window(hass) == {"r0|r1": [8.0]}
        assert await api.command(hass, COMMANDS[0])(hass, {}) == calibration.status(cal)
        assert (await api.command(hass, COMMANDS[1])(hass, {"action": "auto", "enabled": True}))["mode"] == "auto"
        await _call(hass, "cancel_calibration")
        assert cal["mode"] == "off" and _runs() == []
        await _call(hass, "start_calibration", floor="F", duration=120)
        assert (cal["mode"], cal["floor"], cal["duration"]) == ("manual", "F", 120)
        await _call(hass, "cancel_calibration")
        await _call(hass, "set_auto_calibration", enabled=True)
        assert cal["mode"] == "auto"
        await _call(hass, "set_auto_calibration", enabled=False)
        assert cal["mode"] == "off"
        _solved(house, cal)
        await _call(hass, "apply_corrections", floor="F")
        assert house.api.proxies()["floors"]["F"]["proxies"]["r2"]["correction"] == 0.8
        await _call(hass, "reset_corrections", floor="F")
        assert house.api.proxies()["floors"]["F"]["proxies"]["r2"]["correction"] is None
    run(scenario())


def test_the_window_the_core_saved_is_the_one_the_add_on_starts_with(tmp_path):
    house = _placed(tmp_path, make=_with_sensor)
    # As the core saved its window when it handed calibration over (Sextant before 2026.12.26).
    house.hass._store_backing[STORE_KEY] = {"saved_at": time.time(), "results": {}, "applied": {}, "samples": dict(SAMPLES)}
    run(_set_up(house))
    assert calibration.window(house.hass) == SAMPLES
    assert len(SAMPLES) == 20 and {len(values) for values in SAMPLES.values()} == {12}


def test_unload_stops_the_run_saves_the_window_and_takes_every_registration_back(tmp_path):
    house = _placed(tmp_path, auto=True)
    hass, steps = house.hass, []
    unload_platforms = hass.config_entries.async_unload_platforms

    async def unload(entry, platforms):
        steps.append((_registered(hass), api.range_window(hass), _runs(), hass.data[DOMAIN]["mode"]))
        return await unload_platforms(entry, platforms)

    hass.config_entries.async_unload_platforms = unload

    async def scenario():
        cal = await _set_up(house)
        cal["samples"].update(SAMPLES)
        assert _runs() == [cal["task"]]
        task = cal["task"]
        await _unload(house)
        # Nothing before the platform has gone: one that cannot be unloaded leaves the add-on at work.
        assert steps == [([*COMMANDS, *SERVICES], SAMPLES, [task], "auto")]
        assert _registered(hass) == [] and api.range_window(hass) is None and _runs() == []
        assert hass._store_backing[STORE_KEY]["samples"] == SAMPLES
        assert DOMAIN not in hass.data and house.listeners == {}
        assert house.api.proxies()["auto_calibration"] is True   # still the user's setting

        again = await _set_up(house)   # a new state, which the shutdown did not close
        assert again is not cal and calibration.window(hass) == SAMPLES
        await _call(hass, "set_auto_calibration", enabled=True)
        assert again["mode"] == "auto" and _runs() == [again["task"]]
        await _unload(house)
        assert _runs() == []
    run(scenario())


def test_a_setup_that_fails_at_the_platform_leaves_no_run_and_no_registration(tmp_path):
    house = _placed(tmp_path)
    hass, forward = house.hass, house.hass.config_entries.async_forward_entry_setups

    async def fail(entry, platforms):
        house.platforms.extend(platforms)
        for name, data in (("set_auto_calibration", {"enabled": True}), ("start_calibration", {"floor": "F"})):
            with pytest.raises(HomeAssistantError, match="starting or stopping"):   # one that comes meanwhile
                await _call(hass, name, **data)
        with pytest.raises(ValueError, match="starting or stopping"):
            await api.command(hass, COMMANDS[1])(hass, {"action": "solve", "floor": "F"})
        await asyncio.sleep(0)

    async def scenario():
        hass.config_entries.async_forward_entry_setups = fail
        with pytest.raises(ConfigEntryNotReady, match="could not be set up"):
            await addon.async_setup_entry(hass, house.entry)
        assert _runs() == _registered(hass) == house.platforms == [] and DOMAIN not in hass.data
        _drop(house)
        assert house.listeners == {}
        hass.config_entries.async_forward_entry_setups = forward
        assert house.api.proxies()["auto_calibration"] is False   # the refused call changed nothing
        assert (await _set_up(house))["mode"] == "off"
        await _unload(house)
    run(scenario())


@pytest.mark.parametrize("meanwhile", ["gone", "another interface"])
def test_a_core_that_goes_away_during_setup_is_waited_for_and_nothing_is_left(tmp_path, monkeypatch, meanwhile):
    house = _placed(tmp_path)
    hass, restore = house.hass, calibration.restore
    hass._store_backing[STORE_KEY] = {"saved_at": calibration.time.time(), "samples": SAMPLES}

    async def changes(hass):
        await restore(hass)
        if meanwhile == "gone":
            hass.data["sextant"].pop("api")
        else:
            house.api.interface = 2

    with monkeypatch.context() as patch:
        patch.setattr(calibration, "restore", changes)
        with pytest.raises(ConfigEntryNotReady):
            run(_set_up(house))
    # No state either: the next try would read the saved window into the one from this try.
    assert house.platforms == _registered(hass) == [] and DOMAIN not in hass.data


def test_a_setup_that_is_cancelled_leaves_nothing_behind(tmp_path):
    house = _placed(tmp_path, auto=True)
    hass = house.hass

    async def never(entry, platforms):
        house.platforms.extend(platforms)
        entry.runtime_data = "ready"
        await asyncio.Event().wait()

    async def scenario():
        hass.config_entries.async_forward_entry_setups = never
        setting_up = asyncio.create_task(addon.async_setup_entry(hass, house.entry))
        await asyncio.sleep(0.01)
        assert len(_registered(hass)) == 7 and DOMAIN in hass.data
        setting_up.cancel()
        with pytest.raises(asyncio.CancelledError):
            await setting_up
        assert _runs() == _registered(hass) == house.platforms == [] and DOMAIN not in hass.data
        assert api.range_window(hass) is None
    run(scenario())


def test_a_registration_the_core_refuses_takes_the_earlier_ones_back(tmp_path):
    house = _placed(tmp_path)
    register = house.api.register_service

    def refuse(name, handler):
        if name == "reset_corrections":
            raise ValueError("not yours")
        return register(name, handler)

    house.api.register_service = refuse
    with pytest.raises(ValueError, match="not yours"):
        run(_set_up(house))
    assert _registered(house.hass) == house.platforms == [] and DOMAIN not in house.hass.data


def test_a_call_during_or_after_an_unload_is_refused_and_changes_nothing(tmp_path):
    house = _placed(tmp_path)
    hass, during = house.hass, []

    async def scenario():
        cal = await _set_up(house)
        cal["samples"].update(SAMPLES)
        _solved(house, cal)
        act, before = api.command(hass, COMMANDS[1]), house.api.proxies()
        held = {name: api.service(hass, name) for name in SERVICES}   # as a call that is on its way holds them

        async def refused():
            for name, data in (("set_auto_calibration", {"enabled": True}), ("apply_corrections", {"floor": "F"}),
                               ("reset_corrections", {"floor": "F"}), ("start_calibration", {"floor": "F"})):
                with pytest.raises(HomeAssistantError, match="starting or stopping"):
                    await held[name](types.SimpleNamespace(data=data))
            with pytest.raises(ValueError, match="starting or stopping"):
                await act(hass, {"action": "auto", "enabled": True})

        store = calibration._store(hass)
        save = store.async_save

        async def slow(payload):
            during.append(_registered(hass))
            await refused()
            await save(payload)

        store.async_save = slow
        await _unload(house)
        assert during == [[]]   # taken out of the core before the shutdown waits and saves
        await refused()
        assert house.api.proxies() == before and _runs() == [] and DOMAIN not in hass.data
    run(scenario())


def test_an_apply_in_flight_at_an_unload_is_finished_and_its_window_is_the_one_saved(tmp_path):
    house = _placed(tmp_path)
    hass = house.hass

    async def scenario():
        cal = await _set_up(house)
        cal["samples"].update(SAMPLES)
        _solved(house, cal)
        pushed = asyncio.Event()

        async def to_bermuda(floor, factors, **kw):
            await pushed.wait()   # as behind the core's layout lock
            return {"updated": 1, "restart": ["r2"], "stale": False}

        house.api.apply_corrections = to_bermuda
        applying = asyncio.create_task(_call(hass, "apply_corrections", floor="F"))
        await asyncio.sleep(0)
        unloading = asyncio.create_task(_unload(house))
        await asyncio.sleep(0.01)
        assert not unloading.done()
        pushed.set()
        await applying
        await unloading
        saved = hass._store_backing[STORE_KEY]
        assert len(saved["samples"]) == 16 and not [pair for pair in saved["samples"] if pair.endswith("|r2")]
        assert saved["applied"] == {"F": {"r2": 0.8}} and DOMAIN not in hass.data
    run(scenario())


def test_an_unload_waits_only_so_long_for_an_action_that_is_stuck_in_the_core(tmp_path, monkeypatch, caplog):
    house = _placed(tmp_path, auto=True)
    hass = house.hass
    monkeypatch.setattr(calibration, "SHUTDOWN_WAIT", 0.02)

    async def scenario():
        cal = await _set_up(house)
        cal["samples"].update(SAMPLES)

        async def stuck(floor):
            await asyncio.Event().wait()

        house.api.reset_corrections = stuck
        resetting = asyncio.create_task(_call(hass, "reset_corrections", floor="F"))
        await asyncio.sleep(0)
        await asyncio.wait_for(_unload(house), 2)
        assert _runs() == [] and DOMAIN not in hass.data and hass._store_backing[STORE_KEY]["samples"] == SAMPLES
        resetting.cancel()
    run(scenario())
    assert [r.levelname for r in caplog.records] == ["WARNING"] and "still at work" in caplog.text


@pytest.mark.parametrize("how", ["refuses", "raises"])
def test_a_removal_after_a_platform_that_would_not_unload_ends_the_run_and_gives_the_sensor_back(tmp_path, how):
    house = _placed(tmp_path, auto=True, make=_with_sensor)
    hass = house.hass

    async def stuck(entry, platforms):
        if how == "raises":
            raise RuntimeError("stuck")
        return False

    async def scenario():
        await _set_up(house)
        hass.config_entries.async_unload_platforms = stuck
        try:
            assert await addon.async_unload_entry(hass, house.entry) is False
        except RuntimeError:
            pass
        assert len(_runs()) == 1 and list(house.loaded) == [ENTITY_ID]
        await addon.async_remove_entry(hass, house.entry)   # Home Assistant removes it whatever the unload said
        assert _runs() == _registered(hass) == [] and DOMAIN not in hass.data and f"{DOMAIN}_sensor" not in hass.data
        assert house.loaded == {} and [(e.platform, e.config_entry_id) for e in house.registry.entities.values()] == [("sextant", "core")]
    run(scenario())


@pytest.mark.parametrize("how", ["refuses", "raises"])
def test_a_platform_that_will_not_unload_leaves_the_add_on_at_work(tmp_path, how):
    house = _placed(tmp_path, auto=True)
    hass = house.hass

    async def stuck(entry, platforms):
        if how == "raises":
            raise RuntimeError("stuck")
        return False

    async def scenario():
        cal = await _set_up(house)
        task = cal["task"]
        unload_platforms, hass.config_entries.async_unload_platforms = hass.config_entries.async_unload_platforms, stuck
        if how == "raises":
            with pytest.raises(RuntimeError):
                await addon.async_unload_entry(hass, house.entry)
        else:
            assert await addon.async_unload_entry(hass, house.entry) is False
        assert len(_registered(hass)) == 7 and _runs() == [task] and hass.data[DOMAIN] is cal
        await _call(hass, "set_auto_calibration", enabled=False)   # and it still answers
        assert cal["mode"] == "off" and house.api.proxies()["auto_calibration"] is False
        hass.config_entries.async_unload_platforms = unload_platforms
        await _unload(house)
    run(scenario())


def test_auto_starts_at_setup_when_the_layout_says_so_and_a_failure_there_does_not_fail_setup(tmp_path, caplog):
    house = _placed(tmp_path, auto=True)

    async def scenario():
        cal = await _set_up(house)
        assert (cal["state"], cal["mode"]) == ("sampling", "auto") and _runs() == [cal["task"]]
        await _unload(house)

        async def full(enabled):
            raise OSError("disk full")

        house.api.set_auto_flag = full
        cal = await _set_up(house)
        assert cal["mode"] == "off" and _runs() == [] and len(_registered(house.hass)) == 7
    run(scenario())
    assert [r.levelname for r in caplog.records] == ["WARNING"] and "disk full" in caplog.text


def _restarted(tmp_path, *, saved=True):
    """A house at a restart: the core is set up, and reads its layout only when Home Assistant has started."""
    house = _placed(tmp_path, auto=True)
    hass = house.hass
    hass.data["sextant"].pop("layout")
    hass.data.pop(st.LAYOUT_VERSION)
    if not saved:
        hass._store_backing.clear()
    house.entry.async_create_background_task = lambda hass, coro, name: asyncio.ensure_future(coro)
    return house


async def _cycle(house):
    api.run_after_cycle(house.hass)
    await asyncio.sleep(0.01)
    return len(house.hass.data.get(api.AFTER_CYCLE, ()))


def test_after_a_restart_auto_starts_once_when_the_core_has_read_its_layout(tmp_path):
    house = _restarted(tmp_path)

    async def scenario():
        cal = await _set_up(house)
        assert await _cycle(house) == 1 and cal["mode"] == "off"   # no layout yet: it goes on waiting
        await st.load_layout(house.hass)
        assert await _cycle(house) == 0 and cal["mode"] == "auto"
        task = cal["task"]
        assert await _cycle(house) == 0 and cal["task"] is task and _runs() == [task]
        await _unload(house)
    run(scenario())


def test_a_house_with_no_saved_layout_stops_waiting_too(tmp_path):
    house = _restarted(tmp_path, saved=False)

    async def scenario():
        cal = await _set_up(house)
        await st.load_layout(house.hass)
        assert await _cycle(house) == 0 and cal["mode"] == "off"
    run(scenario())


def test_with_the_layout_there_at_setup_nothing_waits(tmp_path):
    house = _placed(tmp_path, auto=True)

    async def scenario():
        assert (await _set_up(house))["mode"] == "auto" and not house.hass.data.get(api.AFTER_CYCLE)
        await _unload(house)
    run(scenario())


def test_an_unload_while_it_waits_for_the_layout_ends_the_wait(tmp_path, caplog):
    house = _restarted(tmp_path)
    hass, unload_platforms = house.hass, house.hass.config_entries.async_unload_platforms

    async def unload(entry, platforms):
        assert await _cycle(house) == 0   # a cycle that comes meanwhile ends the wait: auto starts, and the unload stops it
        return await unload_platforms(entry, platforms)

    hass.config_entries.async_unload_platforms = unload

    async def scenario():
        await _set_up(house)
        await st.load_layout(hass)
        await _unload(house)
        assert await _cycle(house) == 0 and _runs() == [] and DOMAIN not in hass.data
    run(scenario())
    assert caplog.records == []


def test_a_resume_after_a_restart_that_fails_is_only_logged(tmp_path, caplog):
    house = _restarted(tmp_path)

    async def full(enabled):
        raise OSError("disk full")

    async def scenario():
        cal = await _set_up(house)
        await st.load_layout(house.hass)
        house.api.set_auto_flag = full
        assert await _cycle(house) == 0 and cal["mode"] == "off"
    run(scenario())
    assert [r.levelname for r in caplog.records] == ["WARNING"] and "disk full" in caplog.text


@pytest.mark.parametrize("asked_again_by", ["the next cycle", "the core's next load"])
def test_a_core_that_goes_away_before_the_resume_reads_it_is_asked_again_and_auto_starts_once(tmp_path, caplog, asked_again_by):
    house, tasks = _restarted(tmp_path), []
    hass = house.hass
    house.entry.async_create_background_task = lambda hass, coro, name: tasks.append(asyncio.ensure_future(coro))

    async def scenario():
        cal = await _set_up(house)
        await st.load_layout(hass)
        api.run_after_cycle(hass)                 # the first cycle with the layout: the resume is on its way,
        core = hass.data["sextant"].pop("api")    # and the core goes away before it has read anything
        await asyncio.gather(*tasks)
        assert cal["mode"] == "off"
        hass.data["sextant"]["api"] = core
        if asked_again_by == "the next cycle":
            api.run_after_cycle(hass)
        else:
            hass.data.pop(api.AFTER_CYCLE)        # a reload of the core forgets who waited
            house.listeners["hot_reload"](types.SimpleNamespace(data={"domain": "sextant"}))
        await asyncio.gather(*tasks)
        assert cal["mode"] == "auto" and _runs() == [cal["task"]]
        task = cal["task"]
        # Once: the user's cancel is not undone by a later cycle or load.
        await _call(hass, "cancel_calibration")
        await _call(hass, "set_auto_calibration", enabled=True)
        task = cal["task"]
        house.listeners["hot_reload"](types.SimpleNamespace(data={"domain": "sextant"}))
        assert await _cycle(house) == 0
        await asyncio.gather(*tasks)
        assert cal["task"] is task and _runs() == [task] and house.reloads == []
        await _unload(house)
    run(scenario())
    assert caplog.records == []


def test_a_manual_run_started_before_the_first_cycle_is_left_alone(tmp_path):
    house = _restarted(tmp_path)

    async def scenario():
        cal = await _set_up(house)
        await st.load_layout(house.hass)
        await _call(house.hass, "start_calibration", floor="F")
        manual = cal["task"]
        assert await _cycle(house) == 0
        assert cal["mode"] == "manual" and cal["task"] is manual and _runs() == [manual]
        await _unload(house)
    run(scenario())


def test_a_cycle_while_an_unload_saves_the_window_says_nothing(tmp_path, caplog):
    house = _restarted(tmp_path)
    hass = house.hass

    async def scenario():
        cal = await _set_up(house)
        await st.load_layout(hass)
        cal["samples"].update(SAMPLES)
        store, cycles = calibration._store(hass), []
        save = store.async_save

        async def slow(payload):
            cycles.append(await _cycle(house))
            await save(payload)

        store.async_save = slow
        await _unload(house)
        assert cycles == [0] and _runs() == []   # the cycle came during the save, and the callback ran
    run(scenario())
    assert caplog.records == []


def test_a_core_hot_reload_leaves_the_run_and_the_registrations(tmp_path):
    house, checks = _placed(tmp_path, auto=True), []
    hass = house.hass
    house.entry.async_create_background_task = lambda hass, coro, name: checks.append(asyncio.ensure_future(coro))

    async def scenario():
        cal = await _set_up(house)
        task = cal["task"]
        await sextant._reset_runtime_state(hass)
        await st.load_layout(hass)
        hass.data.setdefault("sextant", {})["api"] = api.SextantApi(hass)
        api.get(hass).release = MIN_SEXTANT
        house.listeners["hot_reload"](types.SimpleNamespace(data={"domain": "sextant"}))
        assert len(checks) == 1
        await asyncio.gather(*checks)
        assert house.reloads == [] and hass.data[DOMAIN] is cal
        assert cal["mode"] == "auto" and cal["task"] is task and _runs() == [task]
        assert len(_registered(hass)) == 7 and api.range_window(hass) == {}
        await _unload(house)
        assert _registered(hass) == [] and api.range_window(hass) is None
    run(scenario())


def test_a_moved_proxy_reaches_a_running_window(tmp_path):
    house = _placed(tmp_path, auto=True)
    hass = house.hass

    async def scenario():
        cal = await _set_up(house)
        assert cal["receivers"]["r0"]["x"] == 100
        moved = st.get_layout_for_edit(hass)
        moved["floor"][0]["receivers"][0]["cords"]["x"] = 333
        hass.events.clear()
        await st.save_layout(hass, moved)
        for name, _data in hass.events:
            house.listeners[name](None)
        assert cal["receivers"]["r0"]["x"] == 333
        await _unload(house)
    run(scenario())


def test_a_service_s_refusal_reads_as_an_action_failure(tmp_path):
    house = _placed(tmp_path)

    async def scenario():
        await _set_up(house)
        with pytest.raises(HomeAssistantError, match='^No floor named "Attic".$'):
            await _call(house.hass, "start_calibration", floor="Attic")
    run(scenario())


def test_home_assistant_stopping_saves_the_window(tmp_path):
    house = _placed(tmp_path, auto=True)

    async def scenario():
        cal = await _set_up(house)
        cal["samples"].update(SAMPLES)
        await house.listeners["homeassistant_stop"](None)
        assert _runs() == [] and house.hass._store_backing[STORE_KEY]["samples"] == SAMPLES
    run(scenario())
