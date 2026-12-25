"""Adding Sextant Pets Toybox: one confirmation, as there is nothing to fill in."""
from homeassistant.config_entries import ConfigFlow

from .const import DOMAIN


class ToyboxConfigFlow(ConfigFlow, domain=DOMAIN):
    """The manifest's single_config_entry refuses a second one."""

    VERSION = 1

    async def async_step_user(self, user_input=None):
        """Ask, then make the entry."""
        if user_input is None:
            return self.async_show_form(step_id="user")
        return self.async_create_entry(title="Sextant Pets Toybox", data={})
