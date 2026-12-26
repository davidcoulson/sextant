"""Play a cycle recording through the whole engine, on a stand-in Home Assistant, and write down all it publishes.

    cycle_run.py <recording> --out <file> [--code <custom_components dir>] [--ticks N] [--set module.NAME=json] [--keep]
                 [--dump-stores <new folder>] [--stores <folder> --from N [--must-restore]]

Every tick and push of the recording is run again, by its name and in its order, with the clock standing at the
moment it was recorded. What the engine reads through world.py's door is answered from the recording, but for the
states it has itself written in this run (see Source). Two runs of the same code over the same recording give the
same bytes, so two versions of the code can be compared.

Only the ticks and pushes are played. What Home Assistant's setup of Sextant does outside them never happens here:
nothing listens for config entries changing, Bermuda and the add-ons are not checked (so no Repairs of theirs), there
is no add-on interface object (no after-cycle callback runs), the robot timer sends no push of its own, and the
cycle interval is the default, not the configured one.

A restart in the middle is two runs. The first, with --ticks N-1 --dump-stores, writes down what the engine had last saved
under each store key, a file each. The second, with --stores and --from N, starts from those files: it plays what the
recording holds before its first `cycle` (the engine's start, and what arrived meanwhile), all of it at tick N's moment,
and goes on with tick N. N counts the ticks and pushes of the recording from 1, as --ticks does then too. The lines
before N are read all the same, so from tick N on a question gets the answer it gets in a full run, and one of the start
gets what the house had by then. But a store there is a file for is the run's own from the start on, whenever it is read:
what was saved, by the first run or since, and never what the recording says. Any other store is as the recording has it.
With --must-restore the run is refused when the engine did not get back all of its saved state (_watch_restore).
A real restart does more than this one:
- Home Assistant's clean stop saves the state once more. Here the last save is up to a minute old, as after a crash.
- It is down for a while. Here tick N comes at its own time.
- What an entity restores itself (world.last_state), and a state of the engine's own that it reads before it has written
  it again, are what the recording has of them, not what the first run last wrote.
- A store changed from outside (a truth mark set on the pages) is not in the files. Only the layout is.

The output is a JSON object a line, `i` the number of its tick and `k` its kind. What the engine published: `state`,
`entity` (made, changed or removed, with what Home Assistant keeps of it beside its state: its unique id, unit, device
and the like), `event`, `call`, `issue`, `signal` and `save`. What went wrong: `error`. And what it asked and the recording did
not answer for that tick: `miss` (it went on with a default) and `borrowed` (it got what a tick still at work read later:
cycle_log.Reader.answer), one line for each question in a tick, with `asks`, how often it was asked there. They stand
at the end of the tick, sorted, the misses first. `unknown` is a reader newer than the recording, which was answered with its
default: a line for each at the end of the run, with its `asks`. `untapped` is what it asked of Home Assistant around the recording: a
line the first time, and one with the count `n` at the end of the run. Two are there in every run, with `n` 0: they are
what a replay never has (NOT_PLAYED). `warned`, at the end too, is a warning the engine logged, `n` times, by the text in the
code and without its values: often an error it caught.
Two kinds stand before the first tick. `damage` is what the recording has lost: a file cut short, or ticks that are not
there (and later, in its tick, an answer that cannot be parsed). It is on the screen too. An hour without a file is no loss
by itself. A last file that is gone cannot be seen: nothing in a recording says how many there were. `from` is the number of
the tick a restart began at.

Some reads of the entity and device registries stay `untapped` on purpose:
- The device of a room's sensor (binary_sensor._device), asked again and again by link_room_areas: it only leads to an
  area set in the registry. That it is asked so often is the replay's doing, where the device never appears.
- The device a sensor hangs under (sensor.find_bermuda_via_device, and a robot's): it is not published, and the answer
  would be a device id, which no recording may hold.
- What tidies the registry and tells the engine nothing: the renames, the clean-up and the stale sweep in sensor.py,
  prune_person_sensors, prune_person_trackers, and the orphans removed in binary_sensor.py and switch.py.
- sensor.prune_sensors_for_untracked, which can reach the output, though rarely: the leftover states of a thing that is
  no longer tracked are removed, as `entity` lines. Its answer names such things, whose ids the recorder's scrubber may
  never have learned. So a replay does not show those lines.

And what people do on the pages during a recording is not recorded: a Force Occupied switch, Release, location pins
changed, the Wi-Fi heat map cleared. They change the engine's memory outside every tick, and a replay goes on without
them. Only a change of the layout is there, in the recording's layout lines.

The output holds rooms, positions and GPS fixes of real people, and so do the dumped stores. They go only to --out and to
the folder of --dump-stores, which only their owner can read; the screen gets counts. The folder the engine writes its
own files to is as private, and is deleted at the end unless --keep.

Exit 0: the run finished. 3: it finished, and there are `error` lines. 2: refused; what was at --out before is still there. 1: the
run failed, and --out holds what it had written by then.
Run it as the tests are run: Python 3.14, with requirements_test.txt.
"""
from __future__ import annotations

import argparse
import asyncio
import copy
import importlib
import importlib.util
import json
import os
import pkgutil
import resource
import shutil
import sys
import tempfile
import time
import traceback
from collections import Counter
from pathlib import Path
from urllib.parse import quote, unquote

HERE = Path(__file__).resolve().parent
# What the live engine has around world.py's door that nobody asks for in words, so no ask can show it: every run says it.
NOT_PLAYED = {
    "position history": "not restored in a replay, which begins with none: since when a thing is where it is, and when it was last seen",
    "entity enabled": "what the class says by default stands in for what the user switched on or off, as for the self-test's sensor",
}

# The door's readers that answer with a whole store, and its key.
STORES = {
    "store.layout": "sextant", "store.truth": "sextant_truth", "store.fp_gains": "sextant_fingerprint_gains",
    "store.fp_refs": "sextant_fingerprint_refs", "store.wifi_heat": "sextant_wifi_heat", "store.habits": "sextant_habits",
    "store.runtime": "sextant_runtime",
}


def untapped_kind(what: str) -> str:
    """What was asked, without its arguments: they may name the house."""
    return what if what in NOT_PLAYED else what.partition(" ")[0]


class Lines:
    """The output: each line with the number of the tick it came from, written as it comes. It takes its place at `path`
    once `settle` is called: a run may still be refused after its first lines, and then what was there before stays."""

    def __init__(self, path: str, text):
        self._path, self._new = path, f"{path}.new"
        fd = os.open(self._new, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)   # one that was there before keeps its mode otherwise
        self._f, self._text = os.fdopen(fd, "w", encoding="utf-8"), text
        self.i = None
        self.kinds: Counter = Counter()

    def __call__(self, line: dict) -> None:
        self.kinds[line["k"]] += 1
        self._f.write(self._text({"i": self.i, **line}) + "\n")

    def settle(self) -> None:
        if self._new:
            os.replace(self._new, self._path)
            self._new = None

    def close(self, refused: bool) -> None:
        self._f.close()
        if not refused:
            self.settle()
        elif self._new:
            os.unlink(self._new)


class Refused(Exception):
    """Its text goes to the screen: it never quotes the recording."""


def dump_stores(folder, stores) -> None:
    """A file for each store, `folder` and all in it for their owner only."""
    os.makedirs(folder, exist_ok=True)
    os.chmod(folder, 0o700)
    written = []
    try:
        for key, data in stores.items():
            # Quoted, a key is one file's name whatever is in it, and can be read back from it.
            path = os.path.join(folder, f"{quote(key, safe='')}.json")
            fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            written.append(path)
            with os.fdopen(fd, "w", encoding="utf-8") as f:
                json.dump(data, f)
    except BaseException:
        for path in written:   # half of the stores would be restored as if they were all
            os.unlink(path)
        raise


def saved_stores(folder) -> dict:
    """What dump_stores wrote: store key -> its data."""
    return {unquote(path.name.removesuffix(".json")): json.loads(path.read_text(encoding="utf-8")) for path in sorted(Path(folder).glob("*.json"))}


def _plain(st) -> dict:
    """A state as contract 2 records it (world._plain_state)."""
    return {"s": st.state, "a": st.attributes, "lc": st.last_changed.timestamp(), "lu": st.last_updated.timestamp()}


class Source:
    """The recording as world.py asks it, but for three things, and a fourth after a restart: a store the run was seeded
    with is answered with what is in it now.

    The state of what is no text (None, where a thing has no such entity) is what Home Assistant makes of it, mostly
    an error, which the engine catches: a recording holds no line of it, and it is not a miss.

    What this run has itself written to the state machine is the run's own, not the outside world's. A read of such
    an entity is answered as Home Assistant would answer it: with the state the engine last wrote, in the very tick
    that wrote it, where the recording holds what the house had when the tick first asked; and with nothing once the
    run has removed it. Until the run's first write of an entity the recording answers. A list keeps the recorded
    members and their order, each with the run's own state if it has one, but for those the run has removed. That covers
    `state`, `states`, `device_trackers` and `entity_ids`; `zones` holds none of the engine's, and `last_state` is what
    was there before the run.

    And each readings answer is decoded once a tick. They are megabytes, the engine asks for them again for every
    thing, and decoding one takes as long as the rest of a cycle. (Each time counts as an ask all the same.) In the house it is handed Bermuda's one cached
    answer each time too, and may not change it (bermuda_source._plain_readings)."""

    ONCE = ("bermuda.async_get_readings", "bermuda.async_get_readings_by_address")
    # The readers that answer with an entry per entity: where its id is, and the entry for a state of the run's own.
    LISTS = {
        "states": (lambda entry: entry["e"], lambda entry, st: {"e": entry["e"], **_plain(st)}),
        # Of a tracker the recording holds the attributes the Wi-Fi view reads, if it has them.
        "device_trackers": (lambda entry: entry[0], lambda entry, st: (
            entry[0], st.state, {key: st.attributes[key] for key in entry[2] if key in st.attributes})),
        "entity_ids": (lambda entry: entry, lambda entry, st: entry),
    }

    def __init__(self, reader, log, states, stores=None):
        """`log` is the cycle_log module `reader` is of; `states` the stand-in's state machine; `stores` its Store files,
        when they were seeded for a restart: the ones there now are the run's own from here on."""
        self._stores, self._seeded = stores, frozenset(stores or ())
        self._reader, self._log, self._states, self._own = reader, log, states, states.own
        self._tick, self._held = None, {}

    def _as_read(self, name, plain):
        """`plain` as the Reader hands back an answer of the reader `name`: in a recording's types, and made anew."""
        return self._log.decode(json.loads(json.dumps(self._log._encode_answer(name, plain))))

    def answer(self, i, name, args, default):
        if STORES.get(name) in self._seeded:
            return copy.deepcopy(self._stores[STORES[name]])
        if name == "state" and not isinstance(args[0], str):
            # What Home Assistant's states.get does, with no such entity there: most of what is no entity id fails, for
            # it has no lower() or cannot be looked up, and the engine catches that. So the house had no answer to
            # record, and this is no miss.
            return {}.get(args[0]) or {}.get(args[0].lower())
        if name == "state" and args[0] in self._own:
            own = self._own[args[0]]
            return own and self._as_read(name, _plain(own))
        if name in self.ONCE:
            if i != self._tick:
                self._tick, self._held = i, {}
            key, counters = (name, args), (self._reader.misses, self._reader.borrowed)
            if key not in self._held:
                before = [counted[key] for counted in counters]
                answer = self._reader.answer(i, name, args, default)
                self._held[key] = answer, [counted for counted, count in zip(counters, before) if counted[key] != count]
            else:
                for counted in self._held[key][1]:
                    counted[key] += 1
            return self._held[key][0]
        answer = self._reader.answer(i, name, args, default)
        if name in self.LISTS and answer:
            entity, entry_of = self.LISTS[name]
            answer = [self._as_read(name, [entry_of(entry, own)])[0] if (own := self._own.get(entity(entry))) else entry
                      for entry in answer if self._own.get(entity(entry), entry) is not None]
        elif name == "zones":
            self._states.zones = dict(answer)   # a tracker that names one of them has its name for a state
        return answer


def _own_cycle_log():
    """This checkout's cycle_log, as a module of its own: the code under --code may be too old to read the recording."""
    spec = importlib.util.spec_from_file_location("cycle_log_of_the_runner", HERE.parent / "custom_components" / "sextant" / "cycle_log.py")
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def damaged(line: dict) -> str:
    """A `damage` line in words."""
    return (f"DAMAGED: {line['what']}" + ("" if line["lines"] is None else f" was cut short: {line['lines']} lines of it could be read")
            + (". What came after that is NOT COMPARED." if line["last"] else ". All after that may be wrong."))


def _load_engine(code: str | None, lines) -> None:
    """The engine as the package `sextant`, the way tests/conftest.py loads it, from `code` if that is given."""
    if code:
        if not (Path(code) / "sextant" / "__init__.py").is_file():
            raise Refused(f"--code {code}: no sextant package in it")
        sys.path.insert(0, str(Path(code).resolve()))   # before this checkout's, which conftest has put there
    # Compiled from the source as it is now: bytecode beside it may be of an edit of the same size in the same second.
    # Nothing can lie under the null device, so none is read, and none is written.
    kept, sys.pycache_prefix = sys.pycache_prefix, os.devnull
    try:
        engine = importlib.import_module("sextant")
        for found in pkgutil.iter_modules(engine.__path__):   # all of them now: the clock is to stand in each from the first tick
            try:
                importlib.import_module(f"sextant.{found.name}")
            except Exception as err:  # noqa: BLE001 - its text may be anything
                lines({"k": "error", "where": f"import {found.name}", "what": type(err).__name__})
    finally:
        sys.pycache_prefix = kept
    if "sextant.world" not in sys.modules:
        raise Refused("this code has no world.py: it cannot be replayed")


def _set(settings) -> None:
    for setting in settings:
        path, _, value = setting.partition("=")
        module, _, name = path.rpartition(".")
        target = sys.modules.get("sextant" if module == "sextant" else f"sextant.{module}")
        if target is None or not hasattr(target, name):
            raise Refused(f"--set {path}: the engine has no such name (write sextant.NAME, or <module>.NAME)")
        try:
            setattr(target, name, json.loads(value))
        except ValueError:
            raise Refused(f"--set {path}: its value is not JSON") from None


def _watch_restore():
    """Watch what the engine gets back of its saved state. Returns a function that refuses when it was not all of it.

    How old a save may be is the engine's to say, and is not repeated here: its own runtime.restore is asked again as of
    the moment of the save, and has to give the same."""
    # shortcut: a restore whose answer moves with the clock is always refused; compare what it holds when one does.
    runtime = sys.modules["sextant.runtime"]
    restore, whole = runtime.restore, []

    def watched(data, now, *args, **named):
        back = restore(data, now, *args, **named)
        whole.append({**back, "age": None} == {**restore(data, data["saved_at"], *args, **named), "age": None})
        return back

    def check():
        if not whole or not all(whole):
            raise Refused("the engine did not get back all it had saved: the save was too old for it at the restart, or was not read")
    runtime.restore = watched
    return check


def _schedule(reader, limit, restart):
    """Each line to play, and the line at whose moment that is: itself, but for the start that a restart plays again."""
    opening, opened, n = [], False, 0
    for n, line in enumerate(reader.ticks(), 1):
        if n - 1 == limit:
            return
        opened = opened or line["n"] == "cycle"
        if n == restart:
            if not opened:
                raise Refused(f"--from {restart} is before the recording's first cycle")
            if not any(before["n"] == "start" for before in opening):
                raise Refused("this recording does not hold the engine's start: there is nothing to restart with")
            for before in opening:
                yield before, line
        if restart is None or n >= restart:
            yield line, line
        elif not opened:
            opening.append(line)
    if restart is not None and n < restart:
        raise Refused(f"--from {restart}: the recording ends before that")


async def _play(reader, source, hass, lines, step, limit, restart=None, restored=None) -> dict:
    """Every tick and push in the recording's order. Returns, by name, how many were played and the seconds they took.
    `restored` is called once the start of a restart was played."""
    world, storage = sys.modules["sextant.world"], sys.modules["sextant.storage"]
    world.replay(source)
    # The layout the engine's own was last made from. A restart's is in its store already.
    recorded_layout = None if restart is None else copy.deepcopy(dict.get(hass._store_backing, STORES["store.layout"]))
    unknown, unreadable, done, started, took = set(), set(), 0, time.monotonic(), {}
    for lost in reader.damage():
        print(damaged(lost), file=sys.stderr, flush=True)
        lines({"k": "damage", **lost})
    if restart is not None:
        lines({"k": "from", "n": restart})
    asked = {"miss": Counter(), "borrowed": Counter()}   # as the reader's counters stood at the end of the last tick
    for line, at in _schedule(reader, limit, restart):
        if restored and line is at:
            restored()
            restored = None
        if line is at:   # nothing refuses the run from here on
            lines.settle()
        began = time.perf_counter()
        lines.i = line["i"]
        world.current.set(at["i"])
        hass.clock.t, hass.clock.m = at["t"], at["m"]
        # A layout line is the layout as the live engine had it when this tick began. The engine here has made the
        # same one by itself, unless it was saved from outside: from the panel, or by code that has changed since.
        # The start of a restart has the one in its store: like any start, it begins with none. When that is the one the
        # recording has at tick N, what the engine made of it stays.
        if line is at and (layout := reader.layout_at(line["i"])) is not None and layout != recorded_layout:
            recorded_layout = layout
            hass._store_backing[STORES["store.layout"]] = copy.deepcopy(layout)   # on the disk too, for a restart later on
            if layout != storage.get_layout(hass):
                storage._bucket(hass)["layout"] = copy.deepcopy(layout)   # what storage.save_layout does, without the disk
                storage._bump_layout_version(hass)
        function = (world.TICKS if line["k"] == "tick" else world.PUSHES).get(line["n"])
        if function is None:
            if line["n"] not in unknown:   # said once: a recording may hold thousands of them
                unknown.add(line["n"])
                lines({"k": "error", "where": line["n"], "what": f"this code has no {line['k']} of that name"})
        elif line["n"].startswith("platform."):
            await step(hass, line["n"], function, hass, hass.entry, hass.add)
        else:
            # shortcut: a push's keyword arguments would come as one last tuple of pairs; no push has any today.
            await step(hass, line["n"], function, hass, *line.get("a", ()))
        for kind, counted in (("miss", reader.misses), ("borrowed", reader.borrowed)):
            for (name, about), asks in sorted((counted - asked[kind]).items(), key=repr):   # whatever was asked first
                lines({"k": kind, "n": name, "a": about, "asks": asks})
            asked[kind] = counted.copy()
        for name in sorted(reader.unreadable - unreadable):
            unreadable.add(name)
            lines({"k": "damage", "what": f"an answer of {name}", "lines": None, "last": False})
        count, seconds = took.get(line["n"], (0, 0.0))
        took[line["n"]] = count + 1, seconds + time.perf_counter() - began
        done += 1
        if done % 500 == 0:
            print(f"{done} ticks, {time.monotonic() - started:.0f} s, {sum(reader.misses.values())} misses", file=sys.stderr, flush=True)
    lines.i = None
    for name, asks in sorted(reader.unknown.items()):
        lines({"k": "unknown", "n": name, "asks": asks})
    for what, count in sorted({**dict.fromkeys(NOT_PLAYED, 0), **hass.untapped}.items()):
        lines({"k": "untapped", "what": what, "n": count})
    for what, count in sorted(hass.warned.items()):
        lines({"k": "warned", "what": what, "n": count})
    return took


def _run(args) -> tuple:
    """The whole run: (seconds by tick name, (misses, borrowed answers), lines by kind). One that is refused leaves no output."""
    if args.ticks is not None and args.ticks < 0:
        raise Refused("--ticks cannot be below 0")
    if args.restart is not None and args.restart < 1:
        raise Refused("--from counts from 1")
    if not os.path.isfile(os.path.join(args.recording, "header.json")):
        raise Refused(f"{args.recording} is not a recording: it has no header.json")
    if Path(args.out).resolve().is_relative_to(Path(args.recording).resolve()):
        raise Refused("--out is inside the recording")
    if args.dump_stores and os.path.exists(args.dump_stores) and (not os.path.isdir(args.dump_stores) or os.listdir(args.dump_stores)):
        raise Refused("--dump-stores: there is something there already")
    if (args.stores is None) != (args.restart is None):
        raise Refused("--stores and --from go together")
    if None not in (args.restart, args.ticks) and args.ticks < args.restart:
        raise Refused("--ticks ends the run before --from begins it")
    if args.must_restore and args.restart is None:
        raise Refused("--must-restore goes with --stores and --from")
    stores = saved_stores(args.stores) if args.stores else {}
    if args.stores and not stores:
        raise Refused("--stores: no saved store there")
    log = _own_cycle_log()
    reader = log.Reader(args.recording)
    import cycle_standin  # noqa: PLC0415 - it puts conftest's stubbed Home Assistant in place: not before the seed is right
    config = tempfile.mkdtemp(prefix="cycle_run_")   # private to its owner
    lines, refused = Lines(args.out, cycle_standin.text), False
    try:
        hass = cycle_standin.build(config, lines)
        cycle_standin.install(hass, reader.header.get("tz") or "UTC")
        hass.config.latitude, hass.config.longitude = reader.header.get("lat"), reader.header.get("lon")
        _load_engine(args.code, lines)
        contract = getattr(sys.modules["sextant.world"], "CONTRACT", None)
        if reader.header.get("contract") != contract:
            raise Refused(f"The recording is of contract {reader.header.get('contract')} and this code reads contract {contract}: "
                          "they do not shape their answers alike")
        _set(args.set)
        hass._store_backing.update(stores)
        source = Source(reader, log, hass.states, hass._store_backing if stores else None)
        took = asyncio.run(_play(reader, source, hass, lines, cycle_standin.step, args.ticks, args.restart,
                                 _watch_restore() if args.must_restore else None))
        if args.dump_stores:
            dump_stores(args.dump_stores, hass._store_backing)
    except Refused:
        refused = True
        raise
    finally:
        lines.close(refused)
        if args.keep:
            print(f"The engine's own files are in {config}", file=sys.stderr)
        else:
            shutil.rmtree(config, ignore_errors=True)
    return took, (sum(reader.misses.values()), sum(reader.borrowed.values())), lines.kinds


def main() -> int:
    if os.environ.get("PYTHONHASHSEED") != "0":   # the order of a set must not differ from one run to the next
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, "PYTHONHASHSEED": "0"})
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording", help="a recording's folder")
    parser.add_argument("--out", required=True, help="where the lines go; private to its owner")
    parser.add_argument("--code", help="the custom_components folder holding the sextant to run (default: this checkout's)")
    parser.add_argument("--ticks", type=int, help="stop after this many ticks and pushes of the recording")
    parser.add_argument("--set", action="append", default=[], metavar="module.NAME=json", help="change a constant of the engine before the run")
    parser.add_argument("--keep", action="store_true", help="keep the folder the engine wrote its own files to")
    parser.add_argument("--dump-stores", metavar="folder", help="write what the engine had last saved under each store key here, at the end; private to its owner")
    parser.add_argument("--stores", metavar="folder", help="restart from these saved stores (with --from)")
    parser.add_argument("--from", type=int, dest="restart", metavar="N", help="where in the recording to restart (with --stores)")
    parser.add_argument("--must-restore", action="store_true", help="refuse a restart whose engine dropped any of the saved state for its age (it proves no more than that)")
    args = parser.parse_args()

    started = time.monotonic()
    try:
        took, (misses, borrowed), kinds = _run(args)
    except Refused as refused:
        print(f"cycle_run: {refused}", file=sys.stderr)
        return 2
    except Exception as err:  # noqa: BLE001 - its text may quote the recording: only where it happened is said
        at = traceback.extract_tb(err.__traceback__)[-1]
        print(f"cycle_run failed: {type(err).__name__} at {Path(at.filename).name}:{at.lineno}", file=sys.stderr)
        return 1
    # Counts and the names of ticks, nothing of the house.
    print(f"{sum(count for count, _s in took.values())} ticks, {time.monotonic() - started:.0f} s, {misses} misses, {borrowed} borrowed. Lines: "
          + (", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items())) or "none"), file=sys.stderr)
    print("Seconds: " + ", ".join(f"{name} {count} in {seconds:.1f}" for name, (count, seconds) in sorted(took.items()))
          + f". Most memory: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB", file=sys.stderr)
    return 3 if kinds["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
