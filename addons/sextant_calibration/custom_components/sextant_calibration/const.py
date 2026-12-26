"""Names and versions; imports nothing, so the config flow loads quickly."""
DOMAIN = "sextant_calibration"

# The integration this one adds to, and the oldest release and the interface versions (its api.py) it works with.
PARENT = "sextant"
PARENT_NAME = "Sextant"
PARENT_URL = "https://github.com/davidcoulson/sextant"
MIN_SEXTANT = "2026.12.25.3"
INTERFACES = (1,)
# The identifier of the core's own device, which the binary sensor sits on.
CORE_DEVICE = ("sextant", "sextant_system")
# The binary sensor and the store keep the names they have in the core.
ENTITY_ID = "binary_sensor.sextant_calibrating"
UNIQUE_ID = "sextant_calibrating"
STORE_KEY = "sextant_calibration_state"
