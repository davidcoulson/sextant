"""binary_sensor.sextant_calibrating: on while a calibration samples, which the light proxies follow."""

import asyncio
import types

import sextant
from sextant import binary_sensor as platform
from sextant import calibration as cal_mod
from conftest import make_hass
from test_setup import _Entry, _full_hass


def test_calibrating_follows_the_calibration_state():
    hass = make_hass()
    sensor = platform.SextantCalibrating(hass)
    assert sensor.entity_id == "binary_sensor.sextant_calibrating"
    assert sensor.is_on is False
    cal = cal_mod.get_calibration_state(hass)
    for state, on in (("sampling", True), ("done", False), ("error", False), ("idle", False)):
        cal["state"] = state
        assert sensor.is_on is on, state


def test_calibrating_pushes_changes_on_its_own_timer(monkeypatch):
    # Its own timer, not HA polling, which a config entry can switch off.
    hass = make_hass()
    sensor = platform.SextantCalibrating(hass)
    assert sensor._attr_should_poll is False
    timers, writes, removers = [], [], []
    monkeypatch.setattr(platform, "async_track_time_interval", lambda h, cb, every: timers.append(cb) or (lambda: None))
    monkeypatch.setattr(sensor, "async_write_ha_state", lambda: writes.append(sensor.is_on), raising=False)
    monkeypatch.setattr(sensor, "async_on_remove", removers.append, raising=False)

    async def noop(*_a):
        return None
    monkeypatch.setattr(platform.BinarySensorEntity, "async_added_to_hass", noop, raising=False)
    asyncio.new_event_loop().run_until_complete(sensor.async_added_to_hass())
    assert len(timers) == 1 and len(removers) == 1
    cal = cal_mod.get_calibration_state(hass)
    timers[0](None)
    assert writes == []                       # nothing changed, nothing written
    cal["state"] = "sampling"
    timers[0](None)
    timers[0](None)
    cal["state"] = "done"
    timers[0](None)
    assert writes == [True, False]


def _set_up(tmp_path, monkeypatch, *addon):
    """What the core makes and starts with these config entries of Sextant Calibration."""
    async def register_panel(_hass, **_kw):
        pass

    did = []

    def noted(name):
        async def call(_hass):
            did.append(name)
        return call

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    for name in ("async_restore_calibration_state", "async_start_auto_if_enabled"):
        monkeypatch.setattr(sextant, name, noted(name))
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    entries = {"sextant": [entry], "sextant_calibration": list(addon)}
    # Home Assistant's own signature: a disabled entry is listed unless the caller leaves it out.
    hass.config_entries.async_entries = lambda domain, include_ignore=True, include_disabled=True: [
        e for e in entries.get(domain, []) if include_disabled or getattr(e, "disabled_by", None) is None]
    added = []

    async def scenario():
        assert await sextant.async_setup(hass, {}) is True
        await platform.async_setup_entry(hass, entry, lambda entities, **_kw: added.extend(entities))
        for task in hass.tasks:
            task.cancel()

    asyncio.run(scenario())
    return hass, [e for e in added if isinstance(e, platform.SextantCalibrating)], did


def test_with_a_calibration_entry_the_core_makes_no_sensor_and_starts_no_run(tmp_path, monkeypatch):
    hass, sensors, did = _set_up(tmp_path, monkeypatch, types.SimpleNamespace(entry_id="cal", disabled_by=None))
    assert sensors == [] and did == [] and hass.data["sextant_binary_sensors"] == {}


def test_a_disabled_entry_keeps_the_core_from_running_its_own(tmp_path, monkeypatch):
    _hass, sensors, did = _set_up(tmp_path, monkeypatch, types.SimpleNamespace(entry_id="cal", disabled_by="user"))
    assert sensors == [] and did == []


def test_without_a_calibration_entry_the_core_makes_the_sensor_and_resumes(tmp_path, monkeypatch):
    hass, sensors, did = _set_up(tmp_path, monkeypatch)
    assert len(sensors) == 1 and hass.data["sextant_binary_sensors"] == {"binary_sensor.sextant_calibrating": sensors[0]}
    assert did == ["async_restore_calibration_state", "async_start_auto_if_enabled"]
    asyncio.run(sextant.async_unload_entry(hass, _Entry()))
    assert "sextant_binary_sensors" not in hass.data
