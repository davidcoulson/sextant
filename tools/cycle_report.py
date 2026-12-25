"""Say how closely a run of a cycle recording (cycle_run.py) followed the live house, and what the recording exercised.

    cycle_report.py <recording> <run output> [--kept <folder>] [--ids] [--json]

The house's side is the recording's `pub` lines: every state Sextant's entities took while it was recorded. The two
sides are held against each other at the end of every cycle, by state (attributes are not compared), for the entities
both sides have. A run that stopped early is compared as far as it went.

The run writes one `miss` line for each question the recording could not answer in a tick, however often it was asked
there, so the misses here are the least there were: the runner's own screen has the number of asks.

--kept is the folder `cycle_run.py --keep` left the engine's own files in: its election log, if the recorded house has
one switched on, says which rules placed the things.

Both files hold where real people were. This prints counts, shares, times and the names of readers and ticks. Entity
ids, which name people, are printed only with --ids; a state, never.

Exit 0: reported, whatever it says. 2: refused. Run it as the tests are run: Python 3.14, with requirements_test.txt.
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
from collections import Counter, defaultdict
from pathlib import Path

from cycle_run import HERE, Refused, _own_cycle_log

KINDS = ("room", "floor", "spot")
_THING = re.compile(rf"sensor\.(.+)_sextant_({'|'.join(KINDS)})")
# Seconds within which a change to the same state on the other side is the same change.
PAIRED = 120.0
# What Home Assistant shows for an entity that has nothing to say.
BLANK = (None, "unknown", "unavailable")


def _is_set(value) -> str:
    return "set" if value else "none"   # it names a room or a proxy


# The fields of an election log row (election_log.KEEP) that say which rule had its hand in it, and how to name the value.
RULES = {"estimator": str, "activity": str, "zone_locked": str, "closed": _is_set, "anchor": _is_set, "cross": _is_set}


def _run_lines(path: str):
    with open(path, encoding="utf-8") as f:
        for text in f:
            yield json.loads(text)


def _state(line: dict) -> str:
    """The state Home Assistant would show for a `state` line of the run (as cycle_standin._States.write has it)."""
    value = next((line[key] for key in ("state", "native_value", "is_on", "location_name") if line.get(key) is not None), None)
    return "unknown" if value is None else ("on" if value else "off") if isinstance(value, bool) else str(value)


class Lag:
    """How long after the house the run makes the same change, over the entities of one kind."""

    def __init__(self):
        self.cycles, self.seconds, self.alone = Counter(), Counter(), Counter()
        self._waiting = defaultdict(list)   # (side, entity) -> its changes not yet paired: (state, cycle, seconds)

    def change(self, side: str, entity: str, state, cycle: int, t: float) -> None:
        for whose in ("house", "run"):
            waiting = self._waiting[whose, entity]
            while waiting and t - waiting[0][2] > PAIRED:
                waiting.pop(0)
                self.alone[whose] += 1
        others = self._waiting["run" if side == "house" else "house", entity]
        # The nearest: the last one made.
        at = next((at for at in range(len(others) - 1, -1, -1) if others[at][0] == state), None)
        if at is None:
            self._waiting[side, entity].append((state, cycle, t))
            return
        _state_, their_cycle, their_t = others.pop(at)
        sign = 1 if side == "run" else -1
        self.cycles[sign * (cycle - their_cycle)] += 1
        self.seconds[round(abs(t - their_t), 1)] += 1

    def result(self) -> dict:
        for (whose, _entity), waiting in self._waiting.items():
            self.alone[whose] += len(waiting)
        self._waiting.clear()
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
    """The state of each entity on one side. `changed` hears of each change after an entity's first state."""

    def __init__(self, changed):
        self.states, self._changed = {}, changed

    def says(self, entity: str, state) -> None:
        if entity in self.states and self.states[entity] != state:
            self._changed(entity, state)
        self.states[entity] = state   # None: removed


def _compare(reader, run: str, last: int) -> dict:
    """Both files walked side by side, a line at a time."""
    lags = {kind: Lag() for kind in (*KINDS, "all")}
    cycles, compared, ticks, stopped = 0, 0, 0, False
    now = (None, None, 0.0)   # the number, name and time of the tick last begun
    reads, score, misses, asked = Counter(), defaultdict(lambda: [0, 0, 0, 0]), defaultdict(Counter), defaultdict(set)

    def changed(side):
        def told(entity, state):
            for kind in (match[2], "all") if (match := _THING.fullmatch(entity)) else ("all",):
                lags[kind].change(side, entity, state, cycles, now[2])
        return told

    house, ours = Side(changed("house")), Side(changed("run"))
    lines = _run_lines(run)
    held = next(lines, None)

    def take(upto) -> None:
        """What the run said in the ticks before number `upto`: all of them are of the tick last begun."""
        nonlocal held
        while held is not None and (held["i"] is None or held["i"] < upto):
            if held["i"] not in (None, now[0]):
                raise Refused("this is not a run of this recording: it has a tick the recording has not")
            if held["k"] == "state":
                ours.says(held["e"], _state(held))
            elif held["k"] == "entity" and held["op"] == "remove":
                ours.says(held["e"], None)
            elif held["k"] == "miss":
                misses[held["n"]][now[1]] += 1
                asked[held["n"]].add(json.dumps(held["a"]))
            held = next(lines, None)

    def compare() -> None:
        nonlocal compared
        compared += 1
        for entity, state in house.states.items():
            if state is not None or ours.states.get(entity) is not None:
                counts, alike = score[entity], ours.states.get(entity) == state
                counts[0] += alike
                counts[1] += 1
                if state not in BLANK:   # the same two again, of the cycles in which the house had something to say
                    counts[2] += alike
                    counts[3] += 1

    recorded = 0
    # Reader._lines: the only walk that has the ticks and what the house published in the order they came.
    for line in reader._lines():
        if line["k"] == "read":
            reads[line["n"]] += 1
        elif line["k"] in ("tick", "push"):
            recorded += 1
            if stopped:
                continue
            take(line["i"])
            if line["n"] == "cycle":
                if cycles:
                    compare()
                if stopped := line["i"] > last:
                    continue
                cycles += 1
            ticks += 1
            now = line["i"], line["n"], line["t"]
        elif line["k"] == "pub" and "e" in line and not stopped:
            house.says(line["e"], line["s"])
    take(math.inf)
    if cycles and not stopped:
        compare()

    both = {entity: counts for entity, counts in score.items() if entity in ours.states}
    return {"cycles": compared, "ticks": ticks, "recorded_ticks": recorded, "stopped_at": last if stopped else None,
            "reads": dict(reads.most_common()),
            "misses": {name: {"lines": count.total(), "questions": len(asked[name]), "ticks": dict(count.most_common())}
                       for name, count in sorted(misses.items(), key=lambda item: -item[1].total())},
            "score": both, "only_house": sorted(house.states.keys() - ours.states.keys()),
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
                     "only_house": _domains(only_house), "only_run": _domains(only_run)}}
    if ids:
        out["ids"] = {"things": {kind: dict(sorted(of_kind.items())) for kind, of_kind in things.items()},
                      "not_always": dict(sorted(((entity, counts) for entity, counts in score.items() if counts[0] < counts[1]), key=lambda item: item[1][0] / item[1][1])),
                      "never": never, "only_house": only_house, "only_run": only_run}
    return out


def _rules(kept: str) -> dict:
    """How many rows of the engine's election log carried each value of the fields that name a rule."""
    spec = importlib.util.spec_from_file_location("election_log_of_the_report", HERE.parent / "custom_components" / "sextant" / "election_log.py")
    log = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(log)
    rows, fields = 0, {field: Counter() for field in log.KEEP if field in RULES}
    for row in log.iter_rows(os.path.join(kept, log.LOG_DIRNAME)):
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
    last, errors, untapped = 0, Counter(), defaultdict(lambda: {"things": 0, "asks": 0})
    for line in _run_lines(run):
        last = max(last, line["i"] or 0)
        if line["k"] == "error":
            errors[line["where"]] += 1
        elif line["k"] == "untapped" and "n" in line:   # the counts at the end; the rest of the text may be an id
            what = untapped[line["what"].partition(" ")[0]]
            what["things"] += 1
            what["asks"] += line["n"]
            if ids:
                what.setdefault("ids", []).append(line["what"])
    found = _compare(reader, run, last)
    here = {"python": platform.python_version(), **{name: importlib.metadata.version(name) for name in ("numpy", "shapely")}}
    agreement = _agreement(found, ids)   # first: it takes what names entities out of `found`
    return {**found, **agreement, "errors": dict(errors.most_common()),
            "untapped": dict(sorted(untapped.items(), key=lambda item: -item[1]["asks"])),
            "rules": _rules(kept) if kept else None,
            "sextant": reader.header.get("sextant"),
            "versions": {name: [reader.header.get(name), version] for name, version in here.items()}}


# --- on the screen ----------------------------------------------------------- #


def _percent(alike: int, of: int) -> str:
    """Rounded down: 100 % is every one."""
    return f"{math.floor(10000 * alike / of) / 100:.2f} % ({alike:,} of {of:,})" if of else "nothing to compare"


def _counts(counts: dict) -> str:
    return ", ".join(f"{name} {count:,}" for name, count in counts.items()) or "none"


def _text(out: dict, ids: bool):
    """The report, line by line. The misses come first: with many of them the rest means little."""
    if out["misses"]:
        total = sum(miss["lines"] for miss in out["misses"].values())
        yield f"MISSES: at least {total:,}. The run asked what the recording cannot answer, and went on with a default."
        yield "  One per question and tick; the runner's screen has the number of asks, which can be many times more."
        for name, miss in out["misses"].items():
            yield f"  {name}: {miss['lines']:,} ({miss['questions']:,} different questions), in ticks: {_counts(miss['ticks'])}"
    else:
        yield "MISSES: none"
    yield f"Errors of the engine in the run: {_counts(out['errors'])}"
    yield ""
    yield f"Compared at the end of {out['cycles']:,} cycles, over {out['ticks']:,} of {out['recorded_ticks']:,} ticks and pushes"
    if out["stopped_at"] is not None:
        yield f"  The run's output stops at tick {out['stopped_at']:,} of {out['recorded_ticks']:,}."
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
    yield f"Asked of Home Assistant around the recording (untapped): {sum(what['things'] for what in out['untapped'].values())} things"
    for name, what in out["untapped"].items():
        yield f"  {name}: {what['things']} things, {what['asks']:,} asks"
        for asked in what.get("ids", ()):
            yield f"    {asked}"
    if out["rules"] is None:
        yield "Rules: not counted. Run cycle_run.py with --keep and give that folder as --kept."
    else:
        yield f"Rules, by election log rows ({out['rules']['rows']:,}; none when the recorded house has the log switched off):"
        for field, counts in out["rules"]["fields"].items():
            yield f"  {field}: {_counts(counts)}"
    yield f"The house ran Sextant {out['sextant']}. A run of other code differs from it by design too; the run does not say which it was."
    for name, (then, now) in out["versions"].items():
        yield f"{name}: {then} in the house, {now} here" + ("" if then == now else "  <- DIFFERENT")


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
