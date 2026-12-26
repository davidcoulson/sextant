"""What a plain reload and each way of forgetting a thing do to every table of the engine, written down as it is.

Only _table knows where a table lives. The expected sets are literals: they are what the engine is held to."""
import ast
import asyncio
import copy
import sys
import types
from collections import Counter, deque
from pathlib import Path

import numpy as np
import pytest
from shapely.geometry import Point, box

import sextant
from sextant import bermuda_source, engine_state, replay, ws
from sextant import storage as st
import test_replay_resolve
from test_setup import _Entry, _full_hass

NOW, GAP = 1_800_000_000.0, 30.0
THINGS = ("x", "other", "back", "late", "x")   # whose the n-th values are; the last are what "x" comes to hold after the save


def _seeds(n):
    """The n-th thing's (or door's) entry in every table, each unlike its neighbours' and unlike the other things'."""
    floor, room = ("F", "Up", "Loft", "Cellar", "Annex")[n], ("Kitchen", "Study", "Bedroom", "Dining", "Hall")[n]
    at = NOW - n / 10
    election = {
        "last_floor": floor,
        "floor_since": at - 900,
        "floor_probability": {floor: 0.6, "Roof": 0.4},
        "floor_probability_at": at - 1,
        "floor_challenge": {"floor": "Roof", "led": at - 50, "since": at - 40},
        "floor_dark_cycles": at - 2,
        "floor_arrived": at - 901,
        "last_r_values": {(floor, 0.0, 0.0): 1.5},
        "kf_position_state": {"x": np.array([100.0 + n, 200.0, 3.0, 4.0]), "P": np.arange(16.0).reshape(4, 4), "ts": at - 3, "floor": floor},
        "subzone_state": {"floor": floor, "zone": room, "value": ("Couch", room), "probs": {"Couch": 0.8},
                          "pending": (("Desk", room), at - 6), "since": at - 700, "probs_at": at - 4},
        "anchor_state": {"floor": floor, "slug": "r0", "since": at - 600, "pending": None, "away_since": at - 5, "x": 1.0, "y": 2.0, "m": 0.2},
        "outside_state": {"out_since": None, "in_since": at - 500, "outside": False},
        "nearest_proxy": f"02:00:00:00:00:0{n}",
        "nearest_proxy_challenge": (f"02:00:00:00:00:1{n}", at - 8, at - 7),
        "arrivals": {"floor": floor, "x": 1.0, "y": 2.0, "since": at - 800, "provisional": False, "first_seen": at - 801, "away_since": None},
        "minor_counts": Counter({1: 40 + n, 2: 3}),
        "last_moving": at - 60,
        "still_spot": {"at": (1.0, 2.0), "floor": floor, "far": None, "seen": at - 9, "released": False},
        "shown_activity": f"still {n}",
        "activity_at": at - 10,
        "still_since": at - 61,
        "collar_run": [at - 62, at - 11],
        "slot_runs": deque([(at - 12, True, False)]),
        "tag_beacons": {"minors": {76: n}, "age": 0.5},
        "tag_activity": f"walking {n}",
        "zone_state": {"floor": floor, "zone": room, "since": at - 400, "probs": {room: 1.0}, "challenge": {"zone": "Attic", "since": at - 31, "own_since": at - 30},
                       "still_since": at - 300, "moving_since": None, "away_since": None, "outvoted_since": None, "locked": True, "born": at - 401,
                       "probs_at": at - 13, "clear": ["Attic", at - 14], "park": [100.0, 200.0], "park_away": at - 15, "agree": ["Attic", at - 16],
                       "left_at": at - 17, "entering": False, "let_in": None, "dot": (1.0, 2.0, at - 18), "with_watch": ((("F", "Attic", None), "watch"), at, at, True)},
        "shut_in": (floor, room, at - 200),
        "let_out": (floor, "Attic", at - 201),
        "away_since": at - 19,
        "held_out": [floor, "Attic", at - 21, at - 20],
        "behind_since": (floor, at - 22),
        "door_out": ((floor, room, at - 200), at - 199, [(at - 23, True, False)]),
        "worn_read": (True, at - 24),
        "door_seen": ("off", at - 202, True),
        "door_kept": ["off", at - 203, at - 100, at - 204],
        "habits_last": at - 25,
        "habits_step": (at - 26, at - 27, f"{floor}|{room}"),
        "habits": {"wd14": {"at": at - 28, "z": {f"{floor}|{room}": 100.0}}},
        "released": True,
    }
    beside = {   # no election state, but kept, forgotten or carried with it. These stay names of the module
        "last_seen": {"zone": room, "spot": "Couch", "floor": floor, "updated": at - 31, "cords": [100.0, 200.0]},
        "presence_published": f"quiet {n}",
        "radar_still": {"radar": "sensor.radar", "cords": [100.0, 200.0], "since": at - 29},
        "radar_last_pin": at - 30,
        "auto_pin_declined": [{"floor": floor, "x": 1.0, "y": 2.0}],
        "robot_state": {"fails": n},
        "thing_error_counts": 2 + n,
        "cat_activity": {"1799996400": 5.0 + n},
        "range_scale": 1.1 + n / 100,
        "thing_gain": 1.2 + n / 100,
        "last_charging": at - 32,
        "watch_worn": [True, at - 33, False, False],
        "phone_use": [False, at - 34, False, False],
        "charging_asked": True,
        "together": at - 35,
        "truth_buffer": deque([{"t": at - 36, "gain": 1.0, "estimator": "geometric", "thing_vec": {"r0": 1.5},
                                "floors": {floor: {"weighted": ((0.0, 0.0, 1.5, 1.5, 1.0),), "bounds": None, "min_wr": 0.001, "scale": 100.0}}}], maxlen=48),
        "radar_claims": {"id": n, "floor": floor, "cords": [100.0, 200.0], "thing": THINGS[n]},
    }
    return {**election, **beside}


TABLES = list(_seeds(0))
SETS = {"released", "charging_asked"}


def _table(name):
    if name in engine_state.EngineState.__slots__:
        return getattr(sextant._engine, name)
    nested = {"thing_gain": lambda: sextant._fingerprint_db.thing_gain, "truth_buffer": lambda: sextant._truth_buffer._by_entity,
              "radar_claims": lambda: sextant._radar_frame["claims"]}
    return nested[name]() if name in nested else getattr(sextant, f"_{name}")


def _key(name, thing):
    return {"charging_asked": (thing, f"binary_sensor.{thing}_charging"), "together": (thing, f"{thing}_phone")}.get(name, thing)


def _put(n, *names, thing=None):
    for name in names or TABLES:
        table, key = _table(name), _key(name, thing or THINGS[n])
        table.add(key) if name in SETS else table.__setitem__(key, _seeds(n)[name])


def _holding(thing):
    return {name for name in TABLES if _key(name, thing) in _table(name)}


def _typed(value):
    """With the type beside each container and boolean: == takes true for 1 and a Counter for a dictionary, and has no answer for arrays."""
    if isinstance(value, np.ndarray):
        return "array", value.tolist()
    if isinstance(value, dict):
        return type(value).__name__, {key: _typed(inner) for key, inner in value.items()}
    if isinstance(value, (list, tuple, deque)):
        return type(value).__name__, [_typed(inner) for inner in value]
    return ("bool", value) if isinstance(value, bool) else value


def _entries(thing, names):
    return {name: _typed(name in SETS or _table(name)[_key(name, thing)]) for name in names}


def _expected(n, names, **changed):
    return {name: _typed(changed.get(name, _seeds(n)[name])) for name in names}


def _gain_store(*ns):
    return {"learned_gain": 1.0, **{name: {THINGS[n]: _seeds(n)[name] for n in ns} for name in ("thing_gain", "range_scale")}}


def _empty():
    for name in TABLES:
        _table(name).clear()


def _refill(table, content):
    table.clear()
    table.extend(content) if isinstance(content, (list, deque)) else table.update(content)


@pytest.fixture
def clock(monkeypatch):
    """The time, to move; every table empty; and after, all the module holds as it was: what each of its names is bound to,
    what is in its collections, and the attributes of its functions."""
    tables = {name: copy.copy(_table(name)) for name in TABLES}
    parts = [vars(sextant), vars(sextant._fingerprint_db), vars(sextant._truth_buffer)]
    parts += [vars(function) for function in vars(sextant).values() if isinstance(function, types.FunctionType)]
    before = [(part, dict(part), {name: copy.copy(value) for name, value in part.items()
                                   if type(value) in (dict, list, set, deque) and not name.startswith("__")})
              for part in parts]
    now = [NOW]
    monkeypatch.setattr(sextant.time, "time", lambda: now[0])
    monkeypatch.setattr(sextant, "_radar_frame", {"t": 0.0, "targets": [], "claims": {}})
    monkeypatch.setattr(sextant, "_runtime_saved_at", 0.0)
    monkeypatch.setattr(sextant, "apitricords", [])
    _empty()
    yield now
    for part, bound, contents in before:
        if part is not vars(sextant):   # a module imported on the way stays a name of the package
            part.clear()
        part.update(bound)
        for name, content in contents.items():
            _refill(part[name], content)
    for name, content in tables.items():   # wherever _table finds them
        _refill(_table(name), content)


@pytest.fixture
def hass(tmp_path, clock, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    hass = _full_hass(tmp_path, _Entry())
    hass.data["sextant"] = {}
    asyncio.run(st.save_layout(hass, {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []}], "tuning": {},
                                      "thing_names": {"x": "Tom"}, "thing_ids": {"x": "device 1"}}))
    yield hass
    for task in hass.tasks:   # what nothing ran would warn, in some later test, that it was never awaited
        task.cancel()


# --- a plain reload ---------------------------------------------------------- #

def _restored(n, gap):
    """What comes back of the n-th saved entries `gap` seconds later, where that is not the entry as it was."""
    seeds, at = _seeds(n), NOW - n / 10
    return {
        "floor_challenge": {"floor": "Roof", "led": at - 50 + gap, "since": at - 40 + gap},
        "kf_position_state": {**seeds["kf_position_state"], "x": np.array([100.0 + n, 200.0, 0.0, 0.0]), "ts": NOW + gap},
        "anchor_state": {"floor": seeds["last_floor"], "slug": "r0", "since": at - 600, "pending": None, "away_since": None, "x": 1.0, "y": 2.0},
        "zone_state": {**{key: value for key, value in seeds["zone_state"].items() if key not in ("dot", "with_watch")},
                       "clear": None, "park_away": None, "agree": None, "left_at": None},
        "door_kept": ["off", at - 202, NOW + gap + 300, None],
    }


SAVED = {"last_floor", "floor_since", "floor_probability", "floor_challenge", "kf_position_state", "subzone_state", "anchor_state", "arrivals",
         "minor_counts", "zone_state", "shut_in", "let_out", "door_seen", "door_kept", "habits",   # not away_since, though it is handed to the save
         "last_seen", "cat_activity", "last_charging"}
GAINS = {"thing_gain", "range_scale"}


def test_a_plain_reload_merges_the_store_over_what_is_in_memory(hass, clock):
    """An options change keeps the module, and with it the tables. "x" has other values in memory than in the store by the time
    of the set-up, "back" is only in the store, and "late" only in memory."""
    entry = _Entry()
    assert asyncio.run(sextant.async_setup_entry(hass, entry)) is True
    _put(0), _put(2)
    assert asyncio.run(sextant.async_unload_entry(hass, entry)) is True
    for n in (0, 2):
        assert _holding(THINGS[n]) == set(TABLES) and _entries(THINGS[n], TABLES) == _expected(n, TABLES), "the unload empties no table"
    hass._store_backing[st.STORAGE_KEY_FP_GAINS] = _gain_store(0, 2)   # an unload does not save the gains
    _empty()
    _put(4), _put(3)
    clock[0] += GAP
    assert asyncio.run(sextant.async_setup_entry(hass, entry)) is True

    assert _holding("x") == set(TABLES) - {"auto_pin_declined"}, "the declined pins start anew with the marks"
    assert _entries("x", SAVED) == _expected(0, SAVED, **_restored(0, GAP)), "the store wins"
    unsaved = set(TABLES) - SAVED - {"auto_pin_declined"}
    assert _entries("x", unsaved) == _expected(4, unsaved), "memory stays, and wins over the gain store"
    assert _holding("back") == SAVED | GAINS
    assert _entries("back", SAVED | GAINS) == _expected(2, SAVED | GAINS, **_restored(2, GAP))
    late = set(TABLES) - {"auto_pin_declined", "habits"}   # the habits are replaced by the stored ones, not merged
    assert _holding("late") == late and _entries("late", late) == _expected(3, late)


# The keys the evening of test_restart_golden leaves empty, as they lie on disk.
STORE = {
    "saved_at": NOW - 60,
    "things": {"tag": {"floor": {"name": "F", "since": NOW - 900, "probs": {"F": 0.4, "Up": 0.6},
                                 "challenge": {"floor": "Up", "led": NOW - 100, "since": NOW - 90}}}},
    "collars": {"tag": {"1": 40, "2": 3}},
    "activity": {"cat": {"1799996400": 5.5}},
    "asked": {"person.robin": NOW - 500},
    "charging": {"watch": NOW - 600},
    "sleep": {"person.robin": {"night": "2027-01-15", "rooms": {"F|Kitchen": 60.0}, "places": {"F|Kitchen": ["F", "Kitchen"]},
                               "place": ["F", "Kitchen"], "at": NOW - 70}},
    "sensors": {"bad": {"binary_sensor.gone": NOW - 700}, "on": {"binary_sensor.stuck": NOW - 800}},
    "doors": {"seen": {"binary_sensor.door": ["off", NOW - 1000, True]}, "in": {"phone": ["F", "Dining", NOW - 1000]},
              "out": {"tag": ["F", "Kitchen", NOW - 1001]}},
}


def test_a_store_on_disk_is_read_into_these_tables_and_written_back_the_same(hass):
    hass._store_backing[st.STORAGE_KEY_RUNTIME] = copy.deepcopy(STORE)
    for name in ("gps_asked", "person_sleep", "sensor_bad_since", "sensor_on_since"):
        _table(name).clear()
    asyncio.run(sextant._restore_runtime(hass))
    for name, held in (
            ("floor_challenge", {"tag": {"floor": "Up", "led": NOW - 40, "since": NOW - 30}}),
            ("minor_counts", {"tag": Counter({1: 40, 2: 3})}),
            ("cat_activity", {"cat": {"1799996400": 5.5}}),
            ("gps_asked", {"person.robin": NOW - 500}),
            ("last_charging", {"watch": NOW - 600}),
            ("person_sleep", {"person.robin": {"night": "2027-01-15", "rooms": {"F|Kitchen": 60.0}, "places": {"F|Kitchen": ["F", "Kitchen"]},
                                               "place": ["F", "Kitchen"], "at": NOW - 70}}),
            ("sensor_bad_since", {"binary_sensor.gone": NOW - 700}),
            ("sensor_on_since", {"binary_sensor.stuck": [NOW - 800, None]}),
            ("door_seen", {"binary_sensor.door": ("off", NOW - 1000, True)}),
            ("shut_in", {"phone": ("F", "Dining", NOW - 1000)}),
            ("let_out", {"tag": ("F", "Kitchen", NOW - 1001)})):
        assert _typed(_table(name)) == _typed(held)
    asyncio.run(sextant._save_runtime(hass))
    written = hass._store_backing[st.STORAGE_KEY_RUNTIME]
    same = set(STORE) - {"saved_at", "things", "doors"}
    assert _typed({key: written[key] for key in same}) == _typed({key: STORE[key] for key in same})
    assert _typed(written["doors"]) == _typed({**STORE["doors"], "seen": {}}), "a door that has not reported since is not saved again"
    assert written["things"]["tag"]["floor"]["challenge"] == {"floor": "Up", "led": NOW - 40, "since": NOW - 30}


@pytest.mark.parametrize("section, tables", [
    ("kf", {"kf_position_state"}), ("zone", {"zone_state"}), ("spot", {"subzone_state"}), ("arrived", {"arrivals"}), ("anchor", {"anchor_state"}),
    ("floor", {"last_floor", "floor_since", "floor_probability", "floor_challenge"}), ("last", {"last_seen"}), ("collars", {"minor_counts"}),
    ("activity", {"cat_activity"}), ("charging", {"last_charging"}), ("doors.seen", {"door_seen", "door_kept"}), ("doors.in", {"shut_in"}),
    ("doors.out", {"let_out"}),
])
def test_what_the_store_lacks_of_a_thing_it_holds_stays_as_it_is_in_memory(hass, clock, section, tables):
    """A pending anchor is never saved, for one."""
    _put(0)
    asyncio.run(sextant._save_runtime(hass, final=True))
    stored = hass._store_backing[st.STORAGE_KEY_RUNTIME]
    if section in stored["things"]["x"]:
        del stored["things"]["x"][section]
    else:
        del (stored["doors"][section[6:]] if section.startswith("doors.") else stored[section])["x"]
    _empty()
    _put(4)
    clock[0] += GAP
    asyncio.run(sextant._restore_runtime(hass))
    read = SAVED - {"habits"} - tables
    assert _holding("x") == set(TABLES)
    assert _entries("x", read) == _expected(0, read, **_restored(0, GAP))
    assert _entries("x", set(TABLES) - read) == _expected(4, set(TABLES) - read)


# --- forgetting a thing ------------------------------------------------------ #

NEVER = {"released", "tag_beacons", "tag_activity", "door_seen", "door_kept", "habits_last", "habits_step", "habits",
         "last_charging", "watch_worn", "phone_use", "charging_asked", "together", "truth_buffer", "radar_claims"}
COLLAR = {"minor_counts", "last_moving", "still_spot", "shown_activity", "activity_at", "still_since", "collar_run", "slot_runs", "cat_activity"}
SIGHTING = {"last_seen", "presence_published", "radar_still", "radar_last_pin", "auto_pin_declined", "robot_state", "thing_error_counts"}
# On disk, and what a restart reads back from it, when nothing is written at the time, and of what no way of forgetting clears.
DISK = {"kf", "zone", "spot", "arrived", "floor", "anchor", "last", "collars", "activity", "charging", "doors.seen", "doors.in", "doors.out"} | GAINS
DISK_NEVER, SAVED_NEVER = {"charging", "doors.seen"}, {"last_charging", "door_seen", "door_kept", "habits"}
COLLAR_AND_GAINS = {"minor_counts", "cat_activity"} | GAINS


def _on_disk(hass, thing):
    runtime, gains = hass._store_backing[st.STORAGE_KEY_RUNTIME], hass._store_backing[st.STORAGE_KEY_FP_GAINS]
    tables = {**{key: runtime.get(key, {}) for key in ("collars", "activity", "charging")},
              **{f"doors.{key}": table for key, table in runtime["doors"].items()}, **{key: gains[key] for key in GAINS}}
    return {*runtime["things"].get(thing, {}), *(key for key, table in tables.items() if thing in table)}


async def _release(hass, _monkeypatch):
    hass.data["sextant_sensors"] = {"sensor.x_sextant_room": object()}
    assert sextant.release_thing(hass, "x") is True


async def _stale(hass, monkeypatch):
    monkeypatch.setattr(sextant, "apitricords", [{"ent": "x", "updated": NOW - 3600}])   # "other" has no row, and was seen lately
    _table("last_seen")["x"]["updated"] = NOW - 3600
    await sextant.prune_stale_positions(sextant._engine, hass)
    assert sextant.apitricords == []


async def _stale_outside_its_shut_room(hass, monkeypatch):
    _table("zone_state")["x"]["zone"] = "Attic"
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


GONE_QUIET = {"presence_published": "away", "last_seen": {"zone": "Kitchen", "spot": "Couch", "floor": "F", "updated": NOW - 3600, "cords": [100.0, 200.0]}}


# After each: the tables still holding "x"; where it still is on disk; the tables a restart then puts it back in.
@pytest.mark.parametrize("path, still_there, on_disk, back", [
    (_release, NEVER | COLLAR | SIGHTING | GAINS, DISK, SAVED | GAINS),
    (_stale, NEVER | COLLAR | SIGHTING | GAINS | {"shut_in"}, DISK, SAVED | GAINS),   # gone quiet in the room it is shut in: still inside
    (_stale_outside_its_shut_room, NEVER | COLLAR | SIGHTING | GAINS, DISK, SAVED | GAINS),
    (_forget_button, NEVER | COLLAR | GAINS, DISK_NEVER | {"collars", "activity"} | GAINS, SAVED_NEVER | COLLAR_AND_GAINS),
    (_forget_button_untracked, NEVER, DISK_NEVER, SAVED_NEVER),
    (_identity_gone, NEVER, DISK_NEVER, SAVED_NEVER),
    (_rename, (NEVER | COLLAR) - {"minor_counts", "cat_activity"}, DISK, SAVED | GAINS),
])
def test_each_way_of_forgetting_clears_exactly_these_tables(hass, clock, monkeypatch, path, still_there, on_disk, back):
    _put(0), _put(1)
    asyncio.run(sextant._save_runtime(hass, final=True))
    hass._store_backing[st.STORAGE_KEY_FP_GAINS] = _gain_store(0, 1)
    assert _on_disk(hass, "x") == _on_disk(hass, "other") == DISK

    asyncio.run(path(hass, monkeypatch))
    assert _holding("x") == still_there
    assert _entries("x", still_there) == _expected(0, still_there, **(GONE_QUIET if path in (_stale, _stale_outside_its_shut_room) else {}))
    assert _holding("other") == set(TABLES) and _entries("other", TABLES) == _expected(1, TABLES)
    carried = COLLAR_AND_GAINS | {"last_seen"} if path is _rename else set()
    assert _holding("new") == carried and _entries("new", carried) == _expected(0, carried)
    assert _on_disk(hass, "x") == on_disk and _on_disk(hass, "other") == DISK and not _on_disk(hass, "new")

    _empty()
    clock[0] += GAP
    asyncio.run(sextant._start_engine(hass))
    assert _holding("x") == back and _entries("x", back) == _expected(0, back, **_restored(0, GAP))
    assert _holding("other") == SAVED | GAINS and _entries("other", SAVED | GAINS) == _expected(1, SAVED | GAINS, **_restored(1, GAP))
    assert not _holding("new")


def test_a_rename_leaves_what_the_new_name_has_learned_itself(hass, monkeypatch):
    _put(0), _put(1), _put(2, *COLLAR_AND_GAINS, "last_seen", thing="new")
    asyncio.run(_rename(hass, monkeypatch))
    assert _holding("new") == COLLAR_AND_GAINS | {"last_seen"}
    assert _entries("new", COLLAR_AND_GAINS) == _expected(2, COLLAR_AND_GAINS)
    assert _entries("new", {"last_seen"}) == _expected(0, {"last_seen"}), "but not where it was last seen"
    left = NEVER | COLLAR | GAINS
    assert _holding("x") == left and _entries("x", left) == _expected(0, left), "the old name keeps what was not carried"


@pytest.mark.parametrize("sign", ["kf_position_state", "zone_state", "subzone_state", "last_floor", "a row", "known to have left"])
def test_each_sign_of_a_thing_gone_quiet_is_enough_alone(hass, sign):
    left, rows = (), []
    if sign in TABLES:
        _put(0, sign, "last_seen"), _put(1, sign, "last_seen")
        _table("last_seen")["x"]["updated"] = NOW - 3600
    else:
        left = ("x",) if sign == "known to have left" else ()
        rows = [{"ent": "x", "updated": NOW if left else NOW - 3600}, {"ent": "other", "updated": NOW}]
    sextant.apitricords = rows
    asyncio.run(sextant.prune_stale_positions(sextant._engine, hass, left))
    assert set(_table("presence_published")) == {"x"}
    assert [row["ent"] for row in sextant.apitricords] == (["other"] if rows else [])
    if sign in TABLES:
        assert _holding("x") == {"last_seen", "presence_published"} and _holding("other") == {sign, "last_seen"}


def test_a_released_thing_is_forgotten_again_when_its_next_cycle_starts(hass, monkeypatch):
    _put(1)
    asyncio.run(_release(hass, monkeypatch))
    assert _holding("x") == {"released"}
    _put(0, *set(TABLES) - {"released"})   # the cycle that was already solving it writes the old state back
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "x", "data": {"floor": []}}], "x"))   # nothing hears it: no solve
    kept = (NEVER | COLLAR | SIGHTING | GAINS) - {"released"}
    assert _holding("x") == kept | {"zone_state"} and _entries("x", kept) == _expected(0, kept)
    assert _typed(_table("zone_state")["x"]) == _typed({
        "floor": None, "zone": None, "since": NOW, "probs": {}, "challenge": None, "still_since": None, "moving_since": None,
        "away_since": None, "outvoted_since": None, "locked": False, "born": NOW, "probs_at": None, "clear": None, "park": None, "park_away": None})
    assert _holding("other") == set(TABLES) and _entries("other", TABLES) == _expected(1, TABLES)


def test_a_thing_whose_floor_is_gone_is_elected_afresh(hass, monkeypatch):
    """The election clears most of these itself by the end of the cycle, so they are looked at as it starts."""
    before, held, elect = set(TABLES) - {"released"}, [], sextant._update_floor_probabilities
    _put(1, *before)   # on "Up", which the layout does not have
    monkeypatch.setattr(sextant, "_update_floor_probabilities", lambda *args, **kw: held.append(_holding("other")) or elect(*args, **kw))
    proxies = [{"entity_id": f"r{i}", "distance": 5.0, "cords": {"x": x, "y": y, "r": 500.0}} for i, (x, y) in enumerate(((0, 0), (600, 0), (0, 800), (600, 800)))]
    data = {"floor": [{"name": "F", "scale": 100.0, "receivers": proxies, "zones": [], "subzones": []}]}
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "other", "data": data}], "other"))
    gone = {"last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles", "floor_arrived"}
    assert held == [before - gone]
    fresh = {"last_floor": "F", "floor_since": NOW, "floor_probability": {"F": 1.0}, "floor_probability_at": NOW}
    assert _holding("other") & gone == set(fresh) and _entries("other", fresh) == _typed(fresh)[1]


def test_each_collar_heard_has_counts_of_its_own(clock):
    sextant._activity(sextant._engine, "x", {"seen": [1]}), sextant._activity(sextant._engine, "other", {"seen": [2]})
    assert _typed(_table("minor_counts")) == _typed({"x": Counter({1: 1}), "other": Counter({2: 1})})


# --- the engine's own object -------------------------------------------------- #

FIELDS = ("last_floor", "floor_since", "floor_probability", "floor_probability_at", "floor_challenge", "floor_dark_cycles", "floor_arrived",
          "last_r_values", "kf_position_state", "subzone_state", "anchor_state", "outside_state", "nearest_proxy", "nearest_proxy_challenge",
          "arrivals", "released", "minor_counts", "last_moving", "still_spot", "shown_activity", "activity_at", "still_since", "collar_run",
          "slot_runs", "tag_beacons", "tag_activity")
# Who may name the live engine; every other function is handed one.
ENTRY_POINTS = {"_cycle_once", "_radar_once", "_robot_once", "_start_engine", "async_unload_entry", "_save_runtime", "_restore_runtime",
                "_forget_thing_state", "release_thing", "forget_thing_settings", "carry_renamed_thing_settings", "_switch_frames",
                "_update_people",
                "_elect_zone"}   # until the room election moves and it takes a state of its own


def _source(module):
    return ast.parse(Path(module.__file__).read_text(encoding="utf-8"))


def test_the_engine_has_exactly_these_fields():
    assert engine_state.EngineState.__slots__ == FIELDS
    assert set(engine_state.RELEASE) <= set(FIELDS)
    assert set(engine_state.IDENTITY) == COLLAR - {"cat_activity"}   # a table of the module


def test_forgetting_an_identity_empties_only_what_its_collar_said():
    engine = engine_state.EngineState()
    for name in set(FIELDS) - {"released"}:
        getattr(engine, name).update(x=1, other=2)
    engine.forget_identity("x")
    engine.forget_identity("never heard")
    for name in set(FIELDS) - {"released"}:
        assert getattr(engine, name) == ({"other": 2} if name in COLLAR else {"x": 1, "other": 2}), name


def test_the_state_file_imports_only_the_standard_library():
    for node in ast.walk(_source(engine_state)):
        if isinstance(node, ast.Import):
            assert all(alias.name.split(".")[0] in sys.stdlib_module_names for alias in node.names)
        elif isinstance(node, ast.ImportFrom):
            assert node.level == 0 and node.module.split(".")[0] in sys.stdlib_module_names


def test_no_moved_table_is_left_as_a_module_name():
    assert [name for name in (*(f"_{field}" for field in FIELDS), "_thing_floors") if hasattr(sextant, name)] == []
    assert not {"last_floor", "last_r_values"} & vars(sextant.update_trilateration_and_zone).keys()


def test_only_entry_points_name_the_live_engine():
    named = set()

    def walk(node, function):
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            defaults = [*node.args.defaults, *node.args.kw_defaults]
            assert not any(isinstance(n, ast.Name) and n.id == "_engine" for d in defaults if d for n in ast.walk(d))
            function = node.name
        if isinstance(node, ast.Name) and node.id == "_engine" and isinstance(node.ctx, ast.Load):
            named.add(function)
        for child in ast.iter_child_nodes(node):
            walk(child, function)

    walk(_source(sextant), None)
    assert named and named <= ENTRY_POINTS


def test_two_engines_share_no_table():
    a, b = engine_state.EngineState(), engine_state.EngineState()
    sextant._update_floor_probabilities(a, "e", {"F": 1.0}, now=0.0)
    assert a.floor_probability == {"e": {"F": 1.0}}
    assert [name for name in FIELDS if getattr(b, name)] == []
    assert [name for name in FIELDS if getattr(a, name) is getattr(b, name)] == []


class _Poisoned:
    def __getattribute__(self, name):
        raise AssertionError(f"a replay reached the live engine: {name}")


def test_resolving_a_logged_cycle_never_touches_the_live_engine(tmp_path, monkeypatch):
    layout, rows = test_replay_resolve._logged(tmp_path, monkeypatch)
    rows = [row for row in rows if row.get("rp")]
    resolved = [replay.resolve(sextant, layout, row) for row in rows]
    assert any(got["probs"] for got in resolved)
    replayed = replay.run(sextant, layout, rows)
    monkeypatch.setattr(sextant, "_engine", _Poisoned())
    assert [replay.resolve(sextant, layout, row) for row in rows] == resolved
    assert replay.run(sextant, layout, rows) == replayed


@pytest.mark.parametrize("why", ["nan", "frame", "ok"])
def test_a_floor_change_keeps_no_filter_from_the_old_floor(hass, monkeypatch, why):
    """Also on a cycle whose fix is dropped ("nan", "frame"), when the filter does not run and restart itself."""
    _put(0, "last_floor", "kf_position_state", "floor_dark_cycles")   # on "F"
    corners = ((0, 0), (600, 0), (0, 800), (600, 800))
    proxies = [{"entity_id": f"r{i}", "distance": 5.0, "cords": {"x": x, "y": y, "r": 500.0}} for i, (x, y) in enumerate(corners)]
    data = {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []},
                      {"name": "Up", "scale": 100.0, "receivers": proxies, "zones": [], "subzones": []}]}
    solve = sextant._solve_floor_jobs

    def solved(jobs):
        out = solve(jobs)
        if why == "frame":   # an import moved the plan during the solve
            monkeypatch.setitem(sextant._frame_epoch, "Up", sextant._frame_epoch.get("Up", 0) + 1)
        if why == "nan":
            return [((float("nan"), float("nan")), *o[1:]) for o in out]
        return out

    monkeypatch.setattr(sextant, "_solve_floor_jobs", solved)
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "x", "data": data}], "x"))
    assert _table("last_floor") == {"x": "Up"}
    assert _table("floor_arrived") == {"x": NOW} and _table("floor_dark_cycles") == {}
    assert {thing: kf["floor"] for thing, kf in _table("kf_position_state").items()} == ({"x": "Up"} if why == "ok" else {})


def test_the_live_engine_is_bound_once():
    tree = _source(sextant)
    stores = [n for n in ast.walk(tree) if isinstance(n, ast.Name) and n.id == "_engine" and not isinstance(n.ctx, ast.Load)]
    assert len(stores) == 1
    assert any(stores[0] in node.targets for node in tree.body if isinstance(node, ast.Assign))
    assert not any("_engine" in node.names for node in ast.walk(tree) if isinstance(node, ast.Global))


def test_a_replayed_pet_is_let_out_on_the_floor_odds_of_its_own_rows(monkeypatch):
    """Zone hysteresis on, so replay.run reaches _elect_zone's read of floor_probability."""
    boxes = {"Kitchen": (0, 100), "Hall": (100, 400), "Office": (400, 500)}
    zones = [{"entity_id": name, "cords": [{"x": x, "y": y} for x, y in ((a, 0), (b, 0), (b, 100), (a, 100))]} for name, (a, b) in boxes.items()]
    layout = {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": zones}], "thing_classes": {"socks": "cat"},
              "tuning": {"zone_hysteresis": True, "zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0,
                         "zone_switch_secs": 0.0, "door_pet_out_secs": 600.0}}

    def rooms(floors):
        rows = [{"t": 10.0 * i, "ent": "socks", "floor": "F", "cords": [250.0 if i <= 70 else 450.0, 50.0],
                 "zone_raw": "Hall" if i <= 70 else "Office", "activity": "shake", "closed": ["Hall"] if i else [], "floors": floors}
                for i in range(81)]
        return [zone for _t, _floor, zone in replay.run(sextant, layout, rows, habits={})["socks"]]

    monkeypatch.setattr(sextant, "_engine", _Poisoned())
    assert rooms({"F": 0.9, "G": 0.1}) == ["Hall"] * 81   # ten cycles in the Office are under door_leave_secs
    got = rooms({"F": 0.3, "G": 0.6})
    assert got[:71] == ["Hall"] * 71 and got[-1] == "Office"   # let out before them: no door holds it


def test_a_live_anchor_being_let_go_says_nothing_to_a_replay(clock):
    """On the replay's own elector: replay.run gives it no door times, without which _elect_zone never asks of the anchor."""
    zones = [(name, box(a, 0, b, 100), 0.0, False) for name, (a, b) in {"Hall": (100, 400), "Office": (400, 500)}.items()]
    layout = {"tuning": {"zone_hysteresis": True, "zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}

    def rooms():   # in the Hall as its door shuts, then on a proxy in the Office
        elect = replay._elector(sextant, {})
        return [elect("x", "F", None, Point(250, 50), None, sextant._FloorZones(zones), 100.0, layout, now=t, closed=set(), doors_shut={"Hall": 5.0},
                      anchor_point=anchor)[0] for t, anchor in ((0.0, None), (10.0, None), (60.0, Point(450, 50)))]

    assert rooms() == ["Hall", "Hall", "Office"]
    _table("anchor_state")["x"] = {"away_since": 55.0}
    assert rooms() == ["Hall", "Hall", "Office"]


def test_a_first_floor_starts_the_spot_and_the_anchor_afresh(hass):
    """Kept from a store that had no floor for the thing: both are of the floor and room it is then elected in."""
    _put(0, "subzone_state", "anchor_state")   # on "F", in the Kitchen, on r0
    corners = ((0, 0), (600, 0), (0, 800), (600, 800))
    proxies = [{"entity_id": f"r{i}", "distance": 5.0, "cords": {"x": x, "y": y, "r": 500.0}} for i, (x, y) in enumerate(corners)]
    data = {"floor": [{"name": "F", "scale": 100.0, "receivers": proxies, "subzones": [],
                       "zones": [{"entity_id": "Kitchen", "cords": [{"x": x, "y": y} for x, y in ((0, 0), (600, 0), (600, 800), (0, 800))]}]}]}
    asyncio.run(st.save_layout(hass, data))
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "x", "data": data}], "x"))
    assert _table("zone_state")["x"]["zone"] == "Kitchen"
    assert _table("subzone_state")["x"] == sextant._new_subzone_state("F", "Kitchen", NOW)
    assert _table("anchor_state") == {}


@pytest.mark.parametrize("why", ["unheard", "unsolved", "dark", "unelectable", "heard"])
def test_a_cycle_that_ends_before_the_anchor_starts_its_steady_clock_again(hass, monkeypatch, why):
    """Without the gap in the cycles telling: the interval may have grown since the last one."""
    _put(0, "last_floor", "floor_probability")   # on "F"
    _table("anchor_state")["x"] = {"floor": "F", "slug": "r0", "since": NOW - 100, "steady_since": NOW - 100, "held_at": NOW - 1,
                                   "pending": None, "away_since": None, "x": 0.0, "y": 0.0, "m": 0.3}
    proxies = [{"entity_id": f"r{i}", "distance": m, "cords": {"x": x, "y": y, "r": m * 100}}
               for i, (x, y, m) in enumerate(((0, 0, 0.3), (600, 0, 6.0), (0, 800, 8.0), (600, 800, 10.0)))]
    floors = {"unheard": [], "unsolved": proxies[:1]}.get(why, proxies)
    data = {"floor": [{"name": "F", "scale": 100.0, "receivers": [] if why == "dark" else floors, "zones": [], "subzones": []},
                      {"name": "Up", "scale": 100.0, "receivers": proxies if why == "dark" else [], "zones": [], "subzones": []}]}
    if why == "unelectable":
        monkeypatch.setattr(sextant, "_elect_floor", lambda *args, **kw: (None, None))
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "x", "data": data}], "x"))
    assert _table("anchor_state")["x"]["steady_since"] == (NOW - 100 if why == "heard" else None)


def test_a_cycle_keeps_no_collar_frame_from_the_one_before(hass, monkeypatch):
    """Bermuda says nothing this cycle, so nothing fills them again."""
    _put(0, "tag_beacons", "tag_activity")
    monkeypatch.setattr(bermuda_source, "async_get_tracked_device_prefixes", lambda hass: None)
    asyncio.run(sextant._cycle_once(hass))
    assert _table("tag_beacons") == {} and _table("tag_activity") == {}


def test_a_cycle_with_no_fix_breaks_off_a_walk_off_spell(hass, monkeypatch):
    _put(0, "last_floor", "still_spot")
    _table("still_spot")["x"]["far"] = NOW - 5
    solve = sextant._solve_floor_jobs
    monkeypatch.setattr(sextant, "_solve_floor_jobs", lambda jobs: [((float("nan"), float("nan")), *out[1:]) for out in solve(jobs)])
    proxies = [{"entity_id": f"r{i}", "distance": 5.0, "cords": {"x": x, "y": y, "r": 500.0}} for i, (x, y) in enumerate(((0, 0), (600, 0), (0, 800), (600, 800)))]
    data = {"floor": [{"name": "F", "scale": 100.0, "receivers": proxies, "zones": [], "subzones": []}]}
    asyncio.run(sextant.update_trilateration_and_zone(sextant._engine, hass, [{"entity": "x", "data": data}], "x"))
    assert _table("still_spot")["x"] == {**_seeds(0)["still_spot"], "far": None}
