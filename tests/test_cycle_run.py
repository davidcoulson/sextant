"""The runner (tools/cycle_run.py): a recording played through the whole engine on a stand-in Home Assistant.

The scripted house (cycle_house.py) is lived once, in a process of its own with the hash seed the runner pins, on
the same stand-in: its recording and what it published are what the runs below are held against."""
import asyncio
import copy
import gzip
import json
import os
import py_compile
import re
import shutil
import stat
import subprocess
import sys
import types
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path

import pytest
from homeassistant.helpers import issue_registry as ir

from cycle_house import PHONE_ID
from sextant import cycle_log, world
from test_cycle_log import unpacked

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT / "tools"))
import cycle_run  # noqa: E402
import cycle_run  # noqa: E402
import cycle_standin  # noqa: E402

TICKS = 60
DOOR = "binary_sensor.dining_door"


def _python(*args, **env):
    return subprocess.run([sys.executable, *map(str, args)], env={**os.environ, "PYTHONHASHSEED": "0", **env},
                          capture_output=True, text=True, timeout=300)


def run_recording(recording, out, *args, seed="0"):
    """tools/cycle_run.py in a process of its own, its temporary files beside `out`: (the process, the output's lines)."""
    done = _python(ROOT / "tools" / "cycle_run.py", recording, "--out", out, *args, PYTHONHASHSEED=seed, TMPDIR=str(out.parent))
    return done, [json.loads(line) for line in out.read_text().splitlines()] if out.exists() else None


def _published(lines):
    """What a replay has to repeat of the live house: all but what was asked around the door (live, the door's own
    readers ask Home Assistant too), the count of the warnings, which only the runner writes, and the bytes of the saved layout (it holds the things' ids, and a recording
    holds a stand-in for each)."""
    return [{**line, "sha": None} if line["k"] == "save" and line["key"] == "sextant" else line
            for line in lines if line["k"] not in ("untapped", "warned")]


def _ticks(recording) -> int:
    return sum(json.loads(text)["k"] in ("tick", "push") for path in sorted(recording.glob("*.jsonl.*")) for text in unpacked(path).splitlines())


def _rewritten(recording, to, change):
    """A copy of the recording with `change(line)` in place of each line of its files; None drops the line."""
    shutil.copytree(recording, to)
    for path in sorted(to.glob("*.jsonl.*")):
        lines = [change(json.loads(text)) for text in unpacked(path).splitlines()]
        data = "".join(json.dumps(line) + "\n" for line in lines if line is not None).encode()
        path.write_bytes((cycle_log.zstd if path.suffix == ".zst" else gzip).compress(data))
    return to


def _engine_copy(tmp_path):
    """A custom_components folder with a copy of the engine, to change."""
    shutil.copytree(ROOT / "custom_components" / "sextant", tmp_path / "custom_components" / "sextant",
                    ignore=shutil.ignore_patterns("__pycache__", "frontend", "brand"))
    return tmp_path / "custom_components"


@pytest.fixture(scope="module")
def recorded(tmp_path_factory):
    """(the recording's folder, the lines the house published while it was made)."""
    home = tmp_path_factory.mktemp("house")
    done = _python(ROOT / "tests" / "cycle_house.py", home, TICKS)
    assert done.returncode == 0, done.stderr
    (recording,) = (home / "sextant_cycle_log").iterdir()
    return recording, [json.loads(line) for line in (home / "live.jsonl").read_text().splitlines()]


@pytest.fixture(scope="module")
def played(recorded, tmp_path_factory):
    """One run of the recording: (the process, its lines, the output file)."""
    out = tmp_path_factory.mktemp("run") / "out.jsonl"
    return (*run_recording(recorded[0], out), out)


def test_the_runner_repeats_what_the_recorded_house_published(recorded, played):
    _recording, live = recorded
    done, out, _path = played
    assert done.returncode == 0, done.stderr
    # The house did what it is for: the phone was published in the Kitchen and then in the Dining room.
    rooms = [line["state"] for line in live if line["k"] == "state" and line["e"] == "sensor.phone_sextant_room"]
    assert "Kitchen" in rooms and rooms[-1] == "Dining", rooms
    assert {"entity", "state", "signal", "save"} <= {line["k"] for line in live}
    assert not [line for line in out if line["k"] in ("miss", "error")]
    assert _published(out) == _published(live), "record then replay must be exact in a house we control"


def _follows_the_registries(lines):
    """What the four readers of the registries lead to: the names the phone was shown under, whether the robot and the
    tag's battery have their sensors, and (in the order of their first ticks) the names of the guest's access point."""
    states = {}
    for line in lines:
        if line["k"] == "state":
            states.setdefault(line["e"], []).append(line)
    names = {name for e in ("binary_sensor.kitchen_sextant_occupancy", "binary_sensor.dining_sextant_occupancy")
             for line in states[e] for name, thing in line["extra_state_attributes"].get("ids", {}).items() if thing == "phone"}
    points = {}
    for line in states["sensor.sam_sextant_person_location"]:
        points.setdefault(line["extra_state_attributes"].get("access_point"), line["i"])
    points.pop(None, None)
    return names, "sensor.vacuum_robo_sextant_room" in states, "sensor.tag_sextant_battery" in states, points


def test_a_changed_answer_of_each_reader_of_the_registries_is_played_back(recorded, played, tmp_path):
    recording, live = recorded
    names, robot, battery, points = _follows_the_registries(live)
    assert names == {"phone", "Robin's new phone"} and robot and battery and list(points) == ["Attic AP", "Loft AP"]
    assert _follows_the_registries(played[1]) == (names, robot, battery, points)

    answers = {"registry.device_name": "Zed", "registry.has": False, "registry.battery": None, "registry.device_count": 2}

    def another(line):
        return {**line, "v": answers[line["n"]]} if line["k"] == "read" and line["n"] in answers else line
    done, out = run_recording(_rewritten(recording, tmp_path / "rec", another), tmp_path / "out.jsonl")
    assert done.returncode == 0, done.stderr
    names, robot, battery, later = _follows_the_registries(out)
    assert names == {"Zed"} and not robot and not battery
    assert later["Loft AP"] > points["Loft AP"], "no change in their number: the access points are looked up again after a minute"


NEW = ("registry.battery", "registry.device_count", "registry.device_name", "registry.has")


def older(recording, to):
    """The recording as release 2026.12.24.7 would have made it: no list of readers, and nothing of those that came later."""
    _rewritten(recording, to, lambda line: None if line["k"] == "read" and line["n"] in NEW else line)
    header = json.loads((to / "header.json").read_text())
    del header["readers"]
    (to / "header.json").write_text(json.dumps(header))
    return to


def test_a_reader_newer_than_the_recording_is_named_once_and_is_no_miss(recorded, played, tmp_path):
    assert not [line for line in played[1] if line["k"] == "unknown"]
    done, out = run_recording(older(recorded[0], tmp_path / "rec"), tmp_path / "out.jsonl")
    assert done.returncode == 0, done.stderr
    assert not [line for line in out if line["k"] in ("miss", "borrowed", "error")]
    unknown = [at for at, line in enumerate(out) if line["k"] == "unknown"]
    assert [(out[at]["i"], out[at]["n"]) for at in unknown] == [(None, name) for name in NEW], "after the ticks, by name"
    assert all(out[at]["asks"] > 0 for at in unknown)
    assert unknown == list(range(unknown[0], unknown[0] + 4)) and out[unknown[0] - 1]["i"] is not None and out[unknown[-1] + 1]["k"] == "untapped"
    assert _follows_the_registries(out)[:3] == ({"phone"}, False, False), "the defaults"


def test_a_thing_named_after_an_old_beacon_id_replays_under_its_stand_in(tmp_path):
    slug = "".join(f"{n:02x}" for n in range(0xC0, 0xD0)) + "_101_20202"   # made up; Bermuda's id for the tag now is a MAC
    done = _python(ROOT / "tests" / "cycle_house.py", tmp_path, 20, slug)
    assert done.returncode == 0, done.stderr
    (recording,) = (tmp_path / "sextant_cycle_log").iterdir()
    assert slug[:32] not in "".join(map(unpacked, recording.iterdir()))
    done, out = run_recording(recording, tmp_path / "out.jsonl")
    assert done.returncode == 0, done.stderr
    assert not [line for line in out if line["k"] in ("miss", "borrowed", "error")]
    live = (tmp_path / "live.jsonl").read_text()
    (stand_in,) = {found[1] for line in out if line["k"] == "state" and (found := re.fullmatch(r"sensor\.(h_[0-9a-f]{16})_sextant_room", line["e"]))}
    assert f"sensor.{slug}_sextant_room" in live

    def without_digests(lines):   # what is saved and signalled holds the slug, so its digest differs
        return [{key: value for key, value in line.items() if key != "sha"} for line in _published(lines)]
    assert without_digests(out) == without_digests(map(json.loads, live.replace(slug, stand_in).splitlines()))


def test_the_same_recording_twice_gives_the_same_bytes(recorded, played, tmp_path):
    again, _lines = run_recording(recorded[0], tmp_path / "out.jsonl")
    assert again.returncode == 0, again.stderr
    assert (tmp_path / "out.jsonl").read_bytes() == played[2].read_bytes()


def test_the_hash_seed_is_pinned(recorded, tmp_path):
    # The scripted walk publishes nothing in the order of a set, so here the engine is made to.
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "__init__.py", "a") as f:
        f.write('\n_LOGGER.error("%s", list({"a", "b", "c", "d", "e", "f", "g", "h"}))\n')
    for seed in ("0", "123"):
        done, _lines = run_recording(recorded[0], tmp_path / f"{seed}.jsonl", "--code", code, seed=seed)
        assert done.returncode == 3, done.stderr   # the error it logged
    assert (tmp_path / "0.jsonl").read_bytes() == (tmp_path / "123.jsonl").read_bytes()


def test_a_read_the_recording_cannot_answer_is_named(recorded, tmp_path):
    def without_the_door(line):
        return None if line["k"] == "read" and line["n"] == "state" and DOOR in json.dumps(line["a"]) else line

    done, out = run_recording(_rewritten(recorded[0], tmp_path / "rec", without_the_door), tmp_path / "out.jsonl")
    assert done.returncode == 0, done.stderr
    misses = [line for line in out if line["k"] == "miss"]
    assert misses and all(line["n"] == "state" and DOOR in json.dumps(line["a"]) for line in misses), misses
    assert all(isinstance(line["i"], int) for line in misses)


def test_a_read_answered_by_a_tick_still_at_work_is_named_as_borrowed(recorded, tmp_path):
    def all_by_the_first_tick(line):   # as if the first tick had gone on to the end, and nobody else had asked
        return {**line, "i": 1} if line["k"] == "read" and line["n"] == "state" and DOOR in json.dumps(line["a"]) else line

    done, out = run_recording(_rewritten(recorded[0], tmp_path / "rec", all_by_the_first_tick), tmp_path / "out.jsonl")
    assert done.returncode == 0, done.stderr
    borrowed = [line for line in out if line["k"] == "borrowed"]
    assert borrowed and all(line["n"] == "state" and DOOR in json.dumps(line["a"]) for line in borrowed), borrowed
    assert not [line for line in out if line["k"] == "miss"]
    assert f" 0 misses, {sum(line['asks'] for line in borrowed)} borrowed. " in done.stderr, done.stderr


def test_an_unanswered_question_is_one_line_a_tick_with_how_often_it_was_asked(recorded, tmp_path):
    asks = ["sensor.a"] * 3 + ["sensor.b"]
    outputs = []
    for number, order in enumerate((asks, asks[::-1])):
        code = _engine_copy(tmp_path / str(number))
        with open(code / "sextant" / "__init__.py", "a") as f:
            f.write(f"""
_cycle = world.TICKS["cycle"]
async def _more(hass, *args):
    await _cycle(hass, *args)
    for entity in {order}:
        world.state(hass, entity)
world.TICKS["cycle"] = _more
""")
        done, out = run_recording(recorded[0], tmp_path / f"{number}.jsonl", "--code", code)
        assert done.returncode == 0, done.stderr
        misses = [line for line in out if line["k"] == "miss"]
        cycles = sorted({line["i"] for line in misses})
        assert len(cycles) == TICKS and f" {4 * TICKS} misses, 0 borrowed. " in done.stderr, done.stderr
        assert misses == [{"i": i, "k": "miss", "n": "state", "a": [entity], "asks": n} for i in cycles for entity, n in (("sensor.a", 3), ("sensor.b", 1))]
        outputs.append((tmp_path / f"{number}.jsonl").read_bytes())
    assert outputs[0] == outputs[1], "the place of a line does not hang on what was asked first"


@pytest.mark.parametrize("constant, where", [
    ("sextant.RECEIVER_DUMP_INTERVAL", "cycle"),   # raised out of the tick
    ("sextant.STALE_POSITION_SECS", "cycle"),      # caught by the engine, and logged as an error
])
def test_an_error_inside_a_tick_fails_the_run(recorded, tmp_path, constant, where):
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--set", f'{constant}="not a number"')
    assert done.returncode == 3, done.stderr
    errors = [line for line in out if line["k"] == "error"]
    assert errors and {line["where"] for line in errors} == {where}
    assert "TypeError" in errors[0]["what"]
    assert "not a number" not in done.stderr + done.stdout   # an error's text may quote the house: it stays in the file
    assert done.stderr.startswith(f"{_ticks(recorded[0])} ticks, "), "the run went on to the end"


def test_what_the_engine_loses_or_catches_is_said_without_its_text(recorded, tmp_path):
    code = _engine_copy(tmp_path)
    (code / "sextant" / "newer.py").write_text('raise RuntimeError("Robin is in the Kitchen")\n')
    with open(code / "sextant" / "__init__.py", "a") as f:
        f.write("""
_one = world.TICKS["cycle"]
def _fails(name):
    raise OSError(name + " is in the Kitchen")
async def _more(hass, *args):
    await _one(hass, *args)
    if not hass.data.get("asked"):
        hass.data["asked"] = True
        hass.async_add_executor_job(_fails, "Robin")
        try:
            await hass.async_add_executor_job(_fails, "Sam")
        except OSError:
            _LOGGER.warning("%s was not found", "Sam")
        try:
            await asyncio.gather(hass.async_add_executor_job(_fails, "Tom"))
        except OSError:
            _LOGGER.warning("%s was not found", "Tom")
        _LOGGER.warning("Tom" + " is out")
world.TICKS["cycle"] = _more
""")
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--code", code)
    assert done.returncode == 3, done.stderr
    errors = [(line["where"], line["what"]) for line in out if line["k"] == "error"]
    assert errors == [("import newer", "RuntimeError"), ("cycle", "OSError in __init__.py _fails, in a job nobody waited for")]
    warned = {line["what"]: line["n"] for line in out if line["k"] == "warned"}
    assert warned["%s was not found"] == 2 and warned["__init__.py _more"] == 1, "one that is made of its values is named by its place"
    assert not [what for what in warned if "Tom" in what or "Sam" in what]


def test_a_tick_this_code_does_not_have_is_an_error_and_the_run_goes_on(recorded, tmp_path):
    renamed = []

    def two_radars(line):   # as a recording from a later release would have
        if line["k"] == "tick" and line["n"] == "cycle" and len(renamed) < 2:
            renamed.append(line["i"])
            return {**line, "n": "radar.nonesuch"}
        return line

    done, out = run_recording(_rewritten(recorded[0], tmp_path / "rec", two_radars), tmp_path / "out.jsonl")
    assert done.returncode == 3, done.stderr
    assert [(line["i"], line["where"], line["what"]) for line in out if line["k"] == "error"] == [
        (renamed[0], "radar.nonesuch", "this code has no tick of that name")]
    assert done.stderr.startswith(f"{_ticks(recorded[0])} ticks, "), "the run went on to the end"


def test_a_setting_that_names_nothing_is_refused(recorded, tmp_path):
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--set", "sextant.NO_SUCH_CONSTANT=1")
    assert done.returncode == 2 and "NO_SUCH_CONSTANT" in done.stderr and out is None, "no output is left"


@pytest.mark.parametrize("args, why", [
    (("--set", "sextant.NO_SUCH_CONSTANT=1"), "NO_SUCH_CONSTANT"),
    (("--stores", "{stores}", "--from", "100000"), "ends before"),   # known only once it has been read through
    (("--ticks", "-1"), "--ticks"), (("--stores", "{stores}", "--from", "0"), "--from")])
def test_a_refused_run_leaves_an_earlier_output_alone(recorded, dumped, tmp_path, args, why):
    (out := tmp_path / "out.jsonl").write_text('{"i":1,"k":"earlier"}\n')
    done, lines = run_recording(recorded[0], out, *(arg.format(stores=dumped) for arg in args))
    assert done.returncode == 2 and why in done.stderr and lines == [{"i": 1, "k": "earlier"}]
    assert [left.name for left in tmp_path.iterdir()] == [out.name]


@pytest.mark.parametrize("args", [("--ticks", "-1"), ("--stores", "nowhere", "--from", "0")])
def test_a_number_that_cannot_be_is_refused_before_anything_is_opened(tmp_path, args):
    done, _none = run_recording(tmp_path / "nowhere", tmp_path / "out.jsonl", *args)
    assert done.returncode == 2 and args[-2] in done.stderr


def test_an_output_among_the_recording_is_refused(recorded, tmp_path):
    recording = shutil.copytree(recorded[0], tmp_path / "rec")
    before = {path.name: path.read_bytes() for path in recording.iterdir()}
    (tmp_path / "link").symlink_to(recording)
    for out in (recording / "header.json", recording / "9999.jsonl.zst", tmp_path / "link" / "out.jsonl"):
        done = _python(ROOT / "tools" / "cycle_run.py", recording, "--out", out)
        assert done.returncode == 2 and "--out" in done.stderr
    assert {path.name: path.read_bytes() for path in recording.iterdir()} == before


# --- a damaged recording ------------------------------------------------------ #


def in_hours(recording, to, *cuts):
    """A copy of the recording in as many files as there are `cuts` and one more, each cut at a share of its lines."""
    shutil.copytree(recording, to)
    (path,) = to.glob("*.jsonl.*")
    lines = unpacked(path).splitlines(keepends=True)
    ends = [0, *(int(len(lines) * cut) for cut in cuts), len(lines)]
    for n, (start, end) in enumerate(zip(ends, ends[1:])):
        path.with_name(f"{n:04d}{''.join(path.suffixes)}").write_bytes(
            (cycle_log.zstd if path.suffix == ".zst" else gzip).compress("".join(lines[start:end]).encode()))
    return to


def cut(recording, n):
    """Loses the second half of file `n`."""
    path = sorted(recording.glob("*.jsonl.*"))[n]
    path.write_bytes(path.read_bytes()[:path.stat().st_size // 2])
    return recording


def _damage(lines):
    return [(line["what"].partition(".")[0], line["last"]) for line in lines if line["k"] == "damage"]


def test_what_a_damaged_recording_has_lost_is_in_the_output_and_on_the_screen(recorded, tmp_path):
    whole = in_hours(recorded[0], tmp_path / "whole", 0.4, 0.7)
    done, out = run_recording(whole, tmp_path / "whole.jsonl")
    assert done.returncode == 0 and _damage(out) == [] and "DAMAGED" not in done.stderr
    for n, last in ((1, False), (2, True)):
        done, out = run_recording(cut(shutil.copytree(whole, tmp_path / f"cut{n}"), n), tmp_path / f"cut{n}.jsonl", "--ticks", 3)
        assert done.returncode in (0, 3) and _damage(out) == [(f"000{n}", last)], "said though the run ends before it"
        assert re.search(rf"DAMAGED: 000{n}\S+ was cut short: \d+ lines", done.stderr)
    silent = shutil.copytree(whole, tmp_path / "silent")
    for path in sorted(silent.glob("*.jsonl.*"), reverse=True)[:2]:   # an hour without a file, and no tick is gone
        path.rename(path.with_name(f"{int(path.name[:4]) + 1:04d}{path.name[4:]}"))
    done, out = run_recording(silent, tmp_path / "silent.jsonl", "--ticks", 3)
    assert done.returncode == 0 and _damage(out) == [] and "DAMAGED" not in done.stderr
    next((gone := shutil.copytree(whole, tmp_path / "gone")).glob("0001.*")).unlink()
    done, out = run_recording(gone, tmp_path / "gone.jsonl", "--ticks", 3)
    assert _damage(out) == [("no file 0001", False)] and "DAMAGED: no file 0001" in done.stderr


def test_a_run_that_is_killed_leaves_what_it_had_written_in_its_place(recorded, tmp_path):
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "__init__.py", "a", encoding="utf-8") as f:
        f.write("""
_cycle_as_it_was, _cycles_left = world.TICKS["cycle"], [3]
async def _killed(hass, *args):
    _cycles_left[0] -= 1
    if not _cycles_left[0]:
        import os
        os.kill(os.getpid(), 9)
    return await _cycle_as_it_was(hass, *args)
world.TICKS["cycle"] = _killed
""")
    (tmp_path / "out.jsonl").write_text("an older run\n")
    done = _python(ROOT / "tools" / "cycle_run.py", recorded[0], "--out", tmp_path / "out.jsonl", "--code", code, TMPDIR=str(tmp_path))
    assert done.returncode == -9, done.stderr
    assert not (tmp_path / "out.jsonl.new").exists() and "an older run" not in (tmp_path / "out.jsonl").read_text()


def test_an_answer_that_cannot_be_parsed_is_damage(recorded, tmp_path):
    def broken(text):
        return text.replace('"v":{', '"v":{{', 1) if '"n":"state"' in text else text
    recording = shutil.copytree(recorded[0], tmp_path / "rec")
    (path,) = recording.glob("*.jsonl.*")
    data = "".join(broken(text) for text in unpacked(path).splitlines(keepends=True)).encode()
    path.write_bytes((cycle_log.zstd if path.suffix == ".zst" else gzip).compress(data))
    done, out = run_recording(recording, tmp_path / "out.jsonl")
    assert ("an answer of state", False) in _damage(out), done.stderr


def test_ticks_ends_the_run_early_and_keep_leaves_the_engine_s_own_files(recorded, played, tmp_path):
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--ticks", "12", "--keep")
    assert done.returncode == 0, done.stderr
    numbered = [line for line in out if line["i"] is not None]
    assert numbered == [line for line in played[1] if line["i"] is not None and line["i"] <= numbered[-1]["i"]]
    assert len({line["i"] for line in numbered}) <= 12 < len({line["i"] for line in played[1]})
    kept = Path(re.match(r"The engine's own files are in (\S+)\n12 ticks, ", done.stderr)[1])
    assert kept.parent == tmp_path and stat.S_IMODE(kept.stat().st_mode) == 0o700 and any(kept.iterdir())


def test_the_code_is_the_one_named_and_the_reader_is_the_runner_s(recorded, played, tmp_path):
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "cycle_log.py", "a") as f:   # an older release's cannot read this recording
        f.write("\nReader = None\n")
    done, _lines = run_recording(recorded[0], tmp_path / "out.jsonl", "--code", code)
    assert done.returncode == 0, done.stderr
    assert (tmp_path / "out.jsonl").read_bytes() == played[2].read_bytes()

    with open(code / "sextant" / "world.py", "a") as f:
        f.write("\nCONTRACT = 99\n")
    refused, out = run_recording(recorded[0], tmp_path / "refused.jsonl", "--code", code)
    assert refused.returncode == 2 and "contract" in refused.stderr and out is None


def test_the_output_is_private_and_the_screen_gets_numbers_only(recorded, played):
    done, out, path = played
    assert stat.S_IMODE(path.stat().st_mode) == 0o600
    assert [left.name for left in path.parent.iterdir()] == [path.name], "the engine's own files are gone with the run"
    assert done.stdout == ""
    # Every name of the house is in the output, and none is on the screen.
    assert "Kitchen" in path.read_text() and "robin" in path.read_text()
    kinds = ", ".join(f"{count} {kind}" for kind, count in sorted(Counter(line["k"] for line in out).items()))
    assert re.fullmatch(rf"{_ticks(recorded[0])} ticks, \d+ s, 0 misses, 0 borrowed\. Lines: {kinds}\n"
                        r"Seconds: ([a-z_.]+ \d+ in [\d.]+(, |\. ))+Most memory: \d+ MB\n", done.stderr), done.stderr


def test_the_run_ends_with_how_often_each_thing_was_asked_around_the_door(played):
    _done, out, _path = played
    first = [line["what"] for line in out if line["k"] == "untapped" and line["i"] is not None]
    counts = {line["what"]: line["n"] for line in out if line["k"] == "untapped" and line["i"] is None}
    # The platforms keep their own entities' registry entries in order, around the door. If they ever stop, find another ask.
    assert "entity_registry.entities" in first
    assert sorted(first) == sorted(set(first)) == sorted(counts.keys() - cycle_run.NOT_PLAYED.keys()) and counts["entity_registry.entities"] > 1
    assert [line["k"] for line in out[-len(counts):]] == ["untapped"] * len(counts)


def test_what_no_replay_has_is_said_in_every_run(recorded, played, tmp_path):
    _done, short = run_recording(recorded[0], tmp_path / "out.jsonl", "--ticks", "1")
    for out in (played[1], short):
        assert {line["what"]: line["n"] for line in out if line["k"] == "untapped" and line["i"] is None}.items() >= {
            "position history": 0, "entity enabled": 0}.items()


def test_what_is_asked_around_the_door_is_answered_with_nothing_and_named_once(tmp_path):
    lines = []
    hass = cycle_standin.build(tmp_path, lines.append)
    for _ in range(3):
        assert hass.states.get("light.hall") is None
        assert hass.services.has_service("notify", "phone") is False
        assert hass.config_entries.async_entries("bermuda") == []
        assert list(hass.data["_test_entity_registry"].entities.values()) == []
        assert "recorder" not in hass.config.components
    assert lines == [{"k": "untapped", "what": what} for what in (
        "states.get light.hall", "services.has_service notify phone", "config_entries.async_entries bermuda",
        "entity_registry.entities", "config.components recorder")]
    assert set(hass.untapped.values()) == {3}


def _added(tmp_path, *entities):
    """(hass, the lines): the entities added to a stand-in, as a platform adds them."""
    lines = []
    hass = cycle_standin.build(tmp_path, lambda line: lines.append(json.loads(cycle_standin.text(line))))

    async def add():
        hass.add(entities)
        await hass.drain()
    asyncio.run(add())
    return hass, lines


class _Gauge(cycle_standin.Entity):
    entity_id = "sensor.gauge"
    _attr_name, _attr_icon, _attr_native_value = "Gauge", "mdi:gauge", 1
    _attr_device_class = None   # as good as not said
    _attr_native_unit_of_measurement, _attr_anything_new = "m", 3
    _unrecorded_attributes = frozenset({"b", "a"})

    def __init__(self, **said):
        self._attr_device_info = {"identifiers": {("sextant", "gauge")}, "name": "Gauge"}
        vars(self).update(said)

    @property
    def unique_id(self):
        return "sextant_gauge"


KEPT = {"unique_id": "sextant_gauge", "native_unit_of_measurement": "m", "anything_new": 3, "_unrecorded_attributes": ["a", "b"],
        "device_info": {"identifiers": [["sextant", "gauge"]], "name": "Gauge"}, "name": "Gauge", "icon": "mdi:gauge"}


def test_what_home_assistant_keeps_of_an_entity_is_written_when_it_is_added_and_when_it_changes(tmp_path):
    gauge = _Gauge()
    hass, lines = _added(tmp_path, gauge)
    assert [line["k"] for line in lines] == ["entity", "state"] and lines[0] == {"k": "entity", "op": "add", "e": "sensor.gauge", "d": KEPT}
    gauge._attr_native_value, gauge._attr_icon = 2, "mdi:gauge-full"   # what a state line has is no change of the rest
    gauge.async_write_ha_state()
    assert [line["k"] for line in lines[2:]] == ["state"]
    gauge._attr_device_info["name"] = "Dial"   # in place: the line is of what was there when it was written
    gauge.async_write_ha_state()
    gauge.async_write_ha_state()
    assert [line["k"] for line in lines[3:]] == ["entity", "state", "state"]
    assert (lines[3]["op"], lines[3]["d"]["device_info"]["name"]) == ("change", "Dial")
    gauge.entity_id = "sensor.dial"   # an entity given another id: Home Assistant adds it again under that
    gauge.async_write_ha_state()
    assert [(line["k"], line["e"]) for line in lines[6:]] == [("entity", "sensor.dial"), ("state", "sensor.dial")]


def test_an_entity_made_disabled_is_registered_and_has_no_state(tmp_path):
    off = _Gauge(_attr_entity_registry_enabled_default=False)
    _hass, lines = _added(tmp_path, off)
    assert lines == [{"k": "entity", "op": "add", "e": "sensor.gauge", "d": {**KEPT, "entity_registry_enabled_default": False}}] and off.hass is None


def test_an_id_the_recorder_scrubs_is_written_as_its_stand_in_whatever_the_engine_makes_of_it(recorded, tmp_path):
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "sensor.py", "a") as f:   # no unique id holds one today
        f.write("""
_ensure = ensure_sensors_for_entity
def ensure_sensors_for_entity(hass, entity, sensors_cache, new_sensors):
    _ensure(hass, entity, sensors_cache, new_sensors)
    for sensor in new_sensors:
        if secret := (get_layout(hass).get("thing_ids") or {}).get(entity):
            sensor._unique_id = f"room_{secret}"
            sensor._attr_device_info["identifiers"] = {("sextant", secret)}
""")
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--code", code)
    assert done.returncode == 0, done.stderr
    ids = {line["d"]["unique_id"] for line in out if line["k"] == "entity" and line["e"].startswith("sensor.phone_")}
    assert ids and all(re.fullmatch(r"room_h_[0-9a-f]{16}", uid) for uid in ids), "the changed engine did use it"
    assert PHONE_ID not in (tmp_path / "out.jsonl").read_text().lower()


def test_a_repair_is_written_with_all_it_was_created_with(tmp_path):
    lines = []
    hass = cycle_standin.build(tmp_path, lines.append)
    said = {"is_fixable": False, "severity": "warning", "translation_key": "dead_thing", "translation_placeholders": {"name": "Tom", "age": "2 days"}}
    later = {**said, "translation_placeholders": {"name": "Tom", "age": "3 days"}}
    for issue in (said, said, later):
        ir.async_create_issue(hass, "sextant", "dead_tom", **issue)
    ir.async_delete_issue(hass, "sextant", "dead_tom")
    assert lines == [{"k": "issue", "op": "create", "domain": "sextant", "id": "dead_tom", "d": said}, {"k": "issue", "op": "create", "domain": "sextant", "id": "dead_tom", "d": later},
                     {"k": "issue", "op": "delete", "domain": "sextant", "id": "dead_tom"}]


def test_an_action_is_written_with_its_target(tmp_path):
    lines = []
    hass = cycle_standin.build(tmp_path, lines.append)
    asyncio.run(hass.services.async_call("light", "turn_on", {"v": 1}, target={"area_id": "hall"}))
    assert lines == [{"k": "call", "domain": "light", "service": "turn_on", "d": {"v": 1}, "target": {"area_id": "hall"}}]


def test_a_line_is_the_same_bytes_whatever_order_its_values_were_made_in():
    assert cycle_standin.text({"b": {2: "x", "a": 0.1 + 0.2}, "a": {"y", "x"}}) == '{"a":["x","y"],"b":{"2":"x","a":0.30000000000000004}}'
    assert cycle_standin.text({"at": object()}) == cycle_standin.text({"at": object()})   # no address of an object


# --- what this run wrote, read back through the door ------------------------- #

LOCATION = "sensor.robin_sextant_person_location"


class _Recorded:
    """Answers as the Reader does, from what it is given: (name, arguments) -> the answer."""

    def __init__(self, held):
        self._held, self.asked = held, []
        self.misses, self.borrowed = Counter(), Counter()

    def answer(self, i, name, args, default):
        self.asked.append((name, args))
        if (name, args) not in self._held:
            self.misses[name, args] += 1
        return copy.deepcopy(self._held.get((name, args), default))


def _state(state, at=100.0, **attributes):
    """A state as a recording holds it."""
    return {"s": state, "a": attributes, "lc": at, "lu": at}


def _entity(entity_id, state, **attributes):
    return types.SimpleNamespace(entity_id=entity_id, state=state, extra_state_attributes=attributes)


@pytest.fixture
def replaying(tmp_path):
    """replaying(held) -> a stand-in hass, with the engine's door answered as the runner answers it: from `held`, the
    recording, and from what is written to that hass."""
    def replay(held):
        hass = cycle_standin.build(tmp_path, lambda line: None)
        hass.recorded = _Recorded(held)
        world.replay(cycle_run.Source(hass.recorded, cycle_log, hass.states))
        return hass

    yield replay
    world.off()


def test_the_engine_reads_back_what_this_run_wrote_as_home_assistant_would_show_it(replaying):
    hass = replaying({("state", (LOCATION,)): _state("Kitchen", room="Kitchen")})
    before = world.state(hass, LOCATION)   # as in _publish_rooms: once before the tick's own write, once after
    hass.clock.t = 205.0
    sensor = _entity(LOCATION, "Dining", room="Dining", via=("phone", 1), heard=datetime(2026, 1, 2, tzinfo=timezone.utc))
    hass.states.write(sensor)
    sensor.extra_state_attributes["room"] = "not written yet"   # the state machine has what was written, no more
    after = world.state(hass, LOCATION)
    assert (before.state, before.attributes) == ("Kitchen", {"room": "Kitchen"})
    assert (after.state, after.last_changed.timestamp(), after.last_updated.timestamp()) == ("Dining", 205.0, 205.0)
    # In the types a recording gives: a tuple stays one, and what JSON cannot hold is its text.
    assert type(after) is type(before)
    assert after.attributes == {"room": "Dining", "via": ("phone", 1), "heard": "2026-01-02 00:00:00+00:00"}
    after.attributes["room"] = "changed by the engine"   # made anew each time
    assert world.state(hass, LOCATION).attributes["room"] == "Dining"

    hass.clock.t = 300.0
    hass.states.write(_entity(LOCATION, "Dining", room="Dining", presence="quiet"))
    later = world.state(hass, LOCATION)   # stamped as Home Assistant stamps a state: changed is when its value changed
    assert (later.last_changed.timestamp(), later.last_updated.timestamp(), later.attributes["presence"]) == (205.0, 300.0, "quiet")
    assert hass.recorded.asked == [("state", (LOCATION,))], "the recording is asked only until the run has its own"

    hass.states.async_remove(LOCATION)   # and what the run removed is gone, whatever the house still had
    assert world.state(hass, LOCATION) is None and len(hass.recorded.asked) == 1


def _tracker(**fix):
    """The engine's own tracker with that fix, on the TrackerEntity of the stand-in: where its zones stand, as in a run."""
    code = f"""
import json, sys, types
sys.path[:0] = [{str(ROOT / "tools")!r}, {str(ROOT / "tests")!r}]
import conftest, cycle_standin
lines = []
hass = cycle_standin.build("/nonexistent", lines.append)
cycle_standin.install(hass)
from sextant import device_tracker, world
world.zones = lambda hass: [types.SimpleNamespace(entity_id="zone.office", name="Work")]
hass.states.zones = {{"zone.office": "Work"}}   # as the runner fills it when the engine asks
entity = device_tracker.SextantPersonTracker("Robin", "robin")
entity.hass, entity.entity_id = hass, "device_tracker.robin_sextant"
entity.set_fix({fix!r})
print(json.dumps([[line.get("in_zones"), "location_name" in line] for line in lines if line["k"] == "state"]
                 + [hass.states.own[entity.entity_id].state]))
"""
    done = _python("-c", code)
    assert done.returncode == 0, done.stderr
    said, state = json.loads(done.stdout)
    return *said, state


# What Home Assistant 2026.10.1 shows, worked out by hand from TrackerEntity.state and async_write_ha_state in its
# components/device_tracker: a name first, then the zones, then the coordinates.
@pytest.mark.parametrize("fix, zones, state", [
    ({"location_name": "home", "latitude": 1.0, "longitude": 2.0}, ["zone.home"], "home"),
    ({"location_name": "not_home", "latitude": 1.0, "longitude": 2.0}, [], "not_home"),
    ({"location_name": "Work"}, ["zone.office"], "Work"),
    ({"location_name": "Gym"}, [], "not_home"),   # no zone of that name
    ({"location_name": None, "latitude": 1.0, "longitude": 2.0}, None, "not_home"),   # in none: a recording holds no zone's place
    ({"location_name": None, "latitude": 0.0, "longitude": 0.0}, None, "not_home"),
    ({"location_name": None, "latitude": 1.0}, None, "unknown"),
])
def test_a_tracker_takes_the_branch_and_has_the_state_it_has_in_the_house(fix, zones, state):
    assert _tracker(source="ble", **fix) == (zones, False, state)


def test_a_name_goes_before_the_zones_and_a_zone_that_is_not_there_is_none(replaying):
    hass, tracker = replaying({("zones", ()): [("zone.home", "Our place"), ("zone.office", "Work")]}), "device_tracker.robin_sextant"

    def shown(**said):
        hass.states.write(types.SimpleNamespace(entity_id=tracker, **{f"_attr_{key}": value for key, value in said.items()}))
        return world.state(hass, tracker).state
    assert shown(in_zones=["zone.office"]) == "not_home", "the run has not asked for the zones yet: none is known but home"
    world.zones(hass)
    assert shown(in_zones=["zone.office"]) == "Work" and shown(in_zones=["zone.gone", "zone.office"]) == "Work"
    assert shown(in_zones=["zone.home"]) == "home", "whatever it is called"
    assert shown(in_zones=["zone.home"], location_name="Garden") == "Garden"


def test_a_readings_question_is_counted_each_time_though_the_recording_is_asked_once_a_tick():
    name, borrowed_name = cycle_run.Source.ONCE
    recorded = _Recorded({(borrowed_name, ()): {}})
    source = cycle_run.Source(recorded, cycle_log, types.SimpleNamespace(own={}))
    plain = recorded.answer

    def answer(i, name, args, default):
        if name == borrowed_name and i == 1:
            recorded.borrowed[name, args] += 1
        return plain(i, name, args, default)
    recorded.answer = answer
    for tick, times in ((1, 3), (2, 2)):
        for _ in range(times):
            source.answer(tick, name, (), None)
            source.answer(tick, borrowed_name, (), None)
    assert len(recorded.asked) == 4, "one of each in each tick"
    assert recorded.misses == {(name, ()): 5} and recorded.borrowed == {(borrowed_name, ()): 3}, "answered in the second tick"


def test_the_state_of_no_entity_fails_as_it_does_in_the_house(replaying):
    hass = replaying({})
    # What Home Assistant 2026.12.3 does with each: the engine catches the error, a recording holds nothing of it.
    for nothing, error in ((None, AttributeError), (7, AttributeError), (("a",), AttributeError), (["a"], TypeError), ({}, TypeError), ({"a"}, TypeError)):
        with pytest.raises(error):
            world.state(hass, nothing)
    assert world.state(hass, b"sensor.x") is None
    assert hass.recorded.asked == [], "the recording is not asked, so it counts no miss"


def test_an_entity_this_run_has_not_written_is_answered_from_the_recording(replaying):
    door = "binary_sensor.dining_door"
    hass = replaying({("state", (door,)): _state("on")})
    hass.states.write(_entity(LOCATION, "Dining"))
    assert world.state(hass, door).state == "on"
    assert hass.recorded.asked == [("state", (door,))]


def test_what_this_run_has_removed_is_gone_though_it_never_wrote_it(replaying):
    gone, kept, wifi = "sensor.a_sextant_room", "sensor.b_sextant_room", "device_tracker.a_wifi"
    router = {"source_type": "router"}
    hass = replaying({
        ("state", (gone,)): _state("Den"), ("entity_ids", ("sensor",)): [gone, kept],
        ("states", ("sensor",)): [{"e": gone, **_state("Den")}, {"e": kept, **_state("Den")}],
        ("device_trackers", ()): [(wifi, "home", router)]})
    hass.states.write(_entity(kept, "Dining"))
    for entity in (gone, wifi):
        hass.states.async_remove(entity)
    assert world.state(hass, gone) is None and world.entity_ids(hass, "sensor") == [kept] and world.device_trackers(hass) == []
    assert [(st.entity_id, st.state) for st in world.states(hass, "sensor")] == [(kept, "Dining")]
    hass.states.write(_entity(gone, "Kitchen"))   # made again
    assert world.state(hass, gone).state == "Kitchen" and world.entity_ids(hass, "sensor") == [gone, kept]


def test_a_list_keeps_the_recorded_membership_and_carries_this_run_s_newer_state(replaying):
    a, b, c = (f"sensor.{thing}_sextant_room" for thing in "abc")
    wifi, tracker = "device_tracker.robins_phone_wifi", "device_tracker.robin_sextant"
    router = {"source_type": "router", "mac": "02:00:00:00:01:01"}
    hass = replaying({
        ("states", ("sensor", "_sextant_")): [{"e": a, **_state("Kitchen")}, {"e": b, **_state("Kitchen")}],
        ("entity_ids", ("sensor", "_sextant_")): [a, b],
        ("device_trackers", ()): [(wifi, "home", router), (tracker, "home", {"source_type": "router"})],
    })
    hass.clock.t = 205.0
    hass.states.write(_entity(b, "Dining", via=("phone",)))
    hass.states.write(_entity(c, "Dining"))   # the house did not have it yet
    hass.states.write(types.SimpleNamespace(entity_id=tracker, _attr_location_name="not_home", _attr_extra_state_attributes={"source": "gps"}))

    found = world.states(hass, "sensor", "_sextant_")
    assert [(st.entity_id, st.state, st.attributes, st.last_changed.timestamp()) for st in found] == [
        (a, "Kitchen", {}, 100.0), (b, "Dining", {"via": ("phone",)}, 205.0)]
    assert {type(st) for st in found} == {world.RecordedState}
    assert world.entity_ids(hass, "sensor", "_sextant_") == [a, b]
    # A tracker's entry is what the Wi-Fi view reads of it: of this run's own, its state, and none of a router's attributes.
    assert world.device_trackers(hass) == [(wifi, "home", router), (tracker, "not_home", {})]


# --- a restart from what was saved ------------------------------------------ #


def _rooms_of_first_cycle(recording, out):
    """The phone's room as the first cycle of the output published it, and that cycle's number."""
    cycle = next(line["i"] for path in sorted(recording.glob("*.jsonl.*")) for line in map(json.loads, unpacked(path).splitlines())
                 if line["k"] == "tick" and line["n"] == "cycle" and line["i"] >= RESTART)
    return [line["state"] for line in out if line["k"] == "state" and line["e"] == "sensor.phone_sextant_room" and line["i"] == cycle]


RESTART = 40


@pytest.fixture(scope="module")
def dumped(recorded, tmp_path_factory):
    """The stores as they stood before tick RESTART: their folder."""
    home = tmp_path_factory.mktemp("dump")
    done, _out = run_recording(recorded[0], home / "out.jsonl", "--ticks", RESTART - 1, "--dump-stores", home / "stores")
    assert done.returncode == 0, done.stderr
    return home / "stores"


def test_a_run_seeded_with_stores_restores_at_the_named_tick(recorded, dumped, tmp_path):
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--stores", dumped, "--from", RESTART)
    assert done.returncode == 0, done.stderr
    room = json.loads((dumped / "sextant_runtime.json").read_text())["things"]["phone"]["zone"]["zone"]   # up to a minute old: it walks
    assert room == "Kitchen" and _rooms_of_first_cycle(recorded[0], out) == [room]
    assert not [line for line in out if line["k"] in ("miss", "borrowed", "error")]
    opening = next(line["i"] for path in sorted(recorded[0].glob("*.jsonl.*")) for line in map(json.loads, unpacked(path).splitlines())
                   if line["k"] == "tick" and line["n"] == "cycle")
    assert not [line for line in out if line["i"] is not None and opening <= line["i"] < RESTART], "the start, then tick 40"

    cold = shutil.copytree(dumped, tmp_path / "cold")
    (cold / "sextant_runtime.json").unlink()   # without it the recording answers, and that house had nothing saved
    done, out = run_recording(recorded[0], tmp_path / "cold.jsonl", "--stores", cold, "--from", RESTART)
    assert done.returncode == 0, done.stderr
    assert _rooms_of_first_cycle(recorded[0], out) == ["Dining"], "nothing to restore: a new election, for where it has walked to"


def test_the_stores_are_dumped_as_last_saved_and_private(recorded, dumped, tmp_path):
    assert stat.S_IMODE(dumped.stat().st_mode) == 0o700
    files = {path.name: path for path in dumped.iterdir()}
    assert {"sextant.json", "sextant_runtime.json"} <= files.keys()
    assert {stat.S_IMODE(path.stat().st_mode) for path in files.values()} == {0o600}
    assert json.loads(files["sextant.json"].read_text())["tuning"]["zone_switch_secs"] == 40.0, "the plan saved from the panel is in its store too"
    # One that holds something is somebody's: nothing is written among it.
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--ticks", "1", "--dump-stores", dumped)
    assert done.returncode == 2 and out is None and {path.name for path in dumped.iterdir()} == files.keys()


def test_a_store_key_that_is_no_file_name_stays_in_the_folder(tmp_path):
    stores = {"../up/and out": {"a": 1}, "..": [2], "a%2Fb": None, "a/b": "plain"}
    cycle_run.dump_stores(tmp_path / "stores", stores)
    assert [path.name for path in tmp_path.iterdir()] == ["stores"] and all(path.is_file() for path in (tmp_path / "stores").iterdir())
    assert cycle_run.saved_stores(tmp_path / "stores") == stores


def test_a_dump_that_fails_midway_leaves_no_file(tmp_path):
    with pytest.raises(TypeError):
        cycle_run.dump_stores(tmp_path / "stores", {"first": {"room": "Den"}, "second": {"x": object()}})
    assert not list((tmp_path / "stores").iterdir())


def test_every_reader_of_a_store_is_known_to_the_runner():
    from sextant import storage
    keys = {value for name, value in vars(storage).items() if name.startswith("STORAGE_KEY_")}
    assert cycle_run.STORES.keys() == {name for name in world.READERS if name.startswith("store.")} and {*cycle_run.STORES.values()} <= keys


def test_a_store_that_was_seeded_wins_over_the_recording_and_no_other_does():
    recorded = types.SimpleNamespace(misses=Counter(), borrowed=Counter(), answer=lambda i, name, args, default: "recorded")
    backing = {"sextant_truth": {"marks": []}}
    source = cycle_run.Source(recorded, cycle_log, types.SimpleNamespace(own={}), backing)
    source.answer(1, "store.truth", (), None)["marks"].append("the reader's own copy")
    assert source.answer(1, "store.truth", (), None) == {"marks": []}
    backing["sextant_truth"], backing["sextant_habits"] = {"marks": [1]}, {}   # both saved since
    assert source.answer(2, "store.truth", (), None) == {"marks": [1]}
    assert source.answer(2, "store.habits", (), None) == "recorded"


@pytest.mark.parametrize("args, why", [
    (("--from", "3"), "before the recording's first cycle"),
    (("--from", "100000"), "ends before"),
    (("--from", "40", "--ticks", "39"), "--ticks"),
    ((), "--from"),
])
def test_a_restart_that_cannot_be_played_is_refused(recorded, dumped, tmp_path, args, why):
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--stores", dumped, *args)
    assert done.returncode == 2 and why in done.stderr and out is None, done.stderr


def test_a_recording_without_the_engine_s_start_has_no_restart(recorded, dumped, tmp_path):
    late = _rewritten(recorded[0], tmp_path / "rec", lambda line: None if line["k"] == "tick" and line["n"] == "start" else line)
    done, out = run_recording(late, tmp_path / "out.jsonl", "--stores", dumped, "--from", RESTART)
    assert done.returncode == 2 and "does not hold the engine's start" in done.stderr and out is None


def test_the_start_of_a_restart_sees_the_house_as_of_its_tick(recorded, dumped, tmp_path):
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "__init__.py", "a") as f:
        f.write(f"""
_start = world.TICKS["start"]
async def _more(hass, *args):
    await _start(hass, *args)
    hass.bus.async_fire("sextant_test", {{"t": time.time(), "door": getattr(world.state(hass, {DOOR!r}), "state", None)}})
world.TICKS["start"] = _more
""")
    done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--code", code, "--stores", dumped, "--from", 60)
    assert done.returncode == 0, done.stderr
    (moment,) = [json.loads(text)["t"] for path in recorded[0].glob("*.jsonl.*") for text in unpacked(path).splitlines()
                 if json.loads(text)["k"] == "tick" and json.loads(text)["i"] == 60]
    (said,) = [line["d"] for line in out if line["k"] == "event"]
    assert said == {"t": moment, "door": "off"}, "shut since: it was open when the recording began"


def test_a_restart_keeps_the_layout_the_engine_made_of_the_one_in_its_store(recorded, dumped, tmp_path):
    code = _engine_copy(tmp_path)
    with open(code / "sextant" / "__init__.py", "a") as f:   # a release that moves the layout on when it starts
        f.write("""
from . import storage
_start, _cycle = world.TICKS["start.layout"], world.TICKS["cycle"]
async def _moved_on(hass, *args):
    await _start(hass, *args)
    storage._bucket(hass)["layout"] = {**storage.get_layout(hass), "moved_on": True}
async def _said(hass, *args):
    hass.bus.async_fire("sextant_test", {"moved_on": storage.get_layout(hass).get("moved_on")})
    await _cycle(hass, *args)
world.TICKS["start.layout"], world.TICKS["cycle"] = _moved_on, _said
""")

    def moved_on(stores, name):
        done, out = run_recording(recorded[0], tmp_path / name, "--code", code, "--stores", stores, "--from", RESTART)
        assert done.returncode == 0, done.stderr
        return {line["d"]["moved_on"] for line in out if line["k"] == "event"}
    assert moved_on(dumped, "same.jsonl") == {True}, "the store holds the plan the recording has at that tick"
    other = shutil.copytree(dumped, tmp_path / "other")
    layout = json.loads((other / "sextant.json").read_text())
    layout["tuning"]["zone_switch_secs"] = 7.0
    (other / "sextant.json").write_text(json.dumps(layout))
    assert moved_on(other, "other.jsonl") == {None}, "another one: the recording's goes over it"


def test_a_restarted_run_says_where_it_began(recorded, dumped, played, tmp_path):
    _done, out = run_recording(recorded[0], tmp_path / "out.jsonl", "--stores", dumped, "--from", RESTART)
    assert [(line["i"], line["n"]) for line in out if line["k"] == "from"] == [(None, RESTART)]
    assert not [line for line in played[1] if line["k"] == "from"]


def test_an_engine_that_fails_to_load_leaves_the_bytecode_folder_as_it_was(monkeypatch):
    def fails(name):
        raise SyntaxError(name)
    monkeypatch.setattr(cycle_run.importlib, "import_module", fails)
    monkeypatch.setattr(sys, "pycache_prefix", "as it was")
    with pytest.raises(SyntaxError):
        cycle_run._load_engine(None, print)
    assert sys.pycache_prefix == "as it was"


def test_bytecode_of_an_earlier_edit_is_not_run(recorded, tmp_path):
    # An edit of the same size in the same second: Python takes the bytecode of the one before for its own.
    code = _engine_copy(tmp_path)
    world = code / "sextant" / "world.py"
    plain = world.read_text()
    world.write_text(plain + "\nCONTRACT = 98\n")
    then = world.stat()
    # By its time, whatever SOURCE_DATE_EPOCH would have it be.
    py_compile.compile(str(world), invalidation_mode=py_compile.PycInvalidationMode.TIMESTAMP)
    world.write_text(plain + "\nCONTRACT = 99\n")
    os.utime(world, ns=(then.st_atime_ns, then.st_mtime_ns))
    done, _out = run_recording(recorded[0], tmp_path / "out.jsonl", "--code", code)
    assert "this code reads contract 99" in done.stderr, done.stderr
