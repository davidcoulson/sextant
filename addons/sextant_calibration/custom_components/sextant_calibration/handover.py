"""Taking the calibrating sensor over from Sextant, and giving it back.

Its registry entry is moved, never made again: the entity id, its history and the user's own changes hang on it.
"""
from homeassistant.core import callback
from homeassistant.helpers import entity_registry as er

from .const import DOMAIN, ENTITY_ID, PARENT, UNIQUE_ID


@callback
def _registered(hass, platform: str) -> str | None:
    """The sensor's entity id, whatever the user renamed it to, if it belongs to this integration."""
    return er.async_get(hass).async_get_entity_id("binary_sensor", platform, UNIQUE_ID)


@callback
def _move(hass, old: str, new: str, entry_id: str) -> None:
    if entity_id := _registered(hass, old):
        er.async_get(hass).async_update_entity_platform(entity_id, new, new_config_entry_id=entry_id)


async def take_over(hass, entry) -> None:
    """Make Sextant's sensor this entry's, before its own is added: that then finds its old entry.

    With it Sextant ends its own calibration run and saves its window, which this add-on reads."""
    from . import core  # noqa: PLC0415 - the package imports this module

    # Also with neither holding it, the user having deleted it: Sextant may still be saving its window.
    if _registered(hass, PARENT) or not _registered(hass, DOMAIN):
        # First: the registry refuses to move an entity that is loaded. Sextant keeps it under its fixed id.
        await core(hass).release_entities([ENTITY_ID])
        _move(hass, PARENT, DOMAIN, entry.entry_id)


@callback
def give_back(hass) -> None:
    """Make it Sextant's again. It hears of this entry's removal by itself, and then makes the sensor."""
    # Without a Sextant entry it stays, and Home Assistant deletes it with this one's.
    for parent in hass.config_entries.async_entries(PARENT)[:1]:
        _move(hass, DOMAIN, PARENT, parent.entry_id)
