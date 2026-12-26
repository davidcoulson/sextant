"""A scripted evening's saved form, and the rooms after a restart from it, are what they were when the files in
fixtures/restart were made. The evening (cycle_house.live_evening) is lived in a process of its own, with the hash seed
the runner pins: the stand-in Home Assistant takes a process over."""
import asyncio
import json
import sys
from pathlib import Path

from cycle_house import _evening_layout, _evening_places, live_evening   # first: it puts the stubbed homeassistant in place
from test_cycle_run import _python

import cycle_standin  # test_cycle_run has put tools/ on the path

FIXTURES = Path(__file__).parent / "fixtures" / "restart"


def _rounded(text):
    """To three decimals: another processor's numpy and BLAS differ in the last digits (1e-12 seen), and no value here is within 1e-5 of a rounding tie."""
    return json.loads(text, parse_float=lambda number: round(float(number), 3))


def _committed(name):
    return _rounded((FIXTURES / name).read_text())


def _strict(value):
    """With booleans marked as such: == takes true for 1."""
    if isinstance(value, dict):
        return {key: _strict(inner) for key, inner in value.items()}
    return [_strict(inner) for inner in value] if isinstance(value, list) else ("bool", value) if isinstance(value, bool) else value


def _live(folder, *saved):
    done = _python(__file__, folder, *saved)
    assert done.returncode == 0, done.stderr
    return _rounded((folder / "evening.json").read_text())


def test_the_saved_form_of_a_scripted_evening_is_the_committed_one(tmp_path):
    saved, _states = _live(tmp_path)
    things = saved["things"]
    # What the evening is for is in the store, so the file cannot go quietly empty.
    assert saved["doors"]["in"]["phone"] == ["F", "Dining", 1800000155] and saved["doors"]["out"] == {}
    assert things["tag"]["zone"]["locked"] is True
    assert things["keys"]["anchor"]["slug"] == "r0"
    assert things["cat"]["floor"]["name"] == "F" and things["cat"]["floor"]["challenge"]["floor"] == "Up"
    assert _strict(saved) == _strict(_committed("runtime.json"))


def test_rooms_after_a_restart_follow_the_committed_store(tmp_path):
    saved, states = _live(tmp_path, FIXTURES / "runtime.json")
    phone = [line["extra_state_attributes"] for line in states if line["e"] == "sensor.phone_sextant_location"]
    assert phone[-1]["shut_in"] is True and phone[-1]["since"] == 1800000105, "in the room since before the restart"
    assert [line["state"] for line in states if line["e"] == "sensor.cat_sextant_floor"][-2:] == ["F", "Up"], "the challenge went on"
    assert _strict(states) == _strict(_committed("published.json"))
    assert saved["people"] and saved["wifi"]["matches"] and _strict(saved) == _strict(_committed("saved_again.json")), "and it can be restarted from again"


def test_no_thing_s_identity_is_in_the_files():
    text = "".join(path.read_text() for path in FIXTURES.glob("*.json")).lower()
    ids = [*_evening_layout()["thing_ids"].values(), *(address for _slug, address in _evening_places(0)), "02:00:00:00:03:01"]
    assert text and not [value for value in ids if value in text]


if __name__ == "__main__":   # test_restart_golden.py <folder> [<a saved runtime store>]
    lived = asyncio.run(live_evening(sys.argv[1], *(json.loads(Path(path).read_text()) for path in sys.argv[2:])))
    Path(sys.argv[1], "evening.json").write_text(cycle_standin.text(lived))
