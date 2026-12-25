"""The two sensors: which cat moved most, and which holiday it is."""
import time

from homeassistant.components.sensor import SensorEntity
from homeassistant.core import callback
from homeassistant.exceptions import PlatformNotReady
from homeassistant.helpers import device_registry as dr
from homeassistant.helpers.event import async_track_time_change
from homeassistant.util import dt as dt_util

from . import _parent_entries, core
from .board import cat_board, holiday
from .const import CORE_DEVICE


async def async_setup_entry(hass, entry, async_add_entities) -> None:
    """Make both sensors. entry.runtime_data says how it ended; left alone, it failed (__init__.py)."""
    registry = dr.async_get(hass)
    device = next((found for parent in _parent_entries(hass)
                   if (found := registry.async_get_device_by_identifier(CORE_DEVICE, parent.entry_id))), None)
    # No api: it began a reload since the entry's check, and the cat sensor registers with it.
    if core(hass) is None or device is None:
        entry.runtime_data = "waiting"   # no failure: Home Assistant runs this again by itself
        raise PlatformNotReady("Waiting for Sextant")
    sensors = [ToyboxCatActivitySensor(), ToyboxHolidaySensor()]
    for sensor in sensors:
        # Not device_info: a device belongs to one config entry, so that would make a second one.
        sensor.device_entry = device
    async_add_entities(sensors)
    entry.runtime_data = "ready"


class _ToyboxSensor(SensorEntity):
    """What the two share. ``_stop``, set when added, ends what keeps the sensor up to date."""

    _attr_should_poll = False
    _attr_native_value = None
    _stop = staticmethod(lambda: None)

    async def async_will_remove_from_hass(self) -> None:
        self._stop()


class ToyboxCatActivitySensor(_ToyboxSensor):
    """The cat that moved most over the last day (board.py); ``day`` and ``week`` rank
    every cat by points: minutes of moving, fast minutes counting ``fast_weight``."""

    entity_id = "sensor.sextant_cat_activity"
    _attr_unique_id = "sextant_cat_activity"
    _attr_name = "Cat Activity"
    _attr_icon = "mdi:trophy"

    def __init__(self):
        self._attr_extra_state_attributes = {"day": [], "week": []}

    async def async_added_to_hass(self) -> None:
        api = core(self.hass)
        if api is None:   # renamed during a reload of Sextant: the entry's own setup waits for it
            entries, entry_id = self.hass.config_entries, self.platform.config_entry.entry_id

            @callback
            def reload() -> None:
                if entries.async_get_entry(entry_id) is not None:   # it may have been removed since
                    entries.async_schedule_reload(entry_id)

            # Once this add is finished: a reload starts at once, and would remove a sensor that is then still written.
            self.hass.loop.call_soon(reload)
            return
        self._stop = api.after_cycle(self._on_cycle)

    @callback
    def _on_cycle(self) -> None:
        """Rank the cats again after a positioning cycle, and write only what changed."""
        api = core(self.hass)   # anew each time: a reload of Sextant replaces it
        if api is None:
            return
        leader, attrs = cat_board(api.pet_activity(), self.hass.states.get, time.time())
        if (leader, attrs) != (self._attr_native_value, self._attr_extra_state_attributes):
            self._attr_native_value, self._attr_extra_state_attributes = leader, attrs
            self.async_write_ha_state()


class ToyboxHolidaySensor(_ToyboxSensor):
    """new_year (31 December, 1 January), christmas (24-26 December) or none, by the house's day: the
    cards show their holiday pictures by it."""

    entity_id = "sensor.sextant_holiday"
    _attr_unique_id = "sextant_holiday"
    _attr_name = "Holiday"
    _attr_icon = "mdi:party-popper"

    async def async_added_to_hass(self) -> None:
        self._attr_native_value = holiday(dt_util.now())   # Home Assistant writes it once this returns
        self._stop = async_track_time_change(self.hass, self._on_midnight, hour=0, minute=0, second=5)

    @callback
    def _on_midnight(self, _now) -> None:
        self._attr_native_value = holiday(dt_util.now())
        self.async_write_ha_state()
