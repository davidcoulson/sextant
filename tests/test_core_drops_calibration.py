"""Calibration runs live in Sextant Calibration: the core measures nothing, and tells a house that calibrated."""
import inspect
import re
import types
from pathlib import Path

import pytest

import sextant
from sextant import api, storage as st, ws
from sextant import binary_sensor as platform, sensor
from sextant.const import ADDON_CALIBRATION, ADDON_SERVICES, CALIBRATING_ENTITY_ID

from test_addon_notice import _to, _with_addon
from test_requires import house, issues  # noqa: F401 - house is a fixture
from test_services import _Call, _hass
from test_setup import run

MOVED = ("sextant", "moved_calibration")
FLOOR = {"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []}
PACKAGE = Path(sextant.__file__).parent


def _start(house, layout):  # noqa: F811
    run(st.save_layout(house.hass, layout))
    run(sextant.async_setup_entry(house.hass, house.entry))
    return issues(house.hass).get(MOVED)


@pytest.mark.parametrize("layout", [
    {"floor": [FLOOR], "auto_calibration": True},
    {"floor": [FLOOR, {**FLOOR, "name": "G", "calibration": {"applied_at": "t0", "auto": False}}]},
])
def test_a_house_that_calibrated_and_has_no_add_on_is_told_where_it_went(house, layout):  # noqa: F811
    notice = _start(house, layout)
    assert notice["severity"] == "warning" and notice["is_fixable"] is False
    assert notice["translation_key"] == "moved_calibration"
    assert notice["learn_more_url"] == "https://github.com/davidcoulson/sextant-calibration"


def test_a_house_that_never_calibrated_is_told_nothing(house):  # noqa: F811
    assert _start(house, {"floor": [FLOOR], "auto_calibration": False}) is None


def test_a_house_with_the_add_on_is_told_nothing_even_when_it_is_disabled(house, monkeypatch):  # noqa: F811
    _with_addon(house, monkeypatch, ADDON_CALIBRATION).addons[0].disabled_by = "user"
    assert _start(house, {"floor": [FLOOR], "auto_calibration": True}) is None


def test_adding_the_add_on_clears_the_notice_without_a_core_reload(house, monkeypatch):  # noqa: F811
    _with_addon(house, monkeypatch, ADDON_CALIBRATION)
    added = house.addons.pop()
    assert _start(house, {"floor": [FLOOR], "auto_calibration": True})
    house.addons.append(added)
    _to(house, "NOT_LOADED", change="ADDED", entry=added)
    assert MOVED not in issues(house.hass) and house.reloads == []
    house.addons.clear()
    _to(house, "NOT_LOADED", change="REMOVED", entry=added)
    assert MOVED in issues(house.hass), "and removing it says so again"


def test_a_check_that_fails_does_not_fail_setup(house, monkeypatch, caplog):  # noqa: F811
    monkeypatch.setattr(sextant.ir, "async_create_issue", lambda *_a, **_k: 1 / 0)
    assert _start(house, {"floor": [FLOOR], "auto_calibration": True}) is None
    assert house.hass.data.get("sextant_initialized") and "moved" in caplog.text


def test_the_notice_s_text():
    import json  # noqa: PLC0415

    text = json.loads((PACKAGE / "translations/en.json").read_text(encoding="utf-8"))["issues"]["moved_calibration"]
    assert "Sextant Calibration" in text["title"]
    assert "keep being applied" in text["description"] and "until it is installed" in text["description"]
    assert "receiver" not in (text["title"] + text["description"]).lower()


class _Conn:
    def __init__(self):
        self.errors, self.results = [], []

    def send_error(self, *args):
        self.errors.append(args)

    def send_result(self, *args):
        self.results.append(args)


@pytest.mark.parametrize("entries", [[], [types.SimpleNamespace(entry_id="cal")]])
def test_a_core_alone_lists_no_calibration_service_and_refuses_the_commands(tmp_path, entries):
    hass, handlers = _hass(tmp_path)
    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: entries if domain == ADDON_CALIBRATION else [])
    assert handlers and not ADDON_SERVICES & set(handlers)
    documented = set(re.findall(r"^([a-z_]+):", (PACKAGE / "services.yaml").read_text(), re.M))
    assert set(handlers) == documented - ADDON_SERVICES and ADDON_SERVICES <= documented
    for handler, msg in ((ws.ws_calibration_status, {"type": "sextant/calibration/status"}),
                         (ws.ws_calibration_action, {"type": "sextant/calibration/action", "action": "start", "floor": "F"})):
        conn = _Conn()
        run(handler(hass, conn, {"id": 1, **msg}))
        assert conn.results == [] and conn.errors == [(1, "sextant_error", "Sextant Calibration is not installed, or not running")]
    assert "calibration" not in hass.data["sextant"]


def test_an_add_on_s_handler_makes_the_service_and_its_remover_takes_it_away(tmp_path, monkeypatch):
    hass, handlers = _hass(tmp_path)
    kept, calls = object(), []
    monkeypatch.setitem(api._SERVICE_SCHEMAS, "start_calibration", kept)
    register = hass.services.async_register
    schemas = {}
    hass.services.async_register = lambda domain, name, handler, schema=None, **kw: (
        schemas.__setitem__((domain, name), schema), register(domain, name, handler, schema=schema))
    hass.services.async_remove = lambda domain, name: handlers.pop(name) and schemas.pop((domain, name))
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)

    async def start(call):
        calls.append(call.data)

    remove = a.register_service("start_calibration", start)
    assert schemas == {("sextant", "start_calibration"): kept} and "start_calibration" in hass.data["_admin_services"]
    run(handlers["start_calibration"](_Call(floor="F")))
    assert calls == [{"floor": "F"}]

    async def newer(call):
        calls.append("newer")

    remove_newer = a.register_service("start_calibration", newer)
    remove()   # replaced since: the service is the newer one's, and stays
    run(handlers["start_calibration"](_Call(floor="F")))
    assert calls[-1] == "newer"
    remove_newer()
    assert "start_calibration" not in handlers and schemas == {}
    remove_newer()   # twice does no harm


def test_a_service_whose_handler_is_gone_says_so(tmp_path):
    hass, handlers = _hass(tmp_path)
    hass.services.async_remove = lambda domain, name: None   # as when the remover of old code ran
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    a.register_service("cancel_calibration", lambda call: None)()
    with pytest.raises(sextant.HomeAssistantError, match="not installed, or not running") as err:
        run(handlers["cancel_calibration"](_Call()))
    assert err.value.translation_key == "calibration_not_running"


@pytest.mark.parametrize("owner", ["sextant", "sextant_calibration"])
def test_the_core_makes_no_calibrating_sensor_and_leaves_an_old_registry_entry_alone(tmp_path, owner):
    hass = _hass(tmp_path)[0]
    registry = platform.er.async_get(hass)
    old = registry.add(CALIBRATING_ENTITY_ID, owner, "sextant_calibrating", None)
    old.domain = "binary_sensor"
    added = []
    run(platform.async_setup_entry(hass, types.SimpleNamespace(entry_id="core"), lambda entities, **_kw: added.extend(entities)))
    assert CALIBRATING_ENTITY_ID not in [getattr(e, "entity_id", None) for e in added]
    assert registry.entities[CALIBRATING_ENTITY_ID] is old and old.platform == owner
    assert "sextant_binary_sensors" not in hass.data
    # The add-on, as published, asks for the sensor's release before it takes the entry over: nothing to do.
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    run(a.release_entities([CALIBRATING_ENTITY_ID]))
    assert registry.entities[CALIBRATING_ENTITY_ID] is old


def test_a_save_no_longer_reaches_for_a_calibration_window(tmp_path):
    gone = r"get_calibration_state|refresh_receivers_from_coords|async_shutdown_calibration|SextantCalibrating"
    found = [f"{path.name}:{n}" for path in sorted(PACKAGE.glob("*.py"))
             for n, line in enumerate(path.read_text(encoding="utf-8").splitlines(), 1) if re.search(gone, line)]
    assert found == []
    hass, handlers = _hass(tmp_path)
    run(handlers["update_layout"](_Call(floor="F", kind="receivers", item="r0", changes={"height": 1.5})))
    assert st.get_layout(hass)["floor"][0]["receivers"][0]["height"] == 1.5
    assert "calibration" not in hass.data["sextant"]


def test_the_self_test_has_no_samples_without_an_add_on_s_window(tmp_path):
    hass = _hass(tmp_path)[0]
    hass.data["sextant"]["calibration"] = {"samples": {"r0|r1": [3.0]}}   # as a core before this one left it
    assert sextant._range_samples(hass) == {}
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    a.range_window_source(lambda: {"r0|r1": [8.0]})
    assert sextant._range_samples(hass) == {"r0|r1": [8.0]}, "with or without a config entry"


def test_every_function_left_in_calibration_has_a_caller():
    source = {path: path.read_text(encoding="utf-8") for path in PACKAGE.glob("*.py")}
    names = re.findall(r"^(?:async )?def (\w+)|^class (\w+)", source[PACKAGE / "calibration.py"], re.M)
    for name in (a or b for a, b in names):
        uses = sum(len(re.findall(rf"\b{name}\b", text)) for text in source.values())
        assert uses >= 2, f"{name} is defined in calibration.py and used nowhere"


def test_a_window_of_floats_is_checked_without_a_call_for_each_value(tmp_path, monkeypatch):
    """3000 pairs of 720 readings took 0.3 s on the event loop when each value was checked in a call of its own."""
    hass = _hass(tmp_path)[0]
    window = {f"t{i}|r{i}": [float(k % 9) + 0.5 for k in range(720)] for i in range(50)}
    window["mixed|pair"] = [8, 9.5]
    api._registered(hass, "window")[object()] = lambda: window
    checked, finite = [], api._finite
    monkeypatch.setattr(api, "_finite", lambda value, what: checked.append(value) or finite(value, what))
    got = api.range_window(hass)
    assert checked == [8, 9.5], "only the pair that is not all floats"
    assert got == window and got["t0|r0"] is not window["t0|r0"] and type(got["mixed|pair"][0]) is float


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "8", None, True, 10 ** 400])
def test_the_quick_check_of_a_window_still_refuses_what_the_slow_one_did(tmp_path, bad):
    hass = _hass(tmp_path)[0]
    api._registered(hass, "window")[object()] = lambda: {"r0|r1": [8.0, 9], "r1|r0": [7.0, bad]}
    assert api.range_window(hass) == {}
    api._registered(hass, "window")[object()] = lambda: {"r0|r1": (8, 9.5)}
    got = api.range_window(hass)
    assert got == {"r0|r1": [8.0, 9.5]} and [type(v) for v in got["r0|r1"]] == [float, float]


def test_a_remover_answers_nothing_so_home_assistant_takes_it_as_an_unload_callback(tmp_path):
    """entry.async_on_unload(remover): Home Assistant raises TypeError on a callback that answers something true."""
    hass = _hass(tmp_path)[0]
    hass.services.async_remove = lambda domain, name: None
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    removers = [a.register_command("sextant/calibration/status", lambda hass, msg: {}),
                a.register_service("start_calibration", lambda call: None),
                a.range_window_source(dict), a.after_cycle(lambda: None)]
    assert [remove() for remove in removers] == [None] * 4
    assert [remove() for remove in removers] == [None] * 4, "and a second time"


def test_each_service_an_add_on_may_answer_has_its_fields():
    assert set(api._SERVICE_SCHEMAS) == ADDON_SERVICES


def test_a_service_that_cannot_be_made_leaves_no_handler_behind(tmp_path):
    hass = _hass(tmp_path)[0]
    hass.services.async_register = lambda *_a, **_k: 1 / 0
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    with pytest.raises(ZeroDivisionError):
        a.register_service("start_calibration", lambda call: None)
    assert api.service(hass, "start_calibration") is None


def test_a_code_reload_takes_out_the_calibration_services_of_the_code_before_it(house):  # noqa: F811
    """reload_code keeps the registered services: the five of a core that still calibrated would run its old code."""
    hass = house.hass
    left = {("sextant", name) for name in ADDON_SERVICES} | {("sextant", "get_map"), ("light", "start_calibration")}
    removed = []
    hass.services.has_service = lambda domain, name: (domain, name) in left
    hass.services.async_remove = lambda domain, name: removed.append(name) or left.discard((domain, name))
    hass.data["sextant_services_registered"] = True   # as after a reload
    hass.data[api.REGISTERED] = {"services": {"cancel_calibration": (object(), lambda call: None)}}   # the add-on's, kept
    run(sextant.async_setup_entry(hass, house.entry))
    assert sorted(removed) == sorted(ADDON_SERVICES - {"cancel_calibration"})
    assert left == {("sextant", "cancel_calibration"), ("sextant", "get_map"), ("light", "start_calibration")}


def test_every_save_path_tells_of_a_moved_proxy(tmp_path):
    """Sextant Calibration follows sextant_layout_changed, now that no save hands a running window the new places.
    Each of the five save paths writes through storage.save_layout, and that fires it."""
    hass, handlers = _hass(tmp_path)
    paths = [ws.ws_layout_save, ws.ws_snapshots_restore, sextant.SextantSaveAPIText._write_save,
             handlers["update_layout"], handlers["import_layout"]]
    for path in paths:
        assert "await save_layout(hass, " in inspect.getsource(inspect.unwrap(path)), path
    fired = []
    hass.bus = types.SimpleNamespace(async_fire=lambda name, data=None: fired.append((name, data)))
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["receivers"][0]["cords"]["x"] += 50
    run(st.save_layout(hass, layout))
    assert [(name, data["floors"]) for name, data in fired] == [("sextant_layout_changed", ["F"])]


def test_a_replacement_that_cannot_be_made_leaves_the_handler_before_it(tmp_path):
    hass, handlers = _hass(tmp_path)
    hass.services.async_remove = lambda domain, name: handlers.pop(name, None)
    hass.data["sextant"]["api"] = a = api.SextantApi(hass)
    calls = []

    async def first(call):
        calls.append("first")

    remove_first, register = a.register_service("start_calibration", first), hass.services.async_register
    hass.services.async_register = lambda *_a, **_k: 1 / 0
    with pytest.raises(ZeroDivisionError):
        a.register_service("start_calibration", lambda call: None)
    hass.services.async_register = register
    run(handlers["start_calibration"](_Call(floor="F")))
    assert calls == ["first"]
    remove_first()
    assert api.service(hass, "start_calibration") is None and "start_calibration" not in handlers


def test_services_left_by_removers_of_the_code_before_go_when_the_add_on_s_entry_changes(house, monkeypatch):  # noqa: F811
    """After a code reload of the core alone, the add-on still holds the old code's removers, which take the handler
    out and leave the service: unloaded or removed, its five services would stay, and with no entry run the old run."""
    _with_addon(house, monkeypatch, ADDON_CALIBRATION)
    hass = house.hass
    left, removed = {("sextant", name) for name in ADDON_SERVICES} | {("sextant", "get_map")}, []
    hass.services.has_service = lambda domain, name: (domain, name) in left
    hass.services.async_remove = lambda domain, name: removed.append(name) or left.discard((domain, name))
    hass.data[api.REGISTERED] = {"services": {name: (object(), lambda call: None) for name in ADDON_SERVICES}}
    run(sextant.async_setup_entry(hass, house.entry))
    assert removed == [], "each has the add-on's handler behind it"
    del hass.data[api.REGISTERED]["services"]["start_calibration"]   # an old remover ran: the entry was disabled
    _to(house, "NOT_LOADED")
    assert removed == ["start_calibration"] and ("sextant", "get_map") in left


def test_restoring_a_snapshot_checks_the_notice_again(tmp_path, monkeypatch):
    checked = []

    async def check(hass):
        checked.append(hass)
    monkeypatch.setattr(sextant, "_check_moved_calibration", check)
    source = inspect.getsource(ws.ws_snapshots_restore)
    assert "_check_moved_calibration" in source   # shortcut: read from the source, the restore's own test (test_ws) runs it
    import test_ws  # noqa: PLC0415
    test_ws.test_restoring_a_snapshot_puts_its_kept_plan_back(tmp_path)
    assert len(checked) == 1


@pytest.mark.parametrize("entity_id", [CALIBRATING_ENTITY_ID, "binary_sensor.renamed_by_the_user"])
def test_the_sensor_platform_s_sweep_keeps_the_calibrating_entry_for_the_add_on(tmp_path, monkeypatch, entity_id):
    hass = _hass(tmp_path)[0]
    registry = sensor.er.async_get(hass)
    old = registry.add(entity_id, "sextant", "sextant_calibrating", None)
    registry.add("sensor.gone_thing_sextant_zone", "sextant", "sextant_zone_gone_thing", None)
    monkeypatch.setattr(sensor, "get_filtered_entities", lambda _hass: ["phone"])
    hass.bus.async_listen = lambda *_a: lambda: None
    run(sensor.async_setup_entry(hass, types.SimpleNamespace(entry_id="core", options={}, async_on_unload=lambda f: None), lambda *_a, **_k: None))
    assert registry.entities.get(entity_id) is old
    assert "sensor.gone_thing_sextant_zone" not in registry.entities   # the sweep did run
