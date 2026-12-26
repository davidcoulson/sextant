"""The add-on's setup, and its check that a Sextant it can use is running."""
import asyncio
import json
import re
import string
import types
from pathlib import Path

import pytest

import sextant_pets_toybox as toybox
from conftest import make_hass
from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange, ConfigEntryState
from homeassistant.exceptions import ConfigEntryNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.dispatcher import async_dispatcher_send
from sextant_pets_toybox import sensor
from sextant_pets_toybox.config_flow import ToyboxConfigFlow
from sextant_pets_toybox.const import CORE_DEVICE, DOMAIN, INTERFACES, MIN_SEXTANT

NOTICE = (DOMAIN, "needs_sextant")
PACKAGE = Path(toybox.__file__).parent


class _Entry:
    entry_id = "toy"

    def __init__(self):
        self.on_unload = []

    def async_on_unload(self, stop):
        self.on_unload.append(stop)

    def async_create_background_task(self, hass, coro, name):
        asyncio.run(coro)


def _house(tmp_path, *, on_disk=None, release=MIN_SEXTANT, interface=INTERFACES[-1], state="LOADED"):
    """Home Assistant with a running Sextant that will do, unless told otherwise. ``release`` None: it has no api."""
    hass = make_hass(tmp_path)
    core = types.SimpleNamespace(entry_id="core", domain="sextant", state=ConfigEntryState[state], disabled_by=None)
    house = types.SimpleNamespace(hass=hass, core=core, cores=[core], entry=_Entry(), reloads=[], listeners={}, api=None,
                                  platforms=[], static=[])

    async def forward(entry, platforms):
        house.platforms.extend(platforms)
        entry.runtime_data = "ready"   # as sensor.py says once both sensors are made

    async def unload(entry, platforms):
        for platform in platforms:
            house.platforms.remove(platform)
        return True

    if release is not None:
        house.api = types.SimpleNamespace(interface=interface, release=release)
        hass.data["sextant"] = {"api": house.api}
    if on_disk is not None:
        manifest = tmp_path / "custom_components/sextant/manifest.json"
        manifest.parent.mkdir(parents=True)
        manifest.write_text(json.dumps({"version": on_disk}))
    hass.config_entries = types.SimpleNamespace(
        async_entries=lambda domain, include_ignore=True, include_disabled=True: [
            e for e in house.cores if e.domain == domain and (include_disabled or not e.disabled_by)],
        async_schedule_reload=house.reloads.append,
        async_forward_entry_setups=forward, async_unload_platforms=unload)

    async def serve(configs):
        house.static.extend(configs)

    hass.http = types.SimpleNamespace(async_register_static_paths=serve)
    hass.bus.async_listen = lambda event, target: (house.listeners.update({event: target})
                                                   or (lambda: house.listeners.pop(event)))
    return house


def _set_up(house):
    return asyncio.run(toybox.async_setup_entry(house.hass, house.entry))


def _waits(house):
    with pytest.raises(ConfigEntryNotReady):
        _set_up(house)
    assert house.entry.on_unload == house.platforms == []
    return house.hass.data.get("issues", {}).get(NOTICE)


def _changed(house, change="UPDATED", domain="sextant"):
    changed = house.core if domain == "sextant" else types.SimpleNamespace(domain=domain, state=ConfigEntryState.LOADED, disabled_by=None)
    async_dispatcher_send(house.hass, SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange[change], changed)


def _hot_reload(house, domain="sextant"):
    house.listeners["hot_reload"](types.SimpleNamespace(data={"domain": domain}))


@pytest.mark.parametrize("disabled", [False, True])
def test_without_the_core_setup_waits_and_says_why(tmp_path, disabled):
    house = _house(tmp_path, release=None, state="NOT_LOADED")
    if disabled:
        house.core.disabled_by = "user"
    else:
        house.cores.clear()
    assert _waits(house)["translation_key"] == "needs_missing"


def test_a_core_without_the_interface_is_too_old(tmp_path):
    issue = _waits(_house(tmp_path, release=None, on_disk="2026.12.24.4"))
    assert issue["translation_key"] == "needs_too_old"
    assert issue["translation_placeholders"]["installed"] == "2026.12.24.4"
    assert issue["translation_placeholders"]["minimum"] == MIN_SEXTANT


def test_an_old_core_or_a_lower_interface_is_too_old(tmp_path):
    house = _house(tmp_path, release="2026.12.1.1")
    issue = _waits(house)
    assert issue["translation_key"] == "needs_too_old" and issue["translation_placeholders"]["installed"] == "2026.12.1.1"
    house.api.release, house.api.interface = MIN_SEXTANT, 0
    house.hass.data["issues"].clear()
    assert _waits(house)["translation_key"] == "needs_too_old"


@pytest.mark.parametrize("release", [None, "2026.12.1.1"])
def test_a_core_updated_on_disk_but_not_running_needs_a_restart(tmp_path, release):
    assert _waits(_house(tmp_path, release=release, on_disk=MIN_SEXTANT))["translation_key"] == "needs_not_loaded"


def test_an_interface_newer_than_it_knows_is_refused(tmp_path):
    # The release and the file on disk are fine: only Pets Toybox itself needs an update.
    assert _waits(_house(tmp_path, interface=2, on_disk=MIN_SEXTANT))["translation_key"] == "needs_too_new"


def test_a_core_that_is_still_starting_raises_no_notice(tmp_path):
    house = _house(tmp_path, release=None, on_disk="2026.12.24.4", state="SETUP_IN_PROGRESS")
    assert _waits(house) is None
    house.core.state = ConfigEntryState.SETUP_RETRY
    assert _waits(house) is None
    house.hass.data["issues"] = {NOTICE: "from before"}
    assert _waits(house) == "from before"


@pytest.mark.parametrize("release", [MIN_SEXTANT, "2027.1.1.1", "dev"])
def test_a_good_core_sets_up_and_clears_the_notice(tmp_path, release):
    house = _house(tmp_path, release=release)
    house.hass.data["issues"] = {NOTICE: {}}
    assert _set_up(house) is True
    assert house.platforms == ["sensor"]
    assert house.hass.data["issues"] == {} and house.reloads == []


def _with_the_real_platform(house, monkeypatch):
    """The forward as Home Assistant does it: whatever the platform raises stops there."""
    dr.async_get(house.hass).add({CORE_DEVICE})
    added = []

    async def forward(entry, platforms):
        house.platforms.extend(platforms)
        try:
            await sensor.async_setup_entry(house.hass, entry, added.extend)
        except Exception:  # noqa: BLE001 - PlatformNotReady gets a retry of its own, the rest a line in the log
            pass

    house.hass.config_entries.async_forward_entry_setups = forward
    return added


def test_a_sensor_platform_that_fails_makes_setup_wait_and_leaves_nothing_behind(tmp_path, monkeypatch):
    house = _house(tmp_path)
    added = _with_the_real_platform(house, monkeypatch)

    def broken():
        raise RuntimeError("a bug")

    monkeypatch.setattr(sensor, "ToyboxHolidaySensor", broken)
    with pytest.raises(ConfigEntryNotReady, match="sensors could not be set up"):
        _set_up(house)
    assert house.platforms == added == []   # unloaded, or the next try would find it set up already
    monkeypatch.undo()
    assert _set_up(house) is True
    assert house.platforms == ["sensor"] and len(added) == 2
    # And again after one that worked: what it said then does not count now.
    house.platforms.clear()
    monkeypatch.setattr(sensor, "ToyboxHolidaySensor", broken)
    with pytest.raises(ConfigEntryNotReady):
        _set_up(house)


def test_a_sensor_platform_that_waits_for_the_core_is_left_to_home_assistants_own_retry(tmp_path, monkeypatch):
    house = _house(tmp_path)
    added = _with_the_real_platform(house, monkeypatch)
    dr.async_get(house.hass).devices.clear()
    assert _set_up(house) is True
    assert house.platforms == ["sensor"] and added == []


def test_a_core_reload_to_an_unsupported_version_reloads_toybox(tmp_path):
    house = _house(tmp_path)
    house.hass.data["sextant_reloading"] = True   # hot_reload comes while it is still set
    _set_up(house)
    _hot_reload(house)
    assert house.reloads == []   # the new version will do
    house.api.release = "2026.12.1.1"
    _hot_reload(house, "bermuda")
    assert house.reloads == []
    _hot_reload(house)
    assert house.reloads == ["toy"]


def test_a_refused_second_reload_of_the_core_is_not_judged_halfway(tmp_path):
    """It fires hot_reload too, while the first one is at work."""
    house = _house(tmp_path)
    _set_up(house)
    for state in ("SETUP_IN_PROGRESS", "UNLOAD_IN_PROGRESS"):
        house.core.state = ConfigEntryState[state]
        _hot_reload(house)
    assert house.reloads == []


def test_a_core_entry_that_changes_is_checked_again(tmp_path):
    house = _house(tmp_path)
    _set_up(house)
    del house.hass.data["sextant"]   # as while it reloads
    for state in ("UNLOAD_IN_PROGRESS", "NOT_LOADED", "SETUP_IN_PROGRESS"):
        house.core.state = ConfigEntryState[state]
        _changed(house)
    house.hass.data["sextant"] = {"api": house.api}
    house.core.state = ConfigEntryState.LOADED
    _changed(house)
    _changed(house, domain="bermuda")
    assert house.reloads == [] and NOTICE not in house.hass.data["issues"]

    house.core.state = ConfigEntryState.SETUP_ERROR
    _changed(house)
    assert house.reloads == ["toy"] and NOTICE not in house.hass.data["issues"]
    house.core.state, house.core.disabled_by = ConfigEntryState.NOT_LOADED, "user"
    _changed(house)
    assert house.reloads == ["toy"] * 2 and house.hass.data["issues"][NOTICE]["translation_key"] == "needs_missing"
    house.hass.data["issues"].clear()
    house.cores.clear()
    house.core.disabled_by = None
    _changed(house, "REMOVED")
    assert house.reloads == ["toy"] * 3 and house.hass.data["issues"][NOTICE]["translation_key"] == "needs_missing"


def test_unload_leaves_none_of_its_own_data_but_what_must_outlive_it(tmp_path):
    house = _house(tmp_path)
    flags = {f"{DOMAIN}_reloading": True, f"{DOMAIN}_reload_blocked": True}
    house.hass.data.update(flags)
    paths = {f"{DOMAIN}_static_paths": {f"/{DOMAIN}/{toybox._CODE_VERSION}"}}   # which Home Assistant cannot take back
    _set_up(house)
    assert asyncio.run(toybox.async_unload_entry(house.hass, house.entry)) is True
    for stop in house.entry.on_unload:   # as Home Assistant does after it
        stop()
    assert {k: v for k, v in house.hass.data.items() if k.startswith(DOMAIN)} == flags | paths
    assert house.listeners == {} and house.platforms == []
    house.cores.clear()
    _changed(house, "REMOVED")
    assert house.reloads == []


def test_removed_while_it_waits_it_takes_its_notice_along(tmp_path):
    house = _house(tmp_path, release=None, on_disk="2026.12.24.4")
    house.hass.data["issues"] = {("sextant", "needs_bermuda"): "the core's own"}
    assert _waits(house)
    asyncio.run(toybox.async_remove_entry(house.hass, house.entry))
    assert list(house.hass.data["issues"]) == [("sextant", "needs_bermuda")]


def test_setup_clears_the_restart_notice_of_the_running_version(tmp_path, monkeypatch):
    monkeypatch.setattr(toybox, "_CODE_VERSION", "2026.12.25.1")
    house = _house(tmp_path)
    notice = lambda domain: types.SimpleNamespace(issue_domain=domain)  # noqa: E731
    others = {
        ("marketplace", "restart_required_1_tags/2026.12.25.2"): notice(DOMAIN),   # downloaded later
        ("marketplace", "restart_required_1_tags/2026.12.25.11"): notice(DOMAIN),
        ("marketplace", "restart_required_2_tags/2026.12.25.1"): notice("sextant"),
        ("marketplace", "critical_tags/2026.12.25.1"): notice(DOMAIN),
    }
    house.hass.data["issues"] = {("marketplace", "restart_required_1_tags/2026.12.25.1"): notice(DOMAIN), **others}
    _set_up(house)
    assert house.hass.data["issues"] == others


def test_the_config_flow_is_one_confirmation():
    flow = ToyboxConfigFlow()
    assert asyncio.run(flow.async_step_user())["step_id"] == "user"
    made = asyncio.run(flow.async_step_user({}))
    assert (made["type"], made["title"], made["data"]) == ("create_entry", "Sextant Pets Toybox", {})


def test_every_notice_has_a_text_that_uses_only_what_report_fills_in():
    issues = json.loads((PACKAGE / "translations/en.json").read_text())["issues"]
    assert set(issues) == {"needs_missing", "needs_too_old", "needs_not_loaded", "needs_too_new"}
    for issue in issues.values():
        fields = {field for text in issue.values() for _t, field, _s, _c in string.Formatter().parse(text) if field}
        assert fields <= {"name", "installed", "minimum", "url"}


def test_the_code_version_is_the_manifests_and_nothing_comes_from_the_core():
    assert toybox._CODE_VERSION == json.loads((PACKAGE / "manifest.json").read_text())["version"]
    source = "".join(path.read_text() for path in PACKAGE.rglob("*.py"))
    assert not re.search(r"custom_components\.sextant\b(?!_)|(?:from|import) sextant\b", source)
