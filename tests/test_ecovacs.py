import asyncio
import types

import sextant
from sextant import ecovacs, robots, storage as st
from conftest import make_hass


ROTATED = {
    0: (11.0, -17.0),
    90: (17.0, 11.0),
    180: (-11.0, 17.0),
    270: (-17.0, -11.0),
}
ROOM_ROTATED = {
    0: (10.0, -10.0),
    90: (10.0, 10.0),
    180: (-10.0, 10.0),
    270: (-10.0, -10.0),
}


def _attributes(rotation=0):
    return {
        "schema_version": 2,
        "active_map_id": "map-1",
        "maps": [{"id": "map-1", "name": "Main floor", "active": True, "rotation": rotation}],
        "rotation": rotation,
        "rooms": [{"id": 5, "name": "Kitchen", "coordinates": [[10, 10], [20, 10], [20, 20], [10, 20]]}],
        "positions": [
            {"type": "deebot", "x": 11, "y": 17, "angle": 0},
            {"type": "charger", "x": 40, "y": 50, "angle": 0},
        ],
    }


def _raw_response(x=11, y=17, *, vacuum="vacuum.eco", map_id="map-1", invalid=0):
    return {
        vacuum: {
            "resp": {
                "body": {
                    "data": {
                        "deebotPos": {"x": x, "y": y, "invalid": invalid},
                        "chargePos": [{"x": -100, "y": -200, "invalid": 0}],
                        "mid": map_id,
                    },
                },
            },
        },
    }


def test_raw_action_position_applies_rotation_and_requires_valid_matching_map():
    for rotation, expected in ROTATED.items():
        assert ecovacs.raw_position(_raw_response(), "vacuum.eco", "map-1", rotation) == expected

    assert ecovacs.raw_position(
        _raw_response(invalid=1), "vacuum.eco", "map-1", 0,
    ) is None
    assert ecovacs.raw_position(
        _raw_response(map_id="map-2"), "vacuum.eco", "map-1", 0,
    ) is None
    assert ecovacs.raw_position(
        _raw_response(vacuum="vacuum.other"), "vacuum.eco", "map-1", 0,
    ) is None
    assert ecovacs.raw_position(
        {"vacuum.eco": {"resp": {"body": {"data": {"chargePos": [{"x": 11, "y": 17}]}}}}},
        "vacuum.eco", "map-1", 0,
    ) is None


def test_raw_action_position_rejects_missing_validity_and_bad_coordinates():
    response = _raw_response()
    del response["vacuum.eco"]["resp"]["body"]["data"]["deebotPos"]["invalid"]
    assert ecovacs.raw_position(response, "vacuum.eco", "map-1", 0) is None
    assert ecovacs.raw_position(
        _raw_response(x=float("nan")), "vacuum.eco", "map-1", 0,
    ) is None


def test_all_supported_rotations_apply_to_positions_and_polygons():
    for rotation, expected in ROTATED.items():
        data = ecovacs.geometry(_attributes(rotation))
        assert data["positions"]["deebot"] == expected
        x0, y0 = data["rooms"][0]["coordinates"][0]
        assert (x0, y0) == ROOM_ROTATED[rotation]
        assert data["rooms"][0]["id"] == 5


def test_missing_active_map_and_position_do_not_produce_a_fix():
    attrs = _attributes()
    attrs["active_map_id"] = None
    assert ecovacs.geometry(attrs) is None

    attrs = _attributes()
    attrs["positions"] = [{"type": "charger", "x": 11, "y": 17}]
    data = ecovacs.geometry(attrs)
    assert data is not None and "deebot" not in data["positions"]


def test_ecovacs_rooms_align_positions_at_floor_scale_for_each_rotation():
    for rotation in ROTATED:
        attrs = _attributes(rotation)
        attrs["rooms"] = [
            {"id": 1, "name": "A", "coordinates": [[0, 0], [2000, 0], [2000, 2000], [0, 2000]]},
            {"id": 2, "name": "B", "coordinates": [[5000, 0], [7000, 0], [7000, 2000], [5000, 2000]]},
            {"id": 3, "name": "C", "coordinates": [[0, 5000], [2000, 5000], [2000, 7000], [0, 7000]]},
        ]
        data = ecovacs.geometry(attrs)
        floor = {"scale": 100.0, "zones": []}
        for room in data["rooms"]:
            cx, cy = (room["x0"] + room["x1"]) / 2, (room["y0"] + room["y1"]) / 2
            x, y = cx / 10, cy / 10
            floor["zones"].append({
                "entity_id": room["name"],
                "cords": [
                    {"x": x - 10, "y": y - 10}, {"x": x + 10, "y": y - 10},
                    {"x": x + 10, "y": y + 10}, {"x": x - 10, "y": y + 10},
                ],
            })
        result = ecovacs.alignment(data, floor)
        assert result["fit"] is not None and result["fit"]["rms_m"] < 1e-6
        point = robots.apply(result["fit"]["transform"], data["positions"]["deebot"])
        expected = [v / 10 for v in ROTATED[rotation]]
        assert abs(point[0] - expected[0]) < 1e-6
        assert abs(point[1] - expected[1]) < 1e-6


def test_room_id_override_matches_the_selected_plan_room():
    floor = {"zones": [
        {"entity_id": "Kitchen", "cords": [
            {"x": 0, "y": 0}, {"x": 100, "y": 0},
            {"x": 100, "y": 100}, {"x": 0, "y": 100},
        ]},
    ]}
    rooms = [{"id": 5, "name": "Food room", "x0": 0, "y0": 0, "x1": 1000, "y1": 1000}]
    assert robots.match_rooms(rooms, floor, {"5": "Kitchen"})[0][1] == "Kitchen"


def _run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


def _runtime_setup(tmp_path):
    attrs = _attributes()
    attrs["rooms"] = [
        {"id": 1, "name": "A", "coordinates": [[0, 0], [2000, 0], [2000, 2000], [0, 2000]]},
        {"id": 2, "name": "B", "coordinates": [[5000, 0], [7000, 0], [7000, 2000], [5000, 2000]]},
        {"id": 3, "name": "C", "coordinates": [[0, 5000], [2000, 5000], [2000, 7000], [0, 7000]]},
    ]
    attrs["positions"] = [
        {"type": "deebot", "x": 1000, "y": 1000, "angle": 0},
        {"type": "charger", "x": 1500, "y": 1500, "angle": 0},
    ]
    data = ecovacs.geometry(attrs)
    floor = {"name": "F", "scale": 100.0, "receivers": [], "subzones": [], "zones": []}
    for room in data["rooms"]:
        floor["zones"].append({
            "entity_id": room["name"],
            "cords": [
                {"x": room["x0"] / 10, "y": room["y0"] / 10},
                {"x": room["x1"] / 10, "y": room["y0"] / 10},
                {"x": room["x1"] / 10, "y": room["y1"] / 10},
                {"x": room["x0"] / 10, "y": room["y1"] / 10},
            ],
        })
    cfg = ecovacs.alignment(data, floor)
    cfg.update({"floor": "F", "map_entity": "sensor.eco_map_geometry"})
    layout = {"floor": [floor], "robots": {"vacuum.eco": cfg}}
    hass = make_hass(tmp_path)
    states = {
        "vacuum.eco": types.SimpleNamespace(state="cleaning", attributes={"friendly_name": "Eco"}),
        "sensor.eco_map_geometry": types.SimpleNamespace(state="1", attributes=attrs),
    }
    hass.states = types.SimpleNamespace(get=lambda entity_id: states.get(entity_id))
    tasks, calls = [], []
    action_response = {"value": _raw_response(x=1000, y=1000, map_id="map-1")}

    async def async_call(domain, service, service_data, **kwargs):
        calls.append((domain, service, service_data, kwargs))
        response = action_response["value"]
        if isinstance(response, Exception):
            raise response
        return response

    hass.services = types.SimpleNamespace(
        has_service=lambda *_: True,
        async_call=async_call,
    )
    hass.async_create_background_task = lambda coro, *_a, **_kw: tasks.append(coro)
    _run(st.save_layout(hass, layout))
    sextant._robot_state.clear()
    sextant.apitricords = []
    return hass, states, attrs, layout, tasks, calls, action_response


def test_runtime_polls_raw_action_and_publishes_live_position_without_sensor_change(tmp_path):
    hass, _states, _attrs, layout, tasks, calls, action_response = _runtime_setup(tmp_path)
    _run(sextant._robot_cycle(hass, layout))
    assert len(tasks) == 1
    assert not any(r.get("ent") == "vacuum_eco" for r in sextant.apitricords)
    _run(tasks.pop(0))
    assert calls[0][:3] == (
        "ecovacs", "raw_get_positions", {"entity_id": "vacuum.eco"},
    )
    _run(sextant._robot_cycle(hass, layout))
    row = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")
    assert row["cords"] == [100.0, -100.0]
    assert row["cords"] != [150.0, -150.0]
    _run(sextant._robot_cycle(hass, layout))
    assert tasks == []

    action_response["value"] = _raw_response(x=1200, y=1000, map_id="map-1")
    sextant._robot_state["vacuum.eco"]["last_poll"] -= 31
    _run(sextant._robot_cycle(hass, layout))
    assert len(tasks) == 1
    _run(tasks.pop(0))
    _run(sextant._ecovacs_source_changed(
        hass, types.SimpleNamespace(data={"entity_id": "sensor.eco_map_geometry"}),
    ))
    row = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")
    assert row["cords"] == [120.0, -100.0]
    assert len(calls) == 2


def test_active_map_change_realigns_and_polls_that_map(tmp_path):
    hass, _states, attrs, layout, tasks, _calls, action_response = _runtime_setup(tmp_path)
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    attrs["active_map_id"] = "map-2"
    attrs["maps"] = [
        {"id": "map-1", "name": "Old", "active": False, "rotation": 0},
        {"id": "map-2", "name": "New", "active": True, "rotation": 90},
    ]
    attrs["rotation"] = 90
    _run(sextant._ecovacs_source_changed(
        hass, types.SimpleNamespace(data={"entity_id": "sensor.eco_map_geometry"}),
    ))
    assert len(tasks) == 1
    action_response["value"] = _raw_response(x=1000, y=1200, map_id="map-2")
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, st.get_layout(hass)))
    saved = st.get_layout(hass)["robots"]["vacuum.eco"]
    assert saved["map_id"] == "map-2" and saved["map_rotation"] == 90
    assert any(r.get("ent") == "vacuum_eco" for r in sextant.apitricords)


def test_docked_robot_uses_aligned_charger_without_polling(tmp_path):
    hass, states, _attrs, layout, tasks, calls, _action_response = _runtime_setup(tmp_path)
    states["vacuum.eco"].state = "docked"
    _run(sextant._robot_cycle(hass, layout))
    row = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")
    assert row["cords"] == [150.0, -150.0]
    assert tasks == []
    assert calls == []

    states["vacuum.eco"].state = "cleaning"
    _run(sextant._robot_cycle(hass, layout))
    assert len(tasks) == 1
    assert next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")["cords"] == [150.0, -150.0]
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    assert next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")["cords"] == [100.0, -100.0]


def test_invalid_action_position_is_not_published(tmp_path):
    hass, _states, _attrs, layout, tasks, _calls, action_response = _runtime_setup(tmp_path)
    action_response["value"] = _raw_response(invalid=1)
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    assert not any(r.get("ent") == "vacuum_eco" for r in sextant.apitricords)
    assert tasks == []


def test_invalid_action_position_keeps_the_last_good_fix(tmp_path):
    hass, _states, _attrs, layout, tasks, _calls, action_response = _runtime_setup(tmp_path)
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    before = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")["cords"]

    action_response["value"] = _raw_response(x=1200, invalid=1)
    sextant._robot_state["vacuum.eco"]["last_poll"] -= 31
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    after = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")["cords"]
    assert after == before == [100.0, -100.0]


def test_failed_action_keeps_last_good_position_and_respects_poll_interval(tmp_path):
    hass, _states, _attrs, layout, tasks, _calls, action_response = _runtime_setup(tmp_path)
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))

    action_response["value"] = RuntimeError("temporary failure")
    sextant._robot_state["vacuum.eco"]["last_poll"] -= 31
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))
    row = next(r for r in sextant.apitricords if r["ent"] == "vacuum_eco")
    assert row["cords"] == [100.0, -100.0]
    assert sextant._robot_state["vacuum.eco"]["fails"] == 1
    assert tasks == []


def test_source_changed_pushes_only_when_robot_position_row_changes(tmp_path, monkeypatch):
    hass, _states, _attrs, layout, tasks, _calls, _action_response = _runtime_setup(tmp_path)
    _run(sextant._robot_cycle(hass, layout))
    _run(tasks.pop(0))
    _run(sextant._robot_cycle(hass, layout))

    pushes = []
    monkeypatch.setattr(
        sextant, "async_dispatcher_send",
        lambda _hass, signal, payload: pushes.append((signal, payload)),
    )
    event = types.SimpleNamespace(data={"entity_id": "sensor.eco_map_geometry"})
    _run(sextant._ecovacs_source_changed(hass, event))
    assert pushes == []

    sextant._robot_state["vacuum.eco"]["map"] = (1200.0, -1000.0)
    _run(sextant._ecovacs_source_changed(hass, event))
    assert len(pushes) == 1
    assert pushes[0][0] == sextant.SIGNAL_BPS_UPDATE
    assert next(r for r in pushes[0][1]["positions"] if r["ent"] == "vacuum_eco")["cords"] == [120.0, -100.0]

    _run(sextant._ecovacs_source_changed(hass, event))
    assert len(pushes) == 1


def test_unavailable_geometry_sensor_publishes_nothing(tmp_path):
    hass, states, _attrs, layout, tasks, _calls, _action_response = _runtime_setup(tmp_path)
    states["sensor.eco_map_geometry"].state = "unavailable"
    _run(sextant._robot_cycle(hass, layout))
    assert tasks == []
    assert not any(r.get("ent") == "vacuum_eco" for r in sextant.apitricords)


def test_config_flow_discovers_sensor_and_aligns_ecovacs(tmp_path):
    from homeassistant.helpers import entity_registry as er
    from sextant import ws

    hass, _states, _attrs, _layout, _tasks, _calls, _action_response = _runtime_setup(tmp_path)
    registry = er.async_get(hass)
    registry.add("vacuum.eco", platform="ecovacs", device_id="deebot")
    registry.add("sensor.eco_map_geometry", platform="ecovacs_map_data", device_id="deebot")
    hass.services.has_service = lambda *_: False

    class Conn:
        def send_result(self, _msg_id, result=None):
            self.result = result

        def send_error(self, _msg_id, _code, message):
            raise AssertionError(message)

    conn = Conn()
    _run(ws.ws_robot_list(hass, conn, {"id": 1}))
    assert conn.result["robots"][0]["map_entity"] == "sensor.eco_map_geometry"
    conn = Conn()
    _run(ws.ws_robot_align(hass, conn, {
        "id": 2, "vacuum": "vacuum.eco", "floor": "F",
        "map_entity": "sensor.eco_map_geometry",
    }))
    assert conn.result["provider"] == "ecovacs"
    assert conn.result["fit"]["rms_m"] < 1e-6
