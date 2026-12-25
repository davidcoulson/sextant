"""What an add-on integration gets of Sextant: the object in hass.data["sextant"]["api"].

An add-on imports nothing from this package and fetches the object each time it needs something, so
sextant.reload_code never leaves it holding old code. INTERFACE goes up when something here changes meaning.
"""
import asyncio
import logging
from collections.abc import Callable
from importlib import import_module

from . import world
from .activity import FAST_WEIGHT
from .const import DOMAIN
from .storage import get_layout

_LOGGER = logging.getLogger(__name__)

INTERFACE = 1
# Not inside hass.data["sextant"], which reload_code drops whole: this key is on _reset_runtime_state's keep list.
AFTER_CYCLE = "sextant_after_cycle"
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

    async def release_entities(self, entity_ids) -> None:
        """Unload these of the core's sensors, so an add-on can take them over. Their registry entries stay.

        Each is tried; then the first error is raised. A second call tries the ones that failed again, but Home
        Assistant raises a failed removal's first error on every later call, so that may take a restart."""
        sensors = self._hass.data.get("sextant_sensors") or {}
        error = None
        for entity_id in entity_ids:
            entity = sensors.pop(entity_id, None)
            # One disabled in the registry was never added to Home Assistant: there is nothing to unload.
            if getattr(entity, "hass", None) is not None:
                try:
                    await entity.async_remove()
                except Exception as err:  # noqa: BLE001 - raised below, once the others have gone
                    sensors[entity_id] = entity
                    error = error or err
        if error is not None:
            raise error


def get(hass) -> SextantApi | None:
    """The object while Sextant is set up, else None."""
    return (hass.data.get(DOMAIN) or {}).get("api")


def run_after_cycle(hass) -> None:
    """Call the add-ons' callbacks. Nothing one does reaches the positioning cycle."""
    if get(hass) is None:   # the first pass after a reload can come before the core is all set up
        return
    for key, callback in list(hass.data.get(AFTER_CYCLE, {}).items()):
        try:
            callback()
            _failing.discard(key)
        except (Exception, asyncio.CancelledError):  # noqa: BLE001 - nothing is awaited here, so a cancel is the add-on's own
            if key not in _failing:   # not every cycle; and not the error's text, which may hold the add-on's values
                _failing.add(key)
                _LOGGER.warning("An add-on's after-cycle callback failed (%s); debug logging of %s has the cause. "
                                "Not said again until it has worked", getattr(callback, "__module__", None), __name__)
            _LOGGER.debug("An add-on's after-cycle callback %r failed", callback, exc_info=True)
