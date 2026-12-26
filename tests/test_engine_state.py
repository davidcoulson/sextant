"""What a plain reload and each way of forgetting a thing do to every table of the engine, written down as it is.

Only _table knows where a table lives. The expected sets are literals: they are what the engine is held to."""
import asyncio
import copy
from collections import Counter, deque

import numpy as np
import pytest

import sextant
from sextant import bermuda_source, ws
from sextant import storage as st
from test_setup import _Entry, _full_hass

NOW, GAP = 1_800_000_000.0, 30.0

# One thing's (or door's) entry in every table of the election state, each unlike its neighbours'.
ELECTION = {
    "last_floor": "F",
    "floor_since": NOW - 900,
    "floor_probability": {"F": 0.6, "Up": 0.4},
    "floor_probability_at": NOW - 1,
    "floor_challenge": {"floor": "Up", "led": NOW - 50, "since": NOW - 40},
    "floor_dark_cycles": NOW - 2,
    "floor_arrived": NOW - 901,
    "last_r_values": {"r0": 1.5},
    "kf_position_state": {"x": np.array([100.0, 200.0, 3.0, 4.0]), "P": np.eye(4), "ts": NOW - 3, "floor": "F"},
    "subzone_state": {"floor": "F", "zone": "Kitchen", "value": ("Couch", "Kitchen"), "probs": {"Couch": 0.8},
                      "pending": (("Desk", "Kitchen"), NOW - 6), "since": NOW - 700, "probs_at": NOW - 4},
    "anchor_state": {"floor": "F", "slug": "r0", "since": NOW - 600, "pending": None, "away_since": NOW - 5, "x": 1.0, "y": 2.0, "m": 0.2},
    "outside_state": {"out_since": None, "in_since": NOW - 500, "outside": False},
    "nearest_proxy": "02:00:00:00:00:00",
    "nearest_proxy_challenge": ("02:00:00:00:00:01", NOW - 8, NOW - 7),
    "arrivals": {"floor": "F", "x": 1.0, "y": 2.0, "since": NOW - 800, "provisional": False, "first_seen": NOW - 800, "away_since": None},
    "minor_counts": Counter({1: 40, 2: 3}),
    "last_moving": NOW - 60,
    "still_spot": {"at": (1.0, 2.0), "floor": "F", "far": None, "seen": NOW - 9, "released": False},
    "shown_activity": "still",
    "activity_at": NOW - 10,
    "still_since": NOW - 61,
    "collar_run": [NOW - 62, NOW - 11],
    "slot_runs": deque([(NOW - 12, True, False)]),
    "tag_beacons": {"minors": {76: 1}, "age": 0.5},
    "tag_activity": "walking",
    "zone_state": {"floor": "F", "zone": "Kitchen", "since": NOW - 400, "probs": {"Kitchen": 1.0}, "challenge": None, "still_since": NOW - 300,
                   "moving_since": None, "away_since": None, "outvoted_since": None, "locked": True, "born": NOW - 401, "probs_at": NOW - 13,
                   "clear": ["Dining", NOW - 14], "park": [100.0, 200.0], "park_away": NOW - 15, "agree": ["Dining", NOW - 16], "left_at": NOW - 17,
                   "entering": False, "let_in": None, "dot": (1.0, 2.0, NOW - 18), "with_watch": ((("F", "Kitchen", None), "watch"), NOW, NOW, True)},
    "shut_in": ("F", "Kitchen", NOW - 200),
    "let_out": ("Up", "Study", NOW - 201),
    "away_since": NOW - 19,
    "held_out": ["F", "Dining", NOW - 21, NOW - 20],
    "behind_since": ("F", NOW - 22),
    "door_out": (("F", "Kitchen", NOW - 200), NOW - 199, [(NOW - 23, True, False)]),
    "worn_read": (True, NOW - 24),
    "door_seen": ("off", NOW - 202, True),
    "door_kept": ["off", NOW - 203, NOW - 100, NOW - 204],
    "habits_last": NOW - 25,
    "habits_step": (NOW - 26, NOW - 27, "F|Kitchen"),
    "habits": {"wd14": {"at": NOW - 28, "z": {"F|Kitchen": 100.0}}},
}
# What is no election state and is forgotten or carried beside it. These stay names of the module.
BESIDE = {
    "last_seen": {"zone": "Kitchen", "spot": "Couch", "floor": "F", "updated": NOW - 31, "cords": [100.0, 200.0]},
    "presence_published": "quiet",
    "radar_still": {"radar": "sensor.radar", "cords": [100.0, 200.0], "since": NOW - 29},
    "radar_last_pin": NOW - 30,
    "auto_pin_declined": [{"floor": "F", "x": 1.0, "y": 2.0}],
    "robot_state": {"fails": 1},
    "thing_error_counts": 2,
    "cat_activity": {"1799996400": 5.0},
    "range_scale": 1.1,
}
SEEDS = {**ELECTION, **BESIDE}
TABLES = [*SEEDS, "released"]   # the last is a set of things


def _table(name):
    if name in ("last_floor", "last_r_values"):   # made by the first cycle
        return vars(sextant.update_trilateration_and_zone).setdefault(name, {})
    return getattr(sextant, f"_{name}")


def _seed(*things):
    for name, value in SEEDS.items():
        _table(name).update({thing: copy.deepcopy(value) for thing in things})
    _table("released").update(things)


def _holding(thing):
    return {name for name in TABLES if thing in _table(name)}


def _plain(value):
    """With numpy's arrays as lists: arrays have no one answer to ==."""
    return {key: _plain(inner) for key, inner in value.items()} if type(value) is dict else value.tolist() if isinstance(value, np.ndarray) else value


def _entries(thing, names):
    return {name: _plain(_table(name)[thing]) for name in names}


@pytest.fixture
def clock(monkeypatch):
    """The time, to move; and every table empty, with what other tests left in them put back after."""
    now = [NOW]
    monkeypatch.setattr(sextant.time, "time", lambda: now[0])
    for stamp in ("_wifi_heat_saved_at", "_restored_at", "_wifi_heat", "_local_tz", "apitricords"):   # rebound on the way
        monkeypatch.setattr(sextant, stamp, getattr(sextant, stamp))
    left = {name: copy.copy(_table(name)) for name in TABLES}
    for name in TABLES:
        _table(name).clear()
    yield now
    for name, entries in left.items():
        _table(name).clear()
        _table(name).update(entries)


@pytest.fixture
def hass(tmp_path, clock, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    hass = _full_hass(tmp_path, _Entry())
    hass.data["sextant"] = {}
    asyncio.run(st.save_layout(hass, {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []}], "tuning": {},
                                      "thing_names": {"x": "Tom"}, "thing_ids": {"x": "device 1"}}))
    return hass


# --- a plain reload ---------------------------------------------------------- #

# What comes back of a saved entry, where that is not the entry as it was.
CHANGED = {
    "floor_challenge": {"floor": "Up", "led": NOW - 50 + GAP, "since": NOW - 40 + GAP},
    "kf_position_state": {"x": [100.0, 200.0, 0.0, 0.0], "P": np.eye(4).tolist(), "ts": NOW + GAP, "floor": "F"},
    "anchor_state": {"floor": "F", "slug": "r0", "since": NOW - 600, "pending": None, "away_since": None, "x": 1.0, "y": 2.0},
    "zone_state": {**{key: value for key, value in ELECTION["zone_state"].items() if key not in ("dot", "with_watch")},
                   "clear": None, "park_away": None, "agree": None, "left_at": None},
    "door_kept": ["off", NOW - 202, NOW + GAP + 300, None],
}
SAVED = {"last_floor", "floor_since", "floor_probability", "floor_challenge", "kf_position_state", "subzone_state", "anchor_state", "arrivals",
         "minor_counts", "zone_state", "shut_in", "let_out", "door_seen", "door_kept", "habits"}   # not away_since, though it is handed to the save


def test_a_plain_reload_merges_the_store_over_what_is_in_memory(hass, clock):
    """An options change keeps the module, and with it the tables. "x" is in memory all the while, "back" only in the
    store by the time of the set-up, and "late" only in memory, written after the save."""
    entry = _Entry()
    assert asyncio.run(sextant.async_setup_entry(hass, entry)) is True
    _seed("x", "back")
    assert asyncio.run(sextant.async_unload_entry(hass, entry)) is True
    for name in ELECTION:
        del _table(name)["back"]
    _seed("late")
    clock[0] += GAP
    assert asyncio.run(sextant.async_setup_entry(hass, entry)) is True
    for task in hass.tasks:
        task.cancel()

    assert _entries("x", ELECTION) == {**_plain(ELECTION), **CHANGED}
    assert _holding("back") & set(ELECTION) == SAVED
    assert _entries("back", SAVED) == {name: CHANGED.get(name, _plain(ELECTION[name])) for name in SAVED}
    assert set(ELECTION) - _holding("late") == {"habits"}, "the habits are replaced by the stored ones, not merged"
    assert _entries("late", set(ELECTION) - {"habits"}) == {name: _plain(value) for name, value in ELECTION.items() if name != "habits"}
    assert _table("released") == {"x", "back", "late"}


# --- forgetting a thing ------------------------------------------------------ #

NEVER = {"released", "tag_beacons", "tag_activity", "door_seen", "door_kept", "habits_last", "habits_step", "habits"}
COLLAR = {"minor_counts", "last_moving", "still_spot", "shown_activity", "activity_at", "still_since", "collar_run", "slot_runs", "cat_activity"}
SIGHTING = {"last_seen", "presence_published", "radar_still", "radar_last_pin", "auto_pin_declined", "robot_state", "thing_error_counts"}


async def _release(hass, _monkeypatch):
    hass.data["sextant_sensors"] = {"sensor.x_sextant_room": object()}
    assert sextant.release_thing(hass, "x")


async def _stale(hass, monkeypatch):
    monkeypatch.setattr(sextant, "apitricords", [{"ent": "x", "updated": NOW - 3600}])   # "other" has no row, and was seen lately
    await sextant.prune_stale_positions(hass)
    assert sextant.apitricords == []


async def _stale_outside_its_shut_room(hass, monkeypatch):
    _table("zone_state")["x"]["zone"] = "Dining"
    await _stale(hass, monkeypatch)


def _tracked(monkeypatch, *things):
    monkeypatch.setattr(bermuda_source, "async_get_tracked_devices", lambda hass: {f"device of {thing}": {"slug": thing} for thing in things})
    monkeypatch.setattr(bermuda_source, "async_get_findmy_accessories", lambda hass: [])


async def _button(hass, monkeypatch, *tracked):
    answers = []
    _tracked(monkeypatch, *tracked)
    connection = type("Connection", (), {"send_result": lambda self, msg_id, result: answers.append(result)})()
    await ws.ws_thing_forget(hass, connection, {"id": 1, "type": "sextant/thing/forget", "entity": "x"})
    assert answers[0]["tracked"] is ("x" in tracked)


async def _forget_button(hass, monkeypatch):
    await _button(hass, monkeypatch, "x", "other")


async def _forget_button_untracked(hass, monkeypatch):
    await _button(hass, monkeypatch, "other")


async def _identity_gone(hass, monkeypatch):
    _tracked(monkeypatch, "other")
    hass.data["sextant"]["orphan_since"] = {"x": NOW - 3600}
    assert await sextant.sweep_untracked_things(hass, {"other"}) == ["x"]


async def _rename(hass, _monkeypatch):
    await sextant.carry_renamed_thing_settings(hass, {"new", "other"}, {"new": "device 1", "other": "device 2"})


@pytest.mark.parametrize("path, still_there", [
    (_release, NEVER | COLLAR | SIGHTING | {"range_scale"}),
    (_stale, NEVER | COLLAR | SIGHTING | {"range_scale", "shut_in"}),   # gone quiet in the room it is shut in: still inside
    (_stale_outside_its_shut_room, NEVER | COLLAR | SIGHTING | {"range_scale"}),
    (_forget_button, NEVER | COLLAR | {"range_scale"}),
    (_forget_button_untracked, NEVER),
    (_identity_gone, NEVER),
    (_rename, (NEVER | COLLAR) - {"minor_counts", "cat_activity"}),
])
def test_each_way_of_forgetting_clears_exactly_these_tables(hass, monkeypatch, path, still_there):
    _seed("x", "other")
    asyncio.run(path(hass, monkeypatch))
    assert _holding("x") == still_there
    assert _holding("other") == set(TABLES) and _entries("other", SEEDS) == _plain(SEEDS)
    carried = {"minor_counts", "cat_activity", "range_scale", "last_seen"} if path is _rename else set()
    assert _holding("new") == carried and _entries("new", carried) == {name: SEEDS[name] for name in carried}


def test_a_released_thing_is_forgotten_again_when_its_next_cycle_starts(hass, monkeypatch):
    _seed("other")
    asyncio.run(_release(hass, monkeypatch))
    assert _holding("x") == {"released"}
    _seed("x")   # the cycle that was already solving it writes the old state back
    sextant._start_released("x", NOW)
    assert _holding("x") == ((NEVER | COLLAR | SIGHTING | {"range_scale", "zone_state"}) - {"released"})
    assert _table("zone_state")["x"] == sextant._new_zone_state(None, NOW)
    assert _holding("other") == set(TABLES)
