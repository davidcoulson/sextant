"""Download diagnostics: what an issue report needs, with no plan geometry, names or addresses."""
import json
import re
import time

import homeassistant.const as ha_const

from . import _last_seen, _person_visits, bermuda_source, ws
from .const import ACCURACY_ENTITY_ID, DOMAIN
from .storage import get_layout

# Entity ids and Bluetooth addresses, which an error message can carry.
_PRIVATE = re.compile(r"\b(?:[a-z_]+\.[a-z0-9_]+|(?:[0-9a-f]{2}[:_-]){5}[0-9a-f]{2})\b", re.IGNORECASE)


def _redact(text):
    return _PRIVATE.sub("<redacted>", text) if isinstance(text, str) else text


def _age(now, ts):
    return round(now - ts) if isinstance(ts, (int, float)) else None


def _bermuda_version(path):
    try:
        with open(path, encoding="utf-8") as f:
            return json.load(f).get("version")
    except (OSError, ValueError, AttributeError):
        return None


async def async_get_config_entry_diagnostics(hass, entry):
    core = ws._core()   # read the globals through the module: the cycle rebinds them
    layout = get_layout(hass)
    layout = layout if isinstance(layout, dict) else {}
    dom = hass.data.get(DOMAIN) or {}
    floors = [f for f in layout.get("floor") or [] if isinstance(f, dict)]
    scanner_info = bermuda_source.async_get_scanner_directory(hass) or {}
    now = time.time()

    # How long ago a proxy last heard each thing: one heard lately whose position
    # has not moved on is the "track froze" report.
    # shortcut: needs Bermuda's data API (the fork has it); without it heard ages are None.
    heard = {}
    for (thing, _scanner), reading in (bermuda_source.async_get_readings(hass) or {}).items():
        age = reading.get("age")
        if isinstance(age, (int, float)):
            heard[thing] = min(heard.get(thing, age), age)
    things = sorted(
        ({"class": core.thing_class(layout, ent) or "none",
          "heard_age_s": round(heard[ent]) if ent in heard else None,
          "position_age_s": _age(now, (seen or {}).get("updated"))}
         for ent, seen in _last_seen.items() if isinstance(seen, dict)),
        key=lambda t: (t["heard_age_s"] is None, t["heard_age_s"] or 0))

    accuracy = hass.states.get(ACCURACY_ENTITY_ID)
    attrs = getattr(accuracy, "attributes", None) or {}
    return {
        "version": ws.RUNNING_VERSION,
        "home_assistant_version": getattr(ha_const, "__version__", None),
        "bermuda_version": await hass.async_add_executor_job(
            _bermuda_version, hass.config.path("custom_components/bermuda/manifest.json")),
        "floors": [{"rooms": len(f.get("zones") or []), "receivers": len(f.get("receivers") or [])} for f in floors],
        "tuning_overrides": dict(layout.get("tuning") or {}),
        "bermuda_features": sorted(bermuda_source.async_features(hass)),
        "bermuda_heard_anything_age_s": round(min(heard.values())) if heard else None,
        "cycle": {
            "interval_s": core.cycle_interval(),
            "last_age_s": _age(now, core._cycle_last["at"]),
            "last_ms": core._cycle_last["ms"],
            "last_error_repeats": core._cycle_error_count,
            "last_error": _redact(core._cycle_error_last),
            "last_error_age_s": _age(now, core._cycle_error_at),
        },
        "selftest": {"cep95_m": getattr(accuracy, "state", None),
                     **{k: attrs.get(k) for k in ("solved", "placed", "unsolved", "cep50_m")}},
        "scanners_known": len(scanner_info),
        "receivers_offline": len(dom.get("rl_offline") or []),
        "receivers_offline_guessed": len(dom.get("rl_offline_guessed") or []),
        "things_heard": len(_last_seen),
        "things": things,
        "people_home": sum(1 for v in _person_visits.values() if isinstance(v, dict) and v.get("arrived") is not None),
        "people_away": sum(1 for v in _person_visits.values() if isinstance(v, dict) and v.get("arrived") is None),
    }
