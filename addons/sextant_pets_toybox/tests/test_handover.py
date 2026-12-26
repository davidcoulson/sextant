"""The two sensors change owner, from the core to the add-on and back, and stay the same entities."""
import asyncio
import types

import pytest

import sextant_pets_toybox as toybox
from homeassistant.config_entries import ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import entity_registry as er
from sextant import api
from sextant.const import CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID
from sextant_pets_toybox.const import DOMAIN, MIN_SEXTANT
from test_setup import _changed, _house, _set_up

IDS = [CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID]


def _with_sensors(tmp_path, *, cat_id=CAT_ACTIVITY_ENTITY_ID, platform="sextant"):
    """A house with the core's own interface; on platform "sextant" the core has both sensors loaded."""
    house = _house(tmp_path)
    house.api = house.hass.data["sextant"]["api"] = api.SextantApi(house.hass)
    house.api.release = MIN_SEXTANT
    house.released, house.moved, house.failures = [], [], []
    house.registry = registry = er.async_get(house.hass)
    release, move = house.api.release_entities, registry.async_update_entity_platform

    async def release_entities(entity_ids):
        house.released.append(entity_ids)
        await release(entity_ids)

    def update_platform(entity_id, *args, **kwargs):
        house.moved.append(entity_id)
        return move(entity_id, *args, **kwargs)

    house.api.release_entities, registry.async_update_entity_platform = release_entities, update_platform

    def sensor(entity_id):
        async def async_remove():
            if house.failures:
                raise house.failures.pop()
            registry.states[entity_id] = {"restored": True}

        registry.states[entity_id] = {}
        return types.SimpleNamespace(hass=house.hass, async_remove=async_remove)

    house.hass.data["sextant_sensors"] = {"sensor.other": None}
    for fixed, entity_id in zip(IDS, (cat_id, HOLIDAY_ENTITY_ID)):
        entry = registry.add(entity_id, platform, fixed.removeprefix("sensor."), "the core's device")
        entry.config_entry_id = "core" if platform == "sextant" else "toy"
        if platform == "sextant":
            house.hass.data["sextant_sensors"][fixed] = sensor(entity_id)
    return house


def _owners(house):
    return {e.entity_id: (e.platform, e.config_entry_id, e.unique_id, e.device_id) for e in house.registry.entities.values()}


def _all_on(platform, entry_id, cat_id=CAT_ACTIVITY_ENTITY_ID):
    return {cat_id: (platform, entry_id, "sextant_cat_activity", "the core's device"),
            HOLIDAY_ENTITY_ID: (platform, entry_id, "sextant_holiday", "the core's device")}


def test_added_while_the_core_runs_the_sensors_change_owner_and_keep_their_ids(tmp_path):
    house = _with_sensors(tmp_path)
    before = dict(house.registry.entities)

    forwarded = house.hass.config_entries.async_forward_entry_setups

    async def forward(entry, platforms):
        assert _owners(house) == _all_on(DOMAIN, "toy")   # or Home Assistant would name the new ones "_2"
        await forwarded(entry, platforms)

    house.hass.config_entries.async_forward_entry_setups = forward
    assert _set_up(house) is True
    assert house.platforms == ["sensor"] and house.released == [IDS]
    assert _owners(house) == _all_on(DOMAIN, "toy")
    assert all(house.registry.entities[e] is entry for e, entry in before.items())   # moved, not made again
    assert list(house.hass.data["sextant_sensors"]) == ["sensor.other"]


def test_a_renamed_sensor_is_released_and_keeps_its_name(tmp_path):
    house = _with_sensors(tmp_path, cat_id="sensor.top_cat")
    _set_up(house)
    assert house.released == [IDS]   # the core keeps it under its fixed id
    assert _owners(house) == _all_on(DOMAIN, "toy", "sensor.top_cat")


def test_on_later_starts_nothing_is_migrated_again(tmp_path):
    house = _with_sensors(tmp_path, platform=DOMAIN)
    _set_up(house)
    assert house.released == house.moved == [] and house.platforms == ["sensor"]


def test_a_sensor_that_will_not_unload_is_tried_again(tmp_path):
    house = _with_sensors(tmp_path)
    house.failures.append(RuntimeError("busy"))
    with pytest.raises(ConfigEntryNotReady):
        _set_up(house)
    assert house.platforms == [] and _owners(house) == _all_on("sextant", "core")
    assert _set_up(house) is True
    assert house.platforms == ["sensor"] and _owners(house) == _all_on(DOMAIN, "toy")


def test_a_change_of_the_core_during_the_take_over_is_not_missed(tmp_path):
    house = _with_sensors(tmp_path)
    release, checks = house.api.release_entities, []
    house.entry.async_create_background_task = lambda hass, coro, name: checks.append(asyncio.ensure_future(coro))

    async def release_entities(entity_ids):
        await release(entity_ids)
        house.core.state = ConfigEntryState.SETUP_ERROR
        _changed(house)

    async def set_up():
        await toybox.async_setup_entry(house.hass, house.entry)
        await asyncio.gather(*checks)

    house.api.release_entities = release_entities
    asyncio.run(set_up())
    assert house.reloads == ["toy"]


def test_a_take_over_that_stopped_halfway_is_finished_by_the_next(tmp_path):
    house = _with_sensors(tmp_path)
    house.registry.states[HOLIDAY_ENTITY_ID], loaded = {}, house.hass.data["sextant_sensors"].pop(HOLIDAY_ENTITY_ID)
    with pytest.raises(ConfigEntryNotReady):   # the registry refuses the second, still loaded
        _set_up(house)
    assert [platform for platform, *_ in _owners(house).values()] == [DOMAIN, "sextant"]
    house.hass.data["sextant_sensors"][HOLIDAY_ENTITY_ID] = loaded
    _set_up(house)
    assert _owners(house) == _all_on(DOMAIN, "toy")
    assert house.moved == [CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID, HOLIDAY_ENTITY_ID]


def test_removed_again_the_registry_entries_go_back_and_the_core_is_not_called(tmp_path):
    house = _with_sensors(tmp_path, platform=DOMAIN)
    house.hass.data["sextant"]["api"] = object()   # any call would raise
    for _ in range(2):   # the second finds nothing to do
        asyncio.run(toybox.async_remove_entry(house.hass, house.entry))
        assert _owners(house) == _all_on("sextant", "core")
        assert house.moved == IDS
    assert house.reloads == []


def test_one_sensor_that_cannot_go_back_does_not_keep_the_other(tmp_path, caplog):
    house = _with_sensors(tmp_path, platform=DOMAIN)
    house.registry.states[CAT_ACTIVITY_ENTITY_ID] = {}   # still loaded, so the registry refuses it
    asyncio.run(toybox.async_remove_entry(house.hass, house.entry))
    assert house.moved == IDS
    assert [platform for platform, *_ in _owners(house).values()] == [DOMAIN, "sextant"]
    assert [r.levelname for r in caplog.records] == ["WARNING"] and CAT_ACTIVITY_ENTITY_ID in caplog.text


def test_a_take_over_moves_what_it_can_and_then_waits(tmp_path):
    house = _with_sensors(tmp_path)
    house.registry.states[CAT_ACTIVITY_ENTITY_ID] = {}
    house.hass.data["sextant_sensors"].pop(CAT_ACTIVITY_ENTITY_ID)
    with pytest.raises(ConfigEntryNotReady, match="migrated"):
        _set_up(house)
    assert [platform for platform, *_ in _owners(house).values()] == ["sextant", DOMAIN] and house.platforms == []


def test_an_unload_or_a_reload_gives_nothing_back(tmp_path):
    house = _with_sensors(tmp_path)
    _set_up(house)
    asyncio.run(toybox.async_unload_entry(house.hass, house.entry))
    assert _owners(house) == _all_on(DOMAIN, "toy") and house.platforms == []
    _set_up(house)
    assert _owners(house) == _all_on(DOMAIN, "toy") and house.moved == IDS


def test_removed_with_no_core_entry_nothing_raises(tmp_path):
    house = _with_sensors(tmp_path, platform=DOMAIN)
    house.cores.clear()
    del house.hass.data["sextant"]
    asyncio.run(toybox.async_remove_entry(house.hass, house.entry))
    assert _owners(house) == _all_on(DOMAIN, "toy") and house.moved == []


def test_a_fresh_install_with_no_old_entries_creates_them_under_the_same_ids(tmp_path):
    house = _with_sensors(tmp_path)
    house.registry.entities.clear()
    _set_up(house)
    # Nothing holds the two ids, so the platform's sensors get them (test_sensors.py pins what they ask for).
    assert house.released == house.moved == [] and house.platforms == ["sensor"]
