"""The Repairs notice for an add-on that has an entry but is not running: its features and sensors are then nobody's."""
import json
import types
from pathlib import Path

import pytest

import sextant
from homeassistant.core import CoreState
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange, ConfigEntryState
from sextant.const import ADDON_CALIBRATION, ADDON_NAMES, ADDON_TOYBOX, FAMILY

from test_requires import house, issues  # noqa: F401 - house is a fixture
from test_setup import run

NOTICE = ("sextant", f"addon_not_running_{ADDON_TOYBOX}")


def _with_addon(house, monkeypatch, domain):  # noqa: F811
    """The core's fake house with one add-on entry, loaded."""
    entry = types.SimpleNamespace(entry_id="toy", domain=domain, state=ConfigEntryState.LOADED, disabled_by=None)
    house.addons, house.installed = [entry], {domain: object()}
    others = house.hass.config_entries.async_entries
    house.hass.config_entries.async_entries = lambda asked: list(house.addons) if asked == domain else others(asked)
    house.hass.config.components = {domain}
    house.reloads = []
    house.hass.config_entries.async_schedule_reload = house.reloads.append

    async def custom_components(hass):
        return house.installed

    monkeypatch.setattr(sextant, "async_get_custom_components", custom_components)
    return house


@pytest.fixture
def toybox(house, monkeypatch):  # noqa: F811
    return _with_addon(house, monkeypatch, ADDON_TOYBOX)


def _start(house):  # noqa: F811
    run(sextant.async_setup_entry(house.hass, house.entry))
    return issues(house.hass).get(NOTICE)


def _to(house, state, *, change="UPDATED", entry=None, **fields):  # noqa: F811
    """The add-on's entry goes to this state, as Home Assistant tells it: the notice then up, if any."""
    entry = entry or house.addons[0]
    entry.state = ConfigEntryState[state]
    vars(entry).update(fields)
    sextant.async_dispatcher_send(house.hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange[change], entry)
    return issues(house.hass).get(NOTICE)


def test_without_an_add_on_there_is_never_a_notice(toybox):
    toybox.addons.clear()
    toybox.installed = {}
    assert _start(toybox) is None
    other = types.SimpleNamespace(domain="light", entry_id="light", disabled_by="user")
    for state in ConfigEntryState:
        assert _to(toybox, state.name, entry=other) is None


@pytest.mark.parametrize("state, fields, raised", [
    ("LOADED", {}, False),
    ("NOT_LOADED", {}, False),          # Home Assistant has not come to it yet
    ("SETUP_IN_PROGRESS", {}, False),
    ("UNLOAD_IN_PROGRESS", {"disabled_by": "user"}, False),
    ("NOT_LOADED", {"disabled_by": "user"}, True),
    ("SETUP_ERROR", {}, True),
    ("SETUP_RETRY", {}, False),         # it may only be waiting for this setup of the core
    ("MIGRATION_ERROR", {}, True),
])
def test_what_the_core_finds_when_it_sets_up(toybox, state, fields, raised):
    vars(toybox.addons[0]).update(state=ConfigEntryState[state], **fields)
    assert (_start(toybox) is not None) is raised


def test_an_add_on_whose_files_are_gone(toybox):
    toybox.addons[0].state = ConfigEntryState.NOT_LOADED
    toybox.installed = {}
    notice = _start(toybox)
    assert notice["severity"] == "warning" and notice["is_fixable"] is False
    assert notice["translation_key"] == "addon_files_missing", "to install it again first"
    assert notice["translation_placeholders"] == {"name": "Sextant Pets Toybox"}


def test_one_that_waited_for_the_core_gets_its_next_try(toybox):
    toybox.addons[0].state = ConfigEntryState.SETUP_RETRY
    assert _start(toybox) is None
    assert _to(toybox, "SETUP_IN_PROGRESS") is None
    assert _to(toybox, "SETUP_RETRY")["translation_key"] == "addon_not_running", "that try failed too"


@pytest.mark.parametrize("components, raised", [
    (set(), True),               # its package could not be imported, which changes no entry's state
    ({ADDON_TOYBOX}, False),
])
def test_one_not_loaded_once_home_assistant_has_started(toybox, components, raised):
    toybox.addons[0].state = ConfigEntryState.NOT_LOADED
    toybox.hass.config.components = components
    toybox.hass.state = CoreState.starting   # is_running is true already
    assert _start(toybox) is None, "not during the start"
    assert _to(toybox, "NOT_LOADED") is None, "nor while it is being added"
    if started := toybox.listeners.get("homeassistant_started"):
        started(None)
    assert (NOTICE in issues(toybox.hass)) is raised
    assert _to(toybox, "LOADED") is None


def test_a_core_set_up_after_home_assistant_started_says_at_once_that_the_code_did_not_load(toybox):
    """A reload of Sextant: no start is coming to say it, and the add-on's entry changes no state."""
    toybox.addons[0].state = ConfigEntryState.NOT_LOADED
    toybox.hass.config.components = set()
    assert toybox.hass.state is CoreState.running
    assert _start(toybox)["translation_key"] == "addon_not_running"


def test_one_waiting_to_retry_is_still_left_to_its_next_try_after_the_start(toybox):
    toybox.addons[0].state = ConfigEntryState.SETUP_RETRY
    toybox.hass.config.components = set()
    assert toybox.hass.state is CoreState.running and _start(toybox) is None


def test_one_that_waits_during_the_start_gets_its_next_try(toybox):
    toybox.addons[0].state = ConfigEntryState.NOT_LOADED
    _start(toybox)
    assert _to(toybox, "SETUP_RETRY") is None
    toybox.listeners["homeassistant_started"](None)   # which is when Home Assistant tries again
    assert NOTICE not in issues(toybox.hass)


def test_an_ordinary_start_and_reload_show_nothing(toybox):
    toybox.addons[0].state = ConfigEntryState.NOT_LOADED
    assert _start(toybox) is None
    for state in ("SETUP_IN_PROGRESS", "LOADED", "UNLOAD_IN_PROGRESS", "NOT_LOADED", "SETUP_IN_PROGRESS", "SETUP_RETRY",
                  "SETUP_IN_PROGRESS", "LOADED", "UNLOAD_IN_PROGRESS", "NOT_LOADED", "SETUP_IN_PROGRESS", "SETUP_RETRY"):
        assert _to(toybox, state) is None, state   # one try that must wait is no failure yet


def test_disabled_and_enabled_again(toybox):
    assert _start(toybox) is None
    assert _to(toybox, "LOADED", disabled_by="user") is None   # Home Assistant says this first, and then unloads it
    assert _to(toybox, "UNLOAD_IN_PROGRESS") is None
    assert _to(toybox, "NOT_LOADED")
    assert _to(toybox, "NOT_LOADED", disabled_by=None), "not running yet"
    assert _to(toybox, "SETUP_IN_PROGRESS")
    assert _to(toybox, "LOADED") is None


def test_one_that_keeps_failing_and_then_recovers(toybox):
    _start(toybox)
    assert _to(toybox, "SETUP_RETRY") is None
    assert _to(toybox, "SETUP_IN_PROGRESS") is None
    assert _to(toybox, "SETUP_RETRY")
    assert _to(toybox, "SETUP_IN_PROGRESS"), "it does not come and go with each try"
    assert _to(toybox, "LOADED") is None
    assert _to(toybox, "SETUP_ERROR")


def test_removing_the_entry_clears_it(toybox):
    toybox.addons[0].disabled_by, toybox.addons[0].state = "user", ConfigEntryState.NOT_LOADED
    assert _start(toybox)
    gone = toybox.addons.pop()
    assert _to(toybox, "NOT_LOADED", change="REMOVED", entry=gone) is None
    assert toybox.reloads == ["entry-1"], "and the core sets itself up again"


def test_one_running_entry_is_enough(toybox):
    toybox.addons.append(types.SimpleNamespace(entry_id="toy2", domain=ADDON_TOYBOX, state=ConfigEntryState.SETUP_ERROR, disabled_by=None))
    assert _start(toybox) is None


def test_a_calibration_entry_that_is_not_running_gets_the_core_s_notice(house, monkeypatch):  # noqa: F811
    _with_addon(house, monkeypatch, ADDON_CALIBRATION).addons[0].state = ConfigEntryState.SETUP_ERROR
    assert _start(house) is None, "the Toybox has no entry"
    notice = issues(house.hass)["sextant", "addon_not_running_sextant_calibration"]
    assert notice["translation_placeholders"] == {"name": "Sextant Calibration"}


def test_the_text_and_the_names():
    root = Path(sextant.__file__).parent
    texts = json.loads((root / "translations/en.json").read_text(encoding="utf-8"))["issues"]
    for key in ("addon_not_running", "addon_files_missing"):
        texts[key]["title"].format(name=""), texts[key]["description"].format(name="")   # no other placeholder
        # Sextant makes none of an add-on's sensors itself any more, so removing the entry gives none back.
        assert "back to Sextant" not in texts[key]["description"] and "receiver" not in texts[key]["description"].lower()
        assert "stays" in texts[key]["description"]
    assert set(ADDON_NAMES) == set(FAMILY[1:])
    for domain, name in ADDON_NAMES.items():
        if domain == ADDON_CALIBRATION and not (root.parents[1] / "addons" / domain).exists():
            continue   # the folder arrives with the add-on, in the plan's second pull request
        manifest = root.parents[1] / f"addons/{domain}/custom_components/{domain}/manifest.json"
        assert json.loads(manifest.read_text(encoding="utf-8"))["name"] == name
