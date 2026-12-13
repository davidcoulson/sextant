"""Download diagnostics: what an issue report needs, with no plan geometry, names or addresses."""
import json
import math
import re
import time

import homeassistant.const as ha_const

from . import bermuda_source, ws
from .const import ACCURACY_ENTITY_ID, DOMAIN
from .storage import get_layout

_CLASS = re.compile(r"[a-z]{1,20}")   # the built-in classes; anything typed in is reported as "other"
_KEY = re.compile(r"[a-z0-9_]{1,60}")


def _plain(value):
    return isinstance(value, bool) or _num(value) is not None and not isinstance(value, str) \
        or isinstance(value, str) and _KEY.fullmatch(value) is not None


def _num(value):
    """A finite number, or None: stored and sensor values can be anything."""
    try:
        value = float(value)
    except (TypeError, ValueError):
        return None
    return value if math.isfinite(value) else None


def _age(now, ts):
    ts = _num(ts)
    return None if ts is None else round(now - ts)


def _bermuda_version(path):
    try:
        with open(path, encoding="utf-8") as f:
            return str(json.load(f).get("version"))
    except (OSError, ValueError, AttributeError):
        return None


async def async_get_config_entry_diagnostics(hass, entry):
    core = ws._core()   # read the globals through the module: the cycle rebinds them
    bermuda_version = await hass.async_add_executor_job(
        _bermuda_version, hass.config.path("custom_components/bermuda/manifest.json"))
    now = time.time()   # after the await, so a cycle that ended meanwhile is not in the future
    layout = get_layout(hass)
    layout = layout if isinstance(layout, dict) else {}
    dom = hass.data.get(DOMAIN) or {}
    floors = [f for f in layout.get("floor") or [] if isinstance(f, dict)]
    scanner_info = bermuda_source.async_get_scanner_directory(hass) or {}

    # How long ago a proxy last heard each tracked thing: one heard lately whose
    # position has not updated is the "track froze" report.
    # shortcut: needs Bermuda's data API (the fork has it); without it heard ages are None.
    heard = {}
    for key, reading in (bermuda_source.async_get_readings(hass) or {}).items():
        age = _num(reading.get("age")) if isinstance(reading, dict) else None
        if age is not None and isinstance(key, tuple) and key:
            heard[key[0]] = min(heard.get(key[0], age), age)
    last_seen = core._last_seen
    things = []
    for ent in set(heard) | set(last_seen):
        cls = core.thing_class(layout, ent)
        seen = last_seen.get(ent)
        things.append({
            "class": cls if _CLASS.fullmatch(cls) else ("other" if cls else "none"),
            "heard_age_s": round(heard[ent]) if ent in heard else None,
            "position_age_s": _age(now, seen.get("updated")) if isinstance(seen, dict) else None,
        })
    things.sort(key=lambda t: (t["heard_age_s"] is None, t["heard_age_s"] or 0, t["class"]))

    accuracy = hass.states.get(ACCURACY_ENTITY_ID)
    attrs = getattr(accuracy, "attributes", None) or {}
    tuning = layout.get("tuning") if isinstance(layout.get("tuning"), dict) else {}
    visits = [v for v in core._person_visits.values() if isinstance(v, dict)]
    return {
        "version": ws.RUNNING_VERSION,
        "home_assistant_version": getattr(ha_const, "__version__", None),
        "bermuda_version": bermuda_version,
        "floors": [{"rooms": len(z) if isinstance(z := f.get("zones"), list) else 0,
                    "receivers": len(r) if isinstance(r := f.get("receivers"), list) else 0} for f in floors],
        # Settings by their own names, with plain values: a tuning map is imported as-is and could carry anything.
        "tuning_overrides": {k: v for k, v in tuning.items() if isinstance(k, str) and _KEY.fullmatch(k) and _plain(v)},
        "bermuda_features": sorted(bermuda_source.async_features(hass)),
        "bermuda_heard_tracked_age_s": round(min(heard.values())) if heard else None,
        "cycle": {
            "interval_s": core.cycle_interval(),
            "last_age_s": _age(now, core._cycle_last["at"]),
            "last_ms": _num(core._cycle_last["ms"]),
            # The error's type and where in Sextant, not its message: that can name things and rooms.
            "last_error": core._cycle_error_last.split(":", 1)[0] if isinstance(core._cycle_error_last, str) else None,
            "last_error_where": core._cycle_error_where,
            "last_error_repeats": core._cycle_error_count,
            "last_error_age_s": _age(now, core._cycle_error_at),
        },
        "selftest": {"cep95_m": _num(getattr(accuracy, "state", None)),
                     **{k: _num(attrs.get(k)) for k in ("solved", "placed", "unsolved", "cep50_m")}},
        "scanners_known": len(scanner_info),
        "receivers_offline": len(dom.get("rl_offline") or []),
        "receivers_offline_guessed": len(dom.get("rl_offline_guessed") or []),
        "things_heard": len(last_seen),
        "things": things,
        "people_home": sum(1 for v in visits if v.get("arrived") is not None),
        "people_away": sum(1 for v in visits if v.get("arrived") is None),
    }
