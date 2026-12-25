"""Taking the two sensors over from Sextant, and giving them back.

Their registry entries are moved, never made again: the entity id, its history and the user's own changes hang on them.
"""
import logging

from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, PARENT

_LOGGER = logging.getLogger(__name__)
# Sextant keeps each under this id with "sensor." in front, whatever the user renamed it to.
_UNIQUE_IDS = ("sextant_cat_activity", "sextant_holiday")


@callback
def _registered(hass, platform: str) -> list[str]:
    """The entity ids of those of the two that belong to this integration."""
    registry = er.async_get(hass)
    return [found for uid in _UNIQUE_IDS if (found := registry.async_get_entity_id("sensor", platform, uid))]


@callback
def _move(hass, old: str, new: str, entry_id: str) -> Exception | None:
    """Move each that can be moved; the first error, if any."""
    error = None
    for entity_id in _registered(hass, old):
        try:
            er.async_get(hass).async_update_entity_platform(entity_id, new, new_config_entry_id=entry_id)
        except Exception as err:  # noqa: BLE001 - one that stays must not keep the other
            _LOGGER.warning("Could not move %s from %s to %s: %s", entity_id, old, new, err)
            error = error or err
    return error


async def take_over(hass, entry) -> None:
    """Make Sextant's two sensors this entry's, before its own are added: those then find their old entries."""
    from . import core  # noqa: PLC0415 - the package imports this module

    if _registered(hass, PARENT):
        # First: the registry refuses to move an entity that is loaded.
        await core(hass).release_entities([f"sensor.{uid}" for uid in _UNIQUE_IDS])
        if error := _move(hass, PARENT, DOMAIN, entry.entry_id):
            raise error


@callback
def give_back(hass) -> None:
    """Make both Sextant's again. It hears of this entry's removal by itself, and then makes the sensors."""
    # Without a Sextant entry they stay, and Home Assistant deletes them with this one's.
    for parent in hass.config_entries.async_entries(PARENT)[:1]:
        _move(hass, DOMAIN, PARENT, parent.entry_id)
