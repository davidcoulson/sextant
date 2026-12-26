"""Say how closely a run of a cycle recording (cycle_run.py) followed the live house, and what the recording exercised.

    cycle_report.py <recording> <run output> [--kept <folder>] [--ids] [--json]

The house's side is the recording's `pub` lines: every state Sextant's entities took while it was recorded. The two
sides are held against each other at the end of every cycle, by state (attributes are not compared), for the entities
both sides have. A run that stopped early is compared as far as it went, and one that was started again in the middle
(cycle_run.py --from) from there on. What was not compared is said, and so is what the recording has lost.

The run writes one `miss` line for each question the recording could not answer in a tick, and one `borrowed` line for each
it answered with what another tick read later, with how often it was asked there. The output of an older runner does not
say how often: then the lines are counted, and the number is "at least".
What the run asked through a reader newer than the recording comes before all else: nothing here says a word about it.
A run that was killed is reported as far as its output goes, marked INCOMPLETE.

--kept is the folder `cycle_run.py --keep` left the engine's own files in: its election log, if the recorded house has
one switched on, says which rules placed the things.

Both files hold where real people were. This prints counts, shares, times and the names of readers and ticks. Entity
ids and the questions that missed or were borrowed, which name people, are printed only with --ids; a state, never.

Exit 0: reported, whatever it says. 2: refused. 1: it failed, for one on a damaged run output. Run it as the tests are run: Python 3.14, with requirements_test.txt.
"""
from __future__ import annotations

import argparse
import importlib.metadata
import importlib.util
import json
import logging
import math
import os
import platform
import re
import sys
import traceback
from bisect import bisect_left, bisect_right, insort
from collections import Counter, defaultdict
from pathlib import Path

from cycle_run import HERE, NOT_PLAYED, Refused, _own_cycle_log, damaged, untapped_kind

KINDS = ("room", "floor", "spot")
_THING = re.compile(rf"sensor\.(.+)_sextant_({'|'.join(KINDS)})")
# Seconds within which a change to the same state on the other side is the same change.
PAIRED = 120.0
# The kinds of line for a question the recording did not answer for that tick, and what the report calls them.
UNANSWERED = {"miss": "misses", "borrowed": "borrowed"}
# What Home Assistant shows for an entity that has nothing to say.
BLANK = (None, "unknown", "unavailable")


def _is_set(value) -> str:
    return "set" if value else "none"   # it names a room or a proxy


# The fields of an election log row (election_log.KEEP) that say which rule had its hand in it, and how to name the value.
RULES = {"estimator": str, "activity": str, "zone_locked": str, "closed": _is_set, "anchor": _is_set, "cross": _is_set}


def _run_lines(f):
    """The lines of a run's output, open, from its start, without the half line a killed run ends in."""
    f.seek(0)
    for text in f:
        try:
            line = json.loads(text)
        except ValueError:
            if text.endswith("\n"):
                raise
            return
        yield line


def _cut(f) -> bool:
    """Whether the output ends in the middle of a line."""
    size = os.fstat(f.fileno()).st_size
    return os.pread(f.fileno(), 1, max(0, size - 1)) not in (b"", b"\n")


def _state(line: dict):
    """The state Home Assistant would show for a `state` line of the run (as cycle_standin._States.write has it). Of a
    tracker with coordinates, and neither a name nor zones it says it is in, Home Assistant makes it from its zones, which the run does not know (the stand-in
    takes it for not_home, and the house may have said Work): such a fix is given back as it is, (latitude, longitude, accuracy)."""
    if line.get("state") is None and line.get("location_name") is None and line.get("latitude") is not None and line.get("longitude") is not None:
        return line["latitude"], line["longitude"], line.get("location_accuracy")
    value = next((line[key] for key in ("state", "native_value", "is_on", "location_name") if line.get(key) is not None), None)
    return "unknown" if value is None else ("on" if value else "off") if isinstance(value, bool) else str(value)


class Lag:
    """How long after the house the run makes the same change, over the entities of one kind. Each change is paired with
    the nearest one to the same state on the other side, the nearest pairs first."""

    def __init__(self):
        self.cycles, self.seconds, self.alone = Counter(), Counter(), Counter()
        # (entity, state) -> the changes to it not yet paired, by side: (seconds, cycle), in order.
        self._waiting = defaultdict(lambda: {"house": [], "run": []})

    def change(self, side: str, entity: str, state, cycle: int, t: float) -> None:
        waiting = self._waiting[entity, state]
        # Once all of them are out of reach of this one, no later change can be nearer to any.
        if all(t - made[-1][0] > PAIRED for made in waiting.values() if made):
            self._pair(waiting)
        insort(waiting[side], (t, cycle))   # one of a fix is heard of late

    def _pair(self, waiting: dict) -> None:
        house, run = waiting["house"], waiting["run"]
        near = sorted((abs(run[b][0] - t), a, b) for a, (t, _cycle) in enumerate(house)
                      for b in range(bisect_left(run, (t - PAIRED,)), bisect_right(run, (t + PAIRED, math.inf))))
        paired_house, paired_run = set(), set()
        for apart, a, b in near:
            if a not in paired_house and b not in paired_run:
                paired_house.add(a)
                paired_run.add(b)
                self.cycles[run[b][1] - house[a][1]] += 1
                self.seconds[round(apart, 1)] += 1
        self.alone["house"] += len(house) - len(paired_house)
        self.alone["run"] += len(run) - len(paired_run)
        house.clear()
        run.clear()

    def result(self) -> dict:
        for waiting in self._waiting.values():
            self._pair(waiting)
        return {"cycles": dict(sorted(self.cycles.items())), "p50_s": self._share(0.5), "p95_s": self._share(0.95),
                "max_s": max(self.seconds, default=None), "house_alone": self.alone["house"], "run_alone": self.alone["run"]}

    def _share(self, share: float):
        seen, wanted = 0, share * self.seconds.total()
        for seconds, count in sorted(self.seconds.items()):
            seen += count
            if seen >= wanted:
                return seconds
        return None


class Side:
    """The state of each entity on one side. `changed` hears of each change after an entity's first state, but for one
    from or to coordinates (see _state): nobody knows whether that is a change."""

    def __init__(self, changed):
        self.states, self._changed = {}, changed

    def says(self, entity: str, state) -> None:
        if entity in self.states and self.states[entity] != state and not isinstance(state, tuple) and not isinstance(self.states[entity], tuple):
            self._changed(entity, state)
        self.states[entity] = state   # None: removed


def _compare(reader, run, began: int, last: int, complete) -> dict:
    """Both files walked side by side, a line at a time, from the tick or push the run began at, counted from 1. Of a run not known to be complete the cycle its last line is in
    may lack others: that one is not compared."""
    lags = {kind: Lag() for kind in (*KINDS, "all")}
    cycles, compared, ticks, stopped = 0, 0, 0, False
    now = (None, None, 0.0)   # the number, name and time of the tick last begun
    reads, score = Counter(), defaultdict(lambda: [0, 0, 0, 0])
    # Kind of line -> reader -> [how often each of its lines says it was asked], the questions, the names of the ticks by number.
    unanswered = {kind: defaultdict(lambda: ([], set(), {})) for kind in UNANSWERED}
    # Coordinates -> the state Home Assistant gave one of the house's trackers for them; themselves when it gave two (the
    # engine can say "not_home" against the zones).
    placed, unplaced = {}, Counter()
    behind = {}   # entity -> the fix its state in the run was made from, until the run writes another state
    fixes = {}   # entity -> the run's fix that the house has not had yet, the state before it, and its cycle and time

    def changed(side):
        def told(entity, state, cycle=None, t=None):
            for kind in (match[2], "all") if (match := _THING.fullmatch(entity)) else ("all",):
                lags[kind].change(side, entity, state, *((cycles, now[2]) if cycle is None else (cycle, t)))
        return told

    house, ours = Side(changed("house")), Side(changed("run"))
    lines = _run_lines(run)
    held = next(lines, None)

    def take(upto) -> None:
        """What the run said in the ticks before number `upto`: all of them are of the tick last begun. Before the first
        come those of a restart's opening, played again under its own numbers: where the run stands then, and no change."""
        nonlocal held
        while held is not None and (held["i"] is None or held["i"] < upto):
            opening = now[0] is None and held["i"] in before
            if held["i"] not in (None, now[0]) and not opening:
                raise Refused("this is not a run of this recording: it has a tick the recording has not")
            if opening:
                ours.states.pop(held.get("e"), None)
            if held["k"] == "state":
                state = _state(held)
                behind[held["e"]] = state if isinstance(state, tuple) else None
                state = placed.get(state, state)
                if isinstance(state, tuple) and ours.states.get(held["e"]) != state:
                    fixes[held["e"]] = state, ours.states.get(held["e"], state), cycles, now[2]
                ours.says(held["e"], state)
            elif held["k"] == "entity" and held["op"] == "remove":
                ours.says(held["e"], None)
                behind.pop(held["e"], None)
            elif held["k"] in unanswered:
                asks, questions, in_ticks = unanswered[held["k"]][held["n"]]
                asks.append(held.get("asks"))
                questions.add(json.dumps(held["a"]))
                in_ticks[held["i"]] = before[held["i"]] if opening else now[1]
            held = next(lines, None)

    def compare() -> None:
        nonlocal compared
        compared += 1
        for entity, state in house.states.items():
            said = ours.states.get(entity)
            # A fix the house has since given two states for says nothing, though it was given one of them here.
            if isinstance(said, tuple) or isinstance(placed.get(behind.get(entity)), tuple):
                unplaced[entity] += 1
            elif state is not None or said is not None:
                counts, alike = score[entity], said == state
                counts[0] += alike
                counts[1] += 1
                if state not in BLANK:   # the same two again, of the cycles in which the house had something to say
                    counts[2] += alike
                    counts[3] += 1

    recorded, before = 0, {}   # the ticks and pushes before the one the run began at: number -> name
    # Reader._lines: the only walk that has the ticks and what the house published in the order they came.
    for line in reader._lines():
        if line["k"] == "read":
            reads[line["n"]] += 1
        elif line["k"] in ("tick", "push"):
            recorded += 1
            if recorded < began:
                before[line["i"]] = line["n"]
            if stopped or recorded < began:
                continue
            take(line["i"])
            if line["n"] == "cycle":
                stopped = line["i"] > last
                if cycles and (complete or not stopped):
                    compare()
                if stopped:
                    continue
                cycles += 1
            ticks += 1
            now = line["i"], line["n"], line["m"]
        elif line["k"] == "pub" and "e" in line and not stopped:
            if line["e"].startswith("device_tracker.") and line["a"].get("latitude") is not None:
                fix = line["a"]["latitude"], line["a"].get("longitude"), line["a"].get("gps_accuracy")
                placed[fix] = line["s"] if placed.get(fix, line["s"]) == line["s"] else fix
                # The run is often a tick ahead of the house, whose cycles take seconds.
                for entity in [entity for entity, (theirs, *_rest) in fixes.items() if theirs == fix]:
                    _fix, before, *when = fixes.pop(entity)
                    if ours.states[entity] == fix and not isinstance(placed[fix], tuple):
                        ours.states[entity] = placed[fix]
                        if not isinstance(before, tuple) and before != placed[fix]:
                            changed("run")(entity, placed[fix], *when)
            if recorded < began:
                house.states[line["e"]] = line["s"]   # what it had then, and no change for the run to make
            else:
                house.says(line["e"], line["s"])
    take(math.inf)
    if cycles and complete and not stopped:
        compare()

    both = {entity: counts for entity, counts in score.items() if entity in ours.states}
    return {"began": began, "cycles": compared, "ticks": ticks, "recorded_ticks": recorded,
            "reads": dict(reads.most_common()),
            **{UNANSWERED[kind]: {name: {"lines": len(asks), "asks": None if None in asks else sum(asks), "questions": len(questions),
                                         "ticks": dict(Counter(in_ticks.values()).most_common())}
                                  for name, (asks, questions, in_ticks) in sorted(readers.items(), key=lambda item: -sum(n or 1 for n in item[1][0]))}
               for kind, readers in unanswered.items()},
            "asked": {UNANSWERED[kind]: {name: sorted(questions) for name, (_asks, questions, _ticks) in readers.items()}
                      for kind, readers in unanswered.items()}, "unplaced": unplaced, "score": both, "only_house": sorted(house.states.keys() - ours.states.keys()),
            "only_run": sorted(ours.states.keys() - house.states.keys()),
            "lag": {kind: lag.result() for kind, lag in lags.items()}}


def _total(counts) -> dict:
    counts = list(counts)
    return {"alike": sum(alike for alike, _of in counts), "of": sum(of for _alike, of in counts)}


def _domains(entities) -> dict:
    return dict(Counter(entity.partition(".")[0] for entity in entities).most_common())


def _agreement(found: dict, ids: bool) -> dict:
    """The scores of _compare, summed up; by entity too with `ids`."""
    full, only_house, only_run = found.pop("score"), found.pop("only_house"), found.pop("only_run")
    asked, unplaced = found.pop("asked"), found.pop("unplaced")
    # Both blank while the engine starts is not agreement: without this an entity no replay can match hides behind it.
    never = sorted(entity for entity, (_alike, _of, said, of_said) in full.items() if of_said and not said)
    score = {entity: counts[:2] for entity, counts in full.items()}
    things = {kind: {} for kind in KINDS}
    by_domain = defaultdict(list)
    for entity, counts in score.items():
        by_domain[entity.partition(".")[0]].append(counts)
        if match := _THING.fullmatch(entity):
            things[match[2]][match[1]] = counts
    out = {
        "things": {kind: {"things": len(of_kind), **_total(of_kind.values()), "always": sum(alike == of for alike, of in of_kind.values()),
                          "lowest": min((alike / of for alike, of in of_kind.values()), default=None)} for kind, of_kind in things.items()},
        "entities": {"all": {"entities": len(score), **_total(score.values())},
                     "without_never": {"entities": len(score) - len(never), **_total(counts for entity, counts in score.items() if entity not in never)},
                     "domains": {domain: {"entities": len(counts), **_total(counts)} for domain, counts in sorted(by_domain.items())},
                     "never": _domains(never), "under_half": _domains(entity for entity, (alike, of) in score.items() if alike * 2 < of and entity not in never),
                     "unplaced": _domains(unplaced.elements()), "only_house": _domains(only_house), "only_run": _domains(only_run)}}
    if ids:
        out["ids"] = {"things": {kind: dict(sorted(of_kind.items())) for kind, of_kind in things.items()},
                      "not_always": dict(sorted(((entity, counts) for entity, counts in score.items() if counts[0] < counts[1]), key=lambda item: item[1][0] / item[1][1])),
                      "never": never, "asked": asked, "only_house": only_house, "only_run": only_run}
    return out


def _rules(kept: str) -> dict:
    """How many rows of the engine's election log carried each value of the fields that name a rule."""
    spec = importlib.util.spec_from_file_location("election_log_of_the_report", HERE.parent / "custom_components" / "sextant" / "election_log.py")
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    if not os.path.isdir(folder := os.path.join(kept, log.LOG_DIRNAME)):
        raise Refused("--kept: there is no election log in that folder. The recorded house had it switched off, or this is not what cycle_run.py --keep left")
    rows, fields = 0, {field: Counter() for field in log.KEEP if field in RULES}
    for row in log.iter_rows(folder):
        if "ent" in row:   # not a settings line
            rows += 1
            for field, count in fields.items():
                count[RULES[field](row.get(field))] += 1
    return {"rows": rows, "fields": {field: dict(count.most_common()) for field, count in fields.items()}}


def report(recording: str, run: str, kept: str | None = None, ids: bool = False) -> dict:
    if not os.path.isfile(os.path.join(recording, "header.json")):
        raise Refused("the first argument is not a recording: it has no header.json")
    if not os.path.isfile(run):
        raise Refused("the second argument is not a file")
    reader = _own_cycle_log().Reader(recording)
    # One open file for every read of it: another run may take its place meanwhile.
    with open(run, encoding="utf-8") as f:
        return _report(reader, f, kept, ids)


def _report(reader, run, kept: str | None, ids: bool) -> dict:
    began, last, errors, unknown, asked, counted = 1, 0, Counter(), {}, set(), {}
    damage = reader.damage()
    for line in _run_lines(run):
        last = max(last, line["i"] or 0)
        if line["k"] == "error":
            errors[line["where"]] += 1
        elif line["k"] == "from":
            began = line["n"]
        elif line["k"] == "damage" and line["i"] is not None:   # in an answer: the reader finds the others itself
            damage.append({key: line[key] for key in ("what", "lines", "last")})
        elif line["k"] == "unknown":
            unknown[line["n"]] = line["asks"]
        elif line["k"] == "untapped":
            asked.add(line["what"])
            if "n" in line:   # written when the run is over
                counted[line["what"]] = line["n"]
    # None: it has none of the lines a run ends with, nor one that calls for them.
    complete = False if _cut(run) or asked - counted.keys() else bool(counted) or None
    untapped = defaultdict(lambda: {"things": 0, "asks": 0})
    for text in sorted(asked):
        what = untapped[untapped_kind(text)]
        what["things"] += 1
        what["asks"] = None if what["asks"] is None or text not in counted else what["asks"] + counted[text]
        if ids:
            what.setdefault("ids", []).append(text)
    found = _compare(reader, run, began, last, complete)
    here = {"python": platform.python_version(), **{name: importlib.metadata.version(name) for name in ("numpy", "shapely")}}
    agreement = _agreement(found, ids)   # first: it takes what names entities out of `found`
    return {"complete": complete, "last_tick": last, "damage": damage, "unknown": unknown, **found, **agreement, "errors": dict(errors.most_common()),
            "untapped": dict(sorted(untapped.items(), key=lambda item: -(item[1]["asks"] or 0))),
            "rules": _rules(kept) if kept else None,
            "sextant": reader.header.get("sextant"),
            "versions": {name: [reader.header.get(name), version] for name, version in here.items()}}


# --- on the screen ----------------------------------------------------------- #


def _percent(alike: int, of: int) -> str:
    """Rounded down: 100 % is every one."""
    return f"{math.floor(10000 * alike / of) / 100:.2f} % ({alike:,} of {of:,})" if of else "nothing to compare"


def _counts(counts: dict, none: str = "none") -> str:
    return ", ".join(f"{name} {count:,}" for name, count in counts.items()) or none


def _asks(readers) -> str:
    """How many asks, or the least there were when the run did not write it."""
    counted = all(of["asks"] is not None for of in readers)
    return f"{'' if counted else 'at least '}{sum(of['lines'] if of['asks'] is None else of['asks'] for of in readers):,} asks"


def _text(out: dict, ids: bool):
    """The report, line by line. The misses come first: with many of them the rest means little."""
    yield from map(damaged, out["damage"])
    if out["unknown"]:
        newer = ", ".join(f"{name} ({asks:,} asks)" for name, asks in out["unknown"].items())
        yield f"NOT COMPARED: the recording is older than {newer}. What depends on it is not proven."
    none = "none" if out["complete"] else "none, as far as the output goes"
    if out["complete"] is False:
        yield f"INCOMPLETE: the run did not finish. Its output ends at tick {out['last_tick']:,} of {out['recorded_ticks']:,}, and all below is only of what is there."
    elif out["complete"] is None:
        yield "The run's output does not say whether the run finished."
    if not out["cycles"]:
        yield "NOTHING COMPARED: the output does not reach the end of a cycle."
    for kind, what in (("misses", "The run asked what the recording cannot answer, and went on with a default."),
                       ("borrowed", "The run asked what the recording has only from another tick still at work, read later, and got that.")):
        yield f"{kind.upper()}: " + (f"{_asks(out[kind].values())}. {what}" if out[kind] else none)
        for name, of in out[kind].items():
            yield f"  {name}: {_asks([of])}, {of['questions']:,} different questions, in ticks: {_counts(of['ticks'])}"
            for question in out["ids"]["asked"][kind][name] if ids else ():
                yield f"    {question}"
    yield f"Errors of the engine in the run: {_counts(out['errors'], none)}"
    yield ""
    yield f"Compared at the end of {out['cycles']:,} cycles, over {out['ticks']:,} of {out['recorded_ticks']:,} ticks and pushes"
    if out["began"] > 1:
        yield f"  The run began at tick or push {out['began']:,} of the recording: only what follows was compared."
    if out["began"] - 1 + out["ticks"] < out["recorded_ticks"]:
        yield f"  NOT COMPARED: what the recording has after tick {out['last_tick']:,}: the run was stopped there, or wrote nothing after it."
    yield "Things, share of cycles in which the run says what the house said:"
    for kind, of_kind in out["things"].items():
        yield f"  {kind}: {_percent(of_kind['alike'], of_kind['of'])}" + (
            f"; {of_kind['always']} of {of_kind['things']} things always, the lowest {math.floor(10000 * of_kind['lowest']) / 100:.2f} %" if of_kind["things"] else "")
        for thing, (alike, of) in out["ids"]["things"][kind].items() if ids else ():
            yield f"    {thing}: {_percent(alike, of)}"
    entities = out["entities"]
    yield "All of Sextant's entities that both sides have:"
    yield f"  all {entities['all']['entities']}: {_percent(entities['all']['alike'], entities['all']['of'])}"
    for domain, counts in entities["domains"].items():
        yield f"    {domain} {counts['entities']}: {_percent(counts['alike'], counts['of'])}"
    yield f"  without those that never agree, {entities['without_never']['entities']}: {_percent(entities['without_never']['alike'], entities['without_never']['of'])}"
    for key, what in (("never", "never agree while the house has a value"), ("under_half", "agree in less than half the cycles"),
                      ("unplaced", "cycles not compared, for coordinates the house never had"),
                      ("only_house", "only in the house, not compared"), ("only_run", "only in the run, not compared")):
        yield f"  {what}: {_counts(entities[key])}"
        for entity in out["ids"].get(key, ()) if ids else ():
            yield f"    {entity}"
    for entity, (alike, of) in out["ids"]["not_always"].items() if ids else ():
        yield f"  {entity}: {_percent(alike, of)}"
    yield ""
    yield f"Changes of state, how many cycles after the house the run made the same one (within {PAIRED:.0f} s; below 0 is before it):"
    for kind, lag in out["lag"].items():
        paired = sum(lag["cycles"].values())
        yield (f"  {kind}: {paired:,} made by both" + (f", in the same cycle {_percent(lag['cycles'].get(0, 0), paired)}, seconds apart: half within {lag['p50_s']}, "
               f"95 % within {lag['p95_s']}, most {lag['max_s']}" if paired else "") + f"; by the house alone {lag['house_alone']:,}, by the run alone {lag['run_alone']:,}")
        if paired:
            yield "    cycles after: " + ", ".join(f"{after:+d}: {count:,}" for after, count in lag["cycles"].items())
    yield ""
    yield f"Reads in the recording: {sum(out['reads'].values()):,}"
    yield f"  {_counts(out['reads'])}"
    things = sum(what["things"] for what in out["untapped"].values())
    yield f"Asked of Home Assistant around the recording (untapped): {f'{things} things' if things else none}"
    for name, what in out["untapped"].items():
        yield f"  {name}: {NOT_PLAYED[name]}" if name in NOT_PLAYED else f"  {name}: {what['things']} things, " + ("asks not counted: the run writes that at its end" if what["asks"] is None else f"{what['asks']:,} asks")
        for asked in what.get("ids", ()):
            yield f"    {asked}"
    if out["rules"] is None:
        yield "Rules: not counted. Run cycle_run.py with --keep and give that folder as --kept."
    else:
        yield f"Rules, by election log rows ({out['rules']['rows']:,}):"
        for field, counts in out["rules"]["fields"].items():
            yield f"  {field}: {_counts(counts)}"
    yield f"The house ran Sextant {out['sextant']}. A run of other code differs from it by design too; the run does not say which it was."
    for name, (then, now) in out["versions"].items():
        yield f"{name}: {then} in the house, {now} where this report was made" + ("" if then == now else "  <- DIFFERENT")


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    parser.add_argument("recording", help="a recording's folder")
    parser.add_argument("run", help="what cycle_run.py wrote of it")
    parser.add_argument("--kept", help="the folder cycle_run.py --keep left, for its election log")
    parser.add_argument("--ids", action="store_true", help="name the entities: this names people")
    parser.add_argument("--json", action="store_true")
    args = parser.parse_args()
    logging.basicConfig(format="%(message)s")   # the reader says when a file was cut short
    try:
        out = report(args.recording, args.run, args.kept, args.ids)
        print(json.dumps(out) if args.json else "\n".join(_text(out, args.ids)))
    except Refused as refused:
        print(f"cycle_report: {refused}", file=sys.stderr)
        return 2
    except Exception as err:  # noqa: BLE001 - its text may quote either file: only where it happened is said
        at = traceback.extract_tb(err.__traceback__)[-1]
        print(f"cycle_report failed: {type(err).__name__} at {Path(at.filename).name}:{at.lineno}", file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
