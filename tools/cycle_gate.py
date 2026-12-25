"""Fail a change to the engine that changes anything it publishes: play a recording through a base version and through
this checkout (cycle_run.py, once each, at the same time) and compare the two outputs line by line.

    cycle_gate.py --base <git ref> <recording>... [--allow <pattern>]... [--ticks N] [--show-values] [--out <folder>]
    cycle_gate.py --self <recording>...

This checkout is played as it stands on the disk, uncommitted changes too, and both sides by this checkout's runner.
--self plays it twice instead, and fails on any difference: a run that is not repeatable can prove nothing.

What is published are the lines of every kind but `miss` and `untapped`, which are the questions a run asked and got
no answer to. Published lines have to be the same, in the same order, tick by tick. Of the questions, one more on this
side fails; one fewer is said, and fails nothing by itself.

--allow leaves the lines whose key matches out of the comparison, on both sides, and says how many there were on each.
A line's key is its kind, a space, and what it is about:
    state <entity id>        entity <entity id>       (made or removed)
    event <event>            call <domain>.<service>  issue <repair's id>
    signal <signal>          save <store key>
    miss <reader> <its arguments, a space between; one that is not text as JSON>
    untapped <what was asked> <its arguments that are text>
A pattern is a whole key, where * stands for any text; its kind is written out. No pattern excuses an `error` line.
    --allow "state sensor.robin_old"    --allow "miss entries.addon sextant_new"
A pattern that excused nothing in any of the recordings fails: take it out of the command.

The outputs hold where real people were. The screen gets each differing line's tick, kind and entity domain or reader;
the lines themselves only with --show-values. The outputs are deleted at the end unless --out names a folder for them.

Exit 0: nothing differs. 1: something published differs, the engine logged an error on either side, or (when nothing
else is wrong) a pattern is unused. 2: this checkout has questions the base does not, and all else is well. 4: no
verdict, because a run was refused, failed or was killed, nothing was published, or the command is wrong.
Run it as the tests are run: Python 3.14, with requirements_test.txt.
"""
from __future__ import annotations

import argparse
import heapq
import itertools
import json
import math
import os
import re
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from pathlib import Path

from cycle_run import HERE, Refused

SIDES = ("base", "head")   # the head is this checkout
QUESTIONS = ("miss", "untapped")
# Kind -> where a line of it says what it is about. A `call` and a `miss` say it in two fields (_key).
SUBJECT = {"state": "e", "entity": "e", "event": "ev", "issue": "id", "signal": "n", "save": "key",
           "untapped": "what", "error": "where", "call": None, "miss": None}
SHOWN = 20


# --- a line --------------------------------------------------------------- #


def _key(line: dict) -> str:
    kind = line["k"]
    if kind == "call":
        about = f"{line['domain']}.{line['service']}"
    elif kind == "miss":   # its arguments are one text when they could not be told apart (cycle_log.Reader._miss)
        args = [line["a"]] if isinstance(line["a"], str) else line["a"]
        about = " ".join([line["n"], *(a if isinstance(a, str) else json.dumps(a, separators=(",", ":")) for a in args)])
    else:
        about = line[SUBJECT[kind]]
    return f"{kind} {about}"


def _nameless(line: dict) -> str:
    """The key without what can name a person, a thing or a room."""
    kind, _, about = _key(line).partition(" ")
    if kind in ("state", "entity", "call"):
        about = about.partition(".")[0]
    elif kind in QUESTIONS:
        about = about.partition(" ")[0]
    elif kind == "issue":
        return kind
    return f"{kind} {about}"


def _pattern(text: str):
    kind, _, about = text.partition(" ")
    if kind not in SUBJECT or kind == "error" or not about:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a kind ({', '.join(k for k in SUBJECT if k != 'error')}), a space, and what the line is about")
    return text, re.compile(".*".join(map(re.escape, text.split("*"))), re.DOTALL)


# --- the comparison ------------------------------------------------------- #


def _tick(line: dict) -> float:
    """Its tick. Outside them are what the engine says as it is loaded, and the counts at the end."""
    return line["i"] if line["i"] is not None else math.inf if line["k"] == "untapped" else -1


def _by_tick(path, side: int):
    """(tick, side, its lines), a tick at a time."""
    with open(path, encoding="utf-8") as f:
        last = -math.inf
        for tick, lines in itertools.groupby(((json.loads(text), text.rstrip("\n")) for text in f), lambda pair: _tick(pair[0])):
            if tick <= last:
                raise ValueError("the ticks of a run are not in order")
            last = tick
            yield tick, side, list(lines)


class Found:
    """Lines one side has and the other has not: the first of them, and how many of each sort."""

    def __init__(self):
        self.first, self.sorts = [], Counter()

    def add(self, sign: str, line: dict, text: str, n: int = 1) -> None:
        self.sorts[f"{sign} {_nameless(line)}"] += n
        if len(self.first) < SHOWN:
            self.first.append((sign, line, text))

    def __len__(self) -> int:
        return self.sorts.total()


class Comparison:
    """Two outputs held against each other, a tick of each in memory at a time. `patterns` as _pattern makes them;
    with `strict` a question has to be the same as anything else."""

    def __init__(self, outputs, patterns=(), strict: bool = False):
        self.kinds, self.errors = Counter(), Counter()
        self.differ, self.new, self.gone = Found(), Found(), Found()
        self.excused = {text: [0, 0] for text, _regex in patterns}
        both = heapq.merge(*(_by_tick(path, side) for side, path in enumerate(outputs)), key=lambda part: part[:2])
        for _at, parts in itertools.groupby(both, lambda part: part[0]):
            said, asked, lines_of = ([], []), (Counter(), Counter()), {}
            for _tick_, side, lines in parts:
                for line, text in lines:
                    key = _key(line)
                    if excuses := [name for name, regex in patterns if regex.fullmatch(key)]:
                        for name in excuses:
                            self.excused[name][side] += 1
                    elif line["k"] in QUESTIONS and not strict:
                        lines_of.setdefault(key, (line, text))
                        asked[side][key] += line.get("n", 1) if line["k"] == "untapped" else 1
                    else:
                        lines_of[text] = line, text
                        said[side].append(text)
                        self.kinds[line["k"]] += 1
                        if line["k"] == "error":
                            self.errors[f"{SIDES[side]}: {line['where']}"] += 1
            for found, more, less in ((self.new, 1, 0), (self.gone, 0, 1)):
                for key, n in (asked[more] - asked[less]).items():
                    found.add("+" if more else "-", *lines_of[key], n)
            if said[0] != said[1]:
                before = len(self.differ)
                for sign, more, less in (("-", 0, 1), ("+", 1, 0)):
                    for text, n in (Counter(said[more]) - Counter(said[less])).items():
                        self.differ.add(sign, *lines_of[text], n)
                if len(self.differ) == before:   # the same lines, in another order
                    self.differ.add("~", *lines_of[next(b for a, b in zip(*said) if a != b)])

    def code(self) -> int:
        return 1 if self.differ or self.errors else 2 if self.new else 0

    def text(self, values: bool):
        yield "Compared, both sides together: " + ", ".join(f"{self.kinds[kind]} {kind}" for kind in SUBJECT if self.kinds[kind])
        if never := [kind for kind in SUBJECT if not self.kinds[kind] and kind not in (*QUESTIONS, "error")]:
            yield f"This recording says nothing about: {', '.join(never)}"
        for name, (base, head) in self.excused.items():
            yield f"Excused by {name!r}: {base} on the base, {head} on this checkout"
        for where, n in sorted(self.errors.items()):
            yield f"ENGINE ERRORS, {where}: {n}"
        for title, found in (("DIFFERENT lines (- base only, + this checkout only, ~ in another order)", self.differ),
                             ("NEW unanswered questions of this checkout", self.new),
                             ("Unanswered questions this checkout no longer asks (not a failure)", self.gone)):
            if found:
                yield f"{title}: {len(found)}"
                yield from (f"  {n} x {sort}" for sort, n in found.sorts.most_common())
                yield f"  the first {len(found.first)}:"
                for sign, line, text in found.first:
                    tick = "outside the ticks" if line["i"] is None else f"tick {line['i']}"
                    yield f"  {sign} {tick}: {text if values else _nameless(line)}"


# --- the two runs --------------------------------------------------------- #


def _base_code(ref: str, to: str) -> str:
    """The custom_components folder of `ref`, unpacked in `to`: unlike a git worktree, nothing of it is left in the
    repository when the gate is killed."""
    git = ["git", "-C", str(HERE.parent)]
    commit = subprocess.run([*git, "rev-parse", "--verify", "--quiet", "--end-of-options", f"{ref}^{{commit}}"], capture_output=True, text=True)
    if commit.returncode:
        raise Refused(f"--base {ref}: no such commit here")
    packed = os.path.join(to, "base.tar")
    # From the root of the repository, wherever this is run.
    if (subprocess.run([*git, "archive", "-o", packed, commit.stdout.strip(), "custom_components"]).returncode
            or subprocess.run(["tar", "-xf", packed, "-C", to]).returncode):
        raise Refused(f"--base {ref}: its code could not be unpacked")
    return os.path.join(to, "custom_components")


def _run_both(recording: str, codes, options, folder: str, work: str) -> list:
    """Play the recording on both sides at once, and give back the two outputs. As soon as one has failed the other is
    stopped: a real recording takes an hour."""
    name = Path(recording).resolve().name
    outputs = [os.path.join(folder, f"{name}-{side}.jsonl") for side in SIDES]
    screens = [f"{out}.screen" for out in outputs]
    runs = []
    try:
        for code, out, screen in zip(codes, outputs, screens):
            with open(screen, "w") as f:
                # TMPDIR: a runner that is killed leaves the engine's own files, and they go when `work` does.
                runs.append(subprocess.Popen(
                    [sys.executable, str(HERE / "cycle_run.py"), recording, "--out", out, *(["--code", code] if code else []), *options],
                    stdin=subprocess.DEVNULL, stdout=f, stderr=f, env={**os.environ, "TMPDIR": work}))
        while None in (ended := [run.poll() for run in runs]) and not set(ended) - {None, 0, 3}:
            time.sleep(0.1)
    finally:
        for run in runs:
            if run.poll() is None:
                run.kill()
            run.wait()
    for side, screen, code in zip(SIDES, screens, ended):
        with open(screen) as f:
            for line in f.readlines()[-2:]:   # the runner's own count and times, or why it was refused: nothing of the house
                print(f"{side}: {line.rstrip()}")
        if code not in (None, 0, 3):
            raise Refused(f"the {side} run was killed by signal {-code}" if code < 0 else
                          f"the {side} run was refused" if code == 2 else f"the {side} run failed (exit {code})")
    return outputs


def gate(args, work: str) -> int:
    folder = args.out or work
    os.makedirs(folder, mode=0o700, exist_ok=True)
    codes = [None if args.self else _base_code(args.base, work), None]
    options = [] if args.ticks is None else ["--ticks", str(args.ticks)]
    results, excused = set(), Counter()
    for recording in args.recordings:
        print(f"== {recording}", flush=True)
        found = Comparison(_run_both(recording, codes, options, folder, work), args.allow, strict=args.self)
        if not found.kinds and not any(map(any, found.excused.values())):
            raise Refused("neither run published anything: nothing was compared")
        print("\n".join(found.text(args.show_values)), flush=True)
        excused.update({name: sum(counts) for name, counts in found.excused.items()})
        results.add(found.code())
    unused = [name for name, _regex in args.allow if not excused[name]]
    for name in unused:
        print(f"UNUSED: --allow {name!r} excused nothing")
    code = next((code for code in (1, 2) if code in results), 1 if unused else 0)
    print(("Nothing published differs" if not results - {0, 2} else "FAILED") + f": exit {code}")
    return code


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    parser.error = lambda message: parser.exit(4, f"cycle_gate: {message}\n")   # argparse's own 2 means new questions here
    against = parser.add_mutually_exclusive_group(required=True)
    against.add_argument("--base", metavar="ref", help="the git commit, tag or branch to compare this checkout with")
    against.add_argument("--self", action="store_true", help="play this checkout twice")
    parser.add_argument("recordings", nargs="+", metavar="recording", help="a recording's folder")
    parser.add_argument("--allow", action="append", default=[], type=_pattern, metavar="pattern", help="leave out the lines whose key matches (above)")
    parser.add_argument("--ticks", type=int, help="stop both runs after this many ticks and pushes")
    parser.add_argument("--show-values", action="store_true", help="print the differing lines whole: they say where people were")
    parser.add_argument("--out", metavar="folder", help="keep the outputs here, as <recording>-base.jsonl and -head.jsonl")
    args = parser.parse_args()
    if args.self and args.allow:
        parser.error("--self excuses nothing: leave out --allow")
    signal.signal(signal.SIGTERM, lambda *_: sys.exit(143))   # so that the runs are stopped and the outputs deleted
    try:
        with tempfile.TemporaryDirectory(prefix="cycle_gate_") as work:
            return gate(args, work)
    except Refused as refused:
        print(f"cycle_gate: NO VERDICT: {refused}", file=sys.stderr)
    except Exception as err:  # noqa: BLE001 - its text may quote an output: only where it happened is said
        at = traceback.extract_tb(err.__traceback__)[-1]
        print(f"cycle_gate: NO VERDICT: {type(err).__name__} at {Path(at.filename).name}:{at.lineno}", file=sys.stderr)
    return 4


if __name__ == "__main__":
    sys.exit(main())
