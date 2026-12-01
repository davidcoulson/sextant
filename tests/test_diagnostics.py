"""The diagnostics download carries counts and receiver state, never names or geometry."""
import asyncio
import json

import sextant
from sextant import diagnostics, storage as st

from conftest import make_hass


def test_diagnostics_have_counts_and_no_plan_geometry():
    hass = make_hass()
    st._bucket(hass)["layout"] = {"floor": [{"name": "Secret Floor", "zones": [{"name": "Bedroom"}], "receivers": [{"entity_id": "rx"}]}],
                                  "tuning": {"x": 1}}
    hass.data.setdefault("sextant", {})["rl_offline"] = ["rx"]
    out = asyncio.new_event_loop().run_until_complete(diagnostics.async_get_config_entry_diagnostics(hass, None))
    assert out["floors"] == [{"rooms": 1, "receivers": 1}] and out["receivers_offline"] == 1
    assert "rx" not in json.dumps(out) and "Secret Floor" not in json.dumps(out) and "Bedroom" not in json.dumps(out)


def test_diagnostics_say_whether_the_cycle_and_things_are_moving(monkeypatch):
    """A frozen track shows as a thing Bermuda still hears whose position is old;
    the last cycle error comes with entity ids and addresses taken out."""
    import time

    hass = make_hass()
    st._bucket(hass)["layout"] = {"thing_classes": {"davids_phone": "phone"}}
    now = time.time()
    monkeypatch.setattr(diagnostics.bermuda_source, "async_get_readings",
                        lambda h: {("davids_phone", "kitchen"): {"age": 3.2}, ("davids_phone", "hall"): {"age": 40}})
    monkeypatch.setattr(sextant, "_last_seen", {"davids_phone": {"updated": now - 600, "zone": "Kitchen"}})
    monkeypatch.setattr(diagnostics, "_last_seen", sextant._last_seen)
    monkeypatch.setattr(sextant, "_cycle_last", {"at": now - 2, "ms": 120})
    monkeypatch.setattr(sextant, "_cycle_error_last", "KeyError: 'sensor.davids_phone_area' at aa:bb:cc:dd:ee:ff")
    monkeypatch.setattr(sextant, "_cycle_error_count", 7)
    monkeypatch.setattr(sextant, "_cycle_error_at", now - 30)

    out = asyncio.new_event_loop().run_until_complete(diagnostics.async_get_config_entry_diagnostics(hass, None))
    assert out["things"] == [{"class": "phone", "heard_age_s": 3, "position_age_s": 600}]
    assert out["bermuda_heard_anything_age_s"] == 3
    assert out["cycle"]["last_ms"] == 120 and out["cycle"]["last_error_repeats"] == 7
    assert out["cycle"]["last_error"] == "KeyError: '<redacted>' at <redacted>"
    text = json.dumps(out)
    assert "davids_phone" not in text and "Kitchen" not in text and "aa:bb" not in text
