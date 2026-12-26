"""The two sensors: what they are called, and when they are worked out and written."""
import asyncio
from datetime import datetime
from types import SimpleNamespace

import pytest

import sextant
from conftest import make_hass
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.util import dt as dt_util
from sextant import api
from sextant_pets_toybox import sensor
from sextant_pets_toybox.const import CORE_DEVICE

CATS = {"thing_classes": {"socks": "cat", "meg": "cat"}}


def _house(tmp_path, monkeypatch, points):
    """Home Assistant with the core's own interface over this activity."""
    hass = make_hass(tmp_path)
    monkeypatch.setattr(sextant, "_cat_activity", points)
    monkeypatch.setattr(sensor.time, "time", lambda: 1000.0)
    hass.data["sextant"] = {"layout": CATS, "api": api.SextantApi(hass)}
    core = SimpleNamespace(entry_id="core")
    hass.config_entries = SimpleNamespace(async_entries=lambda domain, **_k: [core] if domain == "sextant" else [])
    return hass


def _add(hass, entity):
    entity.hass = hass
    entity.writes = []
    entity.async_write_ha_state = lambda: entity.writes.append(entity._attr_native_value)
    asyncio.run(entity.async_added_to_hass())
    return entity


def _cycle(hass):
    for callback in list(hass.data[api.AFTER_CYCLE].values()):   # not run_after_cycle, which hides an error
        callback()


@pytest.mark.parametrize("ours, was", [
    (sensor.ToyboxCatActivitySensor, ("sensor.sextant_cat_activity", "sextant_cat_activity", "Cat Activity", "mdi:trophy", {"day": [], "week": []})),
    (sensor.ToyboxHolidaySensor, ("sensor.sextant_holiday", "sextant_holiday", "Holiday", "mdi:party-popper", {}))])
def test_each_sensor_looks_like_the_core_s_did(ours, was):
    """The core's own two (removed since): the registry entries the add-on takes over were made for these."""
    ours = ours()
    assert (ours.entity_id, ours._attr_unique_id, ours._attr_name, ours._attr_icon) == was[:4]
    assert ours._attr_should_poll is False and ours._attr_native_value is None
    assert getattr(ours, "_attr_extra_state_attributes", {}) == was[4]
    # Its own device info would make a second device: the platform sets the core's as device_entry.
    assert getattr(ours, "_attr_device_info", None) is None
    assert CORE_DEVICE == ("sextant", "sextant_system")


def test_the_platform_puts_both_on_the_core_s_device(tmp_path, monkeypatch):
    hass, added = _house(tmp_path, monkeypatch, {}), []
    device = dr.async_get(hass).add({CORE_DEVICE})
    asyncio.run(sensor.async_setup_entry(hass, SimpleNamespace(), added.extend))
    assert [e.entity_id for e in added] == ["sensor.sextant_cat_activity", "sensor.sextant_holiday"]
    assert all(e.device_entry is device for e in added)


@pytest.mark.parametrize("missing", ["api", "device", "entry"])
def test_the_platform_waits_for_the_core(tmp_path, monkeypatch, missing):
    hass, added = _house(tmp_path, monkeypatch, {}), []
    dr.async_get(hass).add({("sextant", "another")} if missing == "device" else {CORE_DEVICE})
    if missing == "api":
        del hass.data["sextant"]["api"]
    if missing == "entry":
        hass.config_entries.async_entries = lambda *a, **k: []
    with pytest.raises(PlatformNotReady):
        asyncio.run(sensor.async_setup_entry(hass, SimpleNamespace(), added.extend))
    assert added == []


def test_the_cat_sensor_is_unknown_until_the_first_cycle(tmp_path, monkeypatch):
    hass = _house(tmp_path, monkeypatch, {"socks": {"0": 2.0}})
    cats = _add(hass, sensor.ToyboxCatActivitySensor())
    assert cats._attr_native_value is None and cats.writes == []
    _cycle(hass)
    assert cats.writes == ["socks"]
    rows = [{"entity": "socks", "name": "socks", "points": 2.0, "person": None}, {"entity": "meg", "name": "meg", "points": 0, "person": None}]
    assert (cats._attr_native_value, cats._attr_extra_state_attributes) == ("socks", {"day": rows, "week": rows, "fast_weight": 4})


def test_the_cat_sensor_writes_only_when_the_board_changes(tmp_path, monkeypatch):
    points = {"socks": {"0": 2.0}}
    hass = _house(tmp_path, monkeypatch, points)
    cats = _add(hass, sensor.ToyboxCatActivitySensor())
    _cycle(hass)
    _cycle(hass)
    assert cats.writes == ["socks"]
    points["socks"]["0"] = 2.5   # the same leader with other points
    _cycle(hass)
    assert cats.writes == ["socks"] * 2 and cats._attr_extra_state_attributes["day"][0]["points"] == 2.5


def test_the_cat_sensor_reads_the_new_core_after_a_core_reload(tmp_path, monkeypatch):
    hass = _house(tmp_path, monkeypatch, {"socks": {"0": 2.0}})
    cats = _add(hass, sensor.ToyboxCatActivitySensor())
    _cycle(hass)

    class New(api.SextantApi):
        def pet_activity(self):
            return {"fast_weight": 5, "things": {"meg": {"class": "cat", "owner": None, "buckets": {"0": 1.0}}}}

    del hass.data["sextant"]["api"]
    _cycle(hass)
    assert cats.writes == ["socks"]
    hass.data["sextant"] = {"api": New(hass)}
    _cycle(hass)
    assert cats.writes == ["socks", "meg"] and cats._attr_extra_state_attributes["fast_weight"] == 5


def test_a_core_that_fails_leaves_the_last_board(tmp_path, monkeypatch):
    hass = _house(tmp_path, monkeypatch, {"socks": {"0": 2.0}})
    cats = _add(hass, sensor.ToyboxCatActivitySensor())
    api.run_after_cycle(hass)

    def broken():
        raise RuntimeError

    hass.data["sextant"]["api"].pet_activity = broken
    api.run_after_cycle(hass)
    assert cats.writes == ["socks"] and cats._attr_native_value == "socks"


def test_an_unloaded_cat_sensor_leaves_nothing_with_the_core(tmp_path, monkeypatch):
    hass = _house(tmp_path, monkeypatch, {})
    cats = _add(hass, sensor.ToyboxCatActivitySensor())
    assert len(hass.data[api.AFTER_CYCLE]) == 1
    del hass.data["sextant"]   # also while the core is away
    asyncio.run(cats.async_will_remove_from_hass())
    assert hass.data[api.AFTER_CYCLE] == {}


@pytest.mark.parametrize("removed", [False, True])
def test_a_cat_sensor_added_while_the_core_is_away_reloads_the_entry(tmp_path, monkeypatch, removed):
    hass, reloaded, entries = _house(tmp_path, monkeypatch, {}), [], {"toybox": object()}
    hass.config_entries.async_schedule_reload = reloaded.append
    hass.config_entries.async_get_entry = entries.get
    cats = sensor.ToyboxCatActivitySensor()
    cats.hass, cats.platform = hass, SimpleNamespace(config_entry=SimpleNamespace(entry_id="toybox"))

    async def scenario():
        hass.loop = asyncio.get_running_loop()
        del hass.data["sextant"]["api"]
        await cats.async_added_to_hass()
        assert reloaded == []   # not before Home Assistant has finished adding it
        if removed:   # Home Assistant raises for an entry it no longer has
            entries.clear()
        await asyncio.sleep(0)
        assert reloaded == ([] if removed else ["toybox"])
        await cats.async_will_remove_from_hass()   # what the reload does first

    asyncio.run(scenario())
    assert not hass.data.get(api.AFTER_CYCLE)


def test_the_holiday_sensor_follows_the_local_date(tmp_path, monkeypatch):
    midnight = {}

    def track(hass, action, **at):
        midnight[action] = at
        return lambda: midnight.pop(action)

    monkeypatch.setattr(sensor, "async_track_time_change", track)
    monkeypatch.setattr(dt_util, "now", lambda: datetime(2026, 12, 25, 9))
    holiday = _add(make_hass(tmp_path), sensor.ToyboxHolidaySensor())
    # Home Assistant writes the state itself once an entity is added.
    assert holiday._attr_native_value == "christmas" and holiday.writes == []
    assert list(midnight.values()) == [{"hour": 0, "minute": 0, "second": 5}]
    now = datetime(2027, 1, 2, 0, 0, 5)
    monkeypatch.setattr(dt_util, "now", lambda: now)
    for action in list(midnight):
        action(now)
    assert holiday.writes == ["none"]
    asyncio.run(holiday.async_will_remove_from_hass())
    assert midnight == {}
