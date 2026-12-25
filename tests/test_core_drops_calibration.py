"""Calibration runs live in Sextant Calibration: the core measures nothing, and tells a house that calibrated."""
import re
import time
import types
from pathlib import Path

import pytest

import sextant
from sextant import api, storage as st, ws
from sextant import binary_sensor as platform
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


def test_a_real_size_window_is_checked_without_holding_the_event_loop(tmp_path):
    """3000 pairs of 720 readings took 0.4 s on the loop when each value was checked in a call of its own."""
    hass = _hass(tmp_path)[0]
    window = {f"t{i}|r{i}": [float(k % 9) + 0.5 for k in range(720)] for i in range(3000)}
    api._registered(hass, "window")[object()] = lambda: window
    took = []
    for _ in range(3):
        began = time.perf_counter()
        got = api.range_window(hass)
        took.append(time.perf_counter() - began)
    assert got == window and got["t0|r0"] is not window["t0|r0"]
    plain = []
    for _ in range(3):
        began = time.perf_counter()
        {pair: list(values) for pair, values in window.items()}
        plain.append(time.perf_counter() - began)
    # Against a plain copy on the same machine, not the clock: the per-value check took eight to nine of them, this three.
    assert min(took) < 5 * min(plain) + 0.01, (min(took), min(plain))


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), "8", None, True, 10 ** 400])
def test_the_quick_check_of_a_window_still_refuses_what_the_slow_one_did(tmp_path, bad):
    hass = _hass(tmp_path)[0]
    api._registered(hass, "window")[object()] = lambda: {"r0|r1": [8.0, 9], "r1|r0": [7.0, bad]}
    assert api.range_window(hass) == {}
    api._registered(hass, "window")[object()] = lambda: {"r0|r1": (8, 9.5)}
    got = api.range_window(hass)
    assert got == {"r0|r1": [8.0, 9.5]} and [type(v) for v in got["r0|r1"]] == [float, float]
