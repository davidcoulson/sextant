"""The gate (tools/cycle_gate.py): the scripted house's recording played through two versions of the engine.

Each test makes a small repository of its own: the base is its commit, the head what is then changed in its files."""
import argparse
import gzip
import json
import os
import shutil
import signal
import stat
import subprocess
import sys
import time

import pytest

from sextant import cycle_log
from test_cycle_log import unpacked
from test_cycle_run import ROOT, _engine_copy, _python, _rewritten, cut, in_hours, older, recorded  # noqa: F401 - the last is a fixture
import cycle_gate  # isort: skip - tools/ is on the path from test_cycle_run on

# After each cycle, one more thing.
AFTER = """
_cycle = world.TICKS["cycle"]
async def _more(hass, *args):
    await _cycle(hass, *args)
    {}
world.TICKS["cycle"] = _more
"""


@pytest.fixture
def versions(tmp_path):
    """versions(base, head) -> gate(*arguments): code added to the engine on either side, or a function of its text."""
    repo, work = tmp_path / "repo", tmp_path / "work"
    work.mkdir()
    _engine_copy(repo)
    for name in ("tools/cycle_run.py", "tools/cycle_standin.py", "tools/cycle_gate.py", "tests/conftest.py"):
        (repo / name).parent.mkdir(exist_ok=True)
        shutil.copy(ROOT / name, repo / name)

    def git(*args):
        subprocess.run(["git", "-C", repo, "-c", "user.name=t", "-c", "user.email=t@example.invalid", "-c", "commit.gpgsign=false", *args],
                       check=True, capture_output=True)

    def of(base="", head="", module="__init__"):
        engine = repo / "custom_components" / "sextant" / f"{module}.py"
        plain = engine.read_text()

        def write(change):
            engine.write_text(change(plain) if callable(change) else plain + change)
        write(base)
        git("init", "-q")
        git("add", ".")
        git("commit", "-q", "-m", "base")
        write(head)

        def gate(*args, against=("--base", "HEAD")):
            done = _python(repo / "tools" / "cycle_gate.py", *against, *args, TMPDIR=str(work))
            assert not list(work.iterdir()), "nothing of the house is left"
            return done
        gate.repo, gate.work = repo, work
        return gate
    return of


def _each_cycle(code):
    return AFTER.format(code)


def test_the_commit_compared_with_is_said(versions, recorded):  # noqa: F811
    gate = versions()
    commit = subprocess.run(["git", "-C", gate.repo, "rev-parse", "HEAD"], capture_output=True, text=True).stdout
    assert f"base: HEAD is {commit[:12]}\n" in gate(recorded[0], "--ticks", "12").stdout


def test_two_runs_of_the_same_code_pass(versions, recorded):  # noqa: F811
    done = versions()(recorded[0], against=("--self",))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Nothing published differs" in done.stdout
    assert "says nothing about: event, issue, call" in done.stdout, "what a pass does not cover is said"


@pytest.mark.parametrize("does, shown", [("hass.bus.async_fire('sextant_test')", "event sextant_test"),
                                         ("hass.states.get('sensor.x')", "untapped states.get")])
def test_code_that_is_not_repeatable_fails_against_itself(versions, recorded, tmp_path, does, shown):  # noqa: F811
    first = f"""with __import__('contextlib').suppress(OSError):
        __import__('os').mkdir({str(tmp_path / "taken")!r})   # one of the two runs gets to, once
        {does}"""
    done = versions(head=_each_cycle(first))(recorded[0], against=("--self",))
    assert done.returncode == 1 and shown in done.stdout and "ENGINE ERRORS" not in done.stdout, done.stdout + done.stderr


def test_a_changed_rule_fails_the_gate(versions, recorded):  # noqa: F811
    rule = '"zone_agree_secs": (4.0,'

    def slower(engine):
        assert engine.count(rule) == 1
        return engine.replace(rule, '"zone_agree_secs": (12.0,')   # the phone's room changes later
    gate = versions(head=slower)
    done = gate(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr
    assert "- tick 34: state sensor\n" in done.stdout and " x + state sensor\n" in done.stdout, done.stdout
    # Who and where only when asked.
    assert not [name for name in ("phone", "robin", "Dining", "Kitchen") if name in done.stdout + done.stderr]
    shown = gate(recorded[0], "--show-values")
    assert shown.returncode == 1 and '"e":"sensor.phone_sextant_room"' in shown.stdout and "Dining" in shown.stdout


@pytest.mark.parametrize("ask, key", [
    ("api_mod.addon_owns(hass, 'sextant_new')", "miss entries.addon sextant_new"),
    ("hass.states.get('sensor.around_the_door')", "untapped states.get sensor.around_the_door"),
])
def test_a_new_unanswered_read_is_exit_2_unless_it_is_excused(versions, recorded, ask, key):  # noqa: F811
    gate = versions(head=_each_cycle(ask))
    done = gate(recorded[0])
    assert done.returncode == 2, done.stdout + done.stderr
    assert "NEW unanswered questions" in done.stdout and " ".join(key.split()[:2]) in done.stdout
    assert "sextant_new" not in done.stdout and "around_the_door" not in done.stdout
    done = gate(recorded[0], "--allow", key)
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"Excused by '{key}': 0 on the base, " in done.stdout and ", 0 on this checkout" not in done.stdout


def test_what_an_older_recording_cannot_prove_is_said_with_the_verdict(versions, recorded, tmp_path):  # noqa: F811
    recording = older(recorded[0], tmp_path / "rec")
    said = "NOT COMPARED: this recording is older than registry.battery; what depends on it is not proven.\n"
    gate = versions()
    for against in (("--base", "HEAD"), ("--self",)):
        done = gate(recording, against=against)
        assert done.returncode == 0, done.stdout + done.stderr
        lines = done.stdout.splitlines(keepends=True)
        assert said in lines[-5:-1] and [line.split()[7] for line in lines[-5:-1]] == [
            "registry.battery;", "registry.device_count;", "registry.device_name;", "registry.has;"]
    both = gate(recording, recorded[0], "--ticks", "12").stdout
    assert f"{recorded[0].name}: NOT COMPARED" not in both and f"\nrec: {said}" in both, "of several, which one"


@pytest.mark.parametrize("base, head", [(1, 3), (3, 1)])
def test_a_question_asked_more_or_less_often_passes(versions, recorded, base, head):  # noqa: F811
    asked = ["api_mod.addon_owns(hass, 'sextant_new')\n    " * n for n in (base, head)]
    done = versions(_each_cycle(asked[0]), _each_cycle(asked[1]))(recorded[0])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "nanswered questions" not in done.stdout, done.stdout
    assert [line.split(" misses")[0].split()[-1] for line in done.stdout.splitlines() if " misses, " in line] == [str(60 * base), str(60 * head)]


def test_a_new_borrowed_question_is_exit_2_unless_it_is_excused(versions, recorded, tmp_path):  # noqa: F811
    # A read of an entity the engine does not ask about, by the first tick, which went on after the second had begun.
    sensor = "sensor.around_the_door"
    recording = shutil.copytree(recorded[0], tmp_path / "rec")
    path = sorted(recording.glob("*.jsonl.*"))[-1]
    lines = unpacked(path).splitlines()
    lines.append(json.dumps({"k": "read", "i": 1, "n": "state", "a": cycle_log.encode((sensor,)), "v": None}))
    path.write_bytes((cycle_log.zstd if path.suffix == ".zst" else gzip).compress(("\n".join(lines) + "\n").encode()))
    gate = versions(head=_each_cycle(f"world.state(hass, '{sensor}')"))
    done = gate(recording)
    assert done.returncode == 2, done.stdout + done.stderr
    assert "NEW unanswered questions of this checkout: 60" in done.stdout and "60 x + borrowed state" in done.stdout, done.stdout
    assert "around_the_door" not in done.stdout
    done = gate(recording, "--allow", f"borrowed state {sensor}")
    assert done.returncode == 0, done.stdout + done.stderr
    assert f"Excused by 'borrowed state {sensor}': 0 on the base, 60 on this checkout" in done.stdout


def test_a_question_no_longer_asked_is_said_and_fails_nothing(versions, recorded):  # noqa: F811
    done = versions(base=_each_cycle("api_mod.addon_owns(hass, 'sextant_old')"))(recorded[0])
    assert done.returncode == 0, done.stdout + done.stderr
    assert "no longer asks (not a failure): 60" in done.stdout and "60 x - miss entries.addon" in done.stdout


def test_a_removed_sensor_can_be_excused_and_a_stale_excuse_fails(versions, recorded):  # noqa: F811
    without = """
_sensors = world.TICKS["platform.sensor"]
async def _fewer(hass, entry, add):
    await _sensors(hass, entry, lambda new, **k: add([e for e in new if e.entity_id != "sensor.sextant_people_home"], **k))
world.TICKS["platform.sensor"] = _fewer
"""
    gate = versions(head=without, module="sensor")
    assert gate(recorded[0]).returncode == 1
    excuses = ("--allow", "state sensor.sextant_people_home", "--allow", "entity sensor.sextant_people_home")
    done = gate(recorded[0], *excuses)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Excused by 'entity sensor.sextant_people_home': 1 on the base, 0 on this checkout" in done.stdout
    stale = gate(recorded[0], *excuses, "--allow", "state sensor.long_gone")
    assert stale.returncode == 1 and "UNUSED: --allow 'state sensor.long_gone'" in stale.stdout


FAILS = _each_cycle("raise ValueError('Robin is in the Kitchen')")


@pytest.mark.parametrize("sides, said", [({"base": FAILS}, "base: cycle: 60"), ({"head": FAILS}, "head: cycle: 60"),
                                         ({"base": FAILS, "head": FAILS}, "head: cycle: 60")])
def test_an_engine_error_on_either_side_is_exit_1(versions, recorded, sides, said):  # noqa: F811
    done = versions(**sides)(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr
    assert f"ENGINE ERRORS, {said}" in done.stdout and "Robin" not in done.stdout + done.stderr


PUBLISH = """hass.bus.async_fire("sextant_test", {{"v": "{event}"}})
    await hass.services.async_call("light", "turn_on", {{"v": "{call}"}})
    ir.async_create_issue(hass, DOMAIN, "test_{issue}")"""
SAME = {"event": "one", "call": "one", "issue": "one"}


@pytest.mark.parametrize("kind, shown", [("event", "event sextant_test"), ("call", "call light"), ("issue", "issue")])
def test_a_changed_event_call_or_repair_fails_the_gate(versions, recorded, kind, shown):  # noqa: F811
    # The scripted house publishes none of the three by itself, nor did the first real recording.
    gate = versions(_each_cycle(PUBLISH.format(**SAME)), _each_cycle(PUBLISH.format(**{**SAME, kind: "two"})))
    done = gate(recorded[0], "--show-values")
    assert done.returncode == 1, done.stdout + done.stderr
    # Every one of them was written on both sides (a repair only when it is new), and only the changed kind differs.
    assert "120 event, 2 issue" in done.stdout and "120 call" in done.stdout, done.stdout
    differing = [line for line in done.stdout.splitlines() if " x " in line]
    count = 1 if kind == "issue" else 60
    assert sorted(differing) == [f"  {count} x + {shown}", f"  {count} x - {shown}"]
    assert "two" in done.stdout


def _swapped(text, other):
    def change(engine):
        assert engine.count(text) == 1
        return engine.replace(text, other)
    return change


PEOPLE = 'hass.data["sextant_sensors"]["sensor.sextant_people_home"]'


@pytest.mark.parametrize("module, head, domain", [
    ("sensor", _swapped('_attr_unique_id = "sextant_position_accuracy"', '_attr_unique_id = "sextant_accuracy"'), "sensor"),
    ("sensor", '\nSextantAccuracySensor._attr_native_unit_of_measurement = "ft"\n', "sensor"),
    ("sensor", '\nSextantAccuracySensor._attr_device_class = "distance"\n', "sensor"),
    ("binary_sensor", '\nSextantClassOccupancy._attr_device_class = "motion"\n', "binary_sensor"),   # made disabled
    ("__init__", _each_cycle(f'{PEOPLE}._attr_unique_id = "sextant_crowd"; {PEOPLE}.async_write_ha_state()'), "sensor"),   # in the middle of a run
], ids=["unique id", "unit", "device class", "of a disabled one", "during the run"])
def test_a_change_to_what_home_assistant_keeps_of_an_entity_fails_the_gate(versions, recorded, module, head, domain):  # noqa: F811
    # The same write on both sides of the last one: only the id is to differ.
    base = _each_cycle(f"{PEOPLE}.async_write_ha_state()") if module == "__init__" else ""
    done = versions(base, head, module)(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr
    differing = {line.split(" x ")[1] for line in done.stdout.splitlines() if " x " in line}
    assert differing in ({f"+ entity {domain}", f"- entity {domain}"}, {f"+ entity {domain}"}), done.stdout


REPAIR = {"is_fixable": False, "severity": "warning", "translation_key": "dead_thing", "translation_placeholders": {"name": "Tom"}}


@pytest.mark.parametrize("other", [{"severity": "error"}, {"translation_key": "dead_receiver"}, {"translation_placeholders": {"name": "Robin"}},
                                   {"learn_more_url": "https://example.invalid"}], ids=lambda other: next(iter(other)))
def test_a_change_to_what_a_repair_says_fails_the_gate(versions, recorded, other):  # noqa: F811
    def raised(said):
        return _each_cycle(f"ir.async_create_issue(hass, DOMAIN, 'test_one', **{said})")
    done = versions(raised(REPAIR), raised({**REPAIR, **other}))(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr
    assert sorted(line for line in done.stdout.splitlines() if " x " in line) == ["  1 x + issue", "  1 x - issue"]


def test_a_repair_under_another_domain_fails_the_gate(versions, recorded):  # noqa: F811
    base, head = (_each_cycle(f"ir.async_create_issue(hass, '{domain}', 'test_one')") for domain in ("sextant", "bermuda"))
    done = versions(base, head)(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr


def test_a_changed_target_of_a_call_fails_the_gate(versions, recorded):  # noqa: F811
    base, head = (_each_cycle(f"await hass.services.async_call('light', 'turn_on', {{}}, target={{'entity_id': 'light.{room}'}})") for room in ("hall", "den"))
    done = versions(base, head)(recorded[0])
    assert done.returncode == 1, done.stdout + done.stderr
    assert sorted(line for line in done.stdout.splitlines() if " x " in line) == ["  60 x + call light", "  60 x - call light"]


def test_a_tracker_s_coordinates_read_back_as_a_state_fail_the_gate(versions, recorded):  # noqa: F811
    def publishes(latitude):
        return _each_cycle(f"""tracker = hass.data["sextant_trackers"]["robin"]
    tracker._attr_location_name = tracker._attr_in_zones = None
    tracker._attr_latitude, tracker._attr_longitude = {latitude}, 2.0
    tracker.async_write_ha_state()
    hass.bus.async_fire("sextant_test", {{"state": world.state(hass, tracker.entity_id).state}})""")
    # The tracker's own line differs either way: it is what the engine makes of the state that is looked at.
    done = versions(publishes(None), publishes(1.0))(recorded[0], "--allow", "state device_tracker.robin_sextant")
    assert done.returncode == 1, done.stdout + done.stderr
    assert sorted(line for line in done.stdout.splitlines() if " x " in line) == ["  60 x + event sextant_test", "  60 x - event sextant_test"]


@pytest.mark.parametrize("base, args, why", [
    ("\n__import__('os').kill(__import__('os').getpid(), 9)\n", (), "the base run was killed by signal 9"),
    ("\nraise SystemExit(7)\n", (), "the base run failed (exit 7)"),
    ("\nworld.CONTRACT = 99\n", (), "the base run was refused"),
    ("", ("--ticks", "0"), "nothing was compared"),
])
def test_a_run_that_did_not_finish_gives_no_verdict(versions, recorded, base, args, why):  # noqa: F811
    done = versions(base=base)(recorded[0], *args)
    assert done.returncode == 4 and why in done.stderr and "Nothing published differs" not in done.stdout, done.stdout + done.stderr


def test_against_itself_too_what_is_asked_around_the_recording_is_nothing_published(versions, recorded):  # noqa: F811
    done = versions()(recorded[0], "--ticks", "0", against=("--self",))
    assert done.returncode == 4 and "nothing was compared" in done.stderr, done.stdout + done.stderr


def test_a_recording_that_ends_in_a_cut_is_compared_up_to_it_and_one_cut_earlier_gives_no_verdict(versions, recorded, tmp_path):  # noqa: F811
    gate, whole = versions(), in_hours(recorded[0], tmp_path / "whole", 0.4, 0.7)
    done = gate(cut(shutil.copytree(whole, tmp_path / "end"), 2))
    assert done.returncode == 0, done.stdout + done.stderr
    assert "DAMAGED: 0002.jsonl" in done.stdout and "What came after that is NOT COMPARED." in done.stdout
    next((gone := shutil.copytree(whole, tmp_path / "gone")).glob("0001.*")).unlink()
    for recording, what in ((cut(shutil.copytree(whole, tmp_path / "early"), 1), "0001.jsonl"), (gone, "no file 0001")):
        done = gate(recording, "--ticks", 12)
        assert done.returncode == 4 and "NO VERDICT: the recording is DAMAGED: " + what in done.stderr, done.stdout + done.stderr
        assert "Nothing published differs" not in done.stdout


def test_warnings_are_said_with_the_verdict_and_fail_nothing(versions, recorded):  # noqa: F811
    done = versions(head=_each_cycle("_LOGGER.warning('%s was not found', 'Robin')"))(recorded[0], "--ticks", 30)
    assert done.returncode == 0 and "Robin" not in done.stdout, done.stdout + done.stderr
    assert "WARNINGS of the engine (not a failure): '%s was not found', 0 on the base, " in done.stdout.split("Compared, ")[1]


def test_outputs_among_the_recording_are_refused(versions, recorded):  # noqa: F811
    before = sorted(recorded[0].iterdir())
    done = versions()(recorded[0], "--out", recorded[0] / "kept")
    assert done.returncode == 4 and "--out" in done.stderr and sorted(recorded[0].iterdir()) == before


@pytest.mark.parametrize("both", [True, False])
def test_a_run_that_stops_early_and_says_all_is_well_gives_no_verdict(versions, recorded, both):  # noqa: F811
    stops = _each_cycle("""_more.n = getattr(_more, 'n', 0) + 1
    if _more.n == 5: raise SystemExit(0)""")
    done = versions(base=stops if both else "", head=stops)(recorded[0])
    assert done.returncode == 4 and "did not reach the end of the recording" in done.stderr, done.stdout + done.stderr


def test_what_a_failed_run_says_of_the_house_stays_off_the_screen(versions, recorded):  # noqa: F811
    done = versions(head="\nraise SystemExit('Robin is in the Kitchen')\n")(recorded[0])
    assert done.returncode == 4 and "the head run failed (exit 1)" in done.stderr and "Robin" not in done.stdout + done.stderr


WITHOUT_PUSH = "\nworld.PUSHES.pop('bermuda_updated')\n"


def test_a_removed_tick_or_push_can_be_excused_and_an_engine_error_of_its_name_cannot(versions, recorded):  # noqa: F811
    gate = versions(head=WITHOUT_PUSH, module="sensor")
    done = gate(recorded[0])
    assert done.returncode == 1 and "NOT IN THE CODE, head: bermuda_updated: 1" in done.stdout and "ENGINE ERRORS" not in done.stdout, done.stdout
    done = gate(recorded[0], "--allow", "absent bermuda_updated")
    assert done.returncode == 0, done.stdout + done.stderr
    assert "Excused by 'absent bermuda_updated': 0 on the base, 1 on this checkout" in done.stdout


def test_only_the_runner_s_own_line_is_an_absent_tick(tmp_path):
    def error(what):
        return {"i": 1, "k": "error", "where": "robot", "what": what}
    absent = [error("this code has no tick of that name")]
    assert _compare(tmp_path, absent, absent).code() == 1, "a tick neither side has was not played"
    assert _compare(tmp_path, absent, absent, "absent robot").code() == 0
    for what in ("ValueError: this code has no tick of that name", "this code has no tick of that name, or so", "KeyError: 'robot'"):
        found = _compare(tmp_path, [error(what)], [error(what)], "absent *")
        assert found.code() == 1 and found.excused == {"absent *": [0, 0]} and found.errors


def test_both_runs_go_at_once_and_one_that_fails_stops_the_other(versions, recorded, tmp_path):  # noqa: F811
    # The head fails only once the base is under way, and the base never ends by itself: were they not at once, or the
    # base not stopped, the gate would not come back (_python's timeout is against that alone).
    under_way = str(tmp_path / "under_way")
    base = f"\nopen({under_way!r}, 'w').close()\nwhile True: __import__('time').sleep(1)\n"
    head = f"\nwhile not __import__('os').path.exists({under_way!r}): __import__('time').sleep(0.05)\nraise SystemExit(7)\n"
    done = versions(base=base, head=head)(recorded[0])
    assert done.returncode == 4 and "the head run failed (exit 7)" in done.stderr, done.stdout + done.stderr


@pytest.mark.parametrize("how, args, running_when", [
    (signal.SIGTERM, (), "*/*-head.jsonl"),
    (signal.SIGHUP, (), "*/*-head.jsonl"),
    (signal.SIGTERM, ("--restart-at", "40"), "*/restart_*/before.jsonl.new"),
])
def test_a_gate_that_is_stopped_takes_its_runs_and_their_files_with_it(versions, recorded, how, args, running_when):  # noqa: F811
    gate = versions(base="\n__import__('time').sleep(100)\n")
    running = subprocess.Popen([sys.executable, gate.repo / "tools" / "cycle_gate.py", "--base", "HEAD", recorded[0], *args],
                               env={**os.environ, "TMPDIR": str(gate.work)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ended = time.monotonic() + 60
    while not list(gate.work.glob(running_when)) and time.monotonic() < ended:
        time.sleep(0.05)
    assert list(gate.work.glob(running_when))
    running.send_signal(how)
    assert running.wait(30) == 128 + how and not list(gate.work.iterdir())


def test_out_gets_the_outputs_only_from_the_gate_s_own_folder_also_when_it_is_stopped(versions, recorded, tmp_path):  # noqa: F811
    # Two gates may have one --out: what a run writes and what is compared are each gate's own.
    gate, kept = versions(base="\n__import__('time').sleep(100)\n"), tmp_path / "kept"
    running = subprocess.Popen([sys.executable, gate.repo / "tools" / "cycle_gate.py", "--base", "HEAD", recorded[0], "--out", kept],
                               env={**os.environ, "TMPDIR": str(gate.work)}, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    ended = time.monotonic() + 60
    while not list(gate.work.glob("*/*-head.jsonl")) and time.monotonic() < ended:
        time.sleep(0.05)
    assert list(gate.work.glob("*/*-head.jsonl")) and not list(kept.iterdir())
    running.send_signal(signal.SIGTERM)
    assert running.wait(30) == 128 + signal.SIGTERM and not list(gate.work.iterdir())
    name = recorded[0].name
    assert {f"{name}-head.jsonl", f"{name}-head.jsonl.screen", f"{name}-base.jsonl.screen"} <= {path.name for path in kept.iterdir()}
    assert {stat.S_IMODE(path.stat().st_mode) for path in kept.iterdir()} == {0o600}


def test_an_out_that_cannot_be_written_is_refused_before_anything_is_played(versions, recorded, tmp_path):  # noqa: F811
    kept = tmp_path / "kept"
    kept.mkdir(mode=0o500)
    done = versions()(recorded[0], "--out", kept)
    assert done.returncode == 4 and "--out cannot be written" in done.stderr and "base" not in done.stdout, done.stdout + done.stderr


@pytest.mark.parametrize("held", ["base.jsonl", "base.jsonl.screen", "head.jsonl", "head.jsonl.screen"])
def test_an_out_that_holds_a_name_of_this_gate_is_refused_before_anything_is_played(versions, recorded, tmp_path, held):  # noqa: F811
    other = shutil.copytree(recorded[0], tmp_path / "other")
    kept, name = tmp_path / "kept", f"other-{held}"   # of the second recording
    kept.mkdir()
    (kept / name).write_text("of another gate")
    done = versions()(recorded[0], other, "--out", kept)
    assert done.returncode == 4 and f"--out already holds {name}: give another folder" in done.stderr, done.stdout + done.stderr
    assert "base" not in done.stdout and str(kept) not in done.stderr
    assert [path.name for path in kept.iterdir()] == [name] and (kept / name).read_text() == "of another gate"


# The head fails only once the base has made its output: the gate stops the base as soon as the head has failed, and
# there would be nothing of it to copy. The wait gives up after 30 s.
FAILS_AFTER_THE_BASE_HAS_BEGUN = """
import os, sys, time
_base, _until = sys.argv[sys.argv.index('--out') + 1].replace('-head.', '-base.'), time.monotonic() + 30
while not os.path.exists(_base) and time.monotonic() < _until: time.sleep(0.05)
raise SystemExit(7)
"""


@pytest.mark.parametrize("more, code, why", [("", 0, ""), (FAILS_AFTER_THE_BASE_HAS_BEGUN, 4, "the head run failed (exit 7)")], ids=["verdict", "refusal"])
def test_a_file_another_gate_put_in_out_meanwhile_is_left_to_it(versions, recorded, tmp_path, more, code, why):  # noqa: F811
    kept, name = tmp_path / "kept", recorded[0].name
    theirs = [kept / f"{name}-base.jsonl", kept / f"{name}-head.jsonl.screen"]
    first = "".join(f"\nopen({str(path)!r}, 'w').write('theirs')" for path in theirs)
    done = versions(head=first + more)(recorded[0], "--ticks", 12, "--out", kept)
    assert done.returncode == code and why in done.stderr, done.stdout + done.stderr
    for path in theirs:
        assert path.read_text() == "theirs" and f"{path.name} could not be written" in done.stderr
    assert str(kept) not in done.stderr and (kept / f"{name}-base.jsonl.screen").exists()


def test_a_copy_that_fails_half_way_leaves_no_part_of_it(tmp_path, monkeypatch, capsys):
    def half(f, to):
        to.write(f.read(2))
        raise OSError(28, "full")
    (tmp_path / "kept").mkdir()
    (tmp_path / "out").write_text("output")
    monkeypatch.setattr(cycle_gate.shutil, "copyfileobj", half)
    cycle_gate._export([str(tmp_path / "out")], str(tmp_path / "kept"))
    assert not list((tmp_path / "kept").iterdir()) and "out could not be written" in capsys.readouterr().err


@pytest.mark.parametrize("swap", [lambda kept, other: kept.symlink_to(other), lambda kept, other: kept.write_text("theirs")], ids=["link", "file"])
def test_a_failed_copy_removes_only_the_file_it_made(tmp_path, monkeypatch, swap):
    kept, other = tmp_path / "kept" / "out", tmp_path / "other"

    def swapped(_f, _to):
        kept.unlink()
        swap(kept, other)
        raise OSError(28, "full")
    kept.parent.mkdir()
    other.write_text("unrelated")
    (tmp_path / "out").write_text("output")
    monkeypatch.setattr(cycle_gate.shutil, "copyfileobj", swapped)
    cycle_gate._export([str(tmp_path / "out")], str(kept.parent))
    assert other.read_text() == "unrelated" and (os.readlink(kept) == str(other) if kept.is_symlink() else kept.read_text() == "theirs")


def test_a_failed_copy_looks_whose_the_file_is_while_its_own_is_open(tmp_path, monkeypatch):
    """Once it is closed, another's file at that name may have been given its inode number."""
    fds, lstat = [], os.lstat

    def fails(_f, to):
        fds.append(to.fileno())
        raise OSError(28, "full")

    def looked(path):
        os.fstat(fds[0])   # an OSError when closed, and then the part is left there
        return lstat(path)
    (tmp_path / "kept").mkdir()
    (tmp_path / "out").write_text("output")
    monkeypatch.setattr(cycle_gate.shutil, "copyfileobj", fails)
    monkeypatch.setattr(cycle_gate.os, "lstat", looked)
    cycle_gate._export([str(tmp_path / "out")], str(tmp_path / "kept"))
    monkeypatch.undo()
    assert not list((tmp_path / "kept").iterdir())
    with pytest.raises(OSError):
        os.fstat(fds[0])   # closed in the end


@pytest.mark.parametrize("args", [(), ("--restart-at", 30)], ids=["whole", "restart"])
def test_a_recording_that_changes_while_it_is_compared_gives_no_verdict(versions, recorded, tmp_path, args):  # noqa: F811
    # A torn write at its end, as a recorder at work leaves for a moment.
    recording = shutil.copytree(recorded[0], tmp_path / "growing")
    last = sorted(recording.glob("*.jsonl.*"))[-1]
    done = versions(head=f"\nopen({str(last)!r}, 'ab').write(open({str(last)!r}, 'rb').read(30))\n")(recording, *args)
    assert done.returncode == 4 and "NO VERDICT: the recording changed while it was compared" in done.stderr, done.stdout + done.stderr
    assert "Nothing published differs" not in done.stdout


@pytest.mark.parametrize("change", ["open({!r}, 'w').close()", "import os; os.symlink('nowhere', {!r})"], ids=["file", "link to nothing"])
def test_a_run_that_fails_is_named_also_when_the_recording_changed(versions, recorded, tmp_path, change):  # noqa: F811
    recording = shutil.copytree(recorded[0], tmp_path / "growing")
    done = versions(head=f"\n{change.format(str(recording / 'new.jsonl.zst'))}\nraise SystemExit(7)\n")(recording)
    # The base run reads the recording at the same time: it may meet the new file, and be the one that failed first.
    failed = "the head run failed (exit 7)" in done.stderr or "the base run failed (exit 1)" in done.stderr
    assert done.returncode == 4 and failed and "the recording changed" in done.stderr, done.stderr


def test_a_file_no_run_reads_is_no_change_of_the_recording(versions, recorded, tmp_path):  # noqa: F811
    recording = shutil.copytree(recorded[0], tmp_path / "noted")
    (recording / "gone").symlink_to(tmp_path / "nowhere")
    done = versions(head=f"\nopen({str(recording / 'notes.txt')!r}, 'a').write('mine')\n")(recording)
    assert done.returncode == 0, done.stdout + done.stderr


def test_two_recordings_in_one_command(versions, recorded, tmp_path):  # noqa: F811
    other = shutil.copytree(recorded[0], tmp_path / "other")
    done = versions(head=_each_cycle("hass.states.get('sensor.x')"))(recorded[0], other)
    assert done.returncode == 2 and done.stdout.count("NEW unanswered") == 2, done.stdout + done.stderr


def test_the_worst_of_two_recordings_counts_and_a_pattern_used_in_either_is_used(versions, recorded, tmp_path):  # noqa: F811
    # The second recording ends before the head's late event, so the two disagree.
    short = _rewritten(recorded[0], tmp_path / "short", lambda line: None if (line.get("i") or 0) > 30 else line)
    gate = versions(head=_each_cycle("""hass.states.get('sensor.x')
    if hass.clock.t > 1_800_000_200: hass.bus.async_fire('sextant_late')"""))
    assert gate(short).returncode == 2
    for order in ((recorded[0], short), (short, recorded[0])):
        done = gate(*order)
        assert done.returncode == 1, done.stdout + done.stderr
        done = gate(*order, "--allow", "event sextant_late", "--allow", "untapped states.get sensor.x")
        assert done.returncode == 0 and "UNUSED" not in done.stdout, done.stdout + done.stderr


def test_a_pass_says_how_much_was_excused(versions, recorded):  # noqa: F811
    allow = [word for kind in ("state", "entity", "signal", "save") for word in ("--allow", f"{kind} *")]
    done = versions()(recorded[0], *allow)
    assert done.returncode == 0, done.stdout + done.stderr
    excused = sum(line["k"] in ("state", "entity", "signal", "save") for line in recorded[1]) * 2
    assert f"Nothing published differs apart from {excused} excused lines: exit 0" in done.stdout, done.stdout
    assert "says nothing about: event, issue, call\n" in done.stdout


def test_the_kept_outputs_of_two_recordings_need_two_names(versions, recorded, tmp_path):  # noqa: F811
    other = shutil.copytree(recorded[0], tmp_path / "other" / recorded[0].name)
    done = versions()(recorded[0], other, "--out", tmp_path / "kept")
    assert done.returncode == 4 and "same name" in done.stderr


@pytest.mark.parametrize("there", [False, True])
def test_ticks_and_out(versions, recorded, tmp_path, there):  # noqa: F811
    names = [f"{recorded[0].name}-{side}.jsonl{screen}" for side in ("base", "head") for screen in ("", ".screen")]
    if there:   # a folder of the user's own, with something else in it
        (tmp_path / "kept").mkdir()
        (tmp_path / "kept" / "notes").touch(mode=0o600)
        names.append("notes")
    umask = os.umask(0)
    try:
        done = versions()(recorded[0], "--ticks", "12", "--out", tmp_path / "kept")
    finally:
        os.umask(umask)
    assert done.returncode == 0 and done.stdout.count(": 12 ticks, ") == 2, done.stdout + done.stderr
    assert there or stat.S_IMODE((tmp_path / "kept").stat().st_mode) == 0o700
    assert {path.name: stat.S_IMODE(path.stat().st_mode) for path in (tmp_path / "kept").iterdir()} == dict.fromkeys(names, 0o600)
    base, head = (tmp_path / "kept" / f"{recorded[0].name}-{side}.jsonl" for side in ("base", "head"))
    assert base.read_bytes() == head.read_bytes() != b"" and stat.S_IMODE(base.stat().st_mode) == 0o600


def test_a_wrong_command_is_not_exit_2(versions, recorded):  # noqa: F811
    gate = versions()
    for args, against in (((), ()), (("--allow", "sensor.phone"), ("--base", "HEAD")), (("--allow", "state x"), ("--self",)),
                          ((), ("--base", "no-such-branch")), (("--ticks", "-1"), ("--self",))):
        done = gate(recorded[0], *args, against=against)
        assert done.returncode == 4 and done.stderr.startswith("cycle_gate: "), done.stderr


# --- the comparison alone, on outputs made up here --- #


def _compare(folder, base, head, *allow):
    for name, lines in (("base", base), ("head", head)):
        (folder / name).write_text("".join(json.dumps(line) + "\n" for line in lines))
    return cycle_gate.Comparison([folder / "base", folder / "head"], [cycle_gate._pattern(text) for text in allow])


def _state(i, entity, value="on"):
    return {"i": i, "k": "state", "e": entity, "state": value}


def test_the_ticks_are_lined_up_whatever_either_side_leaves_out(tmp_path):
    same = [_state(1, "sensor.a"), _state(9, "sensor.a")]
    found = _compare(tmp_path, [same[0], _state(3, "sensor.b"), same[1]], [same[0], _state(5, "sensor.c"), same[1]])
    assert [(sign, line["i"]) for sign, line, _text in found.differ.first] == [("-", 3), ("+", 5)] and found.code() == 1


def test_the_same_lines_in_another_order_or_number_differ(tmp_path):
    a, b = _state(1, "sensor.a"), _state(1, "sensor.b")
    assert [sign for sign, *_rest in _compare(tmp_path, [a, b], [b, a]).differ.first] == ["~"]
    many = list(_compare(tmp_path, [], [_state(n, "sensor.a") for n in range(25)]).text(False))
    assert many[-21] == "  the first 20:" and many[-22] == "  25 x + state sensor"
    assert _compare(tmp_path, [a, b], [a, a, b]).differ.sorts == {"+ state sensor": 1}


def test_the_help_says_what_the_key_of_every_kind_is():
    said = _python(ROOT / "tools" / "cycle_gate.py", "--help").stdout
    assert not [kind for kind in cycle_gate.SUBJECT if kind not in ("error", "unknown") and f" {kind} <" not in said]


def test_the_key_of_every_kind_and_what_the_screen_gets_of_it():
    keys = {
        "state sensor.robin_room": ({"k": "state", "e": "sensor.robin_room"}, "state sensor"),
        "entity sensor.robin_room": ({"k": "entity", "op": "add", "e": "sensor.robin_room"}, "entity sensor"),
        "event sextant_moved": ({"k": "event", "ev": "sextant_moved", "d": {}}, "event sextant_moved"),
        "call notify.robins_phone": ({"k": "call", "domain": "notify", "service": "robins_phone", "d": {}}, "call notify"),
        "issue dead_robin": ({"k": "issue", "op": "create", "id": "dead_robin"}, "issue"),
        "signal sextant_update": ({"k": "signal", "n": "sextant_update", "sha": ""}, "signal sextant_update"),
        "save sextant": ({"k": "save", "key": "sextant", "sha": ""}, "save sextant"),
        "miss state person.robin": ({"k": "miss", "n": "state", "a": ["person.robin"]}, "miss state"),
        'miss history person.robin 24.0 ["a","b"]': ({"k": "miss", "n": "history", "a": ["person.robin", 24.0, ["a", "b"]]}, "miss history"),
        "borrowed state person.robin": ({"k": "borrowed", "n": "state", "a": ["person.robin"], "asks": 2}, "borrowed state"),
        "miss history ('robin', [1])": ({"k": "miss", "n": "history", "a": "('robin', [1])"}, "miss history"),
        "untapped states.get person.robin": ({"k": "untapped", "what": "states.get person.robin"}, "untapped states.get"),
        "untapped position history": ({"k": "untapped", "what": "position history", "n": 0}, "untapped position history"),
        "unknown registry.has": ({"k": "unknown", "n": "registry.has", "asks": 3}, "unknown registry.has"),
        "absent robot": ({"k": "error", "where": "robot", "what": "this code has no push of that name"}, "absent robot"),
        "error cycle": ({"k": "error", "where": "cycle", "what": "robin"}, "error cycle"),
    }
    assert {cycle_gate._kind(line) for line, _shown in keys.values()} == set(cycle_gate.SUBJECT)
    for key, (line, shown) in keys.items():
        assert (cycle_gate._key(line), cycle_gate._nameless(line)) == (key, shown)


def test_a_pattern_is_the_whole_key_with_only_a_star_special(tmp_path):
    base = [_state(1, "sensor.a"), _state(1, "sensor.ab"), {"i": 1, "k": "miss", "n": "history", "a": [["a"]]}]
    excused = lambda *allow: _compare(tmp_path, base, [], *allow).excused  # noqa: E731
    assert excused("state sensor.a", "state sensor.a*", "state sensorxa", 'miss history ["a"]') == {
        "state sensor.a": [1, 0], "state sensor.a*": [2, 0], "state sensorxa": [0, 0], 'miss history ["a"]': [1, 0]}
    for wrong in ("*", "stat* sensor.a", "error cycle", "unknown registry.has", "state", "state "):
        with pytest.raises(argparse.ArgumentTypeError):
            cycle_gate._pattern(wrong)


def test_what_is_asked_around_the_recording_is_new_only_if_the_base_never_asked_it(tmp_path):
    def asked(what, i, n):   # as the stand-in writes it: the first ask, and the count at the end
        return [{"i": i, "k": "untapped", "what": f"states.get {what}"}, {"i": None, "k": "untapped", "what": f"states.get {what}", "n": n}]
    for base, head in ((asked("x", 1, 3), asked("x", 1, 5)), (asked("x", 1, 5), asked("x", 1, 3)), (asked("x", 4, 1), asked("x", 2, 1))):
        found = _compare(tmp_path, base, head)
        assert found.code() == 0 and not found.new and not found.gone, "how often, and when first"
        assert cycle_gate.Comparison([tmp_path / "base", tmp_path / "head"], strict=True).code() == 1
    found = _compare(tmp_path, asked("x", 1, 3), asked("y", 2, 3))
    assert found.code() == 2 and [(sign, line["i"]) for sign, line, _text in found.new.first] == [("+", 2)], "once, with the tick that asked"
    assert len(found.gone) == 1 and _compare(tmp_path, asked("x", 1, 3), []).code() == 0


def test_a_reader_the_recording_never_knew_is_no_failure_and_no_question(tmp_path):
    unknown = [{"i": None, "k": "unknown", "n": "registry.has", "asks": 3}]
    for base, head in (([], unknown), (unknown, []), (unknown, [{**unknown[0], "asks": 9}])):
        found = _compare(tmp_path, base, head)
        assert found.code() == 0 and not found.new and not found.gone
        assert found.beside() == ["NOT COMPARED: this recording is older than registry.has; what depends on it is not proven."]
    assert _compare(tmp_path, [], []).beside() == []


def test_what_is_asked_around_the_recording_more_often_is_said_beside_the_verdict(tmp_path):
    def asked(**counts):
        return [{"i": None, "k": "untapped", "what": what.replace("__", ".").replace("_of_", " "), "n": n} for what, n in counts.items()]
    base = asked(states__get_of_robin=3, states__get_of_tom=9, entity_registry__entities=5)
    more = _compare(tmp_path, base, asked(states__get_of_robin=8, states__get_of_tom=1, entity_registry__entities=7))
    assert more.code() == 0 and more.beside() == [
        "ASKED MORE OFTEN around the recording (not a failure): untapped entity_registry.entities, 5 on the base, 7 on this checkout",
        "ASKED MORE OFTEN around the recording (not a failure): untapped states.get, 3 on the base, 8 on this checkout"], "less often of one thing hides nothing"
    assert _compare(tmp_path, base, base).beside() == [] and _compare(tmp_path, base, asked(states__get_of_robin=1)).beside() == []
    assert _compare(tmp_path, base, [*base, *asked(states__get_of_ann=4)]).beside() == [], "a new question: that is said as one, and fails"
    assert _compare(tmp_path, base, asked(states__get_of_robin=8), "untapped states.get robin").beside() == []


def test_another_look_into_a_table_already_asked_is_said_with_the_verdict(versions, recorded):  # noqa: F811
    done = versions(head=_each_cycle("er_mod = __import__('homeassistant.helpers.entity_registry', fromlist=['x']); er_mod.async_get(hass).entities.get('sensor.x')"))(recorded[0])
    assert done.returncode == 0, done.stdout + done.stderr
    assert done.stdout.splitlines()[-2].startswith("ASKED MORE OFTEN around the recording (not a failure): untapped entity_registry.entities, ")


@pytest.mark.parametrize("kind", ["miss", "borrowed"])
def test_how_often_a_question_was_asked_is_no_difference_but_against_itself(tmp_path, kind):
    def asked(n):
        return [{"i": 1, "k": kind, "n": "state", "a": ["x"], "asks": n}]
    found = _compare(tmp_path, asked(1), asked(7))
    assert found.code() == 0 and not found.new and not found.gone
    assert cycle_gate.Comparison([tmp_path / "base", tmp_path / "head"], strict=True).code() == 1, "a run that is not repeatable"


def test_against_itself_a_question_has_to_be_the_same_too(tmp_path):
    found = _compare(tmp_path, [{"i": 1, "k": "miss", "n": "state", "a": ["x"]}], [])
    assert found.code() == 0
    assert cycle_gate.Comparison([tmp_path / "base", tmp_path / "head"], strict=True).code() == 1


def test_what_a_run_says_of_itself_is_nothing_published(tmp_path):
    def said(n):
        return [{"i": None, "k": "damage", "what": "0003.jsonl.zst", "lines": 7, "last": True}, {"i": None, "k": "from", "n": 40}, _state(1, "sensor.a"),
                {"i": None, "k": "warned", "what": "%s is late", "n": n}, {"i": None, "k": "untapped", "what": "states.get", "n": 0}]
    found = _compare(tmp_path, said(1), said(2))
    assert found.code() == 0 and found.kinds == {"state": 2}
    assert [line["what"] for line in found.damage.values()] == ["0003.jsonl.zst"]
    assert "WARNINGS of the engine (not a failure): '%s is late', 1 on the base, 2 on this checkout" in found.beside()
    with pytest.raises(argparse.ArgumentTypeError):
        cycle_gate._pattern("damage *")


def test_ticks_out_of_order_are_not_compared(tmp_path):
    with pytest.raises(ValueError):
        _compare(tmp_path, [_state(2, "sensor.a"), _state(1, "sensor.a")], [])


def test_the_gate_fails_when_the_head_restores_less_than_the_base(versions, recorded):  # noqa: F811
    def without_the_rooms(text):
        assert text.count('in back["zone"].items():') == 1
        return text.replace('in back["zone"].items():', "in ():")
    gate = versions(head=without_the_rooms)
    whole = gate(recorded[0])
    assert whole.returncode == 0, "the start of the recording restores nothing: " + whole.stdout + whole.stderr
    done = gate(recorded[0], "--restart-at", 40)
    assert done.returncode == 1, done.stdout + done.stderr
    assert "state sensor" in done.stdout and "RESTARTED at tick 40" in done.stdout


@pytest.mark.parametrize("against", [("--base", "HEAD"), ("--self",)])
def test_a_restart_of_the_same_code_passes_and_its_stores_are_not_kept(versions, recorded, tmp_path, against):  # noqa: F811
    done = versions()(recorded[0], "--restart-at", 40, "--ticks", 50, "--out", tmp_path / "kept", against=against)
    assert done.returncode == 0, done.stdout + done.stderr
    assert sorted(path.name.removeprefix(recorded[0].name) for path in (tmp_path / "kept").iterdir()) == [
        "-base.jsonl", "-base.jsonl.screen", "-head.jsonl", "-head.jsonl.screen"]


@pytest.mark.parametrize("base, args, why", [
    ("", (100000,), "ends before"),
    ("", (3,), "nothing to restore"),
    ("\nCONTRACT = 99\n", (40,), "was refused"),
])
def test_a_restart_that_was_not_played_gives_no_verdict(versions, recorded, base, args, why):  # noqa: F811
    done = versions(base, module="world")(recorded[0], "--restart-at", *args)   # the fixture sees that no store is left
    assert done.returncode == 4 and "NO VERDICT" in done.stderr and why in done.stdout + done.stderr, done.stdout + done.stderr


def test_a_restart_after_the_last_tick_played_is_a_wrong_command(versions, recorded):  # noqa: F811
    done = versions()(recorded[0], "--restart-at", 40, "--ticks", 39)
    assert done.returncode == 4 and "--ticks" in done.stderr


NO_WINDOW = "\nTUNING_SPEC['restore_state_secs'] = (0.0, float, 0.0, 86400.0)\n"


def test_a_save_too_old_for_the_base_s_own_window_gives_no_verdict(versions, recorded):  # noqa: F811
    done = versions(base=NO_WINDOW, head=NO_WINDOW)(recorded[0], "--restart-at", 40, "--ticks", 50)
    assert done.returncode == 4 and "did not get back all" in done.stdout and "NO VERDICT" in done.stderr, done.stdout + done.stderr


def test_a_recording_that_stood_still_before_the_restart_gives_no_verdict(versions, recorded, tmp_path):  # noqa: F811
    ticks = 0

    def an_hour_later(line):
        nonlocal ticks
        ticks += line["k"] in ("tick", "push")
        return {**line, "t": line["t"] + 3600, "m": line["m"] + 3600} if line["k"] in ("tick", "push") and ticks >= 40 else line
    done = versions()(_rewritten(recorded[0], tmp_path / "gap", an_hour_later), "--restart-at", 40, "--ticks", 50)
    assert done.returncode == 4 and "did not get back all" in done.stdout, done.stdout + done.stderr


def test_a_head_whose_window_is_shorter_fails(versions, recorded):  # noqa: F811
    done = versions(head=NO_WINDOW)(recorded[0], "--restart-at", 40)
    assert done.returncode == 1, done.stdout + done.stderr


def _saves(change):
    """The engine's snapshot, with `change` made to what it is about to save."""
    return f"""
_snapshot = snapshot
def snapshot(*args, **named):
    out = _snapshot(*args, **named)
    {change}
    return out
"""


def test_a_save_without_things_gives_no_verdict(versions, recorded):  # noqa: F811
    done = versions(base=_saves("out['things'] = {}"), module="runtime")(recorded[0], "--restart-at", 40, "--ticks", 50)
    assert done.returncode == 4 and "holds no things" in done.stderr, done.stdout + done.stderr


def test_what_was_saved_is_counted_by_group_and_an_empty_one_is_said(versions, recorded):  # noqa: F811
    same = _saves("out.update(new_group={}, doors={'seen': {'binary_sensor.secret_door': ['on', 1.0, False]}, 'in': {}, 'out': {}})")
    done = versions(base=same, head=same, module="runtime")(recorded[0], "--restart-at", 40, "--ticks", 50)
    assert done.returncode == 0, done.stdout + done.stderr
    (saved,) = [line for line in done.stdout.splitlines() if line.startswith("SAVED")]
    (untested,) = [line for line in done.stdout.splitlines() if line.startswith("NOT TESTED")]
    assert "doors.seen 1" in saved and "things.zone " in saved and "things.kf " in saved
    assert all(name in untested for name in ("new_group", "doors.in", "doors.out")) and "doors.seen" not in untested
    assert "secret_door" not in done.stdout + done.stderr and "phone" not in saved + untested


def test_the_groups_of_a_save_never_say_whose_they_are():
    groups = cycle_gate._groups({"saved_at": 1.0, "things": {"robin": {"kf": {"x": 1}, "zone": {}}, "alex": {"kf": {"x": 1}}},
                                 "people": {"robin": {"arrived": 1.0}}, "sensors": {"bad": {}, "on": {"binary_sensor.den": 1.0}},
                                 "later": {"robin": {}}})
    assert groups == {"things.kf": 2, "things.zone": 0, "people": 1, "sensors.bad": 0, "sensors.on": 1, "later": 0}


def test_an_engine_error_before_the_restart_is_said_with_the_verdict(versions, recorded):  # noqa: F811
    early = _each_cycle("""_more.n = getattr(_more, 'n', 0) + 1
    if _more.n == 5: raise ValueError('Robin')""")
    done = versions(base=early)(recorded[0], "--restart-at", 40, "--ticks", 41)
    assert done.returncode == 0, done.stdout + done.stderr
    assert "ENGINE ERRORS in the base's run up to tick 40" in done.stdout and "Robin" not in done.stdout + done.stderr


def _damaged_before_the_restart(recorded, tmp_path):
    """A copy of the recording with one damaged answer that only a run up to a restart at 40 asks for."""
    recording = shutil.copytree(recorded[0], tmp_path / "rec")
    (path,) = recording.glob("*.jsonl.*")
    texts = unpacked(path).splitlines(keepends=True)
    lines = [json.loads(text) for text in texts]
    reads = {}   # name and arguments -> where its answers are
    for at, line in enumerate(lines):
        if line["k"] == "read":
            reads.setdefault((line["n"], json.dumps(line["a"])), []).append(at)
    # An answer of the first cycles that a later one takes the place of long before the restart.
    broken = next(at for of_one in reads.values() for at, after in zip(of_one, of_one[1:])
                  if lines[at]["n"] == "bermuda.async_get_readings" and 4 < (lines[at]["i"] or 0) < 20 and lines[after]["v"] != {"same": True})
    texts[broken] = texts[broken].replace('"v":{', '"v":{{', 1)
    path.write_bytes((cycle_log.zstd if path.suffix == ".zst" else gzip).compress("".join(texts).encode()))
    return recording


@pytest.mark.parametrize("saved", [True, False], ids=["and saved", "and saved nothing"])
def test_damage_only_the_base_s_run_up_to_the_restart_comes_by_gives_no_verdict(versions, recorded, tmp_path, saved):  # noqa: F811
    recording = _damaged_before_the_restart(recorded, tmp_path)
    gate = versions() if saved else versions(base=_saves("out['things'] = {}"), module="runtime")
    done = gate(recording, "--restart-at", 40, "--ticks", 50)
    assert done.returncode == 4 and "the recording is DAMAGED: an answer of bermuda.async_get_readings" in done.stderr, done.stdout + done.stderr
