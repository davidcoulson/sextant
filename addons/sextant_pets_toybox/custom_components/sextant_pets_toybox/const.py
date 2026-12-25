"""Names and versions; imports nothing, so the config flow loads quickly."""
DOMAIN = "sextant_pets_toybox"

# The integration this one adds to, and the oldest release and the interface versions (its api.py) it works with.
PARENT = "sextant"
PARENT_NAME = "Sextant"
PARENT_URL = "https://github.com/davidcoulson/sextant"
MIN_SEXTANT = "2026.12.24.5"
INTERFACES = (1,)
# The identifier of the core's own device, which the sensors sit on.
CORE_DEVICE = ("sextant", "sextant_system")
