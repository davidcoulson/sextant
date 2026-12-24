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


def _core():
    """The integration module (sextant/__init__), imported lazily: it imports us."""
    return import_module(__package__)


@world.reads("entries.addon", default=False)
def addon_owns(hass, domain: str) -> bool:
    """Whether an add-on has taken over its sensors: it has a config entry, disabled or not, that is not being removed."""
    entries = getattr(getattr(hass, "config_entries", None), "async_entries", None)
    gone = hass.data.get(DOMAIN, {}).get("addons_gone", ())
    return entries is not None and any(entry.entry_id not in gone for entry in entries(domain))


class SextantApi:
    """Version 1 of the interface."""

    interface = INTERFACE

    def __init__(self, hass):
        self._hass = hass
        self.release: str = _core()._CODE_VERSION

    def pet_activity(self) -> dict:
        """Each classed thing's class, owner and activity points by hour, as copies.

        No things until the layout is loaded, which at a restart is when Home Assistant has started."""
        layout = get_layout(self._hass) or {}
        owners = layout.get("thing_owners") or {}
        activity = _core()._cat_activity
        return {"fast_weight": FAST_WEIGHT,
                "things": {slug: {"class": cls, "owner": owners.get(slug), "buckets": dict(activity.get(slug) or {})}
                           for slug, cls in (layout.get("thing_classes") or {}).items()}}

    def after_cycle(self, callback: Callable[[], None]) -> Callable[[], None]:
        """Call ``callback`` after each positioning cycle, across code reloads too, until the returned remover is called."""
        callbacks = self._hass.data.setdefault(AFTER_CYCLE, {})
        key = object()   # its own, so a remover called twice cannot take out another registration of the same function
        callbacks[key] = callback

        def remove() -> None:
            callbacks.pop(key, None)

        return remove

    async def release_entities(self, entity_ids) -> None:
        """Unload these of the core's sensors, so an add-on can take them over. Their registry entries stay."""
        sensors = self._hass.data.get("sextant_sensors") or {}
        for entity_id in entity_ids:
            entity = sensors.pop(entity_id, None)
            # One disabled in the registry was never added to Home Assistant: there is nothing to unload.
            if getattr(entity, "hass", None) is not None:
                await entity.async_remove()

    def addon_gone(self, domain: str) -> None:
        """An add-on's entry is being removed: set the core up again, with the sensors the add-on had."""
        entries = self._hass.config_entries
        # The entries, not the domain: the add-on added again later has a new one, and owns its sensors.
        gone = self._hass.data.setdefault(DOMAIN, {}).setdefault("addons_gone", set())
        gone.update(entry.entry_id for entry in entries.async_entries(domain))
        for entry in entries.async_entries(DOMAIN):
            entries.async_schedule_reload(entry.entry_id)


def get(hass) -> SextantApi | None:
    """The object while Sextant is set up, else None."""
    return (hass.data.get(DOMAIN) or {}).get("api")


def run_after_cycle(hass) -> None:
    """Call the add-ons' callbacks. Nothing one does reaches the positioning cycle."""
    for callback in list(hass.data.get(AFTER_CYCLE, {}).values()):
        try:
            callback()
        except (Exception, asyncio.CancelledError) as e:  # noqa: BLE001 - nothing is awaited here, so a cancel is the add-on's own
            _LOGGER.debug("An add-on's after-cycle callback failed: %r", e)
