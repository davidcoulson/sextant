"""What an add-on integration gets of Sextant: the object in hass.data["sextant"]["api"].

An add-on imports nothing from this package and fetches the object each time it needs something, so
sextant.reload_code never leaves it holding old code. INTERFACE goes up when something here changes meaning.
"""
import asyncio
import json
import logging
import math
from collections.abc import Awaitable, Callable, Iterable, Mapping, Sequence
from importlib import import_module

import voluptuous as vol
from homeassistant.core import HomeAssistant, ServiceCall
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import config_validation as cv
from homeassistant.helpers.service import async_register_admin_service

from . import calibration, world
from .activity import FAST_WEIGHT
from .const import ADDON_COMMANDS, ADDON_SERVICES, DOMAIN
from .storage import LAYOUT_LOCK, get_layout, get_layout_for_edit, get_layout_version, load_truth, save_layout

_LOGGER = logging.getLogger(__name__)

INTERFACE = 1
# Not inside hass.data["sextant"], which reload_code drops whole: this key is on _reset_runtime_state's keep list.
AFTER_CYCLE = "sextant_after_cycle"
# {"commands": {name: (key, handler)}, "services": the same, "window": {key: snapshot}}, on that keep list too.
REGISTERED = "sextant_registered"
# What an add-on may put in a floor's stamp, which goes with the layout to every browser.
REASON_MAX = 500     # characters of a revert's reason
SELFTEST_MAX = 4096  # characters of a revert's verdict as JSON; the core's own is under 400
# What a calibration command or service answers with no handler of Sextant Calibration's.
NO_CALIBRATION = "Sextant Calibration is not installed, or not running"
# The fields of each service an add-on may answer: fixed here, as its name is (const.ADDON_SERVICES).
_SERVICE_SCHEMAS = {
    "start_calibration": vol.Schema({
        vol.Required("floor"): cv.string,
        vol.Optional("duration", default=600): vol.All(vol.Coerce(int), vol.Range(min=60, max=3600)),
    }),
    "cancel_calibration": vol.Schema({}),
    "apply_corrections": vol.Schema({vol.Optional("floor"): cv.string}),
    "reset_corrections": vol.Schema({vol.Optional("floor"): cv.string}),
    "set_auto_calibration": vol.Schema({vol.Required("enabled"): cv.boolean}),
}
# The keys of the callbacks that failed on their last call, each warned about already.
_failing = set()


def _core():
    """The integration module (sextant/__init__), imported lazily: it imports us."""
    return import_module(__package__)


@world.reads("entries.addon", default=False)
def addon_owns(hass, domain: str) -> bool:
    """Whether an add-on has taken over its sensors: it has a config entry, disabled or not.

    When that is removed the core reloads itself and makes the sensors again (async_setup_entry)."""
    entries = getattr(getattr(hass, "config_entries", None), "async_entries", None)
    return entries is not None and bool(entries(domain))


class SextantApi:
    """Version 1 of the interface."""

    interface = INTERFACE

    def __init__(self, hass):
        self._hass = hass
        self.release: str = _core()._CODE_VERSION

    def pet_activity(self) -> dict:
        """Each classed thing's class, owner and activity points by hour, as copies.

        No things until the layout is loaded, which at a restart is when Home Assistant has started."""
        layout = get_layout(self._hass)
        if not isinstance(layout, dict):   # a fresh install's is an empty list
            layout = {}
        owners = layout.get("thing_owners") or {}
        activity = _core()._cat_activity
        return {"fast_weight": FAST_WEIGHT,
                "things": {slug: {"class": cls, "owner": owners.get(slug), "buckets": dict(activity.get(slug) or {})}
                           for slug, cls in (layout.get("thing_classes") or {}).items()}}

    def after_cycle(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` after every pass of the positioning loop in which Sextant publishes its own sensors, a
        pass with too little to solve included, until the returned remover is called.

        It is a plain function and a quick one: it runs inside the positioning pass, which waits for it, and an
        ``async def`` would never run. It stays registered across a reload of Sextant, so in it fetch
        hass.data["sextant"]["api"] each time (it is always there then) rather than keep the object, and call
        the remover when your config entry unloads: ``entry.async_on_unload(api.after_cycle(callback))``."""
        callbacks = self._hass.data.setdefault(AFTER_CYCLE, {})
        key = object()   # its own, so a remover called twice cannot take out another registration of the same function
        callbacks[key] = callback

        def remove() -> None:
            callbacks.pop(key, None)
            _failing.discard(key)

        return remove

    def register_command(self, name: str, handler: Callable[[HomeAssistant, dict], Awaitable[dict]]) -> Callable[[], None]:
        """Answer this websocket command of the core's (const.ADDON_COMMANDS) until the returned remover is called.

        ``handler(hass, msg)`` answers the result. A later registration of the name replaces this one, and like
        after_cycle's it stays across a reload of Sextant."""
        forget = self._register("commands", ADDON_COMMANDS, name, handler)

        def remove() -> None:   # nothing answered: Home Assistant refuses an unload callback that answers something true
            forget()

        return remove

    def register_service(self, name: str, handler: Callable[[ServiceCall], Awaitable[None]]) -> Callable[[], None]:
        """Make the service ``sextant.<name>`` (const.ADDON_SERVICES) and answer it, until the returned remover is
        called: the service goes with its last handler. It is for administrators and has the fields the core keeps
        for it (services.yaml). Like a command's handler it stays across a reload of Sextant."""
        hass = self._hass
        before = _registered(hass, "services").get(name)
        forget = self._register("services", ADDON_SERVICES, name, handler)

        async def answer(call: ServiceCall) -> None:
            if (current := service(hass, name)) is None:   # taken out by a remover that could not remove the service
                raise HomeAssistantError(NO_CALIBRATION, translation_domain=DOMAIN, translation_key="calibration_not_running")
            await current(call)

        try:
            async_register_admin_service(hass, DOMAIN, name, answer, schema=_SERVICE_SCHEMAS[name])
        except BaseException:
            forget()   # no handler without its service
            if before is not None:   # whose service is still the one there, and whose remover knows this entry
                _registered(hass, "services")[name] = before
            raise

        def remove() -> None:
            if forget():
                hass.services.async_remove(DOMAIN, name)

        return remove

    def _register(self, kind: str, allowed: frozenset, name: str, handler: Callable) -> Callable[[], bool]:
        if name not in allowed:
            raise ValueError(f"{name} is not one of the {kind} an add-on may answer")
        handlers = _registered(self._hass, kind)
        handlers[name] = entry = (object(), handler)   # its own, as in after_cycle: the same function may come again

        def remove() -> bool:
            """Whether it was still the one registered, and so was taken out."""
            if mine := handlers.get(name) is entry:
                del handlers[name]
            return mine

        return remove

    def range_window_source(self, snapshot: Callable[[], dict[str, list[float]]]) -> Callable[[], None]:
        """Give the self-test its samples, until the returned remover is called: ``snapshot()`` answers
        {"tx|rx": [metres, ...]}, the ranges between the proxies, as copies.

        It is a plain function and a quick one: it runs on the event loop. The newest source is the one asked, and
        like after_cycle's it stays across a reload of Sextant."""
        sources = _registered(self._hass, "window")
        key = object()   # as in after_cycle
        sources[key] = snapshot

        def remove() -> None:
            sources.pop(key, None)
            _failing.discard(key)

        return remove

    def proxies(self) -> dict:
        """The placed proxies of each floor and what a calibration run needs of them, as copies: x and y in the
        floor's pixels, scale in pixels to the metre, height in metres. ``version`` is for apply_corrections."""
        layout = get_layout(self._hass)
        if not isinstance(layout, dict):   # a fresh install's is an empty list
            layout = {}
        return {"version": get_layout_version(self._hass), "target": calibration._calibration_target(layout),
                "auto_calibration": bool(layout.get("auto_calibration")),
                "floors": {floor.get("name"): {
                    "scale": float(floor["scale"]) if floor.get("scale") else None,
                    "auto": bool((floor.get("calibration") or {}).get("auto")),
                    "proxies": {str(r["entity_id"]): _proxy(r) for r in floor.get("receivers", []) if r.get("entity_id")}}
                    for floor in layout.get("floor", [])}}

    async def proxy_ranges(self) -> dict:
        """One round of the ranges between the proxies, over every floor: {"source": "ranging" | "dump",
        "pairs": {"tx|rx": [metres, ...]}, "matched": [slug, ...]}. Raises when Bermuda's dump fails."""
        return await calibration.collect_round(self._hass)

    async def apply_corrections(self, floor: str, factors: dict[str, float], *, auto: bool, stats: dict,
                                if_version: int | None = None) -> dict:
        """Store a floor's correction factors where the layout's target says, in the layout or in Bermuda.

        ``stats`` is {"pairs_used", "error_factor_before", "error_factor_after"}. Answers {"updated": int,
        "restart": [slug, ...], "stale": bool}. ``restart`` names the proxies whose offsets in Bermuda changed:
        drop the ranges they heard before. Stale: the layout is no longer ``if_version``, and nothing was written.
        A factor that is not a number from calibration.CORRECTION_MIN to calibration.CORRECTION_MAX, the range a
        solve of the core's is kept to, is a ValueError, and so is an ``auto`` or a ``stats`` of another shape:
        nothing is written. The factors are stored as floats."""
        factors = dict(factors)   # ours from here: the caller's may change while this waits for the lock
        low, high = calibration.CORRECTION_MIN, calibration.CORRECTION_MAX
        for slug, factor in factors.items():
            # Written so that a NaN fails it, and an int too large for a float is never converted.
            if isinstance(factor, bool) or not isinstance(factor, (int, float)) or not low <= factor <= high:
                raise ValueError(f"The correction for proxy {slug} is not a number from {low} to {high}: {factor!r}")
            factors[slug] = float(factor)   # a float of our own, not the caller's object
        if not isinstance(auto, bool):
            raise ValueError(f"auto is not true or false: {auto!r}")
        if not isinstance(stats, Mapping) or set(stats) != set(_STATS):
            raise ValueError(f"stats is not the three of {', '.join(_STATS)}")
        pairs = stats["pairs_used"]
        if isinstance(pairs, bool) or not isinstance(pairs, int) or pairs < 0:
            raise ValueError(f"pairs_used is not a count: {pairs!r}")
        stats = {"pairs_used": int(pairs), **{key: _finite(stats[key], key) for key in _STATS[1:]}}
        async with LAYOUT_LOCK:
            if if_version is not None and if_version != get_layout_version(self._hass):
                return {"updated": 0, "restart": [], "stale": True}
            layout = get_layout_for_edit(self._hass)
            if not layout:
                raise ValueError("No Sextant data saved.")
            stored = calibration._find_floor(layout, floor)
            if stored is None:
                raise ValueError(f'Floor "{floor}" no longer exists.')
            updated, restart = await calibration._write_floor_corrections(
                self._hass, layout, stored, {**stats, "receivers": factors}, auto=auto)
            return {"updated": updated, "restart": restart, "stale": False}

    async def revert_corrections(self, floor: str, *, reason: str, selftest: dict | None = None,
                                 if_version: int | None = None) -> dict[str, float]:
        """Take out the factors of a floor an automatic run last stored on, and keep why with it: what was removed.
        That is every factor on the floor, one set by hand before that run too: the stamp is the floor's.

        A proxy left out of calibration keeps its own. Nothing is removed or written, and the answer is {}, when the
        floor's corrections are not an automatic run's (set by hand since, or taken out already) or the layout is no
        longer ``if_version``. ``reason`` is at most REASON_MAX characters, and ``selftest`` plain JSON values of at
        most SELFTEST_MAX characters: anything else is a ValueError."""
        if not isinstance(reason, str) or len(reason) > REASON_MAX:
            raise ValueError(f"reason is not a text of at most {REASON_MAX} characters")
        if selftest is not None:
            try:
                if not isinstance(selftest, dict):
                    raise TypeError
                text = json.dumps(selftest, allow_nan=False)
                if len(text) > SELFTEST_MAX:
                    raise ValueError
                selftest = json.loads(text)   # the copy that is stored
            except (TypeError, ValueError, RecursionError):
                raise ValueError(f"selftest is not plain JSON values of at most {SELFTEST_MAX} characters") from None
        return await calibration.revert_floor_corrections(self._hass, floor, reason, selftest, if_version)

    async def reset_corrections(self, floor: str) -> int:
        """Remove every correction on this floor, the offsets Sextant wrote into Bermuda too: how many."""
        return await calibration.reset_corrections(self._hass, floor)

    async def set_auto_flag(self, enabled: bool) -> None:
        """Store whether calibration runs by itself. It starts and stops nothing."""
        async with LAYOUT_LOCK:
            layout = get_layout_for_edit(self._hass)
            if not layout:
                raise ValueError("No Sextant data saved yet.")
            if bool(layout.get("auto_calibration")) != bool(enabled):
                layout["auto_calibration"] = bool(enabled)
                await save_layout(self._hass, layout)

    async def selftest(self, samples: dict[str, list[float]], corrections: dict[str, float] | None = None,
                       floors: Iterable[str] | None = None) -> dict:
        """How far each proxy lands from its place when the others locate it, with these factors over the stored
        ones. It runs in another thread, so ``samples`` ({"tx|rx": [metres, ...]}) must be a copy."""
        return await self._hass.async_add_executor_job(_core().run_selftest, self._hass, samples, corrections, floors)

    async def truth_errors(self, floor: str, candidates: dict[str, dict[str, float]]) -> dict | None:
        """How far this floor's pins land under each named set of factors: {"marks": int, "<name>_m": metres, ...},
        or None with no pin to score."""
        marks = [m for m in (await load_truth(self._hass)).get("marks", []) if m.get("floor") == floor]
        if not marks:
            return None
        return await self._hass.async_add_executor_job(
            _core().truth_errors_by_corrections, get_layout(self._hass), marks, floor, candidates)

    async def release_entities(self, entity_ids) -> None:
        """Unload these of the core's sensors, so an add-on can take them over. Their registry entries stay.

        One the core does not make is nothing to do: the calibrating sensor, which Sextant Calibration asks for.

        Each is tried; then the first error is raised. A second call tries the ones that failed again, but Home
        Assistant raises a failed removal's first error on every later call, so that may take a restart."""
        sensors = self._hass.data.get("sextant_sensors") or {}
        error = None
        for entity_id in entity_ids:
            entity = sensors.pop(entity_id, None)
            try:
                # One disabled in the registry was never added to Home Assistant: there is nothing to unload.
                if getattr(entity, "hass", None) is not None:
                    await entity.async_remove()
            except Exception as err:  # noqa: BLE001 - raised below, once the others have gone
                sensors[entity_id] = entity
                error = error or err
        if error is not None:
            raise error


_STATS = ("pairs_used", "error_factor_before", "error_factor_after")


def _finite(value, what: str) -> float:
    """This number as a float of our own, or a ValueError naming it."""
    try:
        if not isinstance(value, bool) and isinstance(value, (int, float)) and math.isfinite(number := float(value)):
            return number
    except OverflowError:   # an int too large for a float
        pass
    raise ValueError(f"{what} is not a finite number: {value!r}")


def _proxy(receiver: dict) -> dict:
    cords, height, correction = receiver.get("cords") or {}, receiver.get("height"), receiver.get("correction")
    return {**{axis: None if cords.get(axis) is None else float(cords[axis]) for axis in ("x", "y")},
            # the ranges calibration._build_receiver_map takes, which leave out a hand-edited NaN
            "height": float(height) if isinstance(height, (int, float)) and 0 <= height <= 10 else None,
            "correction": float(correction) if isinstance(correction, (int, float)) and correction > 0 else None,
            "calibrate": receiver.get("calibrate") is not False}


def get(hass) -> SextantApi | None:
    """The object while Sextant is set up, else None."""
    return (hass.data.get(DOMAIN) or {}).get("api")


def _registered(hass, kind: str) -> dict:
    return hass.data.setdefault(REGISTERED, {}).setdefault(kind, {})   # each kind: the dict outlives a code reload


def command(hass, name: str) -> Callable | None:
    """The add-on's handler for this websocket command, if one is registered."""
    return _registered(hass, "commands").get(name, (None, None))[1]


def service(hass, name: str) -> Callable | None:
    """The add-on's handler for this service, if one is registered."""
    return _registered(hass, "services").get(name, (None, None))[1]


def range_window(hass) -> dict[str, list[float]] | None:
    """The newest source's samples, checked and as copies: none when it fails or answers anything but
    {"tx|rx": [finite number, ...]}, and None when no add-on gives any."""
    sources = _registered(hass, "window")
    if not sources:
        return None
    key, snapshot = list(sources.items())[-1]
    try:
        samples = snapshot()
        if not isinstance(samples, Mapping):
            raise TypeError("not a mapping")
        checked = {}
        for pair, ranges in samples.items():
            if not isinstance(pair, str) or isinstance(ranges, str) or not isinstance(ranges, Sequence):
                raise TypeError("not a text to a sequence")
            values = list(ranges)
            # All floats and finite, the usual case, is told in two passes in C: a call for each value held the
            # event loop for 0.4 s on a house-size window (3000 pairs of 720).
            if set(map(type, values)) - {float} or not all(map(math.isfinite, values)):
                values = [_finite(metres, "a range") for metres in values]
            checked[pair] = values
        _failing.discard(key)
        return checked
    except (Exception, asyncio.CancelledError):  # noqa: BLE001 - as in run_after_cycle
        _say_failed(key, snapshot, "range window source")
        return {}


def _say_failed(key, callback, what: str) -> None:
    """Log the error being handled: a warning the first time, until the callback has worked again."""
    if key not in _failing:   # not every cycle; and not the error's text, which may hold the add-on's values
        _failing.add(key)
        _LOGGER.warning("An add-on's %s failed (%s); debug logging of %s has the cause. "
                        "Not said again until it has worked", what, getattr(callback, "__module__", None), __name__)
    _LOGGER.debug("An add-on's %s %r failed", what, callback, exc_info=True)


def run_after_cycle(hass) -> None:
    """Call the add-ons' callbacks. Nothing one does reaches the positioning cycle."""
    if get(hass) is None:   # the first pass after a reload can come before the core is all set up
        return
    for key, callback in list(hass.data.get(AFTER_CYCLE, {}).items()):
        try:
            callback()
            _failing.discard(key)
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - nothing is awaited here, so a cancel is the add-on's own
            _say_failed(key, callback, "after-cycle callback")
