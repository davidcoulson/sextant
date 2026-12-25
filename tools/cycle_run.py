"""Play a cycle recording through the whole engine, on a stand-in Home Assistant, and write down all it publishes.

    cycle_run.py <recording> --out <file> [--code <custom_components dir>] [--ticks N] [--set module.NAME=json] [--keep]

Every tick and push of the recording is run again, by its name and in its order, with the clock standing at the
moment it was recorded; what the engine reads through world.py's door is answered from the recording. Two runs of
the same code over the same recording give the same bytes, so two versions of the code can be compared.

The output holds rooms, positions and GPS fixes of real people. It goes only to --out, which only its owner can
read; the screen gets counts. So does the folder the engine writes its own files to, which is deleted at the end
unless --keep.

Exit 0: the run finished. 3: it finished, and the engine logged an error (`error` lines). 2: refused, nothing played.
Run it as the tests are run: Python 3.14, with requirements_test.txt.
"""
from __future__ import annotations

import argparse
import asyncio
import contextlib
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

HERE = Path(__file__).resolve().parent


class Lines:
    """The output: each line with the number of the tick it came from, written as it comes."""

    def __init__(self, path: str, text):
        fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
        os.fchmod(fd, 0o600)   # one that was there before keeps its mode otherwise
        self._f, self._text = os.fdopen(fd, "w", encoding="utf-8"), text
        self.i = None
        self.kinds: Counter = Counter()

    def __call__(self, line: dict) -> None:
        self.kinds[line["k"]] += 1
        self._f.write(self._text({"i": self.i, **line}) + "\n")

    def close(self) -> None:
        self._f.close()


class Refused(Exception):
    """Its text goes to the screen: it never quotes the recording."""


class Source:
    """The recording as world.py asks it, with each readings answer decoded once a tick. They are megabytes, the
    engine asks for them again for every thing, and decoding one takes as long as the rest of a cycle. In the house
    it is handed Bermuda's one cached answer each time too, and may not change it (bermuda_source._plain_readings)."""

    ONCE = ("bermuda.async_get_readings", "bermuda.async_get_readings_by_address")

    def __init__(self, reader):
        self._reader, self._tick, self._held = reader, None, {}

    def answer(self, i, name, args, default):
        if name not in self.ONCE:
            return self._reader.answer(i, name, args, default)
        if i != self._tick:
            self._tick, self._held = i, {}
        if (name, args) not in self._held:
            self._held[name, args] = self._reader.answer(i, name, args, default)
        return self._held[name, args]


def _own_reader():
    """This checkout's cycle_log, as a module of its own: the code under --code may be too old to read the recording."""
    spec = importlib.util.spec_from_file_location("cycle_log_of_the_runner", HERE.parent / "custom_components" / "sextant" / "cycle_log.py")
    module = sys.modules[spec.name] = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module.Reader


def _load_engine(code: str | None) -> None:
    """The engine as the package `sextant`, the way tests/conftest.py loads it, from `code` if that is given."""
    if code:
        if not (Path(code) / "sextant" / "__init__.py").is_file():
            raise Refused(f"--code {code}: no sextant package in it")
        sys.path.insert(0, str(Path(code).resolve()))   # before this checkout's, which conftest has put there
    engine = importlib.import_module("sextant")
    for found in pkgutil.iter_modules(engine.__path__):   # all of them now: the clock is to stand in each from the first tick
        with contextlib.suppress(Exception):   # a platform that does not load shows as a tick the code does not have
            importlib.import_module(f"sextant.{found.name}")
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


async def _play(reader, hass, lines, step, limit) -> dict:
    """Every tick and push in the recording's order. Returns, by name, how many were played and the seconds they took."""
    world, storage = sys.modules["sextant.world"], sys.modules["sextant.storage"]
    world.replay(Source(reader))
    recorded_layout, missed, unknown, done, started, took = None, {}, set(), 0, time.monotonic(), {}
    for line in reader.ticks():
        if done == limit:
            break
        began = time.perf_counter()
        lines.i = line["i"]
        world.current.set(line["i"])
        hass.clock.t, hass.clock.m = line["t"], line["m"]
        # A layout line is the layout as the live engine had it when this tick began. The engine here has made the
        # same one by itself, unless it was saved from outside: from the panel, or by code that has changed since.
        if (layout := reader.layout_at(line["i"])) is not None and layout != recorded_layout:
            recorded_layout = layout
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
        for key, count in reader.misses.items():
            if missed.get(key) != count:
                missed[key] = count
                lines({"k": "miss", "n": key[0], "a": key[1]})
        count, seconds = took.get(line["n"], (0, 0.0))
        took[line["n"]] = count + 1, seconds + time.perf_counter() - began
        done += 1
        if done % 500 == 0:
            print(f"{done} ticks, {time.monotonic() - started:.0f} s, {sum(missed.values())} misses", file=sys.stderr, flush=True)
    lines.i = None
    for what, count in sorted(hass.untapped.items()):
        lines({"k": "untapped", "what": what, "n": count})
    return took


def _run(args) -> tuple:
    """The whole run: (seconds by tick name, misses, lines by kind). One that is refused leaves no output."""
    if not os.path.isfile(os.path.join(args.recording, "header.json")):
        raise Refused(f"{args.recording} is not a recording: it has no header.json")
    reader = _own_reader()(args.recording)
    import cycle_standin  # noqa: PLC0415 - it puts conftest's stubbed Home Assistant in place: not before the seed is right
    config = tempfile.mkdtemp(prefix="cycle_run_")   # private to its owner
    lines = Lines(args.out, cycle_standin.text)
    try:
        hass = cycle_standin.build(config, lines)
        cycle_standin.install(hass, reader.header.get("tz") or "UTC")
        hass.config.latitude, hass.config.longitude = reader.header.get("lat"), reader.header.get("lon")
        _load_engine(args.code)
        contract = getattr(sys.modules["sextant.world"], "CONTRACT", None)
        if reader.header.get("contract") != contract:
            raise Refused(f"The recording is of contract {reader.header.get('contract')} and this code reads contract {contract}: "
                          "they do not shape their answers alike")
        _set(args.set)
        took = asyncio.run(_play(reader, hass, lines, cycle_standin.step, args.ticks))
    except Refused:
        os.unlink(args.out)
        raise
    finally:
        lines.close()
        if args.keep:
            print(f"The engine's own files are in {config}", file=sys.stderr)
        else:
            shutil.rmtree(config, ignore_errors=True)
    return took, sum(reader.misses.values()), lines.kinds


def main() -> int:
    if os.environ.get("PYTHONHASHSEED") != "0":   # the order of a set must not differ from one run to the next
        os.execve(sys.executable, [sys.executable, *sys.orig_argv[1:]], {**os.environ, "PYTHONHASHSEED": "0"})
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording", help="a recording's folder")
    parser.add_argument("--out", required=True, help="where the lines go; private to its owner")
    parser.add_argument("--code", help="the custom_components folder holding the sextant to run (default: this checkout's)")
    parser.add_argument("--ticks", type=int, help="stop after this many ticks and pushes")
    parser.add_argument("--set", action="append", default=[], metavar="module.NAME=json", help="change a constant of the engine before the run")
    parser.add_argument("--keep", action="store_true", help="keep the folder the engine wrote its own files to")
    args = parser.parse_args()

    started = time.monotonic()
    try:
        took, misses, kinds = _run(args)
    except Refused as refused:
        print(f"cycle_run: {refused}", file=sys.stderr)
        return 2
    except Exception as err:  # noqa: BLE001 - its text may quote the recording: only where it happened is said
        at = traceback.extract_tb(err.__traceback__)[-1]
        print(f"cycle_run failed: {type(err).__name__} at {Path(at.filename).name}:{at.lineno}", file=sys.stderr)
        return 1
    # Counts and the names of ticks, nothing of the house.
    print(f"{sum(count for count, _s in took.values())} ticks, {time.monotonic() - started:.0f} s, {misses} misses. Lines: "
          + (", ".join(f"{count} {kind}" for kind, count in sorted(kinds.items())) or "none"), file=sys.stderr)
    print("Seconds: " + ", ".join(f"{name} {count} in {seconds:.1f}" for name, (count, seconds) in sorted(took.items()))
          + f". Most memory: {resource.getrusage(resource.RUSAGE_SELF).ru_maxrss // 1024} MB", file=sys.stderr)
    return 3 if kinds["error"] else 0


if __name__ == "__main__":
    sys.exit(main())
