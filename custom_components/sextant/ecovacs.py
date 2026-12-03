"""Ecovacs Map Data sensor geometry, in the coordinate frame Sextant aligns."""

import math
from collections.abc import Mapping

from . import robots

# Keep raw map units for Sextant's millimetre-based fit; deebot-client applies
# the same rotations before dividing by 50 for SVG display.
ROTATIONS = {
    0: lambda x, y: (x, -y),
    90: lambda x, y: (y, x),
    180: lambda x, y: (-x, y),
    270: lambda x, y: (-y, -x),
}


def _point(x, y, rotation):
    if any(isinstance(v, bool) or not isinstance(v, (int, float)) for v in (x, y)):
        return None
    try:
        x, y = float(x), float(y)
    except (OverflowError, ValueError):
        return None
    if not math.isfinite(x) or not math.isfinite(y):
        return None
    return ROTATIONS[rotation](x, y)


def raw_position(response, vacuum_entity_id, map_id, rotation):
    """Extract a valid raw Deebot position from Home Assistant's action response."""
    if (not isinstance(response, Mapping) or isinstance(rotation, bool)
            or not isinstance(rotation, int) or rotation not in ROTATIONS):
        return None
    result = response.get(vacuum_entity_id)
    if not isinstance(result, Mapping):
        return None
    resp = result.get("resp")
    if not isinstance(resp, Mapping):
        return None
    body = resp.get("body")
    if not isinstance(body, Mapping):
        return None
    data = body.get("data")
    if not isinstance(data, Mapping):
        return None
    position = data.get("deebotPos")
    if not isinstance(position, Mapping):
        return None
    invalid = position.get("invalid")
    if isinstance(invalid, bool) or invalid != 0:
        return None
    response_map_id = data.get("mid")
    if (response_map_id is not None and map_id is not None
            and str(response_map_id) != str(map_id)):
        return None
    return _point(position.get("x"), position.get("y"), rotation)


def geometry(attributes):
    """Return active-map rooms/positions, or None while source data is incomplete."""
    if not isinstance(attributes, Mapping):
        return None
    map_id = attributes.get("active_map_id")
    maps = attributes.get("maps")
    active = next((m for m in maps or [] if isinstance(m, Mapping) and m.get("id") == map_id), None)
    if not map_id or active is None:
        return None
    rotation = attributes.get("rotation", active.get("rotation", 0))
    if not isinstance(rotation, int) or isinstance(rotation, bool) or rotation not in ROTATIONS:
        return None

    rooms = []
    for room in attributes.get("rooms") or []:
        if not isinstance(room, Mapping) or not room.get("name"):
            continue
        coordinates = []
        for pair in room.get("coordinates") or []:
            if not isinstance(pair, (list, tuple)) or len(pair) < 2:
                continue
            point = _point(pair[0], pair[1], rotation)
            if point is not None:
                coordinates.append(list(point))
        if len(coordinates) < 3:
            continue
        xs, ys = zip(*coordinates)
        rooms.append({
            "id": room.get("id"),
            "name": room["name"],
            "segment_id": room.get("id"),
            "coordinates": coordinates,
            "x0": min(xs), "y0": min(ys), "x1": max(xs), "y1": max(ys),
        })

    positions = {}
    for position in attributes.get("positions") or []:
        if not isinstance(position, Mapping) or position.get("type") not in ("deebot", "charger"):
            continue
        point = _point(position.get("x"), position.get("y"), rotation)
        if point is not None:
            positions.setdefault(position["type"], point)
    return {
        "map_id": map_id,
        "map_name": active.get("name") or attributes.get("active_map_name"),
        "rotation": rotation,
        "rooms": rooms,
        "positions": positions,
    }


def alignment(data, floor, dock_plan=None, room_overrides=None):
    """Fit the active Ecovacs map using Sextant's existing room-and-dock fit."""
    if not data:
        return None
    matches = robots.match_rooms(data["rooms"], floor, room_overrides)
    dock_map = data["positions"].get("charger")
    dock = (dock_map, dock_plan) if dock_map and dock_plan else None
    fit = robots.fit(matches, floor["scale"], dock)
    matched = {m[0] for m in matches}
    plan_matched = {m[1] for m in matches}
    return {
        "provider": "ecovacs",
        "map_id": data["map_id"],
        "map_name": data["map_name"],
        "map_rotation": data["rotation"],
        "map_rooms": data["rooms"],
        "room_overrides": room_overrides or {},
        "fit": fit,
        "dock_map": list(dock_map) if dock_map else None,
        "unmatched": {
            "robot": [r["name"] for r in data["rooms"] if r["name"] not in matched],
            "plan": [n for n, _a, _c in robots.plan_rooms(floor) if n not in plan_matched],
        },
    }
