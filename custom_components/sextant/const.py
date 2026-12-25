DOMAIN = "sextant"

# Config-entry options (config_flow.py edits them, __init__.py reads them).
OPTION_SHOW_SIDEBAR_PANEL = "show_sidebar_panel"
OPTION_UPDATE_INTERVAL = "update_interval"
# Trilateration (numpy least squares, multi-start) is real CPU work. 1s was
# fine for a handful of things but scales linearly with thing count and
# adds up fast - profiling showed it as the largest chunk of custom-component
# CPU time on a live instance. 15s still updates a thing's room/position
# fast enough for presence automations while cutting recompute volume ~15x.
DEFAULT_UPDATE_INTERVAL = 15

# The features of the Bermuda fork's API that Sextant reads: a loaded fork without one of them is too old.
BERMUDA_FEATURES = frozenset({
    "device_management", "rssi_history", "rssi_history_columns", "rssi_offsets", "scanner_ranging", "scanners",
    "tile_identity", "tracked_devices", "tracked_only",
})
# The first release with all of them, which the notice says to update to: the oldest tag of the fork whose api.py
# lists every one in SNAPSHOT_FEATURES. Work it out again when the list above changes, or a fork that is new
# enough by this but lacks the added feature is told to restart, which would not help.
MIN_BERMUDA_FORK = "2026.12.16.1"
BERMUDA_URL = "https://github.com/davidcoulson/bermuda"

# Global diagnostic sensor: receiver self-localization accuracy (CEP95, m).
# Shared by sensor.py (the entity) and __init__.py (the periodic publisher).
ACCURACY_ENTITY_ID = "sensor.sextant_position_accuracy"
# Global sensor: people the mmWave radars see that no tracked thing accounts for.
UNTRACKED_ENTITY_ID = "sensor.sextant_untracked_people"
# Global sensor: how many people Sextant hears in the house (rooms.people_home).
PEOPLE_HOME_ENTITY_ID = "sensor.sextant_people_home"
# Sextant's own sensors that belong to no thing: never pruned as orphans.
# Global sensor: the one floor everyone at home is on (rooms.household_floor).
HOUSEHOLD_FLOOR_ENTITY_ID = "sensor.sextant_household_floor"
# Global sensor: how many habit pauses are running (sextant.pause_habits).
HABIT_PAUSES_ENTITY_ID = "sensor.sextant_habit_pauses"
# Sextant Pets Toybox, by its integration domain: the cat board, the holiday sensor, the holiday and away pictures.
ADDON_TOYBOX = "sextant_pets_toybox"
# Its two sensors, which the core made until 2026.12: it makes neither now, and never deletes a registry entry
# it made for one, which the add-on takes over with its history when it is installed.
CAT_ACTIVITY_ENTITY_ID = "sensor.sextant_cat_activity"
HOLIDAY_ENTITY_ID = "sensor.sextant_holiday"
TOYBOX_ENTITY_IDS = frozenset({CAT_ACTIVITY_ENTITY_ID, HOLIDAY_ENTITY_ID})
# The add-on that measures the proxies against each other and corrects their ranges.
ADDON_CALIBRATION = "sextant_calibration"
# What the user knows each as.
ADDON_NAMES = {ADDON_TOYBOX: "Sextant Pets Toybox", ADDON_CALIBRATION: "Sextant Calibration"}
# Sextant itself first, then its add-ons: all that sextant.reload_code will reload.
FAMILY = ("sextant", ADDON_TOYBOX, ADDON_CALIBRATION)
# The websocket commands and the sextant.* services an add-on may answer (api.py): no others.
ADDON_COMMANDS = frozenset({"sextant/calibration/status", "sextant/calibration/action"})
ADDON_SERVICES = frozenset({"start_calibration", "cancel_calibration", "apply_corrections", "reset_corrections", "set_auto_calibration"})
# On while a calibration run samples, which the light proxies follow.
CALIBRATING_ENTITY_ID = "binary_sensor.sextant_calibrating"
GLOBAL_ENTITY_IDS = frozenset({ACCURACY_ENTITY_ID, UNTRACKED_ENTITY_ID, PEOPLE_HOME_ENTITY_ID, HOUSEHOLD_FLOOR_ENTITY_ID, HABIT_PAUSES_ENTITY_ID})
# The iBeacon UUID every calibration probe advertises (README, "make each probe advertise"), lower-case
# hex without dashes. Bermuda names such a beacon <uuid>_<major>_<minor>; it is never a device to track.
PROBE_BEACON_UUID = "fde3b1502f6443baaee9867f75ee4a6f"
# What the fit looked like, published on the location sensors so "outside the
# house" can be told from "by a wall". They move with BLE noise every cycle a
# thing is heard, so they are neither recorded (sensor.py) nor on their own a
# reason to write (update_sextant_sensor_state).
# since / spot_since (epoch, kept over a restart) ride along: the Occupancy popup shows how long it has been there.
# settled_conf is conf lifted by that stay (rooms.settled_conf_of); it creeps up every cycle, so it rides here too.
FIT_ATTRIBUTES = ("outside_m", "outside_raw_m", "rms_m", "conf", "n_prox", "nearest_m", "since", "spot_since", "settled_conf")

# No RSSI model reads a thing this close: under it a range is a sentinel (an Android proxy's
# 127 = "no RSSI" relayed as +127 dBm is ~1e-6 m), not a measurement. A raw-input cutoff.
INVALID_RANGE_M = 0.05
