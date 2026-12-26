"""The report (tools/cycle_report.py): how closely a run follows the live house.

The scripted house publishes no `pub` states (the stand-in fires no state_changed), so the live side here is a small
recording made through the real Recording, and the run's side is written by hand. What the runner itself writes
(misses, untapped) is reported from a real run of the scripted house."""
import json
import os
import subprocess
import sys
from pathlib import Path

import pytest

from sextant import cycle_log, election_log
from test_cycle_run import DOOR, RESTART, _rewritten, dumped, played, recorded, run_recording  # noqa: F401 - dumped, played and recorded are fixtures
import cycle_report  # isort: skip - tools/ is on the path from test_cycle_run on

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cycle_report  # noqa: E402

ROOM, FLOOR, SPOT = (f"sensor.robins_phone_sextant_{kind}" for kind in ("room", "floor", "spot"))
CAT, ACCURACY = "sensor.tom_sextant_pet_room", "sensor.sextant_position_accuracy"
HOUSE_ONLY, RUN_ONLY = "switch.hall_sextant_force_occupied", "binary_sensor.den_sextant_occupancy"


def _report(*args):
    return subprocess.run([sys.executable, str(ROOT / "tools" / "cycle_report.py"), *map(str, args)],
                          capture_output=True, text=True, timeout=300)


def _json(*args):
    done = _report(*args, "--json")
    assert done.returncode == 0, done.stderr
    return json.loads(done.stdout)


def _pair(folder, states, lines):
    """(recording, run): `states` is what the house publishes, cycle -> entity -> state or (state, attributes); `lines`
    what the run wrote."""
    header = {"contract": 2, "sextant": "1.2.3", "python": "3.1.4", "numpy": "0.0.1", "shapely": "0.0.2",
              "started": 1000.0, "until": 9000.0, "tz": "UTC", "lat": 12.345678, "lon": 98.765432}
    recording = cycle_log.Recording(str(folder / "rec"), header, cycle_log.Scrubber(), until=9000.0, max_mb=10)
    for n in range(5):
        t = 1000.0 + 10 * n
        recording.tick(2 * n + 1, "cycle", t, t)
        recording.read(2 * n + 1, "state", ("sun.sun",), {"s": str(n), "a": {}, "lc": t, "lu": t})
        for entity, state in states.get(n, {}).items():
            state, attributes = state if isinstance(state, tuple) else (state, {})
            recording.published({"t": t + 1, "e": entity, "s": state, "a": attributes})
        recording.published({"t": t + 1, "ev": "sextant_room_changed", "d": {}})
        recording.tick(2 * n + 2, "radar", t + 5, t + 5)
    recording.close()
    recording.flush()
    run = folder / "run.jsonl"
    run.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return folder / "rec", run


def _said(i, entity, **value):
    return {"k": "state", "i": i, "e": entity, **value}


END = {"k": "untapped", "i": None, "what": "states.get person.robin", "n": 7}


@pytest.fixture
def pair(tmp_path):
    """(recording, run): five cycles ten seconds apart (ticks 1, 3, 5, 7, 9), a radar tick after each. The phone's room
    changes in the house at the second cycle and in the run at the third; everything else but the accuracy agrees."""
    states = {0: {ROOM: "Kitchen", FLOOR: "Ground", SPOT: "unknown", CAT: "Den", ACCURACY: "unknown", HOUSE_ONLY: "off"},
              1: {ROOM: "Dining", ACCURACY: "1.5"}}
    lines = [{"k": "untapped", "i": 1, "what": "states.get person.robin"},
             _said(1, ROOM, state="Kitchen"), _said(1, FLOOR, state="Ground"), _said(1, SPOT, state=None), _said(1, CAT, state="Den"),
             _said(1, ACCURACY, native_value=None), _said(1, RUN_ONLY, is_on=True),
             *({"k": "miss", "i": i, "n": "state", "a": ["person.robin"]} for i in (2, 4)),
             {"k": "miss", "i": 5, "n": "zones", "a": []},
             _said(5, ROOM, state="Dining"), _said(9, FLOOR, state="Ground"),
             END]
    return _pair(tmp_path, states, lines)


def test_the_share_of_cycles_in_which_the_run_agrees_with_the_house(pair):
    out = _json(*pair)
    assert (out["cycles"], out["ticks"]) == (5, 10)
    # At the end of the second cycle the house said Dining and the run Kitchen still.
    assert out["things"]["room"] == {"things": 1, "alike": 4, "of": 5, "always": 0, "lowest": 0.8}
    assert out["things"]["floor"] == {"things": 1, "alike": 5, "of": 5, "always": 1, "lowest": 1.0}
    assert out["things"]["spot"]["alike"] == 5, "None in the run is Home Assistant's unknown"


def test_what_never_agrees_is_apart_from_the_whole_and_both_shares_are_given(pair):
    entities = _json(*pair)["entities"]
    assert (entities["all"]["alike"], entities["all"]["of"]) == (20, 25), "blank on both sides at first"
    assert (entities["without_never"]["alike"], entities["without_never"]["of"]) == (19, 20)
    assert entities["never"] == {"sensor": 1} and entities["under_half"] == {}
    assert entities["only_house"] == {"switch": 1} and entities["only_run"] == {"binary_sensor": 1}


def test_how_late_the_run_makes_the_changes_of_the_house(pair):
    lag = _json(*pair)["lag"]
    assert lag["room"] == {"cycles": {"1": 1}, "p50_s": 10.0, "p95_s": 10.0, "max_s": 10.0, "house_alone": 0, "run_alone": 0}
    assert lag["floor"]["cycles"] == {} and lag["floor"]["max_s"] is None


def test_a_change_one_side_never_makes_is_counted(pair):
    recording, run = pair
    run.write_text("".join(line + "\n" for line in run.read_text().splitlines() if '"Dining"' not in line))
    assert _json(recording, run)["lag"]["room"]["house_alone"] == 1


def test_misses_come_first_by_reader_and_tick(pair):
    # The output of a run from before the runner wrote the number of asks.
    out = _json(*pair)
    assert out["misses"] == {"state": {"lines": 2, "asks": None, "questions": 1, "ticks": {"radar": 2}},
                             "zones": {"lines": 1, "asks": None, "questions": 1, "ticks": {"cycle": 1}}}
    text = _report(*pair).stdout
    assert text.startswith("MISSES: at least 3")
    assert "state: at least 2 asks" in text and "radar 2" in text and "BORROWED: none" in text


def test_the_asks_are_counted_and_the_borrowed_stand_beside_the_misses(tmp_path):
    def asked(kind, i, name, who, n):
        return {"k": kind, "i": i, "n": name, "a": [who], "asks": n}
    pair = _pair(tmp_path, {}, [asked("miss", 1, "zones", "a", 1), asked("miss", 2, "state", "person.robin", 40), asked("miss", 2, "state", "person.tom", 2),
                                asked("borrowed", 2, "state", "person.robin", 5), asked("miss", 3, "state", "person.robin", 1),
                                asked("borrowed", 4, "state", "person.robin", 6), END])
    out = _json(*pair)
    assert out["misses"] == {"state": {"lines": 3, "asks": 43, "questions": 2, "ticks": {"radar": 1, "cycle": 1}},
                             "zones": {"lines": 1, "asks": 1, "questions": 1, "ticks": {"cycle": 1}}}
    assert out["borrowed"] == {"state": {"lines": 2, "asks": 11, "questions": 1, "ticks": {"radar": 2}}}
    text = _report(*pair).stdout
    assert text.startswith("MISSES: 44 asks") and "at least" not in text and "robin" not in text
    assert "\nBORROWED: 11 asks" in text
    assert "  state: 43 asks, 2 different questions, in ticks: radar 1, cycle 1\n" in text
    assert "  state: 11 asks, 1 different questions, in ticks: radar 2\n" in text
    named = _report(*pair, "--ids").stdout
    assert "person.robin" in named[named.index("BORROWED"):named.index("Errors of the engine")]


def test_what_the_recording_is_too_old_for_comes_first(tmp_path):
    pair = _pair(tmp_path, {}, [{"k": "unknown", "i": None, "n": "registry.has", "asks": 1200}, END])
    assert _json(*pair)["unknown"] == {"registry.has": 1200}
    assert _report(*pair).stdout.startswith("NOT COMPARED: the recording is older than registry.has (1,200 asks). What depends on it is not proven.\n")


def test_versions_reads_and_untapped(pair):
    out = _json(*pair)
    assert out["reads"] == {"state": 5}
    assert out["untapped"] == {"states.get": {"things": 1, "asks": 7}}
    assert out["versions"]["numpy"][0] == "0.0.1" and out["versions"]["numpy"][1] != "0.0.1"
    assert set(out["versions"]) == {"python", "numpy", "shapely"}
    assert out["sextant"] == "1.2.3" and "numpy: 0.0.1 in the house" in _report(*pair).stdout


def test_ids_only_when_asked_and_never_a_value(pair):
    for args in ((), ("--json",)):
        quiet, asked = _report(*pair, *args).stdout, _report(*pair, *args, "--ids").stdout
        assert "robin" not in quiet and "tom" not in quiet and ACCURACY not in quiet
        assert "robins_phone" in asked and ACCURACY in asked and HOUSE_ONLY in asked
        assert asked.count("person.robin") >= 2, "the untapped ask and the question that missed"
        for value in ("Kitchen", "Dining", "Ground", "Den", "12.345678", "98.765432", "person.robin"):
            assert value not in quiet and (value not in asked or value == "person.robin")


def test_a_run_that_stopped_early_is_compared_as_far_as_it_went(pair):
    recording, run = pair
    run.write_text("".join(line + "\n" for line in run.read_text().splitlines() if json.loads(line)["i"] in (1, 2, None)))
    out = _json(recording, run)
    assert (out["cycles"], out["ticks"], out["recorded_ticks"]) == (1, 2, 10)
    assert out["things"]["room"]["alike"] == out["things"]["room"]["of"] == 1
    assert "NOT COMPARED: what the recording has after tick 2: " in _report(recording, run).stdout


def test_a_run_of_another_recording_is_refused(pair):
    recording, run = pair
    with run.open("a") as f:
        f.write('{"k":"state","i":99,"e":"sensor.x_sextant_room","state":"SECRET"}\n')
    done = _report(recording, run)
    assert done.returncode == 2 and "not a run of this recording" in done.stderr and "SECRET" not in done.stderr
    assert _report(recording.parent, run).returncode == 2, "a folder that is no recording"


def test_the_election_log_says_which_rules_the_recording_exercised(pair, tmp_path):
    assert _json(*pair)["rules"] is None
    wrong = _report(*pair, "--kept", tmp_path)
    assert wrong.returncode == 2 and "no election log" in wrong.stderr, "not: no rows"
    folder = tmp_path / "kept" / election_log.LOG_DIRNAME
    folder.mkdir(parents=True)
    rows = [{"t": 1.0, "settings": {}},
            {"t": 1.0, "ent": "robins_phone", "estimator": "fused", "zone_locked": True, "closed": ["Den"], "anchor": "den_proxy"},
            {"t": 2.0, "ent": "robins_phone", "estimator": "fused", "zone_locked": False, "closed": [], "anchor": None}]
    (folder / election_log.file_for(1000.0)).write_text("".join(json.dumps(row) + "\n" for row in rows))
    out = _json(*pair, "--kept", tmp_path / "kept")["rules"]
    assert out["rows"] == 2 and out["fields"]["estimator"] == {"fused": 2}
    assert out["fields"]["zone_locked"] == {"True": 1, "False": 1}
    assert out["fields"]["closed"] == out["fields"]["anchor"] == {"set": 1, "none": 1}, "a room or a proxy is not named"
    assert set(cycle_report.RULES) <= set(election_log.KEEP)


def test_the_scripted_house_has_no_misses_and_its_untapped_reads_are_said(recorded, played):  # noqa: F811
    out = _json(recorded[0], played[2])
    assert out["misses"] == {} and out["errors"] == {}
    assert out["untapped"]["entity_registry.async_get_entity_id"]["things"] == 2, "restore_toybox_entity_ids, once a start"
    assert sum(what["things"] for what in out["untapped"].values()) == 3 + 2 + 2
    text = _report(recorded[0], played[2]).stdout
    assert "  position history: not restored" in text and "  entity enabled: " in text
    assert out["entities"]["all"]["of"] == 0, "the stand-in fires no state_changed: there is nothing to hold the run against"
    text = _report(recorded[0], played[2]).stdout
    assert text.startswith("MISSES: none") and "nothing to compare" in text


def test_a_miss_of_the_runner_is_named(recorded, tmp_path):  # noqa: F811
    def without_the_door(line):
        return None if line["k"] == "read" and line["n"] == "state" and DOOR in json.dumps(line["a"]) else line

    recording = _rewritten(recorded[0], tmp_path / "rec", without_the_door)
    run_recording(recording, tmp_path / "out.jsonl")
    misses = _json(recording, tmp_path / "out.jsonl")["misses"]
    assert set(misses) == {"state"} and misses["state"]["questions"] == 1 and misses["state"]["ticks"]["cycle"] > 0
    assert misses["state"]["asks"] >= misses["state"]["lines"]


def test_a_run_killed_in_the_middle_of_a_line_is_reported_as_incomplete(pair):
    recording, run = pair
    whole = run.read_text()
    assert _json(recording, run)["complete"] is True
    # Tick 5 is half written: what the third cycle would have said is not known, so it is not compared.
    run.write_text(whole[:whole.index("Dining") + 2])
    out = _json(recording, run)
    assert out["complete"] is False and out["cycles"] == 2
    assert out["untapped"] == {"states.get": {"things": 1, "asks": None}}, "the counts come at the end of a run"
    text = _report(recording, run).stdout
    assert text.startswith("INCOMPLETE") and "asks not counted" in text


def test_a_run_killed_between_two_lines_is_incomplete_too(pair):
    recording, run = pair
    run.write_text("".join(line + "\n" for line in run.read_text().splitlines()[:7]))
    out = _json(recording, run)
    assert out["complete"] is False and out["misses"] == {}
    text = _report(recording, run).stdout
    assert text.startswith("INCOMPLETE") and "none, as far as the output goes" in text and "MISSES: none\n" not in text


def test_a_broken_line_that_is_not_the_last_is_an_error(pair):
    recording, run = pair
    run.write_text('{"k":"sta\n' + run.read_text())
    assert _report(recording, run).returncode == 1


def test_an_empty_run_says_that_nothing_was_compared(pair):
    recording, run = pair
    run.write_text("")
    out = _json(recording, run)
    assert out["complete"] is None and out["cycles"] == 0, "nothing in it says whether it finished"
    text = _report(recording, run).stdout
    assert "NOTHING COMPARED" in text and "MISSES: none\n" not in text


def test_a_tracker_with_coordinates_alone_is_where_home_assistant_said_they_are(tmp_path):
    """The run does not know the zones. The house published what Home Assistant made of the same coordinates."""
    tracker = "device_tracker.robin_sextant"

    def lived(latitude, state):
        return state, {"latitude": latitude, "longitude": 2.0, "gps_accuracy": 10}

    def ran(i, latitude):
        return _said(i, tracker, latitude=latitude, longitude=2.0, location_accuracy=10, location_name=None)

    out = _json(*_pair(tmp_path, {0: {tracker: "unknown"}, 1: {tracker: lived(1.0, "not_home")}, 2: {tracker: lived(1.5, "Work")}},
                       [_said(1, tracker, location_name=None), ran(3, 1.0), ran(5, 1.5), ran(7, 1.7), ran(9, 1.0), END]))
    # The fourth cycle's coordinates the house never had: not comparable. In the fifth the run is elsewhere: that is a difference.
    assert out["entities"]["all"] == {"entities": 1, "alike": 3, "of": 4}
    assert out["entities"]["never"] == {} and out["entities"]["unplaced"] == {"device_tracker": 1}
    assert out["lag"]["all"]["cycles"] == {"0": 2}


def _lag(house, run):
    """The result for changes given as (cycle, state), ten seconds a cycle, in the order _compare hears of them: by cycle, the house's first."""
    lag = cycle_report.Lag()
    for cycle, _order, side, state in sorted([(c, 0, "house", s) for c, s in house] + [(c, 1, "run", s) for c, s in run]):
        lag.change(side, "sensor.x", state, cycle, 10.0 * cycle)
    return lag.result()


def test_a_change_is_paired_with_the_nearest_not_with_an_earlier_flap():
    out = _lag([(10, "D")], [(1, "D"), (2, "K"), (10, "D")])
    assert (out["cycles"], out["max_s"], out["house_alone"], out["run_alone"]) == ({0: 1}, 0.0, 0, 2)
    # And with a later one that is nearer than an earlier one.
    out = _lag([(10, "D")], [(5, "D"), (11, "D")])
    assert (out["cycles"], out["run_alone"]) == ({1: 1}, 1)
    out = _lag([(5, "D"), (11, "D")], [(10, "D")])
    assert (out["cycles"], out["house_alone"], out["run_alone"]) == ({-1: 1}, 1, 0)


def test_changes_too_far_apart_are_each_alone():
    assert _lag([(1, "D")], [(13, "D")])["cycles"] == {12: 1}, "120 s is within"
    out = _lag([(1, "D")], [(14, "D")])
    assert (out["cycles"], out["house_alone"], out["run_alone"]) == ({}, 1, 1)
    # The same when a third change joins them.
    out = _lag([(1, "D"), (20, "D")], [(14, "D")])
    assert (out["cycles"], out["house_alone"], out["run_alone"]) == ({-6: 1}, 1, 0)
    # And when changes in between keep all of them waiting: what is left over is still too far apart.
    for house, run in (((1, 10), (20, 21)), ((20, 21), (1, 10))):
        out = _lag([(cycle, "D") for cycle in house], [(cycle, "D") for cycle in run])
        assert (out["cycles"].keys(), out["house_alone"], out["run_alone"]) == ({run[0] - house[1]} if house[0] == 1 else {run[1] - house[0]}, 1, 1)


def test_the_shares_of_the_lag():
    house = [(100 * n, "D") for n in range(20)]
    out = _lag(house, [(cycle + (1 if n < 17 else n - 14), state) for n, (cycle, state) in enumerate(house)])
    assert out["cycles"] == {1: 17, 3: 1, 4: 1, 5: 1}
    assert (out["p50_s"], out["p95_s"], out["max_s"]) == (10.0, 40.0, 50.0)


def test_removals_booleans_errors_and_the_ones_mostly_wrong(tmp_path):
    lamp, gone, back = "binary_sensor.hall_sextant_occupancy", "sensor.old_sextant_room", "sensor.kept_sextant_room"
    out = _json(*_pair(tmp_path, {0: {lamp: "off", gone: "Den", back: "Den"}, 1: {lamp: "on", gone: None}},
                       [_said(1, lamp, is_on=False), _said(1, gone, state="Den"), _said(1, back, state="Den"),
                        {"k": "error", "i": 1, "where": "cycle", "what": "SECRET"},
                        {"k": "entity", "op": "remove", "i": 3, "e": gone}, {"k": "entity", "op": "remove", "i": 3, "e": back},
                        _said(9, lamp, is_on=False), END]))
    assert out["errors"] == {"cycle": 1}
    # The lamp: right once, then never on. The one gone on both sides is not compared after it went.
    assert out["entities"]["domains"] == {"binary_sensor": {"entities": 1, "alike": 1, "of": 5}, "sensor": {"entities": 2, "alike": 2, "of": 6}}
    assert out["entities"]["under_half"] == {"binary_sensor": 1, "sensor": 1}
    assert cycle_report._state({"is_on": True}) == "on"


def test_a_share_is_never_rounded_up_to_all():
    assert cycle_report._percent(99_999, 100_000) == "99.99 % (99,999 of 100,000)"


def test_coordinates_the_house_had_two_states_for_decide_nothing(tmp_path):
    # The engine can say "not_home" itself, whatever zone the coordinates are in.
    tracker, at = "device_tracker.robin_sextant", {"latitude": 1.0, "longitude": 2.0, "gps_accuracy": 10}
    out = _json(*_pair(tmp_path, {0: {tracker: ("not_home", at)}, 1: {tracker: ("Work", at)}},
                       [_said(n, tracker, latitude=1.0, longitude=2.0, location_accuracy=10, location_name=None) for n in (3, 9)] + [END]))
    assert out["entities"]["unplaced"] == {"device_tracker": 4}


def test_a_fix_the_run_has_a_tick_before_the_house_is_known_once_the_house_says_it(tmp_path):
    # In the house a cycle takes seconds, and its answer comes in a later tick than the replay's.
    tracker = "device_tracker.robin_sextant"
    out = _json(*_pair(tmp_path, {0: {tracker: "unknown"}, 2: {tracker: ("not_home", {"latitude": 1.0, "longitude": 2.0, "gps_accuracy": 10})}},
                       [_said(1, tracker, location_name=None),
                        *(_said(n, tracker, latitude=1.0, longitude=2.0, location_accuracy=10, location_name=None) for n in (3, 9)), END]))
    assert out["entities"]["unplaced"] == {"device_tracker": 1} and out["entities"]["all"]["alike"] == out["entities"]["all"]["of"] == 4
    assert (out["lag"]["all"]["cycles"], out["lag"]["all"]["house_alone"]) == ({"-1": 1}, 0)


@pytest.mark.parametrize("published, unplaced", [(0, 3), (1, 4)], ids=["at once", "once the house says it"])
def test_a_name_the_house_takes_back_later_counts_as_unplaced_from_then_on(tmp_path, published, unplaced):
    tracker, at = "device_tracker.robin_sextant", {"latitude": 1.0, "longitude": 2.0, "gps_accuracy": 10}
    said = _said(1, tracker, latitude=1.0, longitude=2.0, location_accuracy=10, location_name=None)
    on = {"k": "miss", "i": 9, "n": "zones", "a": []}   # the run goes on to the recording's end
    states = {0: {tracker: "unknown"}, 2: {tracker: ("Work", at)}}
    states[published] = {tracker: ("home", at)}
    out = _json(*_pair(tmp_path, states, [said, on, END]))
    assert out["entities"]["unplaced"] == {"device_tracker": unplaced}
    # A state the run writes afterwards is compared again.
    out = _json(*_pair(tmp_path / "again", states, [said, _said(9, tracker, location_name="Work"), END]))
    assert out["entities"]["unplaced"] == {"device_tracker": unplaced - 1}


def test_a_removed_entity_is_no_longer_where_the_fix_had_it(tmp_path):
    tracker, at = "device_tracker.robin_sextant", {"latitude": 1.0, "longitude": 2.0, "gps_accuracy": 10}
    lines = [_said(1, tracker, latitude=1.0, longitude=2.0, location_accuracy=10, location_name=None),
             {"k": "entity", "i": 3, "op": "remove", "e": tracker}, {"k": "miss", "i": 9, "n": "zones", "a": []}, END]
    out = _json(*_pair(tmp_path, {0: {tracker: ("home", at)}, 2: {tracker: ("Work", at)}}, lines))
    assert out["entities"]["unplaced"] == {}


def test_the_run_is_read_from_one_file_whatever_takes_its_place_meanwhile(tmp_path, monkeypatch):
    lines = [_said(1, ROOM, state="Kitchen"), {"k": "miss", "i": 9, "n": "zones", "a": []}, END]
    recording, run = _pair(tmp_path, {0: {ROOM: "Kitchen"}}, lines)
    compare = cycle_report._compare

    def replaced(*args):
        (tmp_path / "other").write_text(json.dumps(_said(1, ROOM, state="Hall")) + "\n")
        os.replace(tmp_path / "other", run)
        return compare(*args)
    monkeypatch.setattr(cycle_report, "_compare", replaced)
    assert cycle_report.report(str(recording), str(run))["things"]["room"]["alike"] == 5


def test_a_tracker_that_says_its_zones_has_a_state_whatever_its_coordinates(tmp_path):
    tracker = "device_tracker.robin_sextant"

    def lived(state):
        return state, {"latitude": 1.0, "longitude": 2.0, "gps_accuracy": 10}

    def ran(i, zones, state):
        return _said(i, tracker, latitude=1.0, longitude=2.0, location_accuracy=10, in_zones=zones, state=state)
    out = _json(*_pair(tmp_path, {0: {tracker: lived("home")}, 1: {tracker: lived("Work")}, 2: {tracker: lived("not_home")}, 3: {tracker: lived("home")}},
                       [ran(1, ["zone.home"], "home"), ran(3, ["zone.office"], "Work"), ran(5, [], "not_home"), END]))
    assert out["entities"]["all"] == {"entities": 1, "alike": 3, "of": 3} and out["entities"]["unplaced"] == {}


def test_a_restarted_run_is_compared_from_where_it_began(tmp_path):
    lines = [{"k": "from", "i": None, "n": 5}, _said(5, ROOM, state="Dining"), _said(7, ROOM, state="Hall"), _said(9, ROOM, state="Hall"), END]
    recording, run = _pair(tmp_path, {0: {ROOM: "Kitchen", FLOOR: "Ground"}, 1: {ROOM: "Dining"}, 3: {ROOM: "Hall"}}, lines)
    out = _json(recording, run)
    assert (out["began"], out["cycles"], out["ticks"], out["recorded_ticks"]) == (5, 3, 6, 10)
    assert out["things"]["room"]["alike"] == out["things"]["room"]["of"] == 3
    assert out["lag"]["room"]["cycles"] == {"0": 1} and out["lag"]["room"]["house_alone"] == 0, "the change before it is not the run's to make"
    assert out["entities"]["only_house"] == {"sensor": 1}
    text = _report(recording, run).stdout
    assert "The run began at tick or push 5 of the recording: only what follows was compared." in text and "NOT COMPARED" not in text


def test_a_restart_that_the_runner_made_is_compared(recorded, dumped, tmp_path):  # noqa: F811
    done, out = run_recording(recorded[0], tmp_path / "run.jsonl", "--stores", dumped, "--from", RESTART)
    opening = {line["i"] for line in out if line["i"] is not None and line["i"] < RESTART}
    assert done.returncode == 0 and opening, "the start is played again, under its own numbers"
    found = _json(recorded[0], tmp_path / "run.jsonl")
    assert (found["began"], found["ticks"]) == (RESTART, found["recorded_ticks"] - RESTART + 1)
    assert found["cycles"] and found["entities"]["only_run"] and found["misses"] == {}, "the scripted house publishes nothing to hold it against"


def test_what_a_restart_says_in_its_opening_is_where_it_stands_and_no_change(tmp_path):
    lines = [{"k": "from", "i": None, "n": 5}, _said(1, ROOM, state="Hall"), _said(1, ROOM, state="Dining"), _said(1, FLOOR, state="Ground"),
             {"k": "miss", "i": 2, "n": "state", "a": ["person.robin"], "asks": 1}, _said(7, ROOM, state="Hall"), _said(9, ROOM, state="Hall"), END]
    recording, run = _pair(tmp_path, {0: {ROOM: "Dining", FLOOR: "Ground"}, 3: {ROOM: "Hall"}}, lines)
    out = _json(recording, run)
    assert (out["cycles"], out["ticks"]) == (3, 6) and out["misses"]["state"]["ticks"] == {"radar": 1}
    assert out["entities"]["all"]["alike"] == out["entities"]["all"]["of"] == 6
    assert out["lag"]["room"]["cycles"] == {"0": 1} and out["lag"]["room"]["run_alone"] == 0
    run.write_text("".join(json.dumps(line) + "\n" for line in [lines[0], _said(0, ROOM, state="Hall"), *lines[1:]]))
    assert _report(recording, run).returncode == 2, "a tick the recording has not"


def test_a_damaged_recording_is_said_first(pair):
    recording, run = pair
    (path,) = recording.glob("*.jsonl.*")
    path.write_bytes(path.read_bytes()[:-20])
    run.write_text(json.dumps(END) + "\n")   # nothing of a tick that may be lost now
    text = _report(recording, run).stdout
    assert text.startswith(f"DAMAGED: {path.name} was cut short: ") and "What came after that is NOT COMPARED." in text


def test_damage_inside_an_answer_and_before_the_end_is_said_too(pair):
    recording, run = pair
    lines = run.read_text().splitlines()
    lines.insert(1, json.dumps({"k": "damage", "i": 1, "what": "an answer of state", "lines": None, "last": False}))
    run.write_text("".join(line + "\n" for line in lines))
    (path,) = recording.glob("*.jsonl.*")
    path.rename(path.with_name(path.name.replace("0000", "0001")))
    recording = _rewritten(recording, recording.with_name("gone"), lambda line: None if line.get("i") in (6, 7) else line)
    out = _json(recording, run)
    assert [(line["what"], line["last"]) for line in out["damage"]] == [("no tick 6 to 7", False), ("an answer of state", False)]
    assert _report(recording, run).stdout.count("All after that may be wrong.") == 2
