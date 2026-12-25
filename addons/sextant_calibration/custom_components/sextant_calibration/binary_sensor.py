"""The calibrating sensor."""
from datetime import timedelta

from homeassistant.components.binary_sensor import BinarySensorEntity
from homeassistant.core import callback
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_interval

from . import _parent_entries
from .calibration import get_state
from .const import CORE_DEVICE, DOMAIN, ENTITY_ID, UNIQUE_ID

_CHECK = timedelta(seconds=5)


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Make the sensor. entry.runtime_data says how it ended; left alone, it failed (__init__.py)."""
    registry = dr.async_get(hass)
    device = next((found for parent in _parent_entries(hass)
                   if (found := registry.async_get_device_by_identifier(CORE_DEVICE, parent.entry_id))), None)
    if device is None:
        entry.runtime_data = "waiting"   # no failure: Home Assistant runs this again by itself
        raise PlatformNotReady("Waiting for Sextant")
    sensor = CalibratingSensor()
    # Not device_info: a device belongs to one config entry, so that would make a second one.
    sensor.device_entry = device
    hass.data[f"{DOMAIN}_sensor"] = sensor   # for a removal after an unload that failed (__init__.py)
    async_add_entities([sensor])
    entry.runtime_data = "ready"


class CalibratingSensor(BinarySensorEntity):
    """On while a calibration run samples (manual or auto).

    Light proxies follow it to forward the fleet's probe beacons only then. Read again on its own timer, so no
    start or stop path can leave it stale, and Home Assistant's "disable polling" option cannot freeze it.
    """

    entity_id = ENTITY_ID
    _attr_unique_id = UNIQUE_ID
    _attr_name = "Calibrating"
    _attr_icon = "mdi:tune-variant"
    _attr_should_poll = False

    @property
    def is_on(self) -> bool:
        return get_state(self.hass)["state"] == "sampling"

    async def async_added_to_hass(self) -> None:
        published = self.is_on   # Home Assistant writes it once this returns

        @callback
        def check(_now) -> None:
            nonlocal published
            if self.is_on != published:
                published = self.is_on
                self.async_write_ha_state()

        self.async_on_remove(async_track_time_interval(self.hass, check, _CHECK))
