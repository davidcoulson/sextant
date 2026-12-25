"""Sextant Calibration, an add-on to Sextant.

It imports nothing from Sextant: it asks the object in hass.data["sextant"]["api"], fetched anew each time,
so a reload of Sextant's code never leaves it holding the old one.
"""
import json
import logging
from pathlib import Path

from homeassistant.config_entries import SIGNAL_CONFIG_ENTRY_CHANGED, ConfigEntryChange, ConfigEntryState
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import ConfigEntryNotReady, HomeAssistantError
from homeassistant.helpers import issue_registry as ir
from homeassistant.helpers.dispatcher import async_dispatcher_connect

from . import handover, requires, resources
from .const import DOMAIN, INTERFACES, MIN_SEXTANT, PARENT, PARENT_NAME, PARENT_URL

_LOGGER = logging.getLogger(__name__)

# The version this module's code is, read at import (which runs in the import executor).
_CODE_VERSION = json.loads((Path(__file__).parent / "manifest.json").read_text())["version"]

_PLATFORMS = ["binary_sensor"]
_HALFWAY = (ConfigEntryState.SETUP_IN_PROGRESS, ConfigEntryState.UNLOAD_IN_PROGRESS)


def core(hass):
    """Sextant's interface while it is set up, else None."""
    return (hass.data.get(PARENT) or {}).get("api")


from . import calibration  # noqa: E402 - it imports core; here, as a first import in a coroutine blocks the event loop

# What Sextant's five services do here. It has checked the caller and the fields.
_SERVICES = {
    "start_calibration": lambda hass, data: calibration.start(hass, data["floor"], data.get("duration")),
    "cancel_calibration": lambda hass, data: calibration.cancel(hass),
    "apply_corrections": lambda hass, data: calibration.apply(hass, data.get("floor")),
    "reset_corrections": lambda hass, data: calibration.reset(hass, data.get("floor")),
    "set_auto_calibration": lambda hass, data: calibration.set_auto(hass, bool(data["enabled"])),
}


def _parent_entries(hass) -> list:
    return hass.config_entries.async_entries(PARENT, include_ignore=False, include_disabled=False)


async def check_parent(hass) -> bool:
    """Whether a Sextant this add-on can use is running; when not, Repairs says what to do about it."""
    # Read first, so nothing changes between the verdict and what the caller does with it.
    on_disk = await hass.async_add_executor_job(
        requires.read_manifest_version, hass.config.path(f"custom_components/{PARENT}/manifest.json"))
    entries, api = _parent_entries(hass), core(hass)
    if not entries:
        state = "missing"
    # By its state, not the flag "sextant_reloading": that is still set when hot_reload fires.
    elif not any(entry.state is ConfigEntryState.LOADED for entry in entries):
        return False   # starting, or failed, which Home Assistant shows itself: the notice stays as it is
    elif api is not None and api.interface > max(INTERFACES):
        state = "too_new"
    elif api is None or api.interface not in INTERFACES or requires.verdict(True, api.release, MIN_SEXTANT) != "ok":
        have = requires.parse_version(on_disk)
        # The update is there but the old code still runs: updating again would not help.
        state = "not_loaded" if have is not None and have >= requires.parse_version(MIN_SEXTANT) else "too_old"
    else:
        state = "ok"
    return requires.report(hass, domain=DOMAIN, needs=PARENT, name=PARENT_NAME, url=PARENT_URL, state=state,
                           installed=on_disk if api is None else api.release, minimum=MIN_SEXTANT)


def _clear_marketplace_restart(hass) -> None:
    """Drop Marketplace's "restart to finish the update" repair once that version runs: it cannot see reload_code."""
    # shortcut: no check for an update that changed only frontend files (the core's same_code case), add it if a stale notice is seen
    for (domain, issue_id), issue in list(ir.async_get(hass).issues.items()):
        if (domain == "marketplace" and issue_id.startswith("restart_required_")
                and issue.issue_domain == DOMAIN and issue_id.endswith(f"/{_CODE_VERSION}")):
            ir.async_delete_issue(hass, domain, issue_id)


def _register(hass, api) -> list:
    """Answer Sextant's calibration commands and services, and give its self-test the window: the removers."""
    async def status(hass, msg) -> dict:
        return calibration.status(calibration.get_state(hass))

    def service(run):
        async def handler(call) -> None:
            try:
                await run(hass, call.data)
            except ValueError as err:   # a refusal: an action that failed, not a traceback in the log
                raise HomeAssistantError(str(err)) from err
        return handler

    return [api.register_command("sextant/calibration/status", status),
            api.register_command("sextant/calibration/action", calibration.action),
            *(api.register_service(name, service(run)) for name, run in _SERVICES.items()),
            api.range_window_source(lambda: calibration.window(hass))]


async def _stop(hass) -> None:
    """End the run and save the window, and then take the registrations back: no later call starts a run nobody owns."""
    await calibration.shutdown(hass)
    for remove in calibration.get_state(hass).get("removers", ()):
        remove()


async def async_setup_entry(hass, entry) -> bool:
    """Set up, or wait for Sextant: Home Assistant tries again by itself."""
    if not await check_parent(hass):
        raise ConfigEntryNotReady("Waiting for a Sextant that this version can use; if Sextant is running, see Repairs")
    _clear_marketplace_restart(hass)

    async def _check_again() -> None:
        # Halfway through a setup or unload there is no verdict yet, and its end is another change.
        if not await check_parent(hass) and not any(e.state in _HALFWAY for e in _parent_entries(hass)):
            hass.config_entries.async_schedule_reload(entry.entry_id)   # and that setup waits

    @callback
    def _on_entry_change(change, changed) -> None:
        """Any integration's config entry was added, removed or changed state."""
        # An ordinary reload of Sextant passes through these states; a disabled one stays there.
        if changed.domain == PARENT and (change is not ConfigEntryChange.UPDATED or changed.disabled_by
                                         or changed.state not in (ConfigEntryState.NOT_LOADED, *_HALFWAY)):
            entry.async_create_background_task(hass, _check_again(), f"{DOMAIN} check {PARENT}")

    @callback
    def _on_hot_reload(event) -> None:
        if event.data.get("domain") == PARENT:
            entry.async_create_background_task(hass, _check_again(), f"{DOMAIN} check {PARENT}")

    entry.async_on_unload(async_dispatcher_connect(hass, SIGNAL_CONFIG_ENTRY_CHANGED, _on_entry_change))
    entry.async_on_unload(hass.bus.async_listen("hot_reload", _on_hot_reload))
    # After the listeners, so a change of Sextant while this waits is not missed.
    try:
        await handover.take_over(hass, entry)
    # The next try goes on from here, but a removal that failed raises its first error again until a restart.
    except Exception as err:  # noqa: BLE001 - whatever stopped it, setup waits
        raise ConfigEntryNotReady(f"Could not take the calibrating sensor over from Sextant: {err}") from err
    await calibration.restore(hass)
    if (api := core(hass)) is None:   # gone while this waited
        raise ConfigEntryNotReady("Waiting for Sextant")
    # In the state, for an unload to call them early; a second call does nothing.
    cal = calibration.get_state(hass)
    cal["removers"] = removers = _register(hass, api)
    for remove in removers:
        entry.async_on_unload(remove)

    @callback
    def _on_layout_changed(event) -> None:
        calibration.refresh(hass)

    async def _on_stop(event) -> None:
        await calibration.shutdown(hass)

    entry.async_on_unload(hass.bus.async_listen("sextant_layout_changed", _on_layout_changed))
    entry.async_on_unload(hass.bus.async_listen(EVENT_HOMEASSISTANT_STOP, _on_stop))
    # Last of what can fail, so nothing after it leaves the platform behind.
    entry.runtime_data = None   # what binary_sensor.py says of its own setup, not what it said the time before
    try:
        await resources.async_load(hass, entry, _CODE_VERSION)
        await hass.config_entries.async_forward_entry_setups(entry, _PLATFORMS)
        # Home Assistant only logs what a platform raises. The entry would be loaded, with no sensor.
        # shortcut: not seen when the platform fails in Home Assistant's own retry of it (binary_sensor.py), have it reload the entry if that happens
        if entry.runtime_data is None:
            await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)   # or the next try finds it set up already
            raise ConfigEntryNotReady("Its sensor could not be set up; the log has the cause")
    except Exception:
        await _stop(hass)   # a call can have started a run by now, and a failed setup is never unloaded
        hass.data.pop(DOMAIN, None)
        raise

    async def _resume_auto() -> None:
        try:
            proxies = core(hass).proxies()
            if not proxies["version"]:   # at a restart Sextant reads its layout once Home Assistant has started
                removers.append(core(hass).after_cycle(_after_cycle))
            elif proxies["auto_calibration"] and cal["mode"] == "off":   # the user's own run goes on
                await calibration.set_auto(hass, True)
        except Exception as err:  # noqa: BLE001 - the user can still turn it on
            if not cal.get("closed"):   # an unload or a stop refuses it, which is no fault
                _LOGGER.warning("Could not resume auto-calibration: %s", err)

    @callback
    def _after_cycle() -> None:
        if core(hass).proxies()["version"]:
            removers.pop()()   # its own, the last one added: this happens once
            entry.async_create_background_task(hass, _resume_auto(), f"{DOMAIN} resume auto")

    await _resume_auto()
    return True


async def async_unload_entry(hass, entry) -> bool:
    """What it adds to hass.data goes here, as reload_code leaves it to this unload; the static paths stay (resources.py).

    Never the flags "<domain>_reloading" and "<domain>_reload_blocked": they are reload_code's."""
    await _stop(hass)
    unloaded = await hass.config_entries.async_unload_platforms(entry, _PLATFORMS)
    if unloaded:
        hass.data.pop(DOMAIN, None)   # after the platform: the sensor's reads make it
    return unloaded


async def async_remove_entry(hass, entry) -> None:
    """Drop its notice, which one removed while it waited would leave until a restart, and give the sensor back."""
    ir.async_delete_issue(hass, DOMAIN, f"needs_{PARENT}")
    handover.give_back(hass)
