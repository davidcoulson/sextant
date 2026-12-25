"""The browser module: the pictures for Sextant's where card, and the cat board card."""
from pathlib import Path

from homeassistant.components.frontend import add_extra_js_url, remove_extra_js_url
from homeassistant.components.http import StaticPathConfig

from .const import DOMAIN

_FRONTEND = Path(__file__).parent / "frontend"
# The paths Home Assistant serves already: it cannot take one back, so this outlives an unload.
_SERVED = f"{DOMAIN}_static_paths"


async def async_load(hass, entry, version: str) -> None:
    """Load the module on every page until the entry unloads."""
    # The version is in the path, so an update never mixes new files with cached old ones.
    path = f"/{DOMAIN}/{version}"
    served = hass.data.setdefault(_SERVED, set())
    if path not in served:
        # Without a login, as every static path: only this folder.
        await hass.http.async_register_static_paths([StaticPathConfig(path, str(_FRONTEND), True)])
        served.add(path)
    module = f"{path}/sextant-pets-toybox.js"
    add_extra_js_url(hass, module)
    entry.async_on_unload(lambda: remove_extra_js_url(hass, module))
