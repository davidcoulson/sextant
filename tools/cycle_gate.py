"""Fail a change to the engine that changes anything it publishes: play a recording through a base version and through
this checkout (cycle_run.py, once each, at the same time) and compare the two outputs line by line.

    cycle_gate.py --base <git ref> <recording>... [--allow <pattern>]... [--ticks N] [--show-values] [--out <folder>]
                  [--restart-at N]
    cycle_gate.py --self <recording>...

This checkout is played as it stands on the disk, uncommitted changes too, and both sides by this checkout's runner.
--self plays it twice instead, and fails on any difference: a run that is not repeatable can prove nothing.

--restart-at N compares what the two make of a restart instead: the base plays the recording up to the one before tick N, and then both
sides start again at tick N from what the base had saved by then (cycle_run.py says how, and what of a real restart is
missing). N counts the recording's ticks and pushes from 1, and so does --ticks. Nothing before tick N is compared.
There is no verdict when the base had saved nothing of any thing, or does not itself get back all it had saved, as when
the save is older at tick N than it allows. How much was saved is said with the verdict, group by group; an empty group
is NOT TESTED, and neither is one that is not named: the engine leaves most empty ones out of the file.
The engine saves its state once a minute. When the runs end less than a minute after tick N no such save is compared, and
only what is published by then can show that something was lost: choose an N well before the end.

A recording whose last file is cut short, as a crash leaves it, is compared up to there, and that is said with the verdict.
There is no verdict when its files change, in size or time, while the runs read it: they need not have read the same.
When anything before that is lost there is none, also if --ticks ends the runs earlier. A last file that is gone altogether
cannot be seen (cycle_run.py).

What is published are the lines of every kind but `damage`, `from` and `warned`, which the runner says of the run itself,
`unknown`, and `miss`, `borrowed` and `untapped`, the questions a run asked
and got no answer to, or only one that another tick read later (`borrowed`). Published lines have to be the same, in the
same order, tick by tick. Of the questions, one more on this side fails; one fewer is said, and fails nothing by itself.
How often the same one is asked is no difference, nor when an `untapped` one is first asked, but with --self.
An `untapped` one that this checkout asks more often is said with the verdict, though: a line of it does not hold all of
the question, so another look into the same table of a registry shows as nothing but a higher count.
An `unknown` line names a reader that is newer than the recording: both sides went on with its default, so what depends
on it was NOT COMPARED. That fails nothing, and is said with the verdict every time.
So are the warnings the engine logged, by the text in the code: one may be an error it caught.

--allow leaves the lines whose key matches out of the comparison, on both sides, and says how many there were on each.
A line's key is its kind, a space, and what it is about:
    state <entity id>        entity <entity id>       (made, changed or removed)
    event <event>            call <domain>.<service>  issue <repair's id>
    signal <signal>          save <store key>
    miss <reader> <its arguments, a space between; one that is not text as JSON>
    borrowed <reader> <its arguments, as of a miss>
    untapped <what was asked> <its arguments that are text>
    absent <tick or push>    (one of the recording that this side's code does not have)
A pattern is a whole key, where * stands for any text; its kind is written out. No pattern excuses an engine error or an `unknown`.
    --allow "state sensor.robin_old"    --allow "miss entries.addon sextant_new"
A pattern that excused nothing in any of the recordings fails: take it out of the command.

The outputs hold where real people were. The screen gets each differing line's tick, kind and entity domain or reader;
the lines themselves only with --show-values. The outputs are deleted at the end unless --out names a folder for them: one that
holds none of their names, for the gate replaces and deletes nothing there.

Exit 0: nothing differs. 1: something published differs, an engine error or an absent tick on either side, or (when nothing
else is wrong) a pattern is unused. 2: this checkout has questions the base does not, and all else is well. 4: no
verdict, because a run was refused, failed, was killed or stopped before the recording's end, nothing was published, the recording is damaged before
its end or changed while the runs read it, or the command is wrong.
Run it as the tests are run: Python 3.14, with requirements_test.txt.
"""
from __future__ import annotations

import argparse
import contextlib
import heapq
import itertools
import json
import math
import os
import re
import shutil
import signal
import subprocess
import sys
import tempfile
import time
import traceback
from collections import Counter
from pathlib import Path

from cycle_run import HERE, STORES, Refused, damaged, untapped_kind

SIDES = ("base", "head")   # the head is this checkout
QUESTIONS = ("miss", "borrowed", "untapped")
UNEXCUSED = ("error", "unknown")   # no pattern is of these
# The groups of the saved state that are tables under names of their own. Any other is by entity or person, which is not said.
TABLES = ("wifi", "sensors", "doors")
# Kind -> where a line of it says what it is about. A `call`, a `miss` and a `borrowed` say it in two fields (_key).
SUBJECT = {"state": "e", "entity": "e", "event": "ev", "issue": "id", "signal": "n", "save": "key",
           "untapped": "what", "unknown": "n", "error": "where", "absent": "where", "call": None, "miss": None, "borrowed": None}
SHOWN = 20
# The runner's words for a tick or push the code does not have (cycle_run._play). It writes them as an `error` line.
ABSENT = ("this code has no tick of that name", "this code has no push of that name")
# What the runner itself writes last on its screen; the first only once it has played to the end.
FINISHED = re.compile(r"(\d+) ticks, \d+ s, \d+ misses, \d+ borrowed\. Lines: .+")
RUNNER_SAYS = re.compile(rf"{FINISHED.pattern}|Seconds: .+ Most memory: \d+ MB|cycle_run: .+|cycle_run failed: \w+ at \S+:\d+")


# --- a line --------------------------------------------------------------- #


def _kind(line: dict) -> str:
    return "absent" if line["k"] == "error" and line["what"] in ABSENT else line["k"]


def _key(line: dict) -> str:
    kind = _kind(line)
    if kind == "call":
        about = f"{line['domain']}.{line['service']}"
    elif kind in ("miss", "borrowed"):   # its arguments are one text when they could not be told apart (cycle_log.Reader._miss)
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
    elif kind == "untapped":
        about = untapped_kind(about)
    elif kind in QUESTIONS:
        about = about.partition(" ")[0]
    elif kind == "issue":
        return kind
    return f"{kind} {about}"


def _pattern(text: str):
    kind, _, about = text.partition(" ")
    if kind not in SUBJECT or kind in UNEXCUSED or not about:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a kind ({', '.join(k for k in SUBJECT if k not in UNEXCUSED)}), a space, and what the line is about")
    return text, re.compile(".*".join(map(re.escape, text.split("*"))), re.DOTALL)


# --- the comparison ------------------------------------------------------- #


def _tick(line: dict) -> float:
    """Its tick. Outside them are what the engine says as it is loaded, and the counts at the end."""
    return line["i"] if line["i"] is not None else math.inf if line["k"] in ("untapped", "unknown", "warned") else -1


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
        self.kinds, self.left_out, self.errors = Counter(), Counter(), Counter()
        self.differ, self.new, self.gone = Found(), Found(), Found()
        self.excused = {text: [0, 0] for text, _regex in patterns}
        self.unknown = set()
        self.damage = {}   # what -> its line, of either side
        self.warned = Counter(), Counter()   # by side
        self.times = Counter(), Counter()   # by side, how often each `untapped` question was asked
        around = {}, {}   # by side, the first line of each `untapped` question: it is written at its first ask alone
        both = heapq.merge(*(_by_tick(path, side) for side, path in enumerate(outputs)), key=lambda part: part[:2])
        for _at, parts in itertools.groupby(both, lambda part: part[0]):
            said, asked, lines_of = ([], []), (Counter(), Counter()), {}
            for _tick_, side, lines in parts:
                for line, text in lines:
                    if line["k"] == "damage":
                        self.damage[line["what"]] = line
                    elif line["k"] == "warned":
                        self.warned[side][line["what"]] += line["n"]
                    if line["k"] in ("damage", "warned", "from"):   # of the run, not of the engine's work
                        continue
                    key, kind = _key(line), _kind(line)
                    if kind == "unknown":
                        self.unknown.add(line["n"])
                        if not strict:
                            continue
                    if excuses := [name for name, regex in patterns if regex.fullmatch(key)]:
                        self.left_out[kind] += 1
                        for name in excuses:
                            self.excused[name][side] += 1
                    elif kind == "untapped" and not strict:
                        around[side].setdefault(key, (line, text))
                        self.times[side][key] += line.get("n", 0)   # on its last line
                    elif kind in QUESTIONS and not strict:
                        lines_of.setdefault(key, (line, text))
                        asked[side][key] += 1
                    else:
                        lines_of[text] = line, text
                        said[side].append(text)
                        self.kinds[kind] += 1
                        if line["k"] == "error":
                            self.errors[f"{'ENGINE ERRORS' if kind == 'error' else 'NOT IN THE CODE'}, {SIDES[side]}: {line['where']}"] += 1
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
        for found, sign, more, less in ((self.new, "+", 1, 0), (self.gone, "-", 0, 1)):
            for key, first in around[more].items():
                if key not in around[less]:
                    found.add(sign, *first)

    def code(self) -> int:
        return 1 if self.differ or self.errors else 2 if self.new else 0

    def beside(self) -> list:
        """What has to be read with the verdict, whatever that is."""
        base, head, more = *self.times, {}
        for key in base.keys() & head.keys():   # one the base never asked is among the new
            if head[key] > base[key]:
                counts = more.setdefault(f"untapped {untapped_kind(key.partition(' ')[2])}", [0, 0])
                counts[0] += base[key]
                counts[1] += head[key]
        base, head = self.warned
        return [*map(damaged, self.damage.values()),
                *(f"NOT COMPARED: this recording is older than {name}; what depends on it is not proven." for name in sorted(self.unknown)),
                *(f"ASKED MORE OFTEN around the recording (not a failure): {kind}, {was} on the base, {now} on this checkout"
                  for kind, (was, now) in sorted(more.items())),
                *(f"WARNINGS of the engine (not a failure): {what!r}, {base[what]} on the base, {head[what]} on this checkout"
                  for what in sorted(base.keys() | head.keys()))]

    def text(self, values: bool):
        yield "Compared, both sides together: " + ", ".join(f"{self.kinds[kind]} {kind}" for kind in SUBJECT if self.kinds[kind])
        if never := [kind for kind in SUBJECT if not self.kinds[kind] + self.left_out[kind] and kind not in (*QUESTIONS, *UNEXCUSED, "absent")]:
            yield f"This recording says nothing about: {', '.join(never)}"
        for name, (base, head) in self.excused.items():
            yield f"Excused by {name!r}: {base} on the base, {head} on this checkout"
        for where, n in sorted(self.errors.items()):
            yield f"{where}: {n}"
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
    print(f"base: {ref} is {commit.stdout[:12]}")
    packed = os.path.join(to, "base.tar")
    # From the root of the repository, wherever this is run.
    if (subprocess.run([*git, "archive", "-o", packed, commit.stdout.strip(), "custom_components"]).returncode
            or subprocess.run(["tar", "-xf", packed, "-C", to]).returncode):
        raise Refused(f"--base {ref}: its code could not be unpacked")
    return os.path.join(to, "custom_components")


def _run(runs, work: str) -> list:
    """Play `runs` at once, each (its name on the screen, its code, its output, the runner's other arguments), and give back how
    many ticks each played and its exit code. As soon as one has failed the others are stopped: a real recording takes an hour."""
    screens = [f"{out}.screen" for _side, _code, out, _args in runs]
    started = []
    try:
        for (_side, code, out, args), screen in zip(runs, screens):
            with os.fdopen(os.open(screen, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600), "w") as f:
                os.fchmod(f.fileno(), 0o600)   # one of an earlier time keeps its mode otherwise
                # TMPDIR: a runner that is killed leaves the engine's own files, and they go when `work` does.
                started.append(subprocess.Popen(
                    [sys.executable, str(HERE / "cycle_run.py"), *args, "--out", out, *(["--code", code] if code else [])],
                    stdin=subprocess.DEVNULL, stdout=f, stderr=f, env={**os.environ, "TMPDIR": work}))
        while None in (ended := [run.poll() for run in started]) and not set(ended) - {None, 0, 3}:
            time.sleep(0.1)
    finally:
        for run in started:
            if run.poll() is None:
                run.kill()
            run.wait()
    played = []
    for (side, *_), screen, code in zip(runs, screens, ended):
        with open(screen) as f:
            said = [line.rstrip("\n") for line in f.readlines()[-2:]]
        for line in said:
            if RUNNER_SAYS.fullmatch(line):   # its count and times, or why it was refused. Anything else may name the house
                print(f"{side}: {line}")
        if code not in (None, 0, 3):
            raise Refused(f"the {side} run was killed by signal {-code}" if code < 0 else
                          f"the {side} run was refused" if code == 2 else f"the {side} run failed (exit {code})")
        # Its exit code alone is no proof: whatever ends the process from inside a tick may say 0.
        if code is not None:
            played += [(ended_at[1], code) for line in said if (ended_at := FINISHED.fullmatch(line))] or [(None, code)]
    for (side, *_), (ticks, _code) in zip(runs, played):
        if ticks is None:
            raise Refused(f"the {side} run did not reach the end of the recording")
    return played


def _groups(saved: dict) -> dict:
    """How many entries each group of the saved state holds. Only the groups' names are the code's; what is under them is the house's."""
    groups = Counter()
    for of_thing in saved["things"].values():
        for name, value in of_thing.items():
            groups[f"things.{name}"] += bool(value)
    for name, group in saved.items():
        if name == "things" or not isinstance(group, (dict, list)):
            continue
        for table, entries in ({f"{name}.{table}": entries for table, entries in group.items()} if name in TABLES else {name: group}).items():
            groups[table] += sum(map(bool, entries.values() if isinstance(entries, dict) else entries))
    return dict(groups)


def _lost(damage) -> str:
    """Why `damage` lines leave nothing to decide by, or nothing if they are only of the recording's end."""
    lost = [line for line in damage if not line["last"]]
    return "the recording is " + " ".join(map(damaged, lost)) if lost else ""


def _saved_by(recording: str, code, restart: int, work: str) -> tuple:
    """What the base has saved before tick `restart`: its folder, what to say of it with the verdict, and its `damage` lines,
    for an answer that is damaged shows only to a run that asks for it. The folder is in `work`, wherever the outputs go:
    nobody asked to keep it."""
    folder = tempfile.mkdtemp(prefix="restart_", dir=work)
    stores = os.path.join(folder, "stores")
    ((played, ended),) = _run([("base up to the restart", code, os.path.join(folder, "before.jsonl"),
                                [recording, "--ticks", str(restart - 1), "--dump-stores", stores])], work)
    if int(played) < restart - 1:
        raise Refused(f"--restart-at {restart}: the recording ends before that")
    with open(os.path.join(folder, "before.jsonl"), encoding="utf-8") as f:
        damage = [line for line in map(json.loads, f) if line["k"] == "damage"]
    state = Path(stores, f"{STORES['store.runtime']}.json")
    lost = _lost(damage)   # it may be why nothing was saved
    if not state.exists():
        raise Refused(lost or f"--restart-at {restart}: the base had saved no state by then, so there is nothing to restore")
    saved = json.loads(state.read_text(encoding="utf-8"))
    if not saved["things"]:
        raise Refused(lost or f"--restart-at {restart}: what the base had saved by then holds no things, so there is nothing to restore")
    groups = sorted(_groups(saved).items())
    said = [f"SAVED by the base before tick {restart}, entries by group: " + ", ".join(f"{name} {n}" for name, n in groups if n)
            + ". Any other group is not tested."]
    if empty := [name for name, n in groups if not n]:
        said.append(f"NOT TESTED: the base had saved nothing in {', '.join(empty)}")
    if ended == 3:
        said.append(f"ENGINE ERRORS in the base's run up to tick {restart}, or ticks its code does not have: "
                    "it may have saved less than it should, and both sides restored that.")
    return stores, said, damage


def _export(paths, folder: str) -> None:
    """Copy each of `paths` that is there into `folder`, never onto a file: another gate may be writing to it too, and
    what it put there is its own. A file that fails is named and the rest go on: what was found stands."""
    for path in paths:
        if not os.path.exists(path):
            continue
        kept = os.path.join(folder, os.path.basename(path))
        try:
            fd = os.open(kept, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600)
            try:
                with os.fdopen(fd, "wb", closefd=False) as to, open(path, "rb") as f:
                    shutil.copyfileobj(f, to)
            except BaseException:   # also when stopped: part of a file would pass for one
                with contextlib.suppress(OSError):   # the stop or failure is what has to go on
                    if os.path.samestat(os.fstat(fd), os.lstat(kept)):   # not what someone has put at its name since
                        os.unlink(kept)
                raise
            finally:   # not before that look: a file made once this one is closed may get its inode number
                os.close(fd)
        except OSError as err:
            print(f"cycle_gate: --out: {os.path.basename(path)} could not be written ({type(err).__name__}); "
                  "do not use what is there by that name: it is part of the output, or another's", file=sys.stderr)


def _outputs(recording: str, folder: str) -> list:
    name = Path(recording).resolve().name
    return [os.path.join(folder, f"{name}-{side}.jsonl") for side in SIDES]


def _run_both(recording: str, codes, options, work: str) -> list:
    """Play the recording on both sides, and give back the two outputs."""
    outputs = _outputs(recording, work)
    # Only the base has to get back all that was saved: a head that does not is what the comparison is to find.
    must = {"base": ["--must-restore"]} if "--stores" in options else {}
    played = _run([(side, code, out, [recording, *options, *must.get(side, [])]) for side, code, out in zip(SIDES, codes, outputs)], work)
    if len({ticks for ticks, _code in played}) > 1:
        raise Refused("the two runs played different numbers of ticks")
    return outputs


def _files(recording: str) -> list:
    """What tells of a change in what the runs read of it (cycle_log.py): its header and its rows."""
    found = []
    for path in sorted(Path(recording).glob("*")):
        if path.name == "header.json" or path.name.endswith((".jsonl.gz", ".jsonl.zst")):
            try:
                stat = path.stat()
                found.append((path.name, stat.st_size, stat.st_mtime_ns))
            except OSError as err:   # gone since it was listed, or a link to nothing: also something to tell by
                found.append((path.name, type(err).__name__))
    return found


CHANGED = "the recording changed while it was compared: stop the recording, or compare a copy of it"


def gate(args, work: str) -> int:
    if args.out and len({Path(recording).resolve().name for recording in args.recordings}) < len(args.recordings):
        raise Refused("--out: two recordings have the same name, and so would their outputs")
    if args.out and any(Path(args.out).resolve().is_relative_to(Path(recording).resolve()) for recording in args.recordings):
        raise Refused("--out is inside a recording")
    if args.out:
        try:   # found out now, not after an hour of playing
            os.makedirs(args.out, mode=0o700, exist_ok=True)
            tempfile.TemporaryFile(dir=args.out).close()
        except OSError as err:
            raise Refused(f"--out cannot be written ({type(err).__name__})") from None
        if held := [os.path.basename(path) for recording in args.recordings for out in _outputs(recording, args.out)
                    for path in (out, f"{out}.screen") if os.path.lexists(path)]:
            raise Refused(f"--out already holds {', '.join(held)}: give another folder")
    codes = [None if args.self else _base_code(args.base, work), None]
    options = [] if args.ticks is None else ["--ticks", str(args.ticks)]
    results, excused, left_out, beside = set(), Counter(), 0, []
    for recording in args.recordings:
        print(f"== {recording}", flush=True)
        restart, saved, damage = [], [], []
        then = _files(recording)
        try:
            if args.restart_at is not None:
                stores, saved, damage = _saved_by(recording, codes[0], args.restart_at, work)
                restart = ["--stores", stores, "--from", str(args.restart_at)]
            try:
                outputs = _run_both(recording, codes, [*options, *restart], work)
            finally:   # also with no verdict, or when stopped: they are what one looks at then
                if args.out:
                    _export([path for out in _outputs(recording, work) for path in (out, f"{out}.screen")], args.out)
        except Refused as why:
            if _files(recording) != then:   # it may be why, and may not
                raise Refused(f"{why}. Also, {CHANGED}") from None
            raise
        if _files(recording) != then:   # each run reads it for itself: they need not have read the same
            raise Refused(CHANGED)
        found = Comparison(outputs, args.allow, strict=args.self)
        found.damage.update((line["what"], line) for line in damage)
        if lost := _lost(found.damage.values()):
            raise Refused(lost)
        if not (found.kinds.keys() | found.left_out.keys()) - {*QUESTIONS, "unknown"}:
            raise Refused("neither run published anything: nothing was compared")
        print("\n".join(found.text(args.show_values)), flush=True)
        excused.update({name: sum(counts) for name, counts in found.excused.items()})
        left_out += found.left_out.total()
        results.add(found.code())
        beside += [f"{Path(recording).resolve().name}: {said}" if len(args.recordings) > 1 else said for said in (*saved, *found.beside())]
    unused = [name for name, _regex in args.allow if not excused[name]]
    for name in unused:
        print(f"UNUSED: --allow {name!r} excused nothing")
    if args.restart_at is not None:
        print(f"RESTARTED at tick {args.restart_at}: only the start and what follows it were compared.")
    code = next((code for code in (1, 2) if code in results), 1 if unused else 0)
    print("".join(f"{said}\n" for said in beside), end="")
    print(("FAILED" if code == 1 else "Nothing published differs" + (f" apart from {left_out} excused lines" if left_out else "")) + f": exit {code}")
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
    parser.add_argument("--restart-at", type=int, metavar="N", help="compare what both sides make of a restart at this tick, from what the base had saved")
    parser.add_argument("--show-values", action="store_true", help="print the differing lines whole: they say where people were")
    parser.add_argument("--out", metavar="folder", help="keep the outputs here, as <recording>-base.jsonl and -head.jsonl, with what each run said (.screen); the folder may hold none of those names yet")
    args = parser.parse_args()
    if args.self and args.allow:
        parser.error("--self excuses nothing: leave out --allow")
    if args.ticks is not None and args.ticks < 0:
        parser.error("--ticks cannot be below 0")
    if args.restart_at is not None and args.restart_at < 1:
        parser.error("--restart-at counts from 1")
    if None not in (args.restart_at, args.ticks) and args.ticks < args.restart_at:
        parser.error("--ticks ends the runs before --restart-at begins them")
    for ends in (signal.SIGTERM, signal.SIGHUP):
        if signal.getsignal(ends) is not signal.SIG_IGN:   # nohup
            signal.signal(ends, lambda number, _frame: sys.exit(128 + number))   # so that the runs are stopped and the outputs deleted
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
