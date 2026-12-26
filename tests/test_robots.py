"""Robot vacuums on the plan (robots.py, and the runtime in __init__).

The fit is tested on maps made from a known transform, and on the real maps
of the house it was built for: Rocky's Roborock map against the Ground Floor.
The runtime runs against a stub Home Assistant: states, the Roborock action,
background tasks.
"""
import asyncio
import math
import types

import sextant
from sextant import robots
from sextant import storage as st
from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def box(name, x0, y0, x1, y1, **extra):
    return {"entity_id": name, "poly": True, "cords": [{"x": x0, "y": y0}, {"x": x1, "y": y0}, {"x": x1, "y": y1}, {"x": x0, "y": y1}], **extra}


# --- names ---------------------------------------------------------------------

def test_room_names_match_however_they_are_spelt():
    assert robots.norm("Sun Room") == robots.norm("Sunroom") == robots.norm("sun_room")
    assert robots.norm(None) == ""


def test_rooms_match_by_name_or_by_linked_area_once_each():
    floor = {"zones": [
        box("Jamie Room", 0, 0, 100, 100, area_id="jamie_bedroom"),
        box("Kitchen", 200, 0, 300, 100),
        box("Void", 100, 0, 200, 100, no_go=True),
    ]}
    rooms = [
        {"name": "Jamie Bedroom", "x0": 0, "y0": 0, "x1": 4000, "y1": 4000},
        {"name": "kitchen", "x0": 0, "y0": 0, "x1": 2000, "y1": 2000},
        {"name": "Kitchen", "x0": 0, "y0": 0, "x1": 2000, "y1": 2000},   # a second robot room of the same name: plan room used once
        {"name": "Void", "x0": 0, "y0": 0, "x1": 10, "y1": 10},        # no-go areas are never rooms
        {"name": None, "x0": 0, "y0": 0, "x1": 10, "y1": 10},
    ]
    m = robots.match_rooms(rooms, floor)
    assert [(a, b) for a, b, _m, _p in m] == [("Jamie Bedroom", "Jamie Room"), ("kitchen", "Kitchen")]
    assert m[0][2] == (2000.0, 2000.0) and m[0][3] == (50.0, 50.0)


# --- the fit -------------------------------------------------------------------

def _truth(theta_deg, reflect, tx, ty, px_per_m):
    return {"scale": px_per_m / 1000.0, "theta": math.radians(theta_deg), "reflect": reflect, "tx": tx, "ty": ty}


def test_a_mirrored_turned_map_is_recovered_from_three_rooms():
    truth = _truth(30.0, True, 5000.0, 4000.0, 100.0)
    map_pts = [(20000.0, 30000.0), (26000.0, 31000.0), (23000.0, 36000.0)]
    matches = [(f"R{i}", f"P{i}", m, robots.apply(truth, m)) for i, m in enumerate(map_pts)]
    r = robots.fit(matches, 100.0)
    assert r["rms_m"] < 1e-6 and r["transform"]["reflect"] is True
    assert abs(math.degrees(r["transform"]["theta"]) - 30.0) < 1e-3
    assert abs(r["scale_ratio"] - 1.0) < 1e-3
    q = robots.apply(r["transform"], (24000.0, 33000.0))
    t = robots.apply(truth, (24000.0, 33000.0))
    assert math.hypot(q[0] - t[0], q[1] - t[1]) < 1e-3


def test_an_unmirrored_map_is_recognised_too():
    truth = _truth(-80.0, False, 900.0, 200.0, 50.0)
    map_pts = [(1000.0, 1000.0), (9000.0, 2000.0), (4000.0, 8000.0), (7000.0, 7000.0)]
    r = robots.fit([(str(i), str(i), m, robots.apply(truth, m)) for i, m in enumerate(map_pts)], 50.0)
    assert r["transform"]["reflect"] is False and r["rms_m"] < 1e-6


def test_a_room_the_maps_disagree_about_is_left_out_and_the_dock_never():
    truth = _truth(0.0, True, 0.0, 3000.0, 100.0)
    map_pts = [(10000.0, 10000.0), (16000.0, 10000.0), (10000.0, 16000.0), (16000.0, 16000.0), (13000.0, 13000.0)]
    matches = [(f"R{i}", f"P{i}", m, robots.apply(truth, m)) for i, m in enumerate(map_pts)]
    bad = matches[4]
    matches[4] = (bad[0], bad[1], bad[2], (bad[3][0] + 400.0, bad[3][1]))   # 4 m off: Roborock's Foyer
    r = robots.fit(matches, 100.0)
    assert [d["pair"] for d in r["dropped"]] == ["R4 = P4"] and r["rms_m"] < 1e-6
    # A dock marked 0.3 m off is kept (it is never dropped) and pulls the fit.
    dock_map = (12000.0, 11000.0)
    dock_plan = robots.apply(truth, dock_map)
    r2 = robots.fit(matches[:2], 100.0, dock=(dock_map, (dock_plan[0] + 30.0, dock_plan[1])))
    assert "dock" in [p["pair"] for p in r2["pairs"]] and r2["dropped"] == []


def test_fewer_than_two_points_is_no_fit():
    assert robots.fit([], 100.0) is None
    assert robots.fit([("A", "A", (0.0, 0.0), (0.0, 0.0))], 100.0) is None


def test_rockys_map_lines_up_with_the_ground_floor():
    """Rocky's real map (2026-09-26) against the real Ground Floor plan: eight
    rooms agree to under half a metre; the Foyer, which is the front hall on
    his map and the whole open middle of the house on ours, is left out."""
    rooms = [
        ("Morning room", 20900, 34700, 26950, 38050), ("Sunroom", 32150, 34750, 36000, 39000),
        ("Office", 32150, 29950, 36700, 34700), ("Dining room", 24800, 24050, 29200, 28800),
        ("Foyer", 28800, 23300, 32850, 28900), ("Sewing room", 31650, 24450, 36700, 28900),
        ("Laundry room", 21750, 29000, 24800, 31450), ("Kitchen", 18700, 29400, 23500, 34650),
        ("Great room", 27050, 32650, 32100, 38300),
    ]
    plan = {  # bounding-box centre (px) and size (m) of the plan's rooms
        "Great Room": (1272, 413, 4.7, 5.7), "Morning Room": (718, 315, 6.2, 3.1), "Office": (1711, 705, 3.9, 4.7),
        "Sun Room": (1714, 250, 4.0, 4.3), "Laundry Room": (647, 937, 2.9, 2.4), "Kitchen": (458, 741, 7.3, 5.8),
        "Sewing Room": (1682, 1259, 4.3, 4.1), "Dining Room": (1015, 1258, 4.3, 4.0), "Foyer": (1307, 967, 11.7, 9.7),
    }
    s = 102.03586
    floor = {"zones": [box(n, cx - w * s / 2, cy - h * s / 2, cx + w * s / 2, cy + h * s / 2) for n, (cx, cy, w, h) in plan.items()]}
    matches = robots.match_rooms([{"name": n, "x0": a, "y0": b, "x1": c, "y1": d} for n, a, b, c, d in rooms], floor)
    assert len(matches) == 9
    r = robots.fit(matches, s)
    assert r["transform"]["reflect"] is True and abs(math.degrees(r["transform"]["theta"])) < 3
    assert r["rms_m"] < 0.6 and len(r["pairs"]) == 8
    assert [d["pair"] for d in r["dropped"]] == ["Foyer = Foyer"]
    # His dock lands at the Dining Room's west wall ("Dining Room Rocky").
    x, y = robots.apply(r["transform"], (24939, 25673))
    din = plan["Dining Room"]
    assert abs(x - (din[0] - din[2] * s / 2)) < 0.5 * s and din[1] - din[3] * s / 2 < y < din[1] + din[3] * s / 2


# --- the runtime ---------------------------------------------------------------

def _hass_with_robot(tmp_path, state, position=None, fail=False):
    hass = make_hass(tmp_path)
    layout = {"floor": [{"name": "G", "scale": 100.0, "receivers": [], "subzones": [],
                         "zones": [box("Dining Room", 0, 0, 500, 500), box("Kitchen", 500, 0, 1000, 500)]}],
              "robots": {"vacuum.rocky": {"floor": "G", "dock_map": [1000.0, 1000.0],
                                          "fit": {"transform": {"scale": 0.1, "theta": 0.0, "reflect": False, "tx": 0.0, "ty": 0.0}, "rms_m": 0.4}}}}
    run(st.save_layout(hass, layout))
    hass.states = types.SimpleNamespace(get=lambda e: types.SimpleNamespace(state=state, attributes={}) if e == "vacuum.rocky" else None)
    calls, tasks = [], []

    async def async_call(domain, service, data, blocking=False, return_response=False):
        calls.append((domain, service, data))
        if fail:
            raise RuntimeError("Something went wrong creating the map")
        return {"vacuum.rocky": {"x": position[0], "y": position[1]}}

    hass.services = types.SimpleNamespace(async_call=async_call, has_service=lambda d, s: True)
    hass.async_create_background_task = lambda coro, name=None: tasks.append(coro)
    sextant._robot_state.clear()
    sextant.apitricords = []
    return hass, calls, tasks


def _row(thing="vacuum_rocky"):
    return next((r for r in sextant.apitricords if r["ent"] == thing), None)


def test_a_docked_robot_is_at_its_dock_and_never_asked(tmp_path):
    hass, calls, tasks = _hass_with_robot(tmp_path, "docked")
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    row = _row()
    assert row["cords"] == [100.0, 100.0] and row["zone"] == "Dining Room" and row["robot"] == "vacuum.rocky"
    assert calls == [] and tasks == []
    assert sextant.robot_things(st.get_layout(hass)) == ["vacuum_rocky"]


def test_a_cleaning_robot_is_asked_in_the_background_then_placed(tmp_path):
    hass, calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert len(tasks) == 1 and _row() is None, "nothing to place until it has answered"
    run(tasks.pop())
    assert _row()["cords"] == [700.0, 200.0], "a good read is placed when it completes, not on the next pass"
    assert calls == [("roborock", "get_vacuum_current_position", {"entity_id": "vacuum.rocky"})]
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert tasks == [], "not asked again within robot_poll_secs"
    assert _row()["cords"] == [700.0, 200.0] and _row()["zone"] == "Kitchen"


def test_a_failed_read_keeps_the_last_position_and_an_unavailable_robot_is_not_placed(tmp_path):
    hass, calls, tasks = _hass_with_robot(tmp_path, "cleaning", fail=True)
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    run(tasks.pop())
    assert sextant._robot_state["vacuum.rocky"]["fails"] == 1 and sextant._robot_state["vacuum.rocky"]["inflight"] is False
    assert _row() is None
    hass2, _calls, tasks2 = _hass_with_robot(tmp_path, "unavailable")
    run(sextant._robot_cycle(sextant._engine, hass2, st.get_layout(hass2)))
    assert tasks2 == [] and _row() is None


def test_a_robot_without_a_fit_is_not_a_thing(tmp_path):
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "docked")
    layout = st.get_layout(hass)
    layout["robots"]["vacuum.rocky"]["fit"] = None
    assert sextant.robot_things(layout) == []
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None


# --- the commands ----------------------------------------------------------------

class _Conn:
    def __init__(self):
        self.results, self.errors = [], []

    def send_result(self, msg_id, result=None):
        self.results.append((msg_id, result))

    def send_error(self, msg_id, code, message):
        self.errors.append((msg_id, code, message))


def test_line_up_then_mark_the_dock(tmp_path):
    from sextant import ws
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, {"floor": [{"name": "G", "scale": 100.0, "receivers": [], "subzones": [], "zones": [
        box("Kitchen", 0, 0, 400, 400), box("Office", 600, 0, 1000, 400), box("Den", 0, 600, 400, 1000)]}]}))
    # The robot's map: the plan mirrored (its y points up), 1 px = 10 mm.
    rooms = [{"name": "Kitchen", "segment_id": 1, "x0": 0, "y0": -4000, "x1": 4000, "y1": 0},
             {"name": "Office", "segment_id": 2, "x0": 6000, "y0": -4000, "x1": 10000, "y1": 0},
             {"name": "Hallway", "segment_id": 3, "x0": 0, "y0": -1, "x1": 1, "y1": 0}]

    async def async_call(domain, service, data, blocking=False, return_response=False):
        assert (domain, service) == ("roborock", "get_vacuum_map_rooms")
        return {"vacuum.rocky": {"map_name": "Main floor", "charger": {"x": 2000, "y": -8000}, "vacuum": None, "rooms": rooms}}

    hass.services = types.SimpleNamespace(async_call=async_call, has_service=lambda d, s: True)
    hass.states = types.SimpleNamespace(get=lambda e: None)
    conn = _Conn()
    run(ws.ws_robot_align(hass, conn, {"id": 1, "type": "sextant/robot/align", "vacuum": "vacuum.rocky", "floor": "G"}))
    assert not conn.errors, conn.errors
    r = conn.results[-1][1]
    assert r["thing"] == "vacuum_rocky" and len(r["fit"]["pairs"]) == 2 and not r["dock_marked"]
    assert r["unmatched"] == {"robot": ["Hallway"], "plan": ["Den"]}
    layout = st.get_layout(hass)
    assert layout["thing_classes"]["vacuum_rocky"] == "robot"
    assert layout["robots"]["vacuum.rocky"]["dock_map"] == [2000.0, -8000.0]
    # The dock is at (200, 800) on the plan: marking it settles the mirror.
    run(ws.ws_robot_dock(hass, conn, {"id": 2, "type": "sextant/robot/dock", "vacuum": "vacuum.rocky", "floor": "G", "x": 200, "y": 800}))
    r = conn.results[-1][1]
    assert r["dock_marked"] and len(r["fit"]["pairs"]) == 3 and r["fit"]["rms_m"] < 0.01
    assert r["fit"]["transform"]["reflect"] is True
    # A floor without a scale cannot be lined up with.
    run(ws.ws_robot_align(hass, conn, {"id": 3, "type": "sextant/robot/align", "vacuum": "vacuum.rocky", "floor": "Nowhere"}))
    assert conn.errors and "no scale" in conn.errors[-1][2]


def test_reads_are_counted_ok_and_failed(tmp_path):
    hass, _calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    run(tasks.pop())
    rs = sextant._robot_state["vacuum.rocky"]
    assert (rs["reads_ok"], rs["reads_failed"], rs["last_error"]) == (1, 0, None)

    async def broken(*_a, **_k):
        raise RuntimeError("Something went wrong creating the map")
    hass.services.async_call = broken
    rs["last_poll"] = 0.0
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    run(tasks.pop())
    assert (rs["reads_ok"], rs["reads_failed"]) == (1, 1) and "went wrong" in rs["last_error"]
    assert rs["map"] == (1000.0, 1000.0), "the last good position is kept"
    from sextant import ws
    pub = ws._robot_public(hass, "vacuum.rocky", st.get_layout(hass)["robots"]["vacuum.rocky"])
    assert pub["reads"]["ok"] == 1 and pub["reads"]["failed"] == 1


def test_a_roborock_read_is_pushed_to_live_when_it_completes(tmp_path, monkeypatch):
    sent = []
    monkeypatch.setattr(sextant, "async_dispatcher_send", lambda *a, **k: sent.append(a[1]))
    hass, _calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    run(tasks.pop())
    assert sent == [sextant.SIGNAL_BPS_UPDATE]
def test_the_trail_goes_out_as_svg_path_data(tmp_path):
    # A dashboard that can only draw a CSS <path> (ha-floorplan) gets the whole
    # trail in metres; the card applies the metres -> SVG matrix itself.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    sextant._record_robot_path(hass, "vacuum.rocky",
                               [(1000.0, 1000.0), (1100.0, 1000.0), None, (2000.0, 2000.0)], 1000.0)
    trail = sextant._robot_state["vacuum.rocky"]["trail_d"]
    assert trail == "M 1.00 1.00 L 1.10 1.00 M 2.00 2.00"


# --- the trail: what the map drew, as history and as path data -------------------

def _trail_of(hass, vac="vacuum.rocky"):
    return sextant._robot_state[vac]["trail_d"]


def test_a_restarted_path_starts_a_new_line(tmp_path):
    # A new task reports a SHORTER path. Joining its first point to the last
    # one of the task before would draw a pass the robot never made - trail_d
    # (rebuilt from the whole path) starts a new subpath, and the history has
    # to break there too.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    sextant._record_robot_path(hass, "vacuum.rocky", [(1000.0, 1000.0)], 999.0)   # baseline read
    sextant._record_robot_path(hass, "vacuum.rocky",
                               [(1000.0, 1000.0), (2000.0, 1000.0), (3000.0, 1000.0)], 1000.0)
    sextant._record_robot_path(hass, "vacuum.rocky", [(100.0, 100.0), (200.0, 100.0)], 1010.0)
    assert list(h.tracks[thing].gap) == [1, 0, 2, 0], "the new task's first point must break the line"
    assert _trail_of(hass) == "M 0.10 0.10 L 0.20 0.10", "and the path data starts a new subpath"


def test_a_read_that_brings_no_points_does_not_send_the_trail_back_in_time(tmp_path):
    # A poll that finds nothing new must still move the watermark: the next
    # batch is stamped over the time since the PREVIOUS read, and a fix that
    # landed in between would then be later than the first fresh point - which
    # the clock-order guard answers by clearing the whole track.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    first = [(1000.0, 1000.0), (1100.0, 1000.0)]
    sextant._record_robot_path(hass, "vacuum.rocky", first, 1000.0)
    sextant._record_robot_path(hass, "vacuum.rocky", first, 1030.0)          # nothing new
    h.record_path(thing, 1040.0, 5.0, 5.0, "G", 100.0)                      # the fix of that read
    kept = len(h.tracks[thing].t)
    sextant._record_robot_path(hass, "vacuum.rocky",
                               first + [(1200.0, 1000.0), (1300.0, 1000.0),
                                        (1400.0, 1000.0), (1500.0, 1000.0)], 1060.0)
    assert len(h.tracks[thing].t) == kept + 4, "a backdated point wiped the track"
    assert min(list(h.tracks[thing].t)[-4:]) >= 1040.0


def test_the_trail_is_redrawn_when_the_alignment_moves(tmp_path):
    # A realignment moves every point; an unchanged path would otherwise keep
    # publishing the string built from the old transform.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    path = [(1000.0, 1000.0), (1100.0, 1000.0)]
    sextant._record_robot_path(hass, "vacuum.rocky", path, 1000.0)
    assert _trail_of(hass) == "M 1.00 1.00 L 1.10 1.00"
    layout = st.get_layout(hass)
    layout["robots"]["vacuum.rocky"]["fit"]["transform"]["tx"] = 500.0
    run(st.save_layout(hass, layout))
    sextant._record_robot_path(hass, "vacuum.rocky", path, 1010.0)          # same path, realigned
    assert _trail_of(hass) == "M 6.00 1.00 L 6.10 1.00", "the trail kept the old alignment"


def _trail_map(points, position):
    subpath = [types.SimpleNamespace(x=px, y=py) for px, py in points]
    return types.SimpleNamespace(path=types.SimpleNamespace(path=[subpath]),
                                 vacuum_position=types.SimpleNamespace(x=position[0], y=position[1]))


def _trail_coordinator(duid, map_data):
    return types.SimpleNamespace(duid=duid, properties_api=types.SimpleNamespace(
        map_content=types.SimpleNamespace(map_data=map_data)))


def test_the_trail_comes_from_the_vacuum_s_own_map(tmp_path):
    # Two robots on one account report coordinates in their own map, so equal
    # coordinates do not tell them apart: the entity's device (registered with
    # the robot's DUID) names the map this read came from.
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    mine = _trail_coordinator("DUID-A", _trail_map([(1000.0, 1000.0)], (1000.0, 1050.0)))
    other = _trail_coordinator("DUID-B", _trail_map([(1.0, 1.0)] * 9, (1000.0, 1000.0)))
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: (
        [types.SimpleNamespace(runtime_data={"a": mine, "b": other})] if domain == "roborock" else []))
    assert sextant._robot_map_path(hass, "vacuum.rocky", (1000.0, 1000.0)) == [(1.0, 1.0)] * 9, \
        "without an entity in the registry the nearest map wins, as before"
    er.async_get(hass).add("vacuum.rocky", platform="roborock", device_id="dev-a")
    dr.async_get(hass).add({("roborock", "DUID-A")}, device_id="dev-a")
    assert sextant._robot_map_path(hass, "vacuum.rocky", (1000.0, 1000.0)) == [(1000.0, 1000.0)], \
        "this vacuum's own map must win over a nearer one"


# --- second round: what the trail must not cost ----------------------------------

def test_the_placement_still_lands_after_the_trail(tmp_path):
    # Every trail batch used to end exactly at the read's own timestamp, and
    # _publish_robot records the placement with its room and spot at that same
    # timestamp: the min_interval gate then rejected every labelled fix, so a
    # cleaning robot's history carried no room at all.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    sextant._record_robot_path(hass, "vacuum.rocky", [(1000.0, 1000.0)], 1000.0)
    sextant._record_robot_path(hass, "vacuum.rocky", [(1000.0, 1000.0), (1500.0, 1000.0)], 1030.0)
    kept = h.record(thing, 1030.0, 5.0, 5.0, "G", 100.0, "Kitchen", "Dining Room")
    assert kept is True, "the placement must clear the gate the trail left open"
    assert list(h.tracks[thing].z)[-1] == h.tracks[thing].zone_index("Kitchen")
    assert max(list(h.tracks[thing].t)[:-1]) <= 1030.0 - h.cfg["min_interval"]


def test_a_restart_draws_the_task_without_recording_it_again(tmp_path):
    # path_n and path_at live in memory only: after a restart the restored
    # history already holds this task, so the first read takes a baseline
    # instead of replaying the whole clean in the second before it.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    h.record_path(thing, 900.0, 1.0, 1.0, "G", 100.0)          # what the restore brought back
    restored = len(h.tracks[thing].t)
    path = [(1000.0, 1000.0), (1100.0, 1000.0), (1200.0, 1000.0)]
    sextant._record_robot_path(hass, "vacuum.rocky", path, 1000.0)
    assert len(h.tracks[thing].t) == restored, "the restored task was recorded a second time"
    assert _trail_of(hass) == "M 1.00 1.00 L 1.10 1.00 L 1.20 1.00", "but it is still drawn"
    sextant._record_robot_path(hass, "vacuum.rocky", path + [(1300.0, 1000.0)], 1010.0)
    assert len(h.tracks[thing].t) == restored + 1, "and only what is new after that"


def test_a_new_clean_of_the_same_length_is_not_a_continuation(tmp_path):
    # A shorter path is not the only way a task restarts: by the next read the
    # new clean can already be as long as the old one, and then the length
    # says "continuation" while the task began somewhere else.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    old = [(1000.0, 1000.0), (2000.0, 1000.0), (3000.0, 1000.0)]
    sextant._record_robot_path(hass, "vacuum.rocky", old, 1000.0)     # baseline
    sextant._record_robot_path(hass, "vacuum.rocky", old, 1010.0)     # nothing new
    new = [(100.0, 100.0), (200.0, 100.0), (300.0, 100.0)]            # another clean, same length
    sextant._record_robot_path(hass, "vacuum.rocky", new, 1020.0)
    assert _trail_of(hass) == "M 0.10 0.10 L 0.20 0.10 L 0.30 0.10"
    assert len(h.tracks[thing].t) == 3, "the new clean's first points were skipped"


def test_a_robot_without_a_drawn_map_does_not_borrow_a_neighbours(tmp_path):
    # Naming the map is the point: a robot whose own map has not drawn anything
    # yet has no trail, and a neighbour's trail is not a fallback.
    from homeassistant.helpers import device_registry as dr, entity_registry as er
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    empty = types.SimpleNamespace(path=None, vacuum_position=types.SimpleNamespace(x=1000.0, y=1000.0))
    mine = _trail_coordinator("DUID-A", empty)
    other = _trail_coordinator("DUID-B", _trail_map([(1.0, 1.0)] * 9, (1000.0, 1000.0)))
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: (
        [types.SimpleNamespace(runtime_data={"a": mine, "b": other})] if domain == "roborock" else []))
    er.async_get(hass).add("vacuum.rocky", platform="roborock", device_id="dev-a")
    dr.async_get(hass).add({("roborock", "DUID-A")}, device_id="dev-a")
    assert sextant._robot_map_path(hass, "vacuum.rocky", (1000.0, 1000.0)) is None


def test_a_trail_that_raises_does_not_cost_the_position(tmp_path):
    # The trail is optional; placing the robot is not. An unexpected map shape
    # must be logged, not counted as a failed read.
    class OddTrail:
        @property
        def path(self):
            raise RuntimeError("odd map shape")

    hass, _calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    map_data = types.SimpleNamespace(path=OddTrail(), vacuum_position=types.SimpleNamespace(x=7000.0, y=2000.0))
    coord = _trail_coordinator("DUID-A", map_data)
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: (
        [types.SimpleNamespace(runtime_data={"a": coord})] if domain == "roborock" else []))
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    run(tasks.pop())
    assert sextant._robot_state["vacuum.rocky"]["reads_ok"] == 1
    assert _row() is not None and _row()["cords"] == [700.0, 200.0]


def test_the_trail_is_not_written_to_the_recorder():
    # Tens of KB on a long clean; an attribute set that big makes the recorder
    # drop every attribute of the state instead of storing it.
    from sextant import sensor
    assert "trail_d" in sensor.CustomDistanceSensor._unrecorded_attributes


# --- third round: the trail is part of the room timeline ------------------------

def test_a_clean_that_stays_in_one_room_is_one_stay(tmp_path):
    # The timeline starts a new stay whenever floor, room or spot changes, and
    # every trail point used to carry no room: each poll of a clean became a
    # stay with no room (the batch) followed by a short one in the room (the
    # placement), over and over, even though the robot never left it.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    path = [(1000.0 + 50.0 * i, 1000.0) for i in range(20)]     # plan x 100..195: the Dining Room
    sextant._record_robot_path(hass, "vacuum.rocky", path[:5], 1000.0)              # baseline read
    for n, at in ((10, 1030.0), (15, 1060.0), (20, 1090.0)):
        sextant._record_robot_path(hass, "vacuum.rocky", path[:n], at)
        h.record(thing, at, 1.9, 1.0, "G", 100.0, "Dining Room", "unknown")       # the placement of that read
    stays = h.timeline(thing, 0.0, 2000.0)["stays"]
    assert [(s.get("room"), s.get("spot")) for s in stays] == [("Dining Room", None)], stays


def test_a_trail_point_that_leaves_the_rooms_has_the_room_the_placement_would_give(tmp_path):
    # The placement snaps a point outside every room to the nearest one, so
    # the trail does too: a point beyond the walls is the fit's error, not a
    # stay with no room in the timeline.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    sextant._record_robot_path(hass, "vacuum.rocky", [(1000.0, 1000.0)], 1000.0)                     # baseline read
    sextant._record_robot_path(hass, "vacuum.rocky",                                             # then inside, then outside
                               [(1000.0, 1000.0), (1100.0, 1000.0), (3000.0, 6000.0)], 1030.0)
    track = h.tracks[thing]
    assert {track.zones[z] for z in track.z} == {"Dining Room"}
    assert {track.spots[s] for s in track.sp} == {""}


def test_a_trail_point_in_a_no_go_zone_takes_the_room_it_is_snapped_to(tmp_path):
    # Out of a void the placement snaps a fix to the nearest room, or to the
    # room it was in when that is nearly as close; the trail has to agree, or
    # a clean beside a void alternates between stays with and without a room.
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "cleaning", position=(1000.0, 1000.0))
    layout = st.get_layout(hass)
    layout["floor"][0]["zones"].append(box("Void", 0, 500, 1000, 800, no_go=True))
    run(st.save_layout(hass, layout))
    h = sextant.get_position_history(hass)
    thing = sextant.robot_thing("vacuum.rocky")
    sextant._record_robot_path(hass, "vacuum.rocky", [(1000.0, 1000.0)], 1000.0)                    # baseline read
    sextant._record_robot_path(hass, "vacuum.rocky",
                               [(1000.0, 1000.0),
                                (1000.0, 1000.0),      # plan (100, 100): the Dining Room
                                (5200.0, 5600.0),      # (520, 560) in the void, a shade nearer the Kitchen: stays in the Dining Room
                                (3000.0, 7000.0)],     # (300, 700) deep in the void: snapped up into the Dining Room
                               1030.0)
    track = h.tracks[thing]
    assert {track.zones[z] for z in track.z} == {"Dining Room"}, [track.zones[z] for z in track.z]


# --- a Roborock that has another of its maps selected ------------------------------

def test_another_map_is_only_called_when_the_lined_up_one_is_still_known():
    cfg = {"map_name": "Ground"}
    both = ["Ground", "Upstairs"]
    assert robots.other_map(cfg, "Upstairs", both) == "Upstairs"
    assert robots.other_map(cfg, "Ground", both) is None
    for unknown in (None, "", "unknown", "unavailable"):
        assert robots.other_map(cfg, unknown, both) is None, "no selected map known: placed as before"
    assert robots.other_map(cfg, "Main", ["Main", "Upstairs"]) is None, \
        "a renamed map must not hide the robot: the lined-up name is no longer one of its maps"
    assert robots.other_map({}, "Upstairs", both) is None, "lined up before the map was recorded"
    assert robots.other_map({"map_name": "Basement "}, "Basement", ["Basement ", "Upstairs"]) is None, \
        "a selected map that is not one of the robot's maps says nothing"
    assert robots.other_map(cfg, "unavailable", ["Ground", "unavailable"]) is None, \
        "an unavailable select is not a map, even beside a map of that name"
    # Roborock shows a map without a name as "Map <number>".
    assert robots.other_map({"map_name": None, "map_flag": 0}, "Map 1", ["Map 0", "Map 1"]) == "Map 1"
    assert robots.other_map({"map_name": None, "map_flag": 0}, "Map 0", ["Map 0", "Map 1"]) is None


def _select_map(hass, selected, lined_up="Ground"):
    """Line vacuum.rocky up on ``lined_up`` and give it a Roborock map select showing ``selected``."""
    from homeassistant.helpers import entity_registry as er
    layout = st.get_layout(hass)
    layout["robots"]["vacuum.rocky"]["map_name"] = lined_up
    run(st.save_layout(hass, layout))
    reg = er.async_get(hass)
    reg.add("vacuum.rocky", platform="roborock", device_id="dev-a")
    reg.add("select.rocky_selected_map", platform="roborock", unique_id="selected_map_abc", device_id="dev-a")
    vacuum = hass.states.get
    now = {"map": selected}
    hass.states = types.SimpleNamespace(get=lambda e: (
        types.SimpleNamespace(state=now["map"], attributes={"options": ["Ground", "Upstairs"]})
        if e == "select.rocky_selected_map" else vacuum(e)))
    return now


def test_a_docked_robot_on_another_map_is_not_put_at_this_floor_s_dock(tmp_path):
    from sextant import ws
    hass, calls, tasks = _hass_with_robot(tmp_path, "docked")
    _select_map(hass, "Upstairs")
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None and calls == [] and tasks == []
    assert ws._robot_public(hass, "vacuum.rocky", layout["robots"]["vacuum.rocky"])["other_map"] == "Upstairs"


def test_a_robot_on_the_lined_up_map_is_placed_as_before(tmp_path):
    from sextant import ws
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "docked")
    _select_map(hass, "Ground")
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row()["cords"] == [100.0, 100.0]
    assert ws._robot_public(hass, "vacuum.rocky", layout["robots"]["vacuum.rocky"])["other_map"] is None


def test_a_cleaning_robot_on_another_map_is_not_asked_or_placed(tmp_path):
    hass, calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    _select_map(hass, "Upstairs")
    run(sextant._robot_cycle(sextant._engine, hass, st.get_layout(hass)))
    assert tasks == [] and calls == [] and _row() is None


def test_a_read_that_lands_after_the_map_changed_is_dropped_whole(tmp_path):
    hass, _calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    now = _select_map(hass, "Ground")
    drawn = _trail_coordinator("DUID-A", _trail_map([(6000.0, 2000.0), (7000.0, 2000.0)], (7000.0, 2000.0)))
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: (
        [types.SimpleNamespace(runtime_data={"a": drawn})] if domain == "roborock" else []))
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    now["map"] = "Upstairs"
    run(tasks.pop())
    assert _row() is None, "these millimetres may be the other map's"
    assert not sextant._robot_state["vacuum.rocky"].get("trail_d"), "and so may the trail that came with them"
    now["map"] = "Ground"
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None, "back before a pass saw the other map: the dropped read is still not shown"


def test_a_position_from_before_the_other_map_is_not_shown_again_on_return(tmp_path):
    hass, _calls, tasks = _hass_with_robot(tmp_path, "cleaning", position=(7000.0, 2000.0))
    now = _select_map(hass, "Ground")
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    run(tasks.pop())
    assert _row()["cords"] == [700.0, 200.0]
    now["map"] = "Upstairs"
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None, "known to be on another floor: its row goes now, not at the position timeout"
    now["map"] = "Ground"
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None, "it is somewhere else by now: wait for a fresh read"


def test_a_docked_robot_leaves_the_plan_when_its_map_changes(tmp_path):
    hass, _calls, _tasks = _hass_with_robot(tmp_path, "docked")
    now = _select_map(hass, "Ground")
    layout = st.get_layout(hass)
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row()["cords"] == [100.0, 100.0]
    now["map"] = "Upstairs"
    run(sextant._robot_cycle(sextant._engine, hass, layout))
    assert _row() is None, "the dock it is on now is another floor's"


def test_lining_up_records_which_map_it_was(tmp_path):
    from sextant import ws
    hass = make_hass(tmp_path)
    run(st.save_layout(hass, {"floor": [{"name": "G", "scale": 100.0, "receivers": [], "subzones": [], "zones": [
        box("Kitchen", 0, 0, 400, 400), box("Office", 600, 0, 1000, 400)]}]}))
    rooms = [{"name": "Kitchen", "segment_id": 1, "x0": 0, "y0": -4000, "x1": 4000, "y1": 0},
             {"name": "Office", "segment_id": 2, "x0": 6000, "y0": -4000, "x1": 10000, "y1": 0}]

    async def async_call(domain, service, data, blocking=False, return_response=False):
        return {"vacuum.rocky": {"map_flag": 1, "map_name": None, "charger": None, "vacuum": None, "rooms": rooms}}

    hass.services = types.SimpleNamespace(async_call=async_call, has_service=lambda d, s: True)
    hass.states = types.SimpleNamespace(get=lambda e: None)
    conn = _Conn()
    run(ws.ws_robot_align(hass, conn, {"id": 1, "type": "sextant/robot/align", "vacuum": "vacuum.rocky", "floor": "G"}))
    assert not conn.errors, conn.errors
    assert st.get_layout(hass)["robots"]["vacuum.rocky"]["map_flag"] == 1
