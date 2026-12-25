"""The calibrating sensor changes owner, from the core to the add-on and back, and stays the same entity."""
import asyncio

import pytest

import sextant_calibration as addon
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady, PlatformNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers import entity_registry as er
from sextant import binary_sensor as core_platform
from sextant import calibration as core_cal
from sextant_calibration import binary_sensor, calibration
from sextant_calibration.const import CORE_DEVICE, DOMAIN, ENTITY_ID, STORE_KEY, UNIQUE_ID
from test_setup import _changed, _house, _set_up

SAMPLES = {f"r{i}|r{j}": [8.0] * 12 for i in range(5) for j in range(5) if i != j}


def _with_sensor(tmp_path, *, entity_id=ENTITY_ID, platform="sextant"):
    """A house with the core's own interface; on platform "sextant" the core has the sensor loaded."""
    house = _house(tmp_path)
    house.released, house.moved, house.failures = [], [], []
    house.registry = registry = er.async_get(house.hass)
    release, move = house.api.release_entities, registry.async_update_entity_platform

    async def release_entities(entity_ids):
        house.released.append(entity_ids)
        await release(entity_ids)

    def update_platform(moved, *args, **kwargs):
        house.moved.append(moved)
        return move(moved, *args, **kwargs)

    async def async_remove():
        if house.failures:
            raise house.failures.pop()
        registry.states[entity_id] = {"restored": True}

    house.api.release_entities, registry.async_update_entity_platform = release_entities, update_platform
    entry = registry.add(entity_id, platform, UNIQUE_ID, "the core's device")
    entry.config_entry_id = "core" if platform == "sextant" else "cal"
    house.hass.data["sextant_binary_sensors"] = {}
    if platform == "sextant":
        registry.states[entity_id] = {}
        sensor = house.hass.data["sextant_binary_sensors"][ENTITY_ID] = core_platform.SextantCalibrating(house.hass)
        sensor.async_remove = async_remove
    return house


def _owner(house):
    return [(e.entity_id, e.platform, e.config_entry_id, e.unique_id, e.device_id) for e in house.registry.entities.values()]


def _on(platform, entry_id, entity_id=ENTITY_ID):
    return [(entity_id, platform, entry_id, "sextant_calibrating", "the core's device")]


def test_added_while_the_core_calibrates_the_core_stops_and_the_sensor_changes_owner(tmp_path):
    house = _with_sensor(tmp_path)
    before, forwarded = house.registry.entities[ENTITY_ID], house.hass.config_entries.async_forward_entry_setups

    async def forward(entry, platforms):
        assert _owner(house) == _on(DOMAIN, "cal")   # or Home Assistant would name the new one "_2"
        await forwarded(entry, platforms)

    async def scenario():
        cal = core_cal.get_calibration_state(house.hass)
        task = asyncio.create_task(asyncio.sleep(3600))
        cal.update({"state": "sampling", "mode": "auto", "samples": dict(SAMPLES), "task": task})
        assert await addon.async_setup_entry(house.hass, house.entry) is True
        assert cal["mode"] == "off" and task.cancelled()

    house.hass.config_entries.async_forward_entry_setups = forward
    asyncio.run(scenario())
    assert house.hass._store_backing[STORE_KEY]["samples"] == SAMPLES and len(SAMPLES) == 20
    assert house.platforms == ["binary_sensor"] and house.released == [[ENTITY_ID]]
    assert _owner(house) == _on(DOMAIN, "cal")
    assert house.registry.entities[ENTITY_ID] is before   # moved, not made again
    assert house.hass.data["sextant_binary_sensors"] == {}


def test_a_renamed_sensor_is_released_by_its_fixed_id_and_keeps_its_name(tmp_path):
    house = _with_sensor(tmp_path, entity_id="binary_sensor.proxies_busy")
    _set_up(house)
    assert house.released == [[ENTITY_ID]]   # the core keeps it under its fixed id
    assert _owner(house) == _on(DOMAIN, "cal", "binary_sensor.proxies_busy")


def test_on_later_starts_nothing_is_migrated_again(tmp_path):
    house = _with_sensor(tmp_path, platform=DOMAIN)
    _set_up(house)
    assert house.released == house.moved == [] and house.platforms == ["binary_sensor"]


def test_a_sensor_that_will_not_unload_is_tried_again(tmp_path):
    house = _with_sensor(tmp_path)
    house.failures.append(RuntimeError("busy"))
    with pytest.raises(ConfigEntryNotReady, match="busy"):
        _set_up(house)
    assert house.platforms == [] and _owner(house) == _on("sextant", "core")
    assert _set_up(house) is True
    assert house.platforms == ["binary_sensor"] and _owner(house) == _on(DOMAIN, "cal")


def test_a_window_the_core_could_not_save_is_tried_again(tmp_path, monkeypatch):
    house = _with_sensor(tmp_path)

    async def full(hass):
        raise OSError("disk full")

    with monkeypatch.context() as patch:
        patch.setattr(core_cal, "async_hand_over_calibration", full)
        with pytest.raises(ConfigEntryNotReady, match="disk full"):
            _set_up(house)
    assert house.platforms == [] and _owner(house) == _on("sextant", "core")
    assert _set_up(house) is True and _owner(house) == _on(DOMAIN, "cal")


def test_a_change_of_the_core_during_the_take_over_is_not_missed(tmp_path):
    house = _with_sensor(tmp_path)
    release, checks = house.api.release_entities, []
    house.entry.async_create_background_task = lambda hass, coro, name: checks.append(asyncio.ensure_future(coro))

    async def release_entities(entity_ids):
        await release(entity_ids)
        house.core.state = ConfigEntryState.SETUP_ERROR
        _changed(house)

    async def set_up():
        await addon.async_setup_entry(house.hass, house.entry)
        await asyncio.gather(*checks)

    house.api.release_entities = release_entities
    asyncio.run(set_up())
    assert house.reloads == ["cal"]


def test_a_move_the_registry_refuses_makes_setup_wait(tmp_path):
    house = _with_sensor(tmp_path)
    loaded = house.hass.data["sextant_binary_sensors"].pop(ENTITY_ID)   # the core does not unload it
    with pytest.raises(ConfigEntryNotReady, match="migrated"):
        _set_up(house)
    assert house.platforms == [] and _owner(house) == _on("sextant", "core") and house.moved == [ENTITY_ID]
    house.hass.data["sextant_binary_sensors"][ENTITY_ID] = loaded
    assert _set_up(house) is True and _owner(house) == _on(DOMAIN, "cal")


def test_with_the_core_s_sensor_deleted_its_window_is_still_waited_for(tmp_path):
    house = _with_sensor(tmp_path)
    house.registry.entities.clear()   # the user deleted it, and the core still calibrates
    core_cal.get_calibration_state(house.hass)["samples"] = dict(SAMPLES)
    _set_up(house)
    assert house.released == [[ENTITY_ID]] and house.moved == []
    assert house.hass._store_backing[STORE_KEY]["samples"] == SAMPLES


def test_removed_again_the_entry_goes_back_and_the_core_is_not_called(tmp_path):
    house = _with_sensor(tmp_path, platform=DOMAIN)
    house.hass.data["sextant"]["api"] = object()   # any call would raise
    for _ in range(2):   # the second finds nothing to do
        asyncio.run(addon.async_remove_entry(house.hass, house.entry))
        assert _owner(house) == _on("sextant", "core") and house.moved == [ENTITY_ID]
    assert house.reloads == []


def test_removed_with_no_core_entry_nothing_raises(tmp_path):
    house = _with_sensor(tmp_path, platform=DOMAIN)
    house.cores.clear()
    del house.hass.data["sextant"]
    asyncio.run(addon.async_remove_entry(house.hass, house.entry))
    assert _owner(house) == _on(DOMAIN, "cal") and house.moved == []


def test_an_unload_or_a_reload_gives_nothing_back(tmp_path):
    house = _with_sensor(tmp_path)
    _set_up(house)
    assert asyncio.run(addon.async_unload_entry(house.hass, house.entry)) is True
    assert _owner(house) == _on(DOMAIN, "cal") and house.platforms == []
    _set_up(house)
    assert _owner(house) == _on(DOMAIN, "cal") and house.moved == [ENTITY_ID]


def test_the_sensor_sits_on_the_core_s_device_and_waits_when_there_is_none(tmp_path):
    house, added = _house(tmp_path), []
    with pytest.raises(PlatformNotReady):
        asyncio.run(binary_sensor.async_setup_entry(house.hass, house.entry, added.extend))
    assert added == [] and house.entry.runtime_data == "waiting"

    device = dr.async_get(house.hass).add({CORE_DEVICE})
    asyncio.run(binary_sensor.async_setup_entry(house.hass, house.entry, added.extend))
    [ours] = added
    assert ours.device_entry is device and house.entry.runtime_data == "ready"
    # Its own device info would make a second device.
    assert getattr(ours, "device_info", None) is getattr(ours, "_attr_device_info", None) is None
    cores = core_platform.SextantCalibrating(house.hass)
    for field in ("entity_id", "_attr_unique_id", "_attr_name", "_attr_icon", "_attr_should_poll"):
        assert getattr(ours, field) == getattr(cores, field), field


def test_a_platform_that_fails_makes_setup_wait_and_one_that_waits_does_not(tmp_path, monkeypatch):
    house, added = _house(tmp_path), []
    dr.async_get(house.hass).add({CORE_DEVICE})

    async def forward(entry, platforms):   # as Home Assistant does it: whatever the platform raises stops there
        house.platforms.extend(platforms)
        try:
            await binary_sensor.async_setup_entry(house.hass, entry, added.extend)
        except Exception:  # noqa: BLE001
            pass

    def broken():
        raise RuntimeError("a bug")

    house.hass.config_entries.async_forward_entry_setups = forward
    house.entry.runtime_data = "ready"   # what an earlier setup said does not count
    with monkeypatch.context() as patch:
        patch.setattr(binary_sensor, "CalibratingSensor", broken)
        with pytest.raises(ConfigEntryNotReady, match="could not be set up"):
            _set_up(house)
    assert house.platforms == added == []   # unloaded, or the next try would find it set up already
    dr.async_get(house.hass).devices.clear()
    assert _set_up(house) is True   # Home Assistant tries the platform again by itself
    assert house.platforms == ["binary_sensor"] and added == []


def test_it_is_on_only_while_a_run_samples(tmp_path, monkeypatch):
    hass, timers, writes, stops = _house(tmp_path).hass, [], [], []
    monkeypatch.setattr(binary_sensor, "async_track_time_interval",
                        lambda h, action, every: timers.append((action, every.total_seconds())) or "stop")
    sensor = binary_sensor.CalibratingSensor()
    sensor.hass, sensor.async_on_remove = hass, stops.append
    sensor.async_write_ha_state = lambda: writes.append(sensor.is_on)
    cal = calibration.get_state(hass)
    for state, on in (("sampling", True), ("done", False), ("error", False), ("idle", False)):
        cal["state"] = state
        assert sensor.is_on is on, state

    asyncio.run(sensor.async_added_to_hass())
    [(check, every)] = timers
    assert every == 5 and stops == ["stop"]
    check(None)
    assert writes == []   # nothing changed, nothing written
    cal["state"] = "sampling"
    check(None)
    check(None)
    cal["state"] = "done"
    check(None)
    assert writes == [True, False]
