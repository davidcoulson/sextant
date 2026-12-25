"""The report (tools/cycle_report.py): how closely a run follows the live house.

The scripted house publishes no `pub` states (the stand-in fires no state_changed), so the live side here is a small
recording made through the real Recording, and the run's side is written by hand. What the runner itself writes
(misses, untapped) is reported from a real run of the scripted house."""
import json
import subprocess
import sys
from pathlib import Path

import pytest

from sextant import cycle_log, election_log
from test_cycle_run import DOOR, _rewritten, played, recorded, run_recording  # noqa: F401 - the first two are fixtures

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


@pytest.fixture
def pair(tmp_path):
    """(recording, run): five cycles ten seconds apart (ticks 1, 3, 5, 7, 9), a radar tick after each. The phone's room
    changes in the house at the second cycle and in the run at the third; everything else but the accuracy agrees."""
    header = {"contract": 2, "sextant": "1.2.3", "python": "3.1.4", "numpy": "0.0.1", "shapely": "0.0.2",
              "started": 1000.0, "until": 9000.0, "tz": "UTC", "lat": 12.345678, "lon": 98.765432}
    recording = cycle_log.Recording(str(tmp_path / "rec"), header, cycle_log.Scrubber(), until=9000.0, max_mb=10)
    states = {0: {ROOM: "Kitchen", FLOOR: "Ground", SPOT: "unknown", CAT: "Den", ACCURACY: "unknown", HOUSE_ONLY: "off"},
              1: {ROOM: "Dining", ACCURACY: "1.5"}}
    for n in range(5):
        t = 1000.0 + 10 * n
        recording.tick(2 * n + 1, "cycle", t, t)
        recording.read(2 * n + 1, "state", ("sun.sun",), {"s": str(n), "a": {}, "lc": t, "lu": t})
        for entity, state in states.get(n, {}).items():
            recording.published({"t": t + 1, "e": entity, "s": state, "a": {}})
        recording.published({"t": t + 1, "ev": "sextant_room_changed", "d": {}})
        recording.tick(2 * n + 2, "radar", t + 5, t + 5)
    recording.close()
    recording.flush()

    def said(i, entity, **value):
        return {"k": "state", "i": i, "e": entity, **value}

    lines = [{"k": "untapped", "i": 1, "what": "states.get person.robin"},
             said(1, ROOM, state="Kitchen"), said(1, FLOOR, state="Ground"), said(1, SPOT, state=None), said(1, CAT, state="Den"),
             said(1, ACCURACY, native_value=None), said(1, RUN_ONLY, is_on=True),
             *({"k": "miss", "i": i, "n": "state", "a": ["person.robin"]} for i in (2, 4)),
             {"k": "miss", "i": 5, "n": "zones", "a": []},
             said(5, ROOM, state="Dining"), said(9, FLOOR, state="Ground"),
             {"k": "untapped", "i": None, "what": "states.get person.robin", "n": 7}]
    run = tmp_path / "run.jsonl"
    run.write_text("".join(json.dumps(line) + "\n" for line in lines))
    return tmp_path / "rec", run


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
    out = _json(*pair)
    assert out["misses"] == {"state": {"lines": 2, "questions": 1, "ticks": {"radar": 2}}, "zones": {"lines": 1, "questions": 1, "ticks": {"cycle": 1}}}
    text = _report(*pair).stdout
    assert text.startswith("MISSES: at least 3")
    assert "state: 2 " in text and "radar 2" in text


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
        for value in ("Kitchen", "Dining", "Ground", "Den", "12.345678", "98.765432", "person.robin"):
            assert value not in quiet and (value not in asked or value == "person.robin")


def test_a_run_that_stopped_early_is_compared_as_far_as_it_went(pair):
    recording, run = pair
    run.write_text("".join(line + "\n" for line in run.read_text().splitlines() if json.loads(line)["i"] in (1, 2, None)))
    out = _json(recording, run)
    assert (out["cycles"], out["ticks"], out["recorded_ticks"]) == (1, 2, 10)
    assert out["things"]["room"]["alike"] == out["things"]["room"]["of"] == 1
    assert "stops at tick 2 of 10" in _report(recording, run).stdout


def test_a_run_of_another_recording_is_refused(pair):
    recording, run = pair
    with run.open("a") as f:
        f.write('{"k":"state","i":99,"e":"sensor.x_sextant_room","state":"SECRET"}\n')
    done = _report(recording, run)
    assert done.returncode == 2 and "not a run of this recording" in done.stderr and "SECRET" not in done.stderr
    assert _report(recording.parent, run).returncode == 2, "a folder that is no recording"


def test_the_election_log_says_which_rules_the_recording_exercised(pair, tmp_path):
    assert _json(*pair)["rules"] is None
    folder = tmp_path / "kept" / election_log.LOG_DIRNAME
    folder.mkdir(parents=True)
    rows = [{"t": 1.0, "settings": {}},
            {"t": 1.0, "ent": "robins_phone", "estimator": "fused", "zone_locked": True, "closed": ["Den"], "anchor": "den_proxy", "cross": None},
            {"t": 2.0, "ent": "robins_phone", "estimator": "fused", "zone_locked": False, "closed": [], "anchor": None, "cross": None}]
    (folder / election_log.file_for(1000.0)).write_text("".join(json.dumps(row) + "\n" for row in rows))
    out = _json(*pair, "--kept", tmp_path / "kept")["rules"]
    assert out["rows"] == 2 and out["fields"]["estimator"] == {"fused": 2}
    assert out["fields"]["zone_locked"] == {"True": 1, "False": 1}
    assert out["fields"]["closed"] == out["fields"]["anchor"] == {"set": 1, "none": 1}, "a room or a proxy is not named"
    assert set(cycle_report.RULES) <= set(election_log.KEEP)


def test_the_scripted_house_has_no_misses_and_its_untapped_reads_are_said(recorded, played):  # noqa: F811
    out = _json(recorded[0], played[2])
    assert out["misses"] == {} and out["errors"] == {}
    assert sum(what["things"] for what in out["untapped"].values()) == 8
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
