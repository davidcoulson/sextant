"""mmWave radars on the plan (radars.py, and the runtime in __init__).

The geometry and pairing are pure and tested directly; the cycle runs against
a stub Home Assistant (states, and the radar specs primed in the cache so no
registry is needed).
"""
import asyncio
import math
import time
import types

import pytest

import sextant
from sextant import radars
from sextant import storage as st
from sextant import ws
from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def state(value, unit=None):
    return types.SimpleNamespace(state=str(value), attributes={"unit_of_measurement": unit} if unit else {})


# --- units and discovery ---------------------------------------------------------

def test_lengths_in_any_unit_become_metres():
    assert radars.to_metres("39.37", "in") == 39.37 * 0.0254
    assert radars.to_metres("1500", "mm") == 1.5
    assert radars.to_metres("600", "cm") == 6.0
    assert radars.to_metres("unknown", "in") is None
    assert radars.to_metres("5", "lx") is None, "not a length"


def test_a_device_with_target_coordinates_is_a_radar_and_a_plain_sensor_is_not():
    ids = ["sensor.ep_target_1_x", "sensor.ep_target_1_y", "sensor.ep_target_1_speed", "binary_sensor.ep_target_1_active",
           "sensor.ep_target_2_x", "sensor.ep_target_2_y", "sensor.ep_target_3_x",      # target 3 has no y: not usable
           "number.ep_tracking_detection_range", "number.ep_installation_angle", "sensor.ep_illuminance"]
    spec = radars.device_spec(ids)
    assert [t["x"] for t in spec["targets"]] == ["sensor.ep_target_1_x", "sensor.ep_target_2_x"]
    assert spec["targets"][0]["active"] == "binary_sensor.ep_target_1_active" and spec["targets"][1]["active"] is None
    assert spec["range_entity"] == "number.ep_tracking_detection_range" and spec["angle_entity"] == "number.ep_installation_angle"
    assert radars.device_spec(["binary_sensor.kitchen_occupancy", "sensor.kitchen_temperature"]) is None


# --- reading targets ---------------------------------------------------------------

SPEC = {"targets": [{"x": "sensor.t1x", "y": "sensor.t1y", "speed": "sensor.t1s", "active": "binary_sensor.t1a"},
                    {"x": "sensor.t2x", "y": "sensor.t2y", "speed": None, "active": None}],
        "range_entity": "number.range", "angle_entity": None}


def test_targets_are_read_in_metres_and_the_empty_ones_skipped():
    states = {"sensor.t1x": state(-20, "in"), "sensor.t1y": state(80, "in"), "sensor.t1s": state(0, "mph"),
              "binary_sensor.t1a": state("on"), "sensor.t2x": state(0, "in"), "sensor.t2y": state(0, "in"),
              "number.range": state(600, "cm")}
    got = radars.read_targets(SPEC, states.get)
    assert len(got) == 1, "target 2 at the origin is the radar's 'none'"
    i, x, y, speed, z = got[0]
    assert i == 1 and abs(x + 0.508) < 1e-9 and abs(y - 2.032) < 1e-9 and speed == 0.0 and z is None
    states["binary_sensor.t1a"] = state("off")
    assert radars.read_targets(SPEC, states.get) == [], "inactive"
    states["binary_sensor.t1a"] = state("on")
    states["sensor.t1y"] = state(400, "in")      # 10 m: beyond a 6 m range
    assert radars.read_targets(SPEC, states.get) == []
    assert radars.radar_range_m(SPEC, states.get) == 6.0


# --- the plan ----------------------------------------------------------------------

def test_heading_turns_the_radar_frame_onto_the_plan():
    r = {"cords": {"x": 500.0, "y": 500.0}, "heading": 0.0}
    x, y = radars.to_plan(r, 0.0, 2.0, 100.0)
    assert (round(x), round(y)) == (500, 300), "facing up the plan: 2 m ahead is 200 px up"
    x, y = radars.to_plan({**r, "heading": 90.0}, 0.0, 2.0, 100.0)
    assert (round(x), round(y)) == (700, 500), "facing right"
    x, y = radars.to_plan(r, 1.0, 0.0, 100.0)
    assert (round(x), round(y)) == (600, 500), "positive x is to the right of the heading"
    x, y = radars.to_plan({**r, "flip": True}, 1.0, 0.0, 100.0)
    assert (round(x), round(y)) == (400, 500), "flipped: to the left"


def test_pairing_is_one_to_one_nearest_first_within_the_radius():
    targets = [("a", (0.0, 0.0)), ("b", (10.0, 0.0)), ("c", (50.0, 0.0))]
    things = [("phone", (1.0, 0.0)), ("watch", (2.0, 0.0)), ("cat", (11.0, 0.0))]
    pairs, free = radars.pair(targets, things, radius=5.0)
    assert pairs == {"a": "phone", "b": "cat"} and free == ["c"]


# --- the cycle ----------------------------------------------------------------------

def _hass(tmp_path, target_xy_in=(0.0, 39.37), active="on", speed_mph=0.0):
    hass = make_hass(tmp_path)
    layout = {"floor": [{"name": "Office Floor", "scale": 100.0, "receivers": [], "subzones": [],
                         "zones": [{"entity_id": "Office", "poly": True, "cords": [{"x": 0, "y": 0}, {"x": 1000, "y": 0}, {"x": 1000, "y": 1000}, {"x": 0, "y": 1000}]}],
                         "radars": [{"radar_id": "r1", "device_id": "dev1", "cords": {"x": 500.0, "y": 900.0}, "heading": 0.0}]}],
              "tuning": {"mmwave_verify_s": 0.0}}        # counted at once: the delay has tests of its own
    run(st.save_layout(hass, layout))
    states = {"sensor.t1x": state(target_xy_in[0], "in"), "sensor.t1y": state(target_xy_in[1], "in"),
              "sensor.t1s": state(speed_mph, "mph"), "binary_sensor.t1a": state(active)}
    hass.states = types.SimpleNamespace(get=states.get)
    sextant._radar_specs_cache.update(at=time.time(), specs={"dev1": {**SPEC, "range_entity": None, "name": "Office Presence"}})
    sextant._radar_frame.update(t=0.0, targets=[], claims={})
    sextant._radar_tracker = radars.Tracker()
    sextant._radar_pushed = None
    sextant._radar_still.clear(); sextant._radar_last_pin.clear()
    sextant._set_truth_marks([])   # as at a start with no pins
    sextant.apitricords = []
    return hass, states


def _thing(ent, raw, speed=0.0, robot=None, at=None):
    row = {"ent": ent, "floor": "Office Floor", "raw": list(raw), "cords": list(raw), "updated": at or time.time(), "speed": speed}
    if robot:
        row["robot"] = robot
    return row


def test_a_thing_near_a_target_claims_it_and_is_placed_on_it(tmp_path):
    hass, _ = _hass(tmp_path)                     # target 1 m ahead of the radar: (500, 800)
    sextant.apitricords = [_thing("phone", (560, 830)), _thing("watch", (900, 200))]
    run(sextant._radar_cycle(hass, st.get_layout(hass)))
    frame = sextant._radar_frame
    assert frame["targets"][0]["cords"] == [500.0, 800.0] and frame["targets"][0]["thing"] == "phone"
    claim = sextant._radar_claim("phone", "Office Floor", st.get_layout(hass))
    assert claim["cords"] == [500.0, 800.0]
    assert sextant._radar_claim("watch", "Office Floor", st.get_layout(hass)) is None
    assert sextant._radar_claim("phone", "Another Floor", st.get_layout(hass)) is None
    layout = st.get_layout(hass); layout["tuning"]["mmwave_fusion"] = False
    assert sextant._radar_claim("phone", "Office Floor", layout) is None, "fusion off"


def test_a_target_nobody_claims_is_counted_as_untracked(tmp_path):
    hass, _ = _hass(tmp_path)
    sextant.apitricords = [_thing("watch", (900, 200))]           # 7 m away: no claim
    written = {}
    orig = sextant.update_sextant_sensor_state
    sextant.update_sextant_sensor_state = lambda h, e, s, a=None: written.__setitem__(e, (s, a))
    try:
        run(sextant._radar_cycle(hass, st.get_layout(hass)))
    finally:
        sextant.update_sextant_sensor_state = orig
    count, attrs = written[sextant.UNTRACKED_ENTITY_ID]
    assert count == 1 and attrs["rooms"] == ["Office"] and attrs["targets"][0]["radar"] == "Office Presence"


def test_a_room_counts_the_targets_no_thing_claims_as_unknown(tmp_path):
    hass, _ = _hass(tmp_path)
    office = _rooms(hass)[("Office Floor", "Office")]
    sextant.apitricords = [_thing("watch", (900, 200))]           # 7 m away: no claim
    _written(hass)
    assert (office.calls[-1][1]["radar"], office.calls[-1][1]["unknown"]) == (1, 1)
    sextant.apitricords = [_thing("watch", (500, 810))]           # beside the target: its wearer
    _written(hass)
    assert (office.calls[-1][1]["radar"], office.calls[-1][1]["unknown"]) == (1, 0)
    hass.data["sextant_radar_rooms"] = {("Office Floor", "Office"): {"count": 1, "held": 0}}   # the presence sensor's say: someone, not who
    sextant._publish_rooms(hass)
    assert (office.calls[-1][1]["radar"], office.calls[-1][1]["unknown"]) == (1, 0)


def test_a_robot_claims_its_target_but_is_not_moved_by_it(tmp_path):
    hass, _ = _hass(tmp_path)
    sextant.apitricords = [_thing("vacuum_rocky", (500, 810), robot="vacuum.rocky")]
    run(sextant._radar_cycle(hass, st.get_layout(hass)))
    assert sextant._radar_frame["targets"][0]["thing"] == "vacuum_rocky", "not an untracked person"
    assert sextant._radar_claim("vacuum_rocky", "Office Floor", st.get_layout(hass)) is None


def _cycle(hass, layout, at):
    """One cycle at time ``at``, the phone having been heard in it (as it is
    every real cycle)."""
    sextant.apitricords = [_thing("phone", (520, 810), at=at)]
    sextant._radar_specs_cache["at"] = at      # the stub has no registry to refresh the radar list from
    run(sextant._radar_cycle(hass, layout, now=at))


def test_one_still_target_and_one_still_thing_become_a_pin_once(tmp_path, monkeypatch):
    hass, _ = _hass(tmp_path)
    samples = [{"t": time.time() - 10 * i, "floors": {"Office Floor": {}}} for i in range(5)]
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: samples if ent == "phone" else [])
    layout = st.get_layout(hass)
    t0 = time.time()
    _cycle(hass, layout, t0)                                           # starts the still clock
    _cycle(hass, layout, t0 + 30)                                      # not long enough
    assert run(st.load_truth(hass)).get("marks", []) == []
    _cycle(hass, layout, t0 + 61)
    marks = run(st.load_truth(hass))["marks"]
    assert len(marks) == 1 and marks[0]["entity"] == "phone" and marks[0]["source"] == "mmwave:Office Presence"
    assert (marks[0]["x"], marks[0]["y"]) == (500.0, 800.0)
    _cycle(hass, layout, t0 + 200)                                     # within the half hour
    assert len(run(st.load_truth(hass))["marks"]) == 1


_CONN = types.SimpleNamespace(send_result=lambda *args: None, send_error=lambda *args: None)


def _declined_pin(tmp_path, monkeypatch):
    """A phone still at a spot it was pinned at, with the half hour since that pin over (or Sextant reloaded):
    (hass, layout, when, how often the pin store was loaded since)."""
    hass, _ = _hass(tmp_path)
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    layout = st.get_layout(hass)
    t0 = time.time()
    _cycle(hass, layout, t0)
    _cycle(hass, layout, t0 + 61)
    assert len(run(st.load_truth(hass))["marks"]) == 1
    sextant._radar_last_pin.clear()
    loads = []

    async def load(hass, strict=False):
        loads.append(1)
        return await st.load_truth(hass, strict)

    monkeypatch.setattr(sextant, "load_truth", load)
    return hass, layout, t0 + 61, loads


@pytest.mark.parametrize("in_memory", [True, False], ids=["pins in memory", "memory out of step with the file"])
def test_a_declined_auto_pin_does_not_load_the_pin_store_on_every_radar_tick(tmp_path, monkeypatch, in_memory):
    hass, layout, t, loads = _declined_pin(tmp_path, monkeypatch)
    if not in_memory:
        sextant._truth_marks.clear()   # as after a start that could not read the file
    for n in range(1, 21):
        _cycle(hass, layout, t + 4 * n)
    assert len(loads) == (0 if in_memory else 1), "memory decides it; where it cannot, the file does, once"
    assert len(run(st.load_truth(hass))["marks"]) == 1, "within a metre of the last one: still declined"


@pytest.mark.parametrize("in_memory", [True, False], ids=["pins in memory", "memory out of step with the file"])
def test_a_declined_auto_pin_is_taken_once_the_pins_or_the_spot_allow_it(tmp_path, monkeypatch, in_memory):
    hass, layout, t, loads = _declined_pin(tmp_path, monkeypatch)
    if not in_memory:
        sextant._truth_marks.clear()
    _cycle(hass, layout, t + 4)
    assert len(run(st.load_truth(hass))["marks"]) == 1
    [old] = run(st.load_truth(hass))["marks"]
    run(ws.ws_truth_delete(hass, _CONN, {"id": 1, "type": "sextant/truth/delete", "mark_id": old["id"]}))   # in the Tune page
    _cycle(hass, layout, t + 8)
    [new] = run(st.load_truth(hass))["marks"]
    assert new["id"] != old["id"], "no pin within a metre any more"


def test_a_pin_deleted_while_a_radar_tick_arrives_does_not_cost_that_tick_its_pin(tmp_path, monkeypatch):
    """The Tune page holds the lock while it saves: the tick waits for it, as it did when it loaded the file itself."""
    hass, layout, t, loads = _declined_pin(tmp_path, monkeypatch)
    [old] = run(st.load_truth(hass))["marks"]

    async def scenario():
        lock, saving, go_on = asyncio.Lock(), asyncio.Event(), asyncio.Event()   # of this loop
        for module in (sextant, st, ws):
            monkeypatch.setattr(module, "TRUTH_LOCK", lock)

        async def slow(hass, data):
            saving.set()
            await go_on.wait()
            await st.save_truth(hass, data)

        monkeypatch.setattr(ws, "save_truth", slow)
        delete = asyncio.create_task(ws.ws_truth_delete(hass, _CONN, {"id": 1, "type": "sextant/truth/delete", "mark_id": old["id"]}))
        await saving.wait()
        sextant.apitricords = [_thing("phone", (520, 810), at=t + 4)]
        sextant._radar_specs_cache["at"] = t + 4
        tick = asyncio.create_task(sextant._radar_cycle(hass, layout, now=t + 4))   # the only one before the person gets up
        for _ in range(5):
            await asyncio.sleep(0)
        go_on.set()
        await asyncio.gather(delete, tick)

    run(scenario())
    [new] = run(st.load_truth(hass))["marks"]
    assert new["id"] != old["id"]


def test_a_declined_auto_pin_is_taken_once_the_person_sits_elsewhere(tmp_path, monkeypatch):
    hass, layout, t, loads = _declined_pin(tmp_path, monkeypatch)
    sextant._truth_marks.clear()                                       # so the decline is the one remembered from the file
    _cycle(hass, layout, t + 4)
    hass.states.get("sensor.t1y").state = str(39.37 * 3)               # 3 m ahead of the radar now: 2 m from the pin
    sextant.apitricords = [_thing("phone", (520, 610), at=t + 8)]
    sextant._radar_specs_cache["at"] = t + 8
    run(sextant._radar_cycle(hass, layout, now=t + 8))                 # starts the still clock again
    sextant.apitricords = [_thing("phone", (520, 610), at=t + 70)]
    sextant._radar_specs_cache["at"] = t + 70
    run(sextant._radar_cycle(hass, layout, now=t + 70))
    marks = run(st.load_truth(hass))["marks"]
    assert len(marks) == 2 and (marks[1]["x"], marks[1]["y"]) == (500.0, 600.0)


def test_a_moving_target_makes_no_pin(tmp_path, monkeypatch):
    hass, states = _hass(tmp_path, speed_mph=2.0)                      # the target is walking
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    t0 = time.time()
    for dt in (0, 70, 140):
        _cycle(hass, st.get_layout(hass), t0 + dt)
    assert run(st.load_truth(hass)).get("marks", []) == []


# --- mounting height and the room limit -------------------------------------------

def test_the_mounting_height_turns_the_slant_into_floor_distance():
    assert radars.floor_factor(0.0, 3.0, None) == 1.0, "unset: as reported"
    assert radars.floor_factor(0.0, 3.0, 0.9) == 1.0, "no higher than a chest"
    k = radars.floor_factor(0.0, 3.1623, 2.0)                    # 2 m up, 1 m above a chest
    assert abs(3.1623 * k - 3.0) < 1e-3
    assert radars.floor_factor(0.0, 0.8, 2.0) == 0.0, "closer than the height difference: under the sensor"
    x, y = radars.to_plan({"cords": {"x": 0.0, "y": 0.0}, "heading": 180.0, "height_m": 2.0}, 0.0, 3.1623, 100.0)
    assert (round(x), round(y)) == (0, 300), "facing down the plan, 3 m out across the floor"
    assert abs(radars.floor_range_m(3.5, 2.0) - 3.354) < 1e-3


def _two_rooms(tmp_path, room=None, target_in=(0.0, 196.85)):
    """An Office above a Hall; the radar is in the Hall at (500, 900) facing
    up, and its target is ``target_in`` inches ahead (5 m: in the Office)."""
    hass, states = _hass(tmp_path, target_xy_in=target_in)
    layout = st.get_layout(hass)
    fl = layout["floor"][0]
    fl["zones"] = [
        {"entity_id": "Office", "poly": True, "cords": [{"x": 0, "y": 0}, {"x": 1000, "y": 0}, {"x": 1000, "y": 500}, {"x": 0, "y": 500}]},
        {"entity_id": "Hall", "poly": True, "cords": [{"x": 0, "y": 500}, {"x": 1000, "y": 500}, {"x": 1000, "y": 1000}, {"x": 0, "y": 1000}]},
    ]
    if room is not None:
        fl["radars"][0]["room"] = room
    run(st.save_layout(hass, layout))
    return hass


def _untracked(hass):
    written = {}
    orig = sextant.update_sextant_sensor_state
    sextant.update_sextant_sensor_state = lambda h, e, s, a=None: written.__setitem__(e, (s, a))
    try:
        run(sextant._radar_cycle(hass, st.get_layout(hass)))
    finally:
        sextant.update_sextant_sensor_state = orig
    return written[sextant.UNTRACKED_ENTITY_ID][0]


def test_a_target_through_the_wall_is_not_counted(tmp_path):
    hass = _two_rooms(tmp_path)
    assert _untracked(hass) == 0, "the radar is in the Hall; the target is in the Office"
    assert sextant._radar_frame["targets"] == []


def test_a_target_in_its_own_room_is_counted(tmp_path):
    hass = _two_rooms(tmp_path, target_in=(0.0, 78.74))            # 2 m ahead: still the Hall
    assert _untracked(hass) == 1


def test_the_limit_can_be_another_room_or_none(tmp_path):
    assert _untracked(_two_rooms(tmp_path, room="*")) == 1
    assert _untracked(_two_rooms(tmp_path, room="Office")) == 1
    assert _untracked(_two_rooms(tmp_path, room="Hall")) == 0


def test_a_sensor_on_the_wall_belongs_to_the_room_beside_it(tmp_path):
    hass = _two_rooms(tmp_path)
    layout = st.get_layout(hass)
    fl = layout["floor"][0]
    radar = {**fl["radars"][0], "cords": {"x": 500.0, "y": 1030.0}}  # 0.3 m outside the Hall's bottom wall
    assert sextant._radar_room(hass, layout, fl, radar)[0] == "Hall"
    far = {**radar, "cords": {"x": 500.0, "y": 1100.0}}              # 1 m out: no room
    assert sextant._radar_room(hass, layout, fl, far) == (None, None)


def test_an_object_on_the_desk_does_not_claim_the_person_at_it(tmp_path):
    hass, _ = _hass(tmp_path)                     # target 1 m ahead of the radar: (500, 800)
    layout = st.get_layout(hass)
    layout["thing_classes"] = {"airpods_case": "headphones", "tile": "tag", "phone": "phone"}
    run(st.save_layout(hass, layout))
    sextant.apitricords = [_thing("airpods_case", (505, 805)), _thing("tile", (495, 810)), _thing("phone", (560, 880))]
    run(sextant._radar_cycle(hass, st.get_layout(hass)))
    assert sextant._radar_frame["targets"][0]["thing"] == "phone", "the phone, not the nearer case or tag"
    sextant.apitricords = [_thing("airpods_case", (505, 805))]
    run(sextant._radar_cycle(hass, st.get_layout(hass)))
    assert sextant._radar_frame["targets"][0]["thing"] is None, "a case alone leaves the person untracked"
    sextant.apitricords = [_thing("unclassed", (505, 805))]
    run(sextant._radar_cycle(hass, st.get_layout(hass)))
    assert sextant._radar_frame["targets"][0]["thing"] == "unclassed", "no class: usually a phone nobody classed"


# --- 3D radars and the ceiling -----------------------------------------------------

def test_a_3d_radar_reports_z_and_more_than_three_targets():
    ids = [f"sensor.ld_target_{n}_{a}" for n in (1, 4) for a in ("x", "y", "z")]
    spec = radars.device_spec(ids)
    assert [t["z"] for t in spec["targets"]] == ["sensor.ld_target_1_z", "sensor.ld_target_4_z"] and spec["has_z"]
    assert not radars.device_spec(["sensor.ep_target_1_x", "sensor.ep_target_1_y"])["has_z"]
    spec3 = {"targets": [{"x": "sensor.x", "y": "sensor.y", "z": "sensor.z", "speed": None, "active": None}], "range_entity": None}
    states = {"sensor.x": state(500, "mm"), "sensor.y": state(1500, "mm"), "sensor.z": state(-1800, "mm")}
    [(i, x, y, _speed, z)] = radars.read_targets(spec3, states.get)
    assert (i, x, y, z) == (1, 0.5, 1.5, -1.8)


def test_only_a_2d_radar_on_the_wall_is_slant_corrected():
    wall = {"cords": {"x": 0.0, "y": 0.0}, "heading": 90.0, "height_m": 2.0}
    assert radars.to_plan(wall, 0.0, 3.0, 100.0)[0] < 300, "2D on the wall: the slant is shortened"
    assert radars.to_plan(wall, 0.0, 3.0, 100.0, z_m=0.5) == pytest.approx((300.0, 0.0)), "3D: x/y are across the floor already"
    ceiling = {**wall, "mount": "ceiling", "height_m": 3.0}
    assert radars.to_plan(ceiling, 1.0, 2.0, 100.0) == pytest.approx((200.0, 100.0)), "ceiling: offsets from the point below, as reported"


def test_a_3d_target_has_a_height_and_a_posture():
    wall = {"height_m": 1.8}
    assert radars.target_height_m(wall, -0.6) == pytest.approx(1.2), "on the wall z is up from the sensor"
    ceiling = {"mount": "ceiling", "height_m": 3.0}
    assert radars.target_height_m(ceiling, -1.8) == pytest.approx(1.2) and radars.target_height_m(ceiling, 1.8) == pytest.approx(1.2), "down from it, either sign"
    assert radars.target_height_m({**ceiling, "z_ref": "floor"}, 0.9) == 0.9
    assert radars.target_height_m({"mount": "ceiling"}, 1.8) is None, "from the sensor needs its height"
    assert radars.target_height_m(ceiling, None) is None
    assert [radars.posture(h) for h in (0.3, 0.9, 1.3, None)] == ["lying", "sitting", "standing", None]


def test_a_ceiling_radar_covers_a_circle_below_it():
    ceiling = {"mount": "ceiling", "height_m": 3.0}
    # 2 m above a chest, a ±60° cone reaches 3.46 m out; a 6 m range more than that.
    assert abs(radars.floor_reach_m(ceiling, 6.0) - 2.0 * math.tan(math.radians(60))) < 1e-9
    assert abs(radars.floor_reach_m(ceiling, 2.5) - 1.5) < 1e-9, "a short range stops sooner"
    assert radars.floor_reach_m({"height_m": 2.0}, 6.0) == radars.floor_range_m(6.0, 2.0), "on the wall: as before"


# --- one person, two radars ----------------------------------------------------------

def test_two_radars_seeing_one_person_are_one_target():
    got = radars.merge([("a1", "A", (0.0, 0.0)), ("b1", "B", (0.5, 0.0))], radius=0.8)
    assert got == [["a1", "b1"]]


def test_two_people_seen_by_one_radar_stay_two_however_close():
    got = radars.merge([("a1", "A", (0.0, 0.0)), ("a2", "A", (0.3, 0.0))], radius=0.8)
    assert sorted(got) == [["a1"], ["a2"]]


def test_three_radars_and_two_people():
    targets = [("a1", "A", (0.0, 0.0)), ("b1", "B", (0.2, 0.0)), ("c1", "C", (0.1, 0.3)),
               ("a2", "A", (5.0, 0.0)), ("b2", "B", (5.3, 0.0))]
    got = sorted(sorted(c) for c in radars.merge(targets, radius=0.8))
    assert got == [["a1", "b1", "c1"], ["a2", "b2"]]


def test_targets_just_beyond_the_radius_are_not_merged():
    assert len(radars.merge([("a1", "A", (0.0, 0.0)), ("b1", "B", (0.81, 0.0))], radius=0.8)) == 2


def test_a_person_between_two_others_joins_the_nearer():
    # B's target is 0.5 from A's and 0.6 from C's; A and C (1.1 apart) can't both be the same person as B.
    got = radars.merge([("a1", "A", (0.0, 0.0)), ("b1", "B", (0.5, 0.0)), ("c1", "C", (1.1, 0.0))], radius=0.8)
    assert sorted(sorted(c) for c in got) == [["a1", "b1"], ["c1"]]


SPEC2 = {"targets": [{"x": "sensor.u1x", "y": "sensor.u1y", "speed": None, "active": None},
                     {"x": "sensor.u2x", "y": "sensor.u2y", "speed": None, "active": None}],
         "range_entity": None, "name": "Corner Presence"}


def _two_radars(tmp_path, second=None):
    """The office radar (1 m ahead of it: (500, 800)) and a second one in the
    corner at (100, 500) facing right, seeing the same person from 5 m."""
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["floor"][0]["radars"].append({"radar_id": "r2", "device_id": "dev2", "cords": {"x": 100.0, "y": 500.0}, "heading": 90.0})
    run(st.save_layout(hass, layout))
    states.update({"sensor.u1x": state(3.2, "m"), "sensor.u1y": state(4.0, "m")})     # (500, 820)
    if second:
        states.update({"sensor.u2x": state(second[0], "m"), "sensor.u2y": state(second[1], "m")})
    sextant._radar_specs_cache["specs"]["dev2"] = SPEC2
    return hass, states


def _written(hass, at=None):
    written = {}
    orig = sextant.update_sextant_sensor_state
    sextant.update_sextant_sensor_state = lambda h, e, s, a=None: written.__setitem__(e, (s, a))
    try:
        if at is not None:
            sextant._radar_specs_cache["at"] = at
        run(sextant._radar_cycle(hass, st.get_layout(hass), now=at))
    finally:
        sextant.update_sextant_sensor_state = orig
    return written


def test_one_person_seen_by_two_radars_counts_once(tmp_path):
    hass, _ = _two_radars(tmp_path)
    sextant.apitricords = [_thing("watch", (900, 200))]
    count, attrs = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
    assert count == 1 and attrs["targets"][0]["radar"] == "Office Presence, Corner Presence"
    [t] = sextant._radar_frame["targets"]
    assert t["cords"] == [500.0, 810.0] and t["radars"] == ["r1", "r2"], "at the mean of the two"


def test_a_person_seen_by_two_radars_is_claimed_once(tmp_path):
    hass, _ = _two_radars(tmp_path)
    sextant.apitricords = [_thing("phone", (520, 815))]
    count, _attrs = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
    assert count == 0 and sextant._radar_frame["targets"][0]["thing"] == "phone"


def test_two_overlapping_radars_still_take_a_pin(tmp_path, monkeypatch):
    hass, _ = _two_radars(tmp_path)
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    t0 = time.time()
    for dt in (0, 61):
        sextant.apitricords = [_thing("phone", (520, 815), at=t0 + dt)]
        _written(hass, at=t0 + dt)
    marks = run(st.load_truth(hass))["marks"]
    assert len(marks) == 1 and marks[0]["source"] == "mmwave:Office Presence+Corner Presence"


def test_no_pin_when_one_of_the_radars_sees_someone_else_too(tmp_path, monkeypatch):
    hass, _ = _two_radars(tmp_path, second=(0.0, 1.5))                # a second person, 1.5 m in front of the corner radar
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    t0 = time.time()
    for dt in (0, 61):
        sextant.apitricords = [_thing("phone", (520, 815), at=t0 + dt)]
        _written(hass, at=t0 + dt)
    assert run(st.load_truth(hass)).get("marks", []) == []


def test_someone_right_below_a_ceiling_3d_sensor_is_a_target():
    spec3 = {"targets": [{"x": "sensor.x", "y": "sensor.y", "z": "sensor.z", "speed": None, "active": None}], "range_entity": None}
    states = {"sensor.x": state(0, "m"), "sensor.y": state(0, "m"), "sensor.z": state(-1.8, "m")}
    assert [(i, x, y, z) for i, x, y, _s, z in radars.read_targets(spec3, states.get)] == [(1, 0.0, 0.0, -1.8)]
    states["sensor.z"] = state(0, "m")
    assert radars.read_targets(spec3, states.get) == [], "all zero is still 'none'"


def test_no_pin_when_the_sensor_also_sees_someone_through_the_wall(tmp_path, monkeypatch):
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    # Make the office room end 1.5 m in front of the sensor, and put a second person 3 m out, beyond it.
    layout["floor"][0]["zones"][0]["cords"] = [{"x": 0, "y": 750}, {"x": 1000, "y": 750}, {"x": 1000, "y": 1000}, {"x": 0, "y": 1000}]
    run(st.save_layout(hass, layout))
    states.update({"sensor.t2x": state(0, "in"), "sensor.t2y": state(118.1, "in")})
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    t0 = time.time()
    for dt in (0, 61):
        _cycle(hass, st.get_layout(hass), t0 + dt)
    assert [t["cords"] for t in sextant._radar_frame["targets"]] == [[500.0, 800.0]], "the one through the wall isn't counted"
    assert run(st.load_truth(hass)).get("marks", []) == [], "but the sensor saw two people: no pin"


def test_a_3d_sensor_whose_z_drops_out_keeps_its_positions():
    wall = {"cords": {"x": 0.0, "y": 0.0}, "heading": 90.0, "height_m": 3.0}
    assert radars.to_plan(wall, 0.0, 2.0, 100.0, z_m=None, three_d=True) == pytest.approx((200.0, 0.0)), \
        "the device is 3D: x/y are across the floor whether or not this z came through"
    assert radars.to_plan(wall, 0.0, 2.0, 100.0)[0] < 200.0, "a 2D sensor's are still a slant"


def test_two_people_either_side_of_a_wall_are_not_merged():
    got = radars.merge([("a1", "A", (0.0, 0.0), "Office"), ("b1", "B", (0.7, 0.0), "Den")], radius=0.8)
    assert sorted(got) == [["a1"], ["b1"]]
    assert radars.merge([("a1", "A", (0.0, 0.0), "Office"), ("b1", "B", (0.7, 0.0), "Office")], radius=0.8) == [["a1", "b1"]]
    assert radars.merge([("a1", "A", (0.0, 0.0), "Office"), ("b1", "B", (0.7, 0.0), None)], radius=0.8) == [["a1", "b1"]], \
        "a sensor with no room limit can be the same person as one with"


def test_adjacent_rooms_two_people_two_targets_one_untracked(tmp_path):
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    fl = layout["floor"][0]
    # Office is the bottom half (y 500-1000); the Den above it shares the wall at y = 500.
    fl["zones"] = [{"entity_id": "Office", "poly": True, "cords": [{"x": 0, "y": 500}, {"x": 1000, "y": 500}, {"x": 1000, "y": 1000}, {"x": 0, "y": 1000}]},
                   {"entity_id": "Den", "poly": True, "cords": [{"x": 0, "y": 0}, {"x": 1000, "y": 0}, {"x": 1000, "y": 500}, {"x": 0, "y": 500}]}]
    fl["radars"][0]["room"] = "Office"
    fl["radars"].append({"radar_id": "r2", "device_id": "dev2", "cords": {"x": 500.0, "y": 100.0}, "heading": 180.0, "room": "Den"})
    run(st.save_layout(hass, layout))
    sextant._radar_specs_cache["specs"]["dev2"] = SPEC2
    # Office sensor at (500, 900) sees someone 3.65 m ahead: (500, 535). Den sensor at (500, 100) facing down sees someone 3.65 m ahead: (500, 465).
    states.update({"sensor.t1x": state(0, "in"), "sensor.t1y": state(3.65 / 0.0254, "in"),
                   "sensor.u1x": state(0.0, "m"), "sensor.u1y": state(3.65, "m")})
    sextant.apitricords = [_thing("phone", (500, 540))]
    count, _attrs = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
    assert len(sextant._radar_frame["targets"]) == 2 and count == 1


@pytest.mark.parametrize("merged", [False, True])
def test_unnamed_radars_publish_counts_and_take_auto_pins(tmp_path, monkeypatch, merged):
    hass, _ = _two_radars(tmp_path) if merged else _hass(tmp_path)
    specs = sextant._radar_specs_cache["specs"]
    specs["dev1"] = {**specs["dev1"], "name": None}
    expected = "dev1, Corner Presence" if merged else "dev1"
    count, attrs = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
    assert count == 1 and attrs["targets"][0]["radar"] == expected
    monkeypatch.setattr(sextant._truth_buffer, "samples", lambda ent, since=None, floor=None: [{"t": 0, "floors": {}}] * 5)
    t0 = time.time()
    for dt in (0, 61):
        sextant.apitricords = [_thing("phone", (520, 815), at=t0 + dt)]
        _written(hass, at=t0 + dt)
    [mark] = run(st.load_truth(hass))["marks"]
    assert mark["source"] == "mmwave:" + expected.replace(", ", "+")


def test_radar_discovery_names_an_unnamed_device_by_id(tmp_path, monkeypatch):
    hass = make_hass(tmp_path)
    entries = [types.SimpleNamespace(device_id="dev1", disabled_by=None, entity_id=e)
               for e in ("sensor.test_target_1_x", "sensor.test_target_1_y")]
    monkeypatch.setattr(sextant.er, "async_get", lambda h: types.SimpleNamespace(entities=dict(enumerate(entries))))
    device = types.SimpleNamespace(name_by_user=None, name=None, model=None, area_id=None)
    monkeypatch.setattr(sextant.dr, "async_get", lambda h: types.SimpleNamespace(async_get=lambda dev: device))
    specs = sextant._radar_specs(hass, now=sextant._radar_specs_cache["at"] + sextant.RADAR_SPECS_TTL_S + 1)
    assert specs["dev1"]["name"] == "dev1"
    assert specs["dev1"]["macs"] == []


def test_radar_discovery_lists_every_mac_for_the_find_box(tmp_path, monkeypatch):
    hass = make_hass(tmp_path)
    entries = [types.SimpleNamespace(device_id="dev1", disabled_by=None, entity_id=e)
               for e in ("sensor.test_target_1_x", "sensor.test_target_1_y")]
    monkeypatch.setattr(sextant.er, "async_get", lambda h: types.SimpleNamespace(entities=dict(enumerate(entries))))
    device = types.SimpleNamespace(name_by_user=None, name="R_PRO-1", model=None, area_id=None, connections={
        ("mac", "aa:bb:cc:dd:ee:02"), ("bluetooth", "aa:bb:cc:dd:ee:01"), ("zigbee", "00:11")})
    monkeypatch.setattr(sextant.dr, "async_get", lambda h: types.SimpleNamespace(async_get=lambda dev: device))
    specs = sextant._radar_specs(hass, now=sextant._radar_specs_cache["at"] + sextant.RADAR_SPECS_TTL_S + 1)
    assert specs["dev1"]["macs"] == ["aa:bb:cc:dd:ee:01", "aa:bb:cc:dd:ee:02"]


@pytest.mark.parametrize("z_state", [None, "unavailable", "unknown"])
def test_active_target_below_sensor_survives_unknown_z(z_state):
    target = {"x": "sensor.x", "y": "sensor.y", "z": "sensor.z", "active": "binary_sensor.active"}
    spec = {"targets": [target]}
    states = {"sensor.x": state(0, "m"), "sensor.y": state(0, "m"), "binary_sensor.active": state("on")}
    if z_state is not None:
        states["sensor.z"] = state(z_state, "m")
    assert radars.read_targets(spec, states.get) == [(1, 0.0, 0.0, None, None)]
    for active in ("off", "unknown", "unavailable"):
        states["binary_sensor.active"] = state(active)
        assert radars.read_targets(spec, states.get) == []
    states["binary_sensor.active"] = state("on")
    assert radars.read_targets({"targets": [{**target, "active": None}]}, states.get) == []
    states["sensor.x"] = state("unavailable", "m")
    assert radars.read_targets(spec, states.get) == []
    states["sensor.x"] = state(0, "m")
    states["sensor.z"] = state(0, "m")
    assert radars.read_targets(spec, states.get) == [], "explicitly active all-zero is still empty"
    states["sensor.z"] = state(-1.8, "m")
    assert radars.read_targets(spec, states.get) == [(1, 0.0, 0.0, None, -1.8)]


def test_ceiling_target_keeps_count_and_claim_during_z_dropout_and_recovers(tmp_path):
    hass, states = _hass(tmp_path, target_xy_in=(0, 0))
    spec = sextant._radar_specs_cache["specs"]["dev1"]
    spec["targets"] = [{**spec["targets"][0], "z": "sensor.z"}]
    spec["has_z"] = True
    layout = st.get_layout(hass)
    layout["floor"][0]["radars"][0].update(mount="ceiling", height_m=3)
    run(st.save_layout(hass, layout))
    for z, height, posture in [(-1.8, 1.2, "standing"), ("unavailable", None, None), (-2.1, 0.9, "sitting")]:
        states["sensor.z"] = state(z, "m")
        count, _ = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
        assert count == 1
        [target] = sextant._radar_frame["targets"]
        assert target["cords"] == [500.0, 900.0]
        assert target["height_m"] == height and target["posture"] == posture
        sextant.apitricords = [_thing("phone", (500, 900))]
        count, _ = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
        assert count == 0 and sextant._radar_frame["claims"]["phone"]["cords"] == [500.0, 900.0]
        sextant.apitricords = []
    states["binary_sensor.t1a"] = state("off")
    count, attrs = _written(hass)[sextant.UNTRACKED_ENTITY_ID]
    assert count == 1 and attrs["targets"][0]["held"] is True, "lost by the sensor: held where it was"
    assert _written(hass, at=time.time() + 11.0)[sextant.UNTRACKED_ENTITY_ID][0] == 0, "and gone after mmwave_hold_s"


# --- tracks ------------------------------------------------------------------------

SCALES = {"F": 100.0}


def _t(x, y, speed=0.0, room="Office"):
    return {"floor": "F", "cords": [x, y], "speed": speed, "room": room, "thing": None}


def test_a_track_is_new_until_seen_for_verify_s_then_live():
    tr = radars.Tracker(verify_s=2.0, hold_s=10.0)
    [a] = tr.update([_t(500, 800)], 0.0, SCALES)
    assert a["id"] == 1 and a["state"] == "new" and a["cords"] == [500, 800]
    [a] = tr.update([_t(502, 801)], 1.0, SCALES)
    assert a["state"] == "new"
    [a] = tr.update([_t(503, 802)], 2.0, SCALES)
    assert a["id"] == 1 and a["state"] == "live"


def test_verify_s_zero_counts_a_target_at_once():
    [a] = radars.Tracker(verify_s=0.0).update([_t(500, 800)], 0.0, SCALES)
    assert a["state"] == "live"


def test_jitter_is_smoothed_and_a_walk_is_followed():
    tr = radars.Tracker(verify_s=0.0)
    tr.update([_t(500, 800)], 0.0, SCALES)
    [a] = tr.update([_t(510, 800)], 0.5, SCALES)
    assert a["cords"] == [503.0, 800.0], "a 10 cm step: 30 % of it"
    [a] = tr.update([_t(603, 800)], 1.0, SCALES)
    assert a["cords"] == [573.0, 800.0], "a metre's step: 70 % of it"


def test_a_target_beyond_reach_is_someone_else():
    tr = radars.Tracker(verify_s=0.0, hold_s=10.0, jump_m=1.5)
    tr.update([_t(500, 800)], 0.0, SCALES)
    got = tr.update([_t(500, 500)], 0.5, SCALES)          # 3 m in half a second
    assert [(t["id"], t["state"]) for t in got] == [(1, "held"), (2, "live")]
    got = tr.update([_t(500, 500, speed=1.0)], 1.0, SCALES)
    assert [t["id"] for t in got] == [1, 2]


def test_a_lost_track_is_held_then_dropped_and_resumes_if_found_in_time():
    tr = radars.Tracker(verify_s=0.0, hold_s=10.0)
    tr.update([_t(500, 800)], 0.0, SCALES)
    [a] = tr.update([], 3.0, SCALES)
    assert a["id"] == 1 and a["state"] == "held" and a["cords"] == [500, 800]
    [a] = tr.update([_t(540, 790)], 6.0, SCALES)
    assert a["id"] == 1 and a["state"] == "live" and a["cords"] == [540, 790], "snaps back onto the target"
    tr.update([], 7.0, SCALES)
    assert tr.update([], 17.5, SCALES) == []


def test_an_unverified_track_that_vanishes_is_dropped_at_once():
    tr = radars.Tracker(verify_s=2.0, hold_s=10.0)
    tr.update([_t(500, 800)], 0.0, SCALES)
    assert tr.update([], 0.5, SCALES) == []


def test_a_room_with_its_own_hold_keeps_the_track_longer():
    tr = radars.Tracker(verify_s=0.0, hold_s=10.0)
    tr.update([_t(500, 800, room="Bedroom")], 0.0, SCALES)
    holds = {("F", "Bedroom"): 600.0}
    [a] = tr.update([], 300.0, SCALES, holds)
    assert a["state"] == "held" and a["room"] == "Bedroom"
    assert tr.update([], 601.0, SCALES, holds) == []


def test_two_people_keep_their_own_tracks():
    tr = radars.Tracker(verify_s=0.0)
    tr.update([_t(500, 800), _t(200, 300)], 0.0, SCALES)
    got = tr.update([_t(190, 310), _t(520, 790)], 0.5, SCALES)
    assert sorted((t["id"], t["cords"][0] > 400) for t in got) == [(1, True), (2, False)]


def test_a_track_follows_a_slot_change():
    tr = radars.Tracker(verify_s=0.0)
    tr.update([{**_t(500, 800), "index": 1}], 0.0, SCALES)
    [a] = tr.update([{**_t(505, 800), "index": 2}], 0.5, SCALES)
    assert a["id"] == 1 and a["index"] == 2


# --- tracks in the cycle: no-go areas, the rooms, the push ------------------------

class _RoomSensor:
    def __init__(self):
        self.calls = []

    def set_occupancy(self, is_on, attrs):
        self.calls.append((is_on, attrs))


def _rooms(hass):
    """Stub room sensors for every room on the plan, as the platform caches them."""
    from sextant import rooms as rooms_mod
    hass.data["sextant_room_keys"] = rooms_mod.room_keys(st.get_layout(hass))
    hass.data["sextant_room_sensors"] = {(k["floor"], k["room"]): _RoomSensor() for k in hass.data["sextant_room_keys"]}
    return hass.data["sextant_room_sensors"]


def test_a_target_in_a_no_go_area_is_not_a_target(tmp_path):
    hass, _ = _hass(tmp_path)                                    # the target: (500, 800)
    layout = st.get_layout(hass)
    layout["floor"][0]["zones"].append({"entity_id": "Stairwell", "no_go": True, "poly": True,
                                        "cords": [{"x": 400, "y": 700}, {"x": 600, "y": 700}, {"x": 600, "y": 900}, {"x": 400, "y": 900}]})
    run(st.save_layout(hass, layout))
    assert _written(hass)[sextant.UNTRACKED_ENTITY_ID][0] == 0 and sextant._radar_frame["targets"] == []


def test_a_room_turns_on_for_a_track_and_off_after_the_hold(tmp_path):
    hass, states = _hass(tmp_path)
    office = _rooms(hass)[("Office Floor", "Office")]
    at = time.time()
    _written(hass, at=at)
    is_on, attrs = office.calls[-1]
    assert is_on is True and attrs["radar"] == 1 and attrs["held"] is False
    assert attrs["count"] == 0 and attrs["people"] == [] and attrs["room"] == "Office" and attrs["floor"] == "Office Floor"
    states["binary_sensor.t1a"] = state("off")
    _written(hass, at=at + 1.0)
    assert office.calls[-1][0] is True and office.calls[-1][1]["held"] is True, "lost by the sensor: on through the hold"
    _written(hass, at=at + 11.0)
    assert office.calls[-1][0] is False and office.calls[-1][1]["radar"] == 0


def test_a_track_a_pets_tag_claims_keeps_the_people_sensor_off(tmp_path):
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["thing_classes"] = {"willow": "cat", "phone": "phone"}
    run(st.save_layout(hass, layout))
    key = ("Office Floor", "Office")
    office = _rooms(hass)[key]
    people = _RoomSensor()
    hass.data["sextant_room_people"] = {key: people}
    at = time.time()
    sextant.apitricords = [_thing("willow", (500, 810))]          # the cat on the track
    _written(hass, at=at)
    assert office.calls[-1][0] is True and office.calls[-1][1]["radar"] == 1, "the room sensor counts the cat"
    assert people.calls[-1][0] is False and "radar" not in people.calls[-1][1]["sources"]
    states["binary_sensor.t1a"] = state("off")                     # the radar loses her and her fix moves off
    sextant.apitricords = []
    _written(hass, at=at + 1.0)
    assert office.calls[-1][1]["held"] is True and people.calls[-1][0] is False, "a held track keeps its pet claim"
    assert office.calls[-1][1]["unknown"] == 0, "and is not a stranger"
    states["binary_sensor.t1a"] = state("on")
    sextant.apitricords = [_thing("phone", (500, 810))]           # a person on the track
    _written(hass, at=at + 2.0)
    assert people.calls[-1][0] is True and "radar" in people.calls[-1][1]["sources"]


def test_a_rooms_own_hold_outlasts_the_tuning(tmp_path):
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["floor"][0]["zones"][0]["hold_s"] = 600
    run(st.save_layout(hass, layout))
    office = _rooms(hass)[("Office Floor", "Office")]
    at = time.time()
    _written(hass, at=at)
    states["binary_sensor.t1a"] = state("off")
    _written(hass, at=at + 300.0)
    assert office.calls[-1][0] is True and office.calls[-1][1]["held"] is True
    _written(hass, at=at + 601.0)
    assert office.calls[-1][0] is False


def test_rooms_off_leaves_the_radar_out_of_the_rooms(tmp_path):
    hass, _ = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["tuning"]["mmwave_rooms"] = False
    run(st.save_layout(hass, layout))
    office = _rooms(hass)[("Office Floor", "Office")]
    assert _written(hass)[sextant.UNTRACKED_ENTITY_ID][0] == 1, "still counted"
    assert all(not is_on for is_on, _a in office.calls)


def test_a_new_track_is_drawn_but_not_counted_until_verified(tmp_path):
    hass, _ = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["tuning"]["mmwave_verify_s"] = 2.0
    run(st.save_layout(hass, layout))
    office = _rooms(hass)[("Office Floor", "Office")]
    at = time.time()
    assert _written(hass, at=at)[sextant.UNTRACKED_ENTITY_ID][0] == 0
    assert sextant._radar_frame["targets"][0]["state"] == "new" and not any(is_on for is_on, _a in office.calls)
    assert _written(hass, at=at + 2.0)[sextant.UNTRACKED_ENTITY_ID][0] == 1
    assert sextant._radar_frame["targets"][0]["state"] == "live" and office.calls[-1][0] is True


def test_the_things_answer_and_the_radars_combine(tmp_path):
    hass, _ = _hass(tmp_path)
    office = _rooms(hass)[("Office Floor", "Office")]
    by_things = {"room": "Office", "floor": "Office Floor", "area_id": None, "floor_id": None, "count": 1,
                 "people": ["Ada"], "pets": [], "things": ["Ada's phone"], "spots": [], "presence": "here"}
    hass.data["sextant_room_answers"] = {("Office Floor", "Office"): (True, by_things)}
    sextant._publish_rooms(hass)
    assert office.calls[-1][0] is True and {k: v for k, v in office.calls[-1][1].items() if k in {**by_things, "radar": 0, "held": False}} == {**by_things, "radar": 0, "held": False}
    hass.data["sextant_radar_rooms"] = {("Office Floor", "Office"): {"count": 1, "held": 1}}
    sextant._publish_rooms(hass)
    assert office.calls[-1][0] is True and office.calls[-1][1]["held"] is False, "on by the things: the hold is beside the point"
    hass.data["sextant_room_answers"] = {}
    sextant._publish_rooms(hass)
    is_on, attrs = office.calls[-1]
    assert is_on is True and attrs["held"] is True and attrs["count"] == 0 and attrs["people"] == []


def test_tracks_are_pushed_to_subscribers_only_when_they_change(tmp_path):
    from homeassistant.helpers.dispatcher import async_dispatcher_connect
    hass, states = _hass(tmp_path)
    got = []
    async_dispatcher_connect(hass, sextant.SIGNAL_BPS_UPDATE, got.append)
    at = time.time()
    _written(hass, at=at)
    _written(hass, at=at + 0.5)
    assert len(got) == 1 and got[0]["radar"] is True and got[0]["radar_targets"][0]["id"] == 1
    states["sensor.t1y"] = state(78.74, "in")
    _written(hass, at=at + 1.0)
    assert len(got) == 2 and got[1]["radar_targets"][0]["id"] == 1 and got[1]["radar_targets"][0]["cords"][1] < 800
    states["binary_sensor.t1a"] = state("off")
    _written(hass, at=at + 1.5)
    assert len(got) == 3 and got[2]["radar_targets"][0]["state"] == "held"


def test_a_rooms_presence_sensor_fills_it_and_holds_after_it_goes_off():
    """The theater: the tracking radar loses a still audience, the LD2412 does not."""
    key, last = ("Basement", "Home Theater"), {}
    assert radars.presence_rooms({}, {key: True}, last, 100.0) == {key: {"count": 1, "held": 0}}
    assert radars.presence_rooms({}, {key: False}, last, 105.0, hold_s=10.0) == {key: {"count": 1, "held": 1}}
    assert radars.presence_rooms({}, {key: False}, last, 400.0, {key: 600.0}, 10.0) == {key: {"count": 1, "held": 1}}  # the room's own hold
    assert radars.presence_rooms({}, {key: False}, last, 800.0, {key: 600.0}, 10.0) == {} and last == {}


def test_a_presence_sensor_never_changes_a_count_the_tracks_made_or_a_room_never_on():
    key = ("Basement", "Home Theater")
    two = {key: {"count": 2, "held": 0}}
    assert radars.presence_rooms(two, {key: True}, {}, 100.0) == two
    assert radars.presence_rooms({}, {key: False}, {}, 100.0) == {}
    gone = {key: 95.0}
    assert radars.presence_rooms({}, {}, gone, 100.0) == {} and gone == {}   # the room no longer has a sensor


def test_a_presence_sensor_beside_only_pets_tracks_adds_a_person():
    key = ("Office Floor", "Office")
    cat = {key: {"count": 1, "held": 0, "unknown": 0, "pets": 1}}
    assert radars.presence_rooms(cat, {key: True}, {}, 100.0)[key] == {"count": 2, "held": 0, "unknown": 0, "pets": 1}
    both = {key: {"count": 2, "held": 0, "unknown": 1, "pets": 1}}
    assert radars.presence_rooms(both, {key: True}, {}, 100.0) == both    # a person's track already fills it


def test_an_auto_pin_takes_only_the_cycles_since_the_still_period_began(tmp_path):
    from sextant import truth
    hass, _ = _hass(tmp_path)
    now = time.time()
    buf = truth.Buffer()
    jobs = [{"floor": "Office Floor", "weighted": ((0.0, 0.0, 5.0, 1.0, 5.0),), "bounds": None, "min_wr": 50.0, "scale": 100.0}]
    for i in range(12):        # old spot, then five cycles at the new one
        buf.remember("phone", jobs, {"a": 2.0, "b": 4.0, "c": 2.0}, 1.0, "fused", now=now - 150 + i * 5)
    for i in range(5):
        buf.remember("phone", jobs, {"a": 4.0, "b": 2.0, "c": 4.0}, 1.0, "fused", now=now - 80 + i * 15)
    old, sextant._truth_buffer = sextant._truth_buffer, buf
    try:
        sextant._radar_still["phone"] = {"radar": ("r1",), "cords": (500.0, 500.0), "since": now - 90}
        assert run(sextant._add_auto_pin(hass, "phone", {"floor": "Office Floor", "cords": (500.0, 500.0), "radars": ["r1"], "radar": "r1"}, 100.0, now))
        mark = run(st.load_truth(hass))["marks"][0]
        assert len(mark["samples"]) == 5 and all(s["thing_vec"]["a"] == 4.0 for s in mark["samples"])
    finally:
        sextant._truth_buffer = old
        sextant._radar_still.clear()


def test_target_list_entity_is_a_radar_in_cm():
    spec = radars.device_spec(["sensor.kitchen_smart_dimmer_mmwave_targets", "light.kitchen_smart_dimmer"])
    assert spec and spec["targets"][0]["list"] == "sensor.kitchen_smart_dimmer_mmwave_targets"
    payload = '[{"dop": 0, "id": 2, "x": -2, "y": 213, "z": 33}]'
    got = radars.read_targets(spec, lambda e: state(payload), 6.0)
    assert [(i, round(x, 2), round(y, 2)) for i, x, y, _s, _z in got] == [(1, -0.02, 2.13)]
    assert radars.read_targets(spec, lambda e: state("[]"), 6.0) == []
    attr = types.SimpleNamespace(state="3", attributes={"targets": [{"x": 100, "y": 200}]})
    assert len(radars.read_targets(spec, lambda e: attr, 6.0)) == 1


def test_target_list_edge_cases():
    assert radars.device_spec(["sensor.k_mmwave_targets", "sensor.k_target_1_x", "sensor.k_target_1_y"])["targets"][0].get("list") is None
    spec = radars.device_spec(["sensor.k_mmwave_targets"])
    assert spec["targets"][0].get("list") and spec["has_z"]
    hist = types.SimpleNamespace(state="2", attributes={"history": [{"x": 101, "y": 201}]})
    assert radars.read_targets(spec, lambda e: hist, 6.0) == []
    read = lambda st: radars.read_targets(spec, lambda e: st, 6.0)
    stale = types.SimpleNamespace(state="unavailable", attributes={"targets": [{"x": 100, "y": 200}]})
    assert read(stale) == []
    both = types.SimpleNamespace(state="2", attributes={"other": [], "targets": [{"x": 100, "y": 200, "z": 90}]})
    assert [(round(x, 1), round(y, 1), z) for _i, x, y, _s, z in read(both)] == [(1.0, 2.0, 0.9)]
    assert len(read(state('[{"x": %d, "y": 5}, {"x": 100, "y": 200}]' % 10**400))) == 1
    assert len(read(state('[{"x": 0, "y": 0, "z": 80}]'))) == 1


def test_target_list_has_no_fixed_slot_count():
    spec = radars.device_spec(["sensor.k_mmwave_targets"])
    four = "[" + ",".join('{"x": %d, "y": 200}' % (100 * n) for n in range(1, 5)) + "]"
    assert [i for i, *_ in radars.read_targets(spec, lambda e: state(four), 6.0)] == [1, 2, 3, 4]


def test_the_push_names_the_layout_version_so_a_card_can_reload(tmp_path):
    hass, _ = _hass(tmp_path)
    assert sextant._slim_payload(sextant._push_payload(hass))["layout_version"] == st.get_layout_version(hass)
def test_a_rooms_presence_sensor_counts_with_no_radar_on_the_plan(tmp_path):
    hass, states = _hass(tmp_path)
    layout = st.get_layout(hass)
    layout["floor"][0]["radars"] = []
    layout["floor"][0]["zones"][0]["presence_entity"] = "binary_sensor.office_occ"
    states["binary_sensor.office_occ"] = state("on")
    assert run(sextant._radar_cycle(hass, layout)) is True     # keeps its own tick
    assert hass.data["sextant_radar_rooms"] == {("Office Floor", "Office"): {"count": 1, "held": 0}}
    states["binary_sensor.office_occ"] = state("off")
    run(sextant._radar_cycle(hass, layout, now=time.time() + 1000))
    assert hass.data["sextant_radar_rooms"] == {}
    del layout["floor"][0]["zones"][0]["presence_entity"]
    assert run(sextant._radar_cycle(hass, layout)) is False
