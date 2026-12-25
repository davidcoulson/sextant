"""What a restart would otherwise throw away.

A cycle carries state that is not in the layout and not in any sensor: each
thing's Kalman filter, its room and spot elections with their smoothed
probabilities and timers, and when it arrived where it is. All of it is
built from the last few minutes of readings, so after a restart every thing
starts cold - rooms have to be re-earned, a spot cannot be held, and a
person follows whichever of their things happens to settle first. The house
did not change while Home Assistant was down; only Sextant's memory of it.

So the state is written to disk and read back if the gap was short. Read
back it is a starting point, never a lock: the elections carry on from
where they were and the next cycle of readings can disagree with them. A
longer gap keeps only when each thing was last heard and where, which is
what the Live page needs to say "away since 5:32 PM" instead of nothing.

Pure: the caller hands in the live dicts and gets plain JSON back.
"""

from __future__ import annotations

import math
from datetime import datetime, timezone

from . import activity as activity_mod

# How long a gap still counts as "the house has not moved on": a restart, an
# update, a reboot. Past it the elections are stale and only the last sighting
# is kept.
DEFAULT_MAX_AGE_SECS = 300.0
# Room sensor clocks (rooms.sensor_problems) carry over a restart this long at most: past it
# a sensor may have recovered and failed again unseen, and the old clock would raise a false repair.
SENSOR_CLOCK_MAX_GAP_S = 3600.0
# Room-state keys of rules that no longer exist: a store written before is read without them.
GONE_ZONE_KEYS = frozenset({"stay_out", "stay_left", "unheard", "circle_left", "circle_out", "born"})


# "There is no value here", as distinct from a value of None. A state dict is
# full of meaningful Nones - no challenger, not moving since, nothing pending -
# and dropping those keys hands the elections a dict they index by name and
# cannot read: the first st["still_since"] then throws the thing back to a cold
# start, which is the whole thing this module exists to avoid.
_DROP = object()


def _clean(value, depth=0):
    """JSON of a state dict: numbers, strings, bools, None, and lists of them.

    Anything else - a numpy array, an object, a NaN - is dropped rather than
    risk a store that cannot be written or read back.
    """
    if value is None or isinstance(value, (str, bool)):
        return value
    if isinstance(value, (int, float)):
        return value if math.isfinite(value) else _DROP
    if depth >= 4:
        return _DROP
    if isinstance(value, dict):
        out = {}
        for k, v in value.items():
            cleaned = _clean(v, depth + 1)
            if cleaned is not _DROP:
                out[str(k)] = cleaned
        return out
    if isinstance(value, (list, tuple)):
        return [None if (c := _clean(v, depth + 1)) is _DROP else c for v in value]
    if hasattr(value, "tolist"):          # numpy
        return _clean(value.tolist(), depth + 1)
    return _DROP


def _json(value):
    """``_clean`` for a caller that wants None rather than the sentinel."""
    cleaned = _clean(value)
    return None if cleaned is _DROP else cleaned


def _matrix(value, size):
    """``value`` as a size x size list of lists of finite floats, or None."""
    if not isinstance(value, (list, tuple)) or len(value) != size:
        return None
    out = []
    for row in value:
        if not isinstance(row, (list, tuple)) or len(row) != size:
            return None
        cleaned = [float(v) for v in row if isinstance(v, (int, float)) and math.isfinite(v)]
        if len(cleaned) != size:
            return None
        out.append(cleaned)
    return out


def _vector(value, size):
    if not isinstance(value, (list, tuple)) or len(value) != size:
        return None
    out = [float(v) for v in value if isinstance(v, (int, float)) and math.isfinite(v)]
    return out if len(out) == size else None


def snapshot(now, kf=None, zones=None, spots=None, arrivals=None, rows=None, floors=None, visits=None, wifi=None, asked=None, sensors=None, sleep=None, charging=None, anchors=None, collars=None, doors=None, activity=None):
    """The state worth keeping, as JSON.

    ``rows`` are the published positions (ent, zone, sub_zone, floor, updated,
    cords): their last sighting is kept even when the rest is not.
    ``floors`` are the floor elections: {ent: {"name", "since", "probs", "challenge"}}.
    Without them a restart elects every thing's floor from one cold cycle,
    and a floor that comes out differently discards the room and spot
    elections that were just restored - the floor change is what clears them.
    """
    things = {}

    def slot(entity):
        return things.setdefault(str(entity), {})

    for entity, state in (kf or {}).items():
        x, P = _json(state.get("x")), _json(state.get("P"))
        if _vector(x, 4) is None or _matrix(P, 4) is None:
            continue
        slot(entity)["kf"] = {"x": x, "P": P, "ts": state.get("ts"), "floor": state.get("floor")}
    for entity, state in (zones or {}).items():
        # Not the dot and phone-beside-watch window: seconds old at most, and in the frame of the day.
        slot(entity)["zone"] = _json({k: v for k, v in state.items() if k not in ("dot", "with_watch")})
    for entity, state in (spots or {}).items():
        slot(entity)["spot"] = _json(state)
    for entity, state in (arrivals or {}).items():
        slot(entity)["arrived"] = _json(state)
    for entity, state in (floors or {}).items():
        slot(entity)["floor"] = _json(state)
    for entity, state in (anchors or {}).items():
        # Only an adopted near-field anchor: a pending one just dwells again.
        if isinstance(state, dict) and state.get("slug"):
            slot(entity)["anchor"] = {k: state.get(k) for k in ("floor", "slug", "since", "x", "y")}
    for row in rows or []:
        if not isinstance(row, dict) or not row.get("ent"):
            continue
        cords = _json(row.get("cords"))
        slot(row["ent"])["last"] = {
            "zone": row.get("zone"), "spot": row.get("sub_zone"), "floor": row.get("floor"),
            "updated": row.get("updated"),
            "cords": cords if _vector(cords, 2) is not None else None,
        }
    out = {"saved_at": float(now), "things": things}
    # Each person's visit (persons.visit): when they arrived or left. Kept
    # whatever the gap, so a restart never turns "home since 07:40" into
    # "home since the restart".
    people = {str(p): _json(v) for p, v in (visits or {}).items() if isinstance(v, dict)}
    if people:
        out["people"] = people
    # Who was asked for a location, and for which sighting (persons.should_ask_gps),
    # so a restart does not push the same quiet spell twice.
    if asked:
        out["asked"] = {str(p): t for p, t in asked.items() if _epoch(t) is not None}
    # When each thing last began charging: a full watch on its puck stays out of the running (persons.still_on_charger).
    if charging:
        out["charging"] = {str(e): t for e, t in charging.items() if _epoch(t) is not None}
    # What Wi-Fi association has taught (wifi.py): access-point footprints
    # and tracker-to-person scores. Kept whatever the gap: a week's learning
    # is worth more than a fresh start.
    if isinstance(wifi, dict) and (wifi.get("aps") or wifi.get("matches") or wifi.get("clients")):
        out["wifi"] = _json(wifi)
    # Each person's night so far (persons.sleep_tally): a restart at 3 am keeps the night's count.
    nights = {str(p): _json(v) for p, v in (sleep or {}).items() if isinstance(v, dict)}
    if nights:
        out["sleep"] = nights
    # Since when each room sensor has been missing or unavailable ("bad") or reading on ("on").
    clocks = {k: {str(e): t for e, t in (sensors.get(k) or {}).items() if _epoch(t) is not None}
              for k in ("bad", "on")} if isinstance(sensors, dict) else {}
    if any(clocks.values()):
        out["sensors"] = clocks
    # How often each motion-slot minor was heard per collar: the most heard is its resting one, so a
    # restart or code reload still tells still from moving (Leela's read blank after 2026.11.28.6).
    counts = {str(e): {str(m): int(n) for m, n in c.items()} for e, c in (collars or {}).items() if c}
    if counts:
        out["collars"] = counts
    if activity:   # the cat leaderboard's hourly points (activity.py)
        out["activity"] = {str(e): dict(b) for e, b in activity.items() if b}
    # Closed doors as last read ("seen": door -> [state, last_changed, shutting seen]) and who was shut
    # in or let out ("in", "out": thing -> [floor, room, when it shut]): a restart is not a new shutting.
    if isinstance(doors, dict) and any(doors.values()):
        out["doors"] = {k: {str(e): list(v) for e, v in (doors.get(k) or {}).items()} for k in ("seen", "in", "out")}
    return out


def _epoch(t):
    """A stored epoch second, or None: not a bool, finite, and within datetime's
    range. All inside the try: math.isfinite itself raises on an int too big
    for a float."""
    if isinstance(t, bool) or not isinstance(t, (int, float)):
        return None
    try:
        f = float(t)
        if not math.isfinite(f) or f <= 0:
            return None
        datetime.fromtimestamp(f, timezone.utc)
    except (OverflowError, OSError, ValueError):
        return None
    return f


def _counts(value):
    """A {name: finite non-negative number} table, or {} for anything else."""
    if not isinstance(value, dict):
        return {}
    return {str(k): float(v) for k, v in value.items()
            if isinstance(v, (int, float)) and not isinstance(v, bool) and math.isfinite(v) and v >= 0}


def _wifi_clean(wifi):
    """The Wi-Fi store (wifi.py) with only well-formed leaves: a footprint is
    two count tables, a match is finite agree/cycles (and a seen time). A
    stored record missing or mangling any of them is dropped, not carried
    into arithmetic that would raise every cycle."""
    aps, matches = {}, {}
    for mac, fp in (wifi.get("aps") or {}).items():
        if isinstance(fp, dict):
            floors = _counts(fp.get("floors"))
            if floors:
                aps[str(mac)] = {"floors": floors, "rooms": _counts(fp.get("rooms"))}
    for tracker, people in (wifi.get("matches") or {}).items():
        if not isinstance(people, dict):
            continue
        kept = {}
        for person, m in people.items():
            if not isinstance(m, dict):
                continue
            nums = _counts({"agree": m.get("agree"), "cycles": m.get("cycles")})
            if {"agree", "cycles"} <= set(nums) and nums["cycles"] > 0:
                rec = {"agree": nums["agree"], "cycles": nums["cycles"]}
                seen = _epoch(m.get("seen"))
                if seen is not None:
                    rec["seen"] = seen
                kept[str(person)] = rec
        if kept:
            matches[str(tracker)] = kept
    clients = {}
    raw_clients = wifi.get("clients")
    for entity, c in (raw_clients.items() if isinstance(raw_clients, dict) else ()):
        if isinstance(entity, str) and entity.startswith("device_tracker.") and isinstance(c, dict):
            mac = c.get("mac")
            clients[entity] = {"mac": str(mac).lower() if isinstance(mac, str) and mac else None}
    return {"aps": aps, "matches": matches, "clients": clients}


def restore(data, now, max_age=DEFAULT_MAX_AGE_SECS):
    """``{"kf", "zone", "spot", "arrivals", "floors", "last", "age"}`` from a snapshot.

    Everything comes back after a short gap; after a long one only ``last``,
    so the Live page can still say where a thing was and when. A snapshot
    from the future (the clock moved) is treated as a long gap.
    """
    out = {"kf": {}, "zone": {}, "spot": {}, "arrivals": {}, "floors": {}, "anchors": {}, "last": {}, "visits": {}, "asked": {}, "charging": {}, "wifi": None, "sensors": {"bad": {}, "on": {}}, "sleep": {}, "collars": {}, "activity": {}, "doors": {"seen": {}, "in": {}, "out": {}}, "age": None}
    if not isinstance(data, dict):
        return out
    # Kept whatever the gap, like the Wi-Fi learning: a collar's slots do not change while HA is down.
    for ent, counts in (data.get("collars") or {}).items() if isinstance(data.get("collars"), dict) else ():
        try:
            kept = {int(m): int(n) for m, n in counts.items() if int(n) > 0}
        except (AttributeError, TypeError, ValueError, OverflowError):
            continue
        if kept:
            out["collars"][str(ent)] = kept
    # Kept whatever the gap: a week's leaderboard outlasts any downtime.
    out["activity"] = activity_mod.restore(data.get("activity"))
    asked = data.get("asked")
    if isinstance(asked, dict):
        out["asked"] = {p: t for p, t in asked.items() if _epoch(t) is not None}
    charging = data.get("charging")
    if isinstance(charging, dict):
        out["charging"] = {e: t for e, t in charging.items() if _epoch(t) is not None}
    wifi = data.get("wifi")
    if isinstance(wifi, dict) and isinstance(wifi.get("aps"), dict) and isinstance(wifi.get("matches"), dict):
        out["wifi"] = _wifi_clean(wifi)
    for person, v in (data.get("sleep") or {}).items() if isinstance(data.get("sleep"), dict) else ():
        try:
            rooms = {str(k): float(t) for k, t in v["rooms"].items() if 0 <= float(t) <= 86400}
            places = {str(k): [str(p[0]), str(p[1])] for k, p in v["places"].items() if k in rooms}
            place = [str(v["place"][0]), str(v["place"][1])] if v.get("place") else None
            if isinstance(v["night"], str) and set(rooms) <= set(places):
                out["sleep"][person] = {"night": v["night"], "rooms": rooms, "places": places, "place": place, "at": _epoch(v.get("at"))}
        except (AttributeError, KeyError, TypeError, ValueError, IndexError, OverflowError):
            continue   # one person's damaged night, not the restore
    people = data.get("people")
    if isinstance(people, dict):
        for person, v in people.items():
            if not isinstance(v, dict):
                continue
            arrived, departed = _epoch(v.get("arrived")), _epoch(v.get("departed"))
            # Exactly one of the two, as persons.visit writes them; anything else is noise.
            if (arrived is None) != (departed is None):
                kept = {"arrived": arrived, "departed": departed}
                if arrived is not None and v.get("via") in ("ble", "gps"):
                    kept["via"] = v["via"]
                out["visits"][person] = kept
    saved_at = data.get("saved_at")
    things = data.get("things")
    if not isinstance(saved_at, (int, float)) or not math.isfinite(saved_at) or not isinstance(things, dict):
        return out
    age = float(now) - float(saved_at)
    out["age"] = age
    sensors = data.get("sensors")
    if isinstance(sensors, dict) and 0 <= age <= SENSOR_CLOCK_MAX_GAP_S:
        for k in ("bad", "on"):
            if isinstance(sensors.get(k), dict):
                out["sensors"][k] = {e: float(t) for e, t in sensors[k].items() if _epoch(t) is not None and t <= now}
    fresh = 0 <= age <= max(0.0, float(max_age))
    doors = data.get("doors")
    if fresh and isinstance(doors, dict):
        def when(t):   # a door's last_changed, or None/False for a shutting nobody saw
            return t in (None, False) or (isinstance(t, (int, float)) and not isinstance(t, bool) and math.isfinite(t))
        for door, v in (doors.get("seen") or {}).items() if isinstance(doors.get("seen"), dict) else ():
            if isinstance(v, list) and len(v) == 3 and isinstance(v[0], str) and _epoch(v[1]) is not None:
                out["doors"]["seen"][door] = (v[0], float(v[1]), bool(v[2]))
        for k in ("in", "out"):
            for ent, v in (doors.get(k) or {}).items() if isinstance(doors.get(k), dict) else ():
                if isinstance(v, list) and len(v) == 3 and isinstance(v[0], str) and isinstance(v[1], str) and when(v[2]):
                    out["doors"][k][ent] = (v[0], v[1], v[2])
    for entity, state in things.items():
        if not isinstance(state, dict):
            continue
        last = state.get("last")
        if isinstance(last, dict) and isinstance(last.get("updated"), (int, float)):
            out["last"][entity] = last
        if not fresh:
            continue
        kf = state.get("kf")
        if isinstance(kf, dict):
            x, P = _vector(kf.get("x"), 4), _matrix(kf.get("P"), 4)
            ts, floor = kf.get("ts"), kf.get("floor")
            if x and P and isinstance(ts, (int, float)) and isinstance(floor, str):
                out["kf"][entity] = {"x": x, "P": P, "ts": float(ts), "floor": floor}
        for key, target in (("zone", "zone"), ("spot", "spot"), ("arrived", "arrivals"),
                            ("floor", "floors")):
            value = state.get(key)
            if isinstance(value, dict) and value:
                out[target][entity] = {k: v for k, v in value.items() if k not in GONE_ZONE_KEYS} if key == "zone" else value
        a = state.get("anchor")
        if (isinstance(a, dict) and isinstance(a.get("floor"), str) and isinstance(a.get("slug"), str)
                and _vector([a.get("x"), a.get("y")], 2) is not None):
            out["anchors"][entity] = {"floor": a["floor"], "slug": a["slug"], "since": _epoch(a.get("since")),
                                      "pending": None, "away_since": None, "x": float(a["x"]), "y": float(a["y"])}
    return out
