"""presence / last_heard on every per-thing sensor.

here while heard within stale_after_secs, quiet until away_after_secs, away
after that - the Live page's own three states, so an automation can read
home/away off a sensor and fall back to GPS when it says away.
"""
import time

import sextant
from sextant import storage as st
from conftest import make_hass

LAYOUT = {"floor": [], "tuning": {"stale_after_secs": 120.0, "away_after_secs": 900.0}}


def test_the_three_states_from_age():
    now = 1_000_000.0
    assert sextant._presence_of(now - 10, now, LAYOUT) == "here"
    assert sextant._presence_of(now - 120, now, LAYOUT) == "here"
    assert sextant._presence_of(now - 121, now, LAYOUT) == "quiet"
    assert sextant._presence_of(now - 900, now, LAYOUT) == "quiet"
    assert sextant._presence_of(now - 901, now, LAYOUT) == "away"
    assert sextant._presence_of(None, now, LAYOUT) == "away", "never heard is away"


def test_last_heard_is_an_iso_timestamp_or_none():
    a = sextant._presence_attrs(1_790_000_000, 1_790_000_005, LAYOUT)
    assert a["presence"] == "here" and a["last_heard"].startswith("2026-09-")
    assert sextant._presence_attrs(None, 1.0, LAYOUT) == {"presence": "away", "last_heard": None}


class _Sensor:
    def __init__(self, state, attrs):
        self._state, self._attrs, self.hass = state, attrs, None


def _hass_with_sensors(ent):
    hass = make_hass()
    hass.data["sextant_sensors"] = {
        f"sensor.{ent}{s}": _Sensor("Office", {"kind": "room"}) for s in sextant.THING_SENSOR_SUFFIXES
    }
    return hass


def test_a_thing_that_goes_quiet_gets_the_transition_written_once(monkeypatch):
    ent = "thing"
    hass = _hass_with_sensors(ent)
    sextant._last_seen.clear(); sextant._presence_published.clear()
    now = time.time()
    sextant._last_seen[ent] = {"updated": now - 300}
    calls = []
    orig = sextant.update_sextant_sensor_state
    monkeypatch.setattr(sextant, "update_sextant_sensor_state", lambda h, e, s, a=None: (calls.append(e), orig(h, e, s, a)))
    sextant._publish_presence(sextant._engine, hass, LAYOUT)
    assert len(calls) == len(sextant.THING_SENSOR_SUFFIXES)
    loc = hass.data["sextant_sensors"][f"sensor.{ent}_sextant_location"]
    assert loc._attrs["presence"] == "quiet" and loc._attrs["kind"] == "room", "other attributes kept"
    assert loc._state == "Office", "the state is untouched: it is still the last known place"
    calls.clear()
    sextant._publish_presence(sextant._engine, hass, LAYOUT)
    assert calls == [], "the same presence is not written again every cycle"
    sextant._last_seen[ent] = {"updated": now - 2000}
    sextant._publish_presence(sextant._engine, hass, LAYOUT)
    assert loc._attrs["presence"] == "away"


def test_a_thing_still_heard_is_written_once_not_every_cycle(monkeypatch):
    ent = "thing"
    hass = _hass_with_sensors(ent)
    sextant._last_seen.clear(); sextant._presence_published.clear()
    sextant._last_seen[ent] = {"updated": time.time() - 5}
    calls = []
    orig = sextant.update_sextant_sensor_state
    monkeypatch.setattr(sextant, "update_sextant_sensor_state", lambda h, e, s, a=None: (calls.append(e), orig(h, e, s, a)))
    sextant._publish_presence(sextant._engine, hass, LAYOUT); sextant._publish_presence(sextant._engine, hass, LAYOUT)
    assert len(calls) == len(sextant.THING_SENSOR_SUFFIXES)


def test_a_thing_with_sensors_but_no_remembered_sighting_is_away():
    """Jamie's phone: not heard since before the sightings were first kept, so
    it has no entry - and its sensors must still say away, once."""
    ent = "never_heard"
    hass = _hass_with_sensors(ent)
    sextant._last_seen.clear(); sextant._presence_published.clear()
    sextant._publish_presence(sextant._engine, hass, LAYOUT)
    loc = hass.data["sextant_sensors"][f"sensor.{ent}_sextant_location"]
    assert loc._attrs["presence"] == "away" and loc._attrs["last_heard"] is None
    assert sextant._presence_published[ent] == "away"


def test_a_thing_heard_but_not_located_still_reads_here():
    """Robin's watch: heard, so its sighting is fresh, but too few proxies for
    a fix, so its sensors read unknown and the per-thing write never runs."""
    ent = "heard_unlocated"
    hass = _hass_with_sensors(ent)
    sextant._last_seen.clear(); sextant._presence_published.clear()
    sextant._last_seen[ent] = {"updated": time.time() - 5}
    sextant._publish_presence(sextant._engine, hass, LAYOUT)
    loc = hass.data["sextant_sensors"][f"sensor.{ent}_sextant_location"]
    assert loc._attrs["presence"] == "here" and loc._attrs["last_heard"]


def test_forgetting_clears_the_published_presence():
    sextant._presence_published["gone"] = "away"
    sextant._forget_thing_state("gone")
    assert "gone" not in sextant._presence_published


def test_last_heard_is_not_recorded_but_presence_is():
    from sextant import sensor as sensor_mod
    assert "last_heard" in sensor_mod.CustomDistanceSensor._unrecorded_attributes
    assert "presence" not in sensor_mod.CustomDistanceSensor._unrecorded_attributes


# --- last_heard does not cost a state write every cycle ---------------------------

class _CountingSensor:
    def __init__(self):
        self.hass = object()
        self._state = None
        self._attrs = {}
        self.writes = []

    def async_write_ha_state(self):
        self.writes.append((self._state, dict(self._attrs)))


LOC = "sensor.e_sextant_location"
ROOM = "sensor.e_sextant_room"


def _write(hass, state, heard, now, presence="here", entity=LOC, **extra):
    sextant.update_sextant_sensor_state(
        hass, entity, state,
        {"presence": presence, "last_heard": heard, **extra}, now=now)


def test_a_cycle_that_only_moves_last_heard_writes_once_every_five_minutes():
    hass = make_hass()
    s = _CountingSensor()
    hass.data["sextant_sensors"] = {LOC: s}
    t0 = 1_000_000.0
    for k in range(21):                                  # every 15 s for 5 minutes
        _write(hass, "Kitchen", f"heard+{15 * k}", t0 + 15 * k)
    assert [w[1]["last_heard"] for w in s.writes] == ["heard+0", "heard+300"]
    assert s._attrs["last_heard"] == "heard+300"


def test_only_the_location_sensor_carries_last_heard():
    """On the room, spot, floor and nearest-room sensors it only cost writes:
    with it gone they write when what they say changes, and not otherwise."""
    hass = make_hass()
    room = _CountingSensor()
    hass.data["sextant_sensors"] = {ROOM: room}
    t0 = 1_000_000.0
    for k in range(40):                                  # ten minutes, nothing changing
        _write(hass, "Kitchen", f"heard+{15 * k}", t0 + 15 * k, entity=ROOM)
    assert len(room.writes) == 1 and "last_heard" not in room.writes[0][1]
    assert room.writes[0][1]["presence"] == "here"
    _write(hass, "Dining", "later", t0 + 700, entity=ROOM)
    assert [w[0] for w in room.writes] == ["Kitchen", "Dining"]
    assert "last_heard" not in room._attrs


def test_between_writes_the_entity_holds_what_was_written():
    """Home Assistant polls a sensor every 30 s and writes whatever it holds:
    an entity holding a newer last_heard than the state machine would put the
    write straight back."""
    hass = make_hass()
    s = _CountingSensor()
    hass.data["sextant_sensors"] = {LOC: s}
    t0 = 1_000_000.0
    _write(hass, "Kitchen", "a", t0)
    _write(hass, "Kitchen", "b", t0 + 15)
    _write(hass, "Kitchen", "c", t0 + 30)
    assert len(s.writes) == 1 and s._attrs["last_heard"] == "a"


def test_anything_else_changing_is_written_at_once_with_the_exact_last_heard():
    hass = make_hass()
    s = _CountingSensor()
    hass.data["sextant_sensors"] = {LOC: s}
    t0 = 1_000_000.0
    _write(hass, "Kitchen", "a", t0)
    _write(hass, "Dining", "b", t0 + 15)                       # the room changed
    _write(hass, "Dining", "c", t0 + 30, presence="quiet")     # the presence changed
    _write(hass, "Dining", "d", t0 + 45, presence="quiet", area_id="dining")   # another attribute
    _write(hass, "Dining", "e", t0 + 50, presence="quiet", area_id="dining")   # only last_heard: waits
    assert [(w[0], w[1]["last_heard"]) for w in s.writes] == [
        ("Kitchen", "a"), ("Dining", "b"), ("Dining", "c"), ("Dining", "d")]


def test_fit_quality_moving_alone_waits_like_last_heard():
    """rms, confidence and the nearest proxy wobble with BLE noise every cycle.
    On their own they are topped up with last_heard every five minutes; with
    anything else they are written at once, as they were that moment."""
    hass = make_hass()
    s = _CountingSensor()
    hass.data["sextant_sensors"] = {LOC: s}
    t0 = 1_000_000.0
    for k in range(21):                                  # every 15 s for 5 minutes
        _write(hass, "Kitchen", f"heard+{15 * k}", t0 + 15 * k, rms_m=k, conf=0.5, nearest_m=k / 10, n_prox=5 + k % 2)
    assert [(w[1]["last_heard"], w[1]["rms_m"]) for w in s.writes] == [("heard+0", 0), ("heard+300", 20)]
    _write(hass, "Dining", "x", t0 + 315, rms_m=99, conf=0.5, nearest_m=1, n_prox=5)   # the room changed
    assert s.writes[-1][0] == "Dining" and s.writes[-1][1]["rms_m"] == 99 and s.writes[-1][1]["last_heard"] == "x"


def test_settled_conf_creeping_up_does_not_make_a_write_of_its_own():
    """It grows with every second of the stay: like the rest of the fit it must ride with last_heard."""
    hass = make_hass()
    s = _CountingSensor()
    hass.data["sextant_sensors"] = {LOC: s}
    t0 = 1_000_000.0
    for k in range(21):
        _write(hass, "Kitchen", f"heard+{15 * k}", t0 + 15 * k, conf=0.5, settled_conf=0.5 + k / 1000)
    assert [w[1]["settled_conf"] for w in s.writes] == [0.5, 0.52]


def test_a_person_sensor_tops_up_its_fit_quality_the_same_way():
    hass = make_hass()
    s = _CountingSensor()
    person = "sensor.alex_sextant_person_location"
    hass.data["sextant_sensors"] = {person: s}
    t0 = 1_000_000.0
    for k in range(21):
        _write(hass, "Kitchen", None, t0 + 15 * k, entity=person, conf=0.3 + k / 100, rms_m=k)
    assert [w[1]["rms_m"] for w in s.writes] == [0, 20]


def test_fit_quality_is_not_recorded():
    from sextant import sensor as sensor_mod
    from sextant.const import FIT_ATTRIBUTES
    assert set(FIT_ATTRIBUTES) <= sensor_mod.CustomDistanceSensor._unrecorded_attributes


def test_a_sensor_not_yet_in_home_assistant_keeps_the_value_without_writing():
    hass = make_hass()
    s = _CountingSensor()
    s.hass = None
    hass.data["sextant_sensors"] = {LOC: s}
    _write(hass, "Kitchen", "a", 1_000_000.0)
    assert s.writes == [] and s._state == "Kitchen" and s._attrs["last_heard"] == "a"


def test_a_quiet_house_still_tells_people_they_left(monkeypatch):
    """With fewer than three readings in the house the cycle cannot solve, and
    used to skip presence too: everyone stayed "here" in their last room."""
    ent = "phone"
    hass = _hass_with_sensors(ent)
    sextant._last_seen.clear(); sextant._presence_published.clear()
    sextant._last_seen[ent] = {"updated": time.time() - 2000}
    monkeypatch.setattr(sextant, "get_layout", lambda h: LAYOUT)
    called = []
    monkeypatch.setattr(sextant, "_update_person_sensors", lambda state, h: called.append("people"))
    monkeypatch.setattr(sextant, "_maintain_rooms", lambda h: called.append("rooms"))
    sextant._update_people(hass)
    assert hass.data["sextant_sensors"][f"sensor.{ent}_sextant_location"]._attrs["presence"] == "away"
    assert called == ["people", "rooms"]
    import inspect
    src = inspect.getsource(sextant._cycle_once)
    assert src.count("_update_people(hass)") == 2, "both too-few-readings branches publish people"


def test_a_low_reading_cycle_counts_only_fresh_distances_as_heard(monkeypatch):
    monkeypatch.setattr(sextant, "get_layout", lambda h: {"floor": [], "tuning": {}})
    readings = {("phone", "a"): {"distance": 2.0, "age": 3}, ("gone", "a"): {"distance": 2.0, "age": 10_000},
                ("none", "a"): {"distance": None, "age": 1}}
    assert sextant._heard_now(make_hass(), readings, None) == {"phone"}
    # With the stamps the cycle now passes, a proxy that heard the thing every
    # second and then fell silent for 20 s no longer counts as hearing it.
    readings[("left", "a")] = {"distance": 2.0, "age": 20, "history": [[-60, 100.0 - i] for i in range(8)]}
    readings[("nan", "a")] = {"distance": 2.0, "age": 20, "history": [[-60, float("nan")]] * 8}
    assert sextant._heard_now(make_hass(), readings, None) == {"phone", "nan"}


def test_a_new_floor_map_is_taken_under_any_extension(tmp_path):
    (tmp_path / "Attic.png").write_bytes(b"x")
    assert sextant._map_taken(tmp_path, "attic.jpg") and sextant._map_taken(tmp_path, "Attic.png")
    assert not sextant._map_taken(tmp_path, "Basement.png")


def test_shut_in_follows_the_hold_while_the_thing_is_quiet():
    ent = "thing"
    hass = _hass_with_sensors(ent)
    loc = hass.data["sextant_sensors"][f"sensor.{ent}_sextant_location"]
    loc._attrs["shut_in"] = True   # restored over a restart, or the door opened while it was quiet
    sextant._last_seen.clear(); sextant._presence_published.clear(); sextant._shut_in.clear(); sextant._zone_state.clear()
    sextant._last_seen[ent] = {"updated": time.time() - 300}
    import datetime, types
    door = {"state": "off", "at": 1000.0}
    hass.states = types.SimpleNamespace(get=lambda e: types.SimpleNamespace(
        state=door["state"], last_changed=datetime.datetime.fromtimestamp(door["at"], datetime.timezone.utc)) if e == "binary_sensor.office_door" else None)
    layout = {**LAYOUT, "floor": [{"name": "Ground", "zones": [{"entity_id": "Office", "cords": [{"x": 0, "y": 0}, {"x": 10, "y": 0}, {"x": 10, "y": 10}],
                                                                     "door": "binary_sensor.office_door"}]}]}
    lf = sextant._engine.last_floor
    lf.pop(ent, None)
    try:
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs, "no hold: the flag goes"
        lf[ent] = "Ground"
        sextant._zone_state[ent] = {"zone": "Office"}
        sextant._shut_in[ent] = ("Ground", "Office", 1000.0)
        sextant._publish_presence(sextant._engine, hass, layout)
        assert loc._attrs["shut_in"] is True, "held while quiet: the flag stays"
        door["state"] = "unavailable"   # a brief outage: the chip hides, the hold stays for the election
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs and ent in sextant._shut_in
        door["state"] = "off"
        sextant._publish_presence(sextant._engine, hass, layout)
        assert loc._attrs["shut_in"] is True
        door.update(state="off", at=2000.0)   # opened and shut again between two looks
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs and ent not in sextant._shut_in, "not the shutting that held it: the hold ends too"
        sextant._shut_in[ent] = ("Ground", "Office", None)   # a shutting no cycle saw: only the opening tells
        sextant._publish_presence(sextant._engine, hass, layout)
        assert loc._attrs["shut_in"] is True
        door["state"] = "on"
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs, "the door opened while it was quiet: no election saw it, the flag goes"
        door["state"] = "off"
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs and ent not in sextant._shut_in, "closing again does not bring the old hold back"
        loc._attrs["kind"] = "outside"
        sextant._publish_presence(sextant._engine, hass, layout)
        assert "shut_in" not in loc._attrs, "not outside"
    finally:
        lf.pop(ent, None); sextant._shut_in.clear(); sextant._zone_state.clear()
