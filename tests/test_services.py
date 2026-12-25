"""The sextant.* services (registered by _register_calibration_services) edit
the layout through the store and turn the calibration layer's refusals into
service errors."""
import asyncio
import re
import types
from pathlib import Path

import pytest

import sextant
from sextant import storage as st

from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Call:
    def __init__(self, **data):
        self.data = data


def _hass(tmp_path):
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {}
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [])
    recs = [{"entity_id": s, "cords": {"x": i * 300, "y": 0}} for i, s in enumerate(("r0", "r1", "r2"))]
    run(st.save_layout(hass, {"floor": [{"name": "F", "scale": 100.0, "receivers": recs, "zones": [], "subzones": []}], "tuning": {}}))
    handlers = {}
    hass.services = types.SimpleNamespace(async_register=lambda domain, name, handler, schema=None, **_kw: handlers.__setitem__(name, handler))
    sextant._register_calibration_services(hass)
    return hass, handlers


def _receivers(hass):
    return {r["entity_id"]: r for r in st.get_layout(hass)["floor"][0]["receivers"]}


def test_every_documented_service_is_registered(tmp_path):
    _hass_, handlers = _hass(tmp_path)
    documented = set(re.findall(r"^([a-z_]+):", (Path(sextant.__file__).parent / "services.yaml").read_text(), re.M))
    assert set(handlers) == documented


def test_receiver_heights_are_written_with_a_default_and_range_checked(tmp_path):
    hass, h = _hass(tmp_path)
    run(h["set_receiver_heights"](_Call(heights={"r0": 1.2, "typo": 0.5}, default=0.9)))
    recs = _receivers(hass)
    assert recs["r0"]["height"] == 1.2 and recs["r1"]["height"] == 0.9 and recs["r2"]["height"] == 0.9
    with pytest.raises(Exception, match="between 0 and 10"):
        run(h["set_receiver_heights"](_Call(heights={"r0": 42})))
    assert _receivers(hass)["r0"]["height"] == 1.2


def test_thing_heights_accumulate(tmp_path):
    hass, h = _hass(tmp_path)
    run(h["set_thing_heights"](_Call(heights={"phone": 1.1})))
    run(h["set_thing_heights"](_Call(heights={"watch": 0.9})))
    assert st.get_layout(hass)["thing_heights"] == {"phone": 1.1, "watch": 0.9}


def test_tuning_is_validated_and_reset(tmp_path):
    hass, h = _hass(tmp_path)
    run(h["set_tuning"](_Call(settings={"zone_switch_secs": 45})))
    assert st.get_layout(hass)["tuning"]["zone_switch_secs"] == 45
    with pytest.raises(Exception, match="nope"):
        run(h["set_tuning"](_Call(settings={"nope": 1})))
    with pytest.raises(Exception):
        run(h["set_tuning"](_Call(settings={"zone_switch_secs": -5})))
    assert st.get_layout(hass)["tuning"]["zone_switch_secs"] == 45
    run(h["set_tuning"](_Call(reset=True)))
    assert "zone_switch_secs" not in st.get_layout(hass).get("tuning", {})  # reset drops the key entirely


def test_panel_save_keeps_class_windows(tmp_path):
    hass, h = _hass(tmp_path)
    run(h["set_tuning"](_Call(settings={"median_window_class_secs": {"phone": 10, "paw": 30}})))
    with pytest.raises(Exception, match="map of class"):
        run(h["set_tuning"](_Call(settings={"median_window_class_secs": {"phone": 1}})))
    # The panel resets and resends only what it can edit.
    run(sextant.async_apply_tuning(hass, {"zone_switch_secs": 45}, True, keep_maps=True))
    assert st.get_layout(hass)["tuning"] == {"median_window_class_secs": {"phone": 10.0, "paw": 30.0}, "zone_switch_secs": 45}
    run(sextant.async_apply_tuning(hass, {}, True))  # Restore defaults
    assert "tuning" not in st.get_layout(hass)


def test_calibration_refusals_become_service_errors(tmp_path):
    hass, h = _hass(tmp_path)
    with pytest.raises(Exception, match="No floor named"):
        run(h["start_calibration"](_Call(floor="Nope", duration=600)))
    with pytest.raises(Exception, match="No calibration result"):
        run(h["apply_corrections"](_Call(floor="F")))
    run(h["cancel_calibration"](_Call()))  # nothing running: not an error
    assert run(h["reset_corrections"](_Call(floor="F"))) is None  # nothing to remove: not an error either


def _fielded(tmp_path):
    hass, h = _hass(tmp_path)
    layout = st.get_layout_for_edit(hass)
    # A 6 m x 4 m floor at 100 px/m with one room in its left half.
    layout["floor"][0]["receivers"] = [
        {"entity_id": s, "cords": {"x": x, "y": y}} for s, x, y in (("r0", 0, 0), ("r1", 600, 0), ("r2", 600, 400))
    ]
    layout["floor"][0]["zones"] = [{"entity_id": "Landing", "poly": True, "cords": [
        {"x": 0, "y": 0}, {"x": 300, "y": 0}, {"x": 300, "y": 400}, {"x": 0, "y": 400}]}]
    layout["floor"][0]["bias"] = 1.15
    run(st.save_layout(hass, layout))
    return hass, h


def test_a_flat_bias_field_changes_no_election_input(tmp_path):
    """Laying the field must be a no-op: that is the whole rollout plan."""
    hass, h = _fielded(tmp_path)
    before = {pt: sextant._floor_bias(st.get_layout(hass), "F", pt) for pt in ((10, 10), (299, 200), (590, 390))}
    out = run(h["set_floor_bias_field"](_Call(floor="F", action="flat")))
    assert out["field"] == {"rows": 4, "cols": 6, "cell_m": 1.0, "min": 1.0, "max": 1.0, "flat": True, "shaped_cells": 0}
    after = {pt: sextant._floor_bias(st.get_layout(hass), "F", pt) for pt in before}
    assert after == before and set(after.values()) == {1.15}  # exactly, not approximately


def test_painting_a_room_shapes_only_that_room(tmp_path):
    hass, h = _fielded(tmp_path)
    # No field yet: paint lays the flat one itself.
    out = run(h["set_floor_bias_field"](_Call(floor="F", action="paint", area="Landing", value=1.4)))
    assert out["cells_painted"] == 12 and out["field"]["shaped_cells"] == 12
    layout = st.get_layout(hass)
    assert sextant._floor_bias(layout, "F", (50, 50)) == pytest.approx(1.15 * 1.4)
    assert sextant._floor_bias(layout, "F", (550, 350)) == pytest.approx(1.15)
    # Between the last painted centre (x=250) and the first unpainted (x=350)
    # the bias ramps rather than steps, so a jittering fix cannot flicker it.
    mid = sextant._floor_bias(layout, "F", (300, 200))
    assert mid == pytest.approx(1.15 * 1.2)
    run(h["set_floor_bias_field"](_Call(floor="F", action="paint", area="Landing", value=0.5, mode="multiply")))
    assert sextant._floor_bias(st.get_layout(hass), "F", (50, 50)) == pytest.approx(1.15 * 0.7)
    run(h["set_floor_bias_field"](_Call(floor="F", action="clear")))
    assert "bias_field" not in st.get_layout(hass)["floor"][0]
    assert sextant._floor_bias(st.get_layout(hass), "F", (50, 50)) == 1.15


def test_bias_field_refusals_name_what_is_wrong(tmp_path):
    hass, h = _fielded(tmp_path)
    with pytest.raises(Exception, match="No floor named 'Attic'"):
        run(h["set_floor_bias_field"](_Call(floor="Attic", action="flat")))
    with pytest.raises(Exception, match="no room or spot named 'Nowhere'.*Landing"):
        run(h["set_floor_bias_field"](_Call(floor="F", action="paint", area="Nowhere", value=2)))
    with pytest.raises(Exception, match="exactly one of"):
        run(h["set_floor_bias_field"](_Call(floor="F", action="paint", value=2)))
    # A refused paint must not leave a half-laid field behind in the store.
    assert "bias_field" not in st.get_layout(hass)["floor"][0]


def test_every_service_is_an_admin_service(tmp_path):
    """Any signed-in user may call an ordinary service; these change the
    layout and calibration, so each must be registered as an admin service."""
    hass, handlers = _hass(tmp_path)
    assert handlers and set(handlers) == hass.data["_admin_services"]


def test_get_map_answers_with_the_plan_and_the_rows(tmp_path):
    hass, h = _hass(tmp_path)
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [], get=lambda _eid: None)
    hass.data["sextant"]["apitricords"] = [{"ent": "phone", "floor": "F", "zone": None, "cords": [10, 20]}]
    out = run(h["get_map"](_Call()))
    assert [f["name"] for f in out["floors"]] == ["F"] and out["floors"][0]["proxies"][1]["x_m"] == 3.0
    assert out["things"][0]["key"] == "phone" and out["things"][0]["presence"] == "away"
    with pytest.raises(Exception, match="Roof"):
        run(h["get_map"](_Call(floor="Roof")))


def test_habit_pauses_are_stored_dropped_when_over_and_resumed(tmp_path):
    import time as _t
    hass, h = _hass(tmp_path)
    run(h["pause_habits"](_Call(hours=24, classes=["phone"])))
    run(h["pause_habits"](_Call(hours=2, things=["meg"])))
    pauses = st.get_layout(hass)["habit_pauses"]
    assert [p.get("classes") or p.get("things") for p in pauses] == [["phone"], ["meg"]]
    assert 23.9 * 3600 < pauses[0]["until"] - _t.time() <= 24 * 3600
    layout = st.get_layout_for_edit(hass)
    layout["habit_pauses"][0]["until"] = 1.0   # over: the next pause drops it
    run(st.save_layout(hass, layout))
    run(h["pause_habits"](_Call(hours=1)))
    assert len(st.get_layout(hass)["habit_pauses"]) == 2
    with pytest.raises(Exception, match="until or hours"):
        run(h["pause_habits"](_Call()))
    run(h["resume_habits"](_Call()))
    assert "habit_pauses" not in st.get_layout(hass)


def test_a_full_set_of_pauses_refuses_rather_than_ending_one(tmp_path):
    hass, h = _hass(tmp_path)
    for i in range(20):
        run(h["pause_habits"](_Call(hours=1, things=[f"t{i}"])))
    with pytest.raises(Exception, match="already running"):
        run(h["pause_habits"](_Call(hours=1)))
    assert len(st.get_layout(hass)["habit_pauses"]) == 20


def test_update_layout_sets_removes_and_refuses(tmp_path):
    from sextant.layout_check import patch_layout
    hass, h = _hass(tmp_path)
    out = run(h["update_layout"](_Call(floor="F", kind="receivers", item="r1", changes={"height": 2.4, "nope": None})))
    assert out["changed"] == {"height": [None, 2.4]} and _receivers(hass)["r1"]["height"] == 2.4
    out = run(h["update_layout"](_Call(floor="F", kind="receivers", item="r1", changes={"height": None})))
    assert "height" not in _receivers(hass)["r1"]
    run(h["update_layout"](_Call(floor="F", kind="floor", changes={"level": 1})))
    assert st.get_layout(hass)["floor"][0]["level"] == 1
    for kw, msg in [
        ({"floor": "G", "kind": "floor", "changes": {"a": 1}}, "no floor named"),
        ({"floor": "F", "kind": "receivers", "item": "rx", "changes": {"a": 1}}, "0 receivers"),
        ({"floor": "F", "kind": "receivers", "item": "r0", "changes": {"entity_id": "x"}}, "cannot change entity_id"),
        ({"floor": "F", "kind": "receivers", "item": "r0", "changes": {"correction": 1}}, "cannot change correction"),
        ({"floor": "F", "kind": "floor", "changes": {"receivers": []}}, "cannot change receivers"),
        ({"floor": "F", "kind": "receivers", "item": "r0", "changes": {"cords": {"x": float("nan"), "y": 0}}}, "Not saved"),
        ({"floor": "F", "kind": "receivers", "item": "r0", "changes": {"address": ["x"]}}, "address must be text"),
        ({"floor": "F", "kind": "receivers", "item": "r0", "changes": {"cords": "here"}}, "cords must be dict"),
    ]:
        with pytest.raises(Exception, match=msg):
            run(h["update_layout"](_Call(**kw)))
    assert _receivers(hass)["r0"]["cords"] == {"x": 0, "y": 0}
    with pytest.raises(ValueError, match="0 zones"):
        patch_layout({"floor": [{"name": "F", "zones": [{"name": "A"}]}]}, "F", "zones", "None", {"x": 1})
    with pytest.raises(ValueError, match="2 zones"):
        patch_layout({"floor": [{"name": "F", "zones": [{"name": "A"}, {"name": "A"}]}]}, "F", "zones", "A", {"x": 1})


def test_a_removed_setting_sent_to_set_tuning_is_skipped_not_refused(tmp_path, caplog):
    hass, h = _hass(tmp_path)
    with caplog.at_level("INFO"):
        got = run(sextant.async_apply_tuning(hass, {"zone_cross_secs": 4, "zone_circle_exit_secs": 45, "zone_lock_warmup_secs": 60, "zone_switch_secs": 12}))
    assert got == {"zone_switch_secs": 12} and st.get_layout(hass)["tuning"] == {"zone_switch_secs": 12}
    for key in ("zone_cross_secs", "zone_circle_exit_secs", "zone_lock_warmup_secs"):
        assert sum(key in r.getMessage() and "no longer a setting" in r.getMessage() for r in caplog.records) == 1
    run(h["set_tuning"](_Call(settings={"zone_cross_stay_secs": 120})))   # an automation's call: not an error
    assert st.get_layout(hass)["tuning"] == {"zone_switch_secs": 12}


def test_a_stored_removed_setting_is_dropped_on_the_next_save(tmp_path):
    hass, _h = _hass(tmp_path)
    # As a store written before the update holds it (a save now would drop it: test_storage.py).
    hass.data["sextant"]["layout"]["tuning"] = {"zone_cross_secs": 4, "zone_cross_floor": False, "zone_circle_exit_m": 1, "zone_circle_exit_secs": 45,
                                                   "zone_lock_warmup_secs": 60}
    assert st.get_layout(hass)["tuning"]["zone_cross_secs"] == 4
    assert sextant._tuning(st.get_layout(hass), "zone_switch_secs") == sextant.TUNING_SPEC["zone_switch_secs"][0]   # it loads and runs
    assert run(sextant.async_apply_tuning(hass, {"zone_switch_secs": 12})) == {"zone_switch_secs": 12}
    assert st.get_layout(hass)["tuning"] == {"zone_switch_secs": 12}


def test_a_setting_that_never_existed_is_still_refused(tmp_path):
    hass, _h = _hass(tmp_path)
    with pytest.raises(Exception, match="unknown tuning key 'zone_cross_nope'"):
        run(sextant.async_apply_tuning(hass, {"zone_cross_nope": 1, "zone_cross_secs": 4}))
    assert not st.get_layout(hass).get("tuning")


def test_every_removed_setting_is_gone_from_the_spec_and_the_replay_keys():
    from sextant import replay
    assert sextant.REMOVED_TUNING >= {"zone_cross_secs", "zone_cross_floor", "zone_cross_stay_secs", "zone_cross_still_secs",
                                      "zone_circle_exit_m", "zone_circle_exit_secs", "zone_lock_warmup_secs"}
    assert not sextant.REMOVED_TUNING & set(sextant.TUNING_SPEC) and not sextant.REMOVED_TUNING & set(replay.ROOM_KEYS)
    health = (Path(sextant.__file__).parent / "frontend" / "sextant-health.js").read_text()
    assert not [k for k in sextant.REMOVED_TUNING if k in health]   # no label, group entry or replay key left on the Tuning page
    docs = (Path(sextant.__file__).parents[2] / "docs" / "tuning.md").read_text()
    assert "`zone_switch_secs`" in docs and not [k for k in sextant.REMOVED_TUNING if f"`{k}`" in docs]   # nor a row in the docs
