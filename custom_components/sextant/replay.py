"""Replay the room election over the election log with other tuning values.

What a tuning change would have done to the last hours: how many room
switches and bounces, against what the same replay gives with the tuning as
it is. tools/replay_rooms.py is the workbench this came from.

It is an estimate. The log has no Kalman covariance, so the filter's
uncertainty is stood in for by a circle of SIGMA_K * rms_m; a floor challenge
(hold) is not logged, so the switches it deferred are allowed; and habits are
read as they are now and not learned. ``agree`` says how well the replay at
the current tuning reproduces what was published: judge the rest by it.

Runs in an executor. The election runs on a copy of ``_elect_zone`` bound to
its own state, so nothing the live loop reads is touched from the thread.
"""
import copy
import json
import math
import os
import time
import types

import numpy as np
from shapely.geometry import Point

from . import election_log

SIGMA_K = 0.5
BOUNCE_WINDOW_S = 120.0
# The knobs the room election reads, so the only ones worth replaying.
ROOM_KEYS = (
    "zone_prob_smoothing", "zone_switch_margin", "zone_switch_secs", "stationary_speed", "stationary_secs",
    "zone_lock_warmup_secs", "zone_unlock_margin", "zone_unlock_secs", "far_move_margin", "far_move_secs",
    "zone_anchor_inset_m", "habit_margin_gain", "motion_settle_secs", "motion_hold_secs",
    "motion_hold_release_m", "motion_hold_release_secs",
    "zone_clear_secs", "zone_clear_inset_m", "zone_agree_secs",
)


def cross_was_on(layout, row):
    """Whether the cross-over elector (gone since) could move this logged row's room: True, False,
    or None when the log does not say.

    Every row carried ``cross`` while the elector existed (its answer was logged at 0 too), so a row
    without it was written since. With it, the ``settings`` line the row was made under (``layout``)
    says whether zone_cross_secs was above 0 and zone_hysteresis on; a phone's or watch's room only.
    Not decidable from the log: whether the elector did move the room on that cycle (no reason was
    logged), unless it pulled the floor (``rp.el.xo``, see resolve)."""
    if "cross" not in row:
        return False
    if not isinstance(layout, dict):
        return None
    tuning = layout.get("tuning") if isinstance(layout.get("tuning"), dict) else {}
    secs = tuning.get("zone_cross_secs")
    return (isinstance(secs, (int, float)) and not isinstance(secs, bool) and secs > 0
            and bool(tuning.get("zone_hysteresis", True))
            and (layout.get("thing_classes") or {}).get(row.get("ent")) in ("phone", "watch"))


def load_rows(dirpath: str, hours: float, now: float | None = None) -> list:
    """The log's rows from the last ``hours`` that the room election can replay, oldest first.
    Each has ``crossed``: cross_was_on under the log's own settings line."""
    since = (time.time() if now is None else now) - hours * 3600.0
    rows = []
    was = None   # the layout of the settings line in force
    for r in election_log.iter_rows(dirpath, since):
        if "settings" in r:
            was = r["settings"].get("layout") if isinstance(r["settings"], dict) else None
        elif r.get("cords") and r.get("floor") and r.get("zone_raw"):
            rows.append({**{k: r.get(k) for k in ("t", "ent", "floor", "cords", "zone_raw", "zone", "anchor", "rms_m", "speed", "activity", "beacon", "closed", "floor_cands", "floors")},
                         **({"anchor_steady_s": r["anchor_steady_s"]} if "anchor_steady_s" in r else {}),
                         "crossed": cross_was_on(was, r)})
    rows.sort(key=lambda r: r["t"])
    return rows


def _floors(core, layout):
    """{floor: (zone polygons, scale)} and {proxy: Point}, as the live loop builds them."""
    floors, proxies = {}, {}
    for f in layout.get("floor") or []:
        polys = []
        for z in f.get("zones") or []:
            p = core._zone_polygon(z)
            if p is None:
                continue
            polys.append((z["entity_id"], p, 0.0, bool(z.get("no_go"))))
        floors[f.get("name")] = (core._FloorZones(polys), f.get("scale"))
        for rx in f.get("receivers") or []:
            c = rx.get("cords") or {}
            if c.get("x") is not None and c.get("y") is not None:
                proxies[str(rx.get("entity_id"))] = Point(c["x"], c["y"])
    return floors, proxies


def _elector(core, habits_now):
    """``_elect_zone`` on its own state: fresh zone state, the habits as given, nothing learned."""
    habits = types.SimpleNamespace(**{k: getattr(core.habits_mod, k) for k in dir(core.habits_mod) if not k.startswith("__")})
    habits.learn = lambda *a, **k: None
    scope = {**vars(core), "_zone_state": {}, "_shut_in": {}, "_let_out": {}, "_away_since": {}, "_door_out": {},
             "_tag_activity": {},   # filled from each row in run(), never the live one
             # Temporary, until the room election moves: _elect_zone reads floor_probability, anchor_state and outside_state
             # off _engine. An empty one of its own: run() fills floor_probability from each row, the others stay empty.
             "_engine": core.EngineState(),
             "_worn_read": {},   # not in the log: the phone-beside-watch let-out does not act in a replay
             "_held_out": {}, "_habits_step": {},
             "_habits": copy.deepcopy(habits_now), "_habits_last": {}, "habits_mod": habits}
    for name in ("_pet_door_out", "_phone_with_watch_out"):   # helpers that read the tables above
        fn = getattr(core, name)
        scope[name] = types.FunctionType(fn.__code__, scope, name, fn.__defaults__)
    return types.FunctionType(core._elect_zone.__code__, scope, "_elect_zone", core._elect_zone.__defaults__)


def run(core, layout, rows, tuning=None, habits=None) -> dict:
    """{thing: [(t, floor, room)]}: the rooms the election would publish with ``tuning`` laid over the layout's."""
    lay = {**layout, "tuning": {**(layout.get("tuning") or {}), **(tuning or {})}}
    floors, proxies = _floors(core, lay)
    elect = _elector(core, core._habits if habits is None else habits)
    out = {}
    moved = {}   # the replay's own _last_moving
    spots = {}   # and its own _still_spot
    held = {}    # thing -> (anchor proxy, steady since, last row): the replay's steady-anchor clock

    def still_hold(ent, activity, t, lay, point, scale, floor):
        return core._still_hold(ent, activity, t, lay, point, scale, last_moving=moved, spots=spots, floor=floor, cycle=float(core.secToUpdate))

    for r in rows:
        if r["floor"] not in floors:
            continue
        polys, scale = floors[r["floor"]]
        if not isinstance(scale, (int, float)) or scale <= 0:
            continue
        x, y = r["cords"]
        anchor = proxies.get(str(r["anchor"])) if r.get("anchor") is not None else None
        kf = None
        if r.get("anchor") is None:
            sig = max(0.05, (r.get("rms_m") or 1.0) * SIGMA_K) * scale
            kf = {"floor": r["floor"], "P": np.diag([sig * sig, sig * sig, 1.0, 1.0]),
                  "x": np.array([x, y, (r.get("speed") or 0.0) * scale, 0.0])}
        heard = ((r.get("floor_cands") or {}).get(r["floor"]) or {}).get("heard") or []
        # The live steady clock (_anchor_steady_s) is in the row. A log from before it was kept: the anchor's
        # proxy winning it afresh (within anchor_max_m and anchor_release_m, every other anchor_ratio farther) row
        # after row, with no gap, stands in, on the logged centimetres and the configured interval.
        mine = next((m for n, m in heard if str(n) == str(r.get("anchor"))), None)
        rival = min((m for n, m in heard if str(n) != str(r.get("anchor"))), default=None)
        holding = (anchor is not None and mine is not None and mine <= min(core._tuning(lay, "anchor_max_m"), core._tuning(lay, "anchor_release_m"))
                   and (rival is None or mine * core._tuning(lay, "anchor_ratio") <= rival))
        prev = held.get(r["ent"])
        if not holding:
            held.pop(r["ent"], None)
        elif prev is None or prev[0] != r["anchor"] or r["t"] - prev[2] > 1.5 * float(core.secToUpdate):
            held[r["ent"]] = (r["anchor"], r["t"], r["t"])
        else:
            held[r["ent"]] = (prev[0], prev[1], r["t"])
        secs = r["anchor_steady_s"] if "anchor_steady_s" in r else r["t"] - held[r["ent"]][1] if holding else None
        steady = anchor is not None and secs is not None and secs >= core._tuning(lay, "anchor_secs")
        near = (proxies.get(str(min(heard, key=lambda h: h[1])[0]))
                if heard and (lay.get("thing_classes") or {}).get(r["ent"]) in ("phone", "watch") else None)
        elect.__globals__["_tag_activity"][r["ent"]] = r.get("activity")   # the row's collar and floor odds, not today's
        elect.__globals__["_engine"].floor_probability[r["ent"]] = dict(r.get("floors") or {})
        zone, _locked, _speed = elect(r["ent"], r["floor"], r["zone_raw"], Point(x, y), kf, polys, scale, lay, now=r["t"], anchor_point=anchor,
                                     closed=set(r.get("closed") or ()),
                                     still=still_hold(r["ent"], r.get("activity"), r["t"], lay, Point(x, y), scale, r["floor"]),
                                     parks=(lay.get("thing_classes") or {}).get(r["ent"]) in core.UNATTENDED_CLASSES,
                                     slot=core._slot_says(r.get("activity"), r.get("beacon")),
                                     near_point=near, anchor_steady=steady)
        out.setdefault(r["ent"], []).append((r["t"], r["floor"], zone))
    return out


def logged(rows) -> dict:
    out = {}
    for r in rows:
        out.setdefault(r["ent"], []).append((r["t"], r["floor"], r.get("zone")))
    return out


def switches(series) -> list:
    """(thing, t, from, to) for each room change on one floor."""
    return [(e, t1, z0, z1) for e, s in series.items()
            for (_t0, f0, z0), (t1, f1, z1) in zip(s, s[1:]) if f0 == f1 and z0 != z1 and z0 and z1]


def bounce_pairs(sw) -> list:
    """(A, B) for each switch undone within BOUNCE_WINDOW_S: A to B and straight back."""
    by = {}
    for e, t, a, b in sw:
        by.setdefault(e, []).append((t, a, b))
    return [(a0, b0) for lst in by.values() for (t0, a0, b0), (t1, a1, b1) in zip(lst, lst[1:])
            if b1 == a0 and a1 == b0 and t1 - t0 <= BOUNCE_WINDOW_S]


def bounces(sw) -> int:
    return len(bounce_pairs(sw))


def _same(a, b) -> float | None:
    same = total = 0
    for e, s in a.items():
        for (_t, _f, z), (_t2, _f2, z2) in zip(s, b.get(e, [])):
            total += 1
            same += z == z2
    return round(same / total, 4) if total else None


def _stats(series) -> dict:
    sw = switches(series)
    return {"switches": len(sw), "bounces": bounces(sw)}


def compare(core, layout, rows, tuning, habits=None) -> dict:
    """The replay with the tuning as it is and with ``tuning`` laid over it, side by side.

    ``habits`` is a copy of the learned habits taken on the event loop: the live dict changes there."""
    # Only rows run() will replay, so the three series line up row for row.
    ok = {f.get("name") for f in layout.get("floor") or [] if isinstance(f.get("scale"), (int, float)) and f["scale"] > 0}
    rows = [r for r in rows if r["floor"] in ok]
    if not rows:
        return {"rows": 0}
    base, trial, pub = run(core, layout, rows, habits=habits), run(core, layout, rows, tuning, habits), logged(rows)
    per = {}
    for e in base:
        b, t = _stats({e: base[e]}), _stats({e: trial.get(e, [])})
        if b != t:
            per[e] = {"base": b, "trial": t}
    # The cross-over elector is gone: rows logged with it on are replayed without it. The log says which
    # (load_rows); for rows it cannot speak for, the layout's own stored setting is the only hint.
    on = sum(r.get("crossed") is True for r in rows)
    note = {}
    if on:
        note = {"note": f"{on} of {len(rows)} rows were logged with the cross-over on (zone_cross_secs), which no longer exists: "
                        "they are replayed without it, so neither line is what was published for them."}
    elif any(r.get("crossed") is None for r in rows) and cross_was_on(layout, {"cross": None, "ent": next(
            (e for e, c in (layout.get("thing_classes") or {}).items() if c in ("phone", "watch")), None)}):
        note = {"note": "This log does not say what settings it was made with, and the layout has zone_cross_secs above 0: it may have been "
                        "made with the cross-over on, which no longer exists. It is replayed without it."}
    return {
        **note,
        "rows": len(rows), "things": len(base), "hours": round((rows[-1]["t"] - rows[0]["t"]) / 3600.0, 1),
        "logged": _stats(pub), "base": {**_stats(base), "agree": _same(base, pub)},
        "trial": {**_stats(trial), "same_as_base": _same(trial, base)},
        "things_changed": dict(sorted(per.items(), key=lambda kv: -abs(kv[1]["trial"]["switches"] - kv[1]["base"]["switches"]))[:8]),
    }


# --- Re-solving a logged cycle (the row's "rp" block, election_log.py) -------

def _bound(core, fn, **state):
    """``fn`` from the integration reading ``state`` in place of its module tables."""
    return types.FunctionType(fn.__code__, {**vars(core), **state}, fn.__name__, fn.__defaults__)


def _readings(core, layout, ent, rp):
    """The thing's working copy of ``layout`` with this row's readings on its
    receivers, as update_receiver_radii leaves them: each receiver's own
    correction, then the trim and range scale, the mount height's leg and
    the projected radius, in the same order (so the same floats)."""
    thing_h = core._thing_height(layout, ent)
    factor = core._thing_distance_factor(layout, ent) * rp.get("rs", 1.0)
    fade = core._close_fade_params(layout)
    quality = rp.get("q") or {}
    out = core._thing_layout(layout)
    for floor in out["floor"]:
        scale = floor.get("scale")
        for rx in floor.get("receivers") or []:
            key = core._replay_key(rx)
            d = rp["raw"].get(key) if key else None
            if d is None or scale is None or not core._placed(rx):
                continue
            c = rx.get("correction")
            if isinstance(c, (int, float)) and c > 0:
                d = d * core._close_range_correction(float(c), d, layout, fade)
            d = d * factor
            horizontal = d
            h = rx.get("height")
            if isinstance(h, (int, float)) and 0 <= h <= 10:
                dz = float(h) - thing_h
                if thing_h <= core.UNDER_LEG_THING_MAX_M and not rx.get("near_only_m") \
                        and dz >= core.UNDER_LEG_MIN_M and d < core.UNDER_LEG_SHARE * dz:
                    continue
                horizontal = math.sqrt(max(d * d - dz * dz, min(d * d, core.MIN_WEIGHT_RADIUS_M * core.MIN_WEIGHT_RADIUS_M)))
            rx["cords"]["r"] = scale * horizontal
            rx["distance"] = d
            rx["quality"] = quality.get(key, 1.0)
    return out


def fp_references(core, layout, ent, gain, vectors, mark_refs):
    """{floor: references} as the live cycle builds them for ``ent``, from a log's
    ``fp`` and ``settings`` lines (the probe vectors and the truth marks')."""
    scoped = _bound(core, core._mark_refs, _all_mark_refs=lambda _lay: mark_refs or None)
    return core.fingerprint.build_references(layout, vectors, gain, extra=scoped(layout, ent))


def resolve(core, layout, row, tuning=None, refs=None):
    """Redo one logged cycle under ``layout`` (a ``settings`` line's, edited or
    not) with ``tuning`` laid over its own: the floors are rebuilt from the
    raw readings, chosen for a solve as the live cycle chooses them and solved
    again, then scored, folded into the odds and elected from the elector's
    logged state.

    The fingerprint half blends the match the cycle logged, unless ``refs``
    ({floor: references}, see fp_references) are given to match again: needed
    once corrections or the fingerprint settings change, and then up to
    SETTINGS_FP_SECS stale. Returns None for a row without replay inputs, else
    {"floors": {floor: {fix, conf, rms_m, prox, score}}, "probs", "pick" (the
    floor election's), "floor" (the same), "xo" (the floor the cross-over elector pulled it to, in a log
    made while it existed, else None: that pull is not replayed, so such a row's logged floor is not "floor"),
    "cross_on" (cross_was_on under ``layout`` as given, not ``tuning``: the elector could move this row's room,
    floor pull or not; whether it did is not in the log)}.
    """
    rp = row.get("rp")
    if not rp:
        return None
    ent = row["ent"]
    lay = {**layout, "tuning": {**(layout.get("tuning") or {}), **(tuning or {})}}
    thing = _readings(core, lay, ent, rp)
    ranked = core.extract_candidate_floors([{"entity": ent, "data": thing}], ent)
    cands = {c["name"]: c for c in ranked}
    zones, _proxies = _floors(core, lay)
    estimator = core._thing_estimator(lay, ent)
    own = core._thing_fp_weight(lay, ent)
    thing_vec = core.fingerprint.thing_vector(thing) if refs else {}
    if refs is None:   # the floors that had references live
        fp_floors = set(rp.get("fpf") or ()) if estimator != "geometric" else set()
    else:
        fp_floors = set(refs) if thing_vec and estimator != "geometric" else set()
    el = rp.get("el") or {}
    jobs = []
    # The live choice of floors, so an edit can admit one the cycle did not solve.
    for cand in core._floors_to_solve(ranked, el.get("inc"), fp_floors):
        name = cand["name"]
        f = rp["f"].get(name)
        # A floor solved live has its weights (jump times quality) by receiver; one
        # the cycle did not solve has no jump history, so its readings' quality alone.
        logged = (f.get("w") or {}) if f is not None else None
        weighted = [(x, y, r, q if logged is None else logged.get(eid, 1.0), slant)
                    for (x, y, r, slant, q), (eid, _m) in zip(cand["cords"], cand["heard"])]
        polys, scale = zones.get(name, ([], None))
        spec = None
        if name in fp_floors:
            spec = {
                "mode": estimator, "thing": thing_vec,
                "refs": (refs or {}).get(name), "k": core._tuning(lay, "fingerprint_k"),
                "missing_m": core._tuning(lay, "fingerprint_missing_m"),
                "weight": own if own is not None else core._tuning(lay, "fingerprint_weight"),
                "floor_weight": own if own is not None else core._tuning(lay, "fingerprint_floor_weight"),
                "gain": rp.get("g", 1.0),
            }
            if refs is None:
                if f is None or "fpm" not in f:
                    spec = None   # no match logged for a floor the cycle did not solve: geometric only
                else:
                    fpm = f["fpm"]
                    spec["match"] = None if fpm is None else {"x": fpm[0], "y": fpm[1], "conf": fpm[2], "ratio": fpm[3], "score": 0.0, "refs": []}
        jobs.append({
            "floor": name, "weighted": weighted, "bounds": core._floor_bounds(weighted, polys),
            "heard": cand.get("heard") or [], "no_vote": cand.get("no_vote") or set(),
            "vote_extra": cand.get("vote_extra") or [], "vote_heard": cand.get("vote_heard") or [],
            "min_wr": core.MIN_WEIGHT_RADIUS_M * scale if scale else 1e-3,
            "stable_hint": tuple(f["hint"]) if f and f.get("hint") else None,
            "scale": scale, "zone_polys": polys, "fingerprint": spec,
        })
    solved = {}
    for job, outcome in zip(jobs, core._solve_floor_jobs(jobs)):
        if outcome is not None:
            solved[job["floor"]] = {"fix": outcome[0], "conf": outcome[1], "rms_m": outcome[2]}
    prox = core._proximity_weighted_scores(
        {f: s["conf"] for f, s in solved.items()},
        {c["name"]: c.get("near_k_m", c.get("nearest_m")) for c in cands.values()},
        core._tuning(lay, "floor_proximity_weight"), core._tuning(lay, "floor_proximity_blend"),
        {c["name"]: c.get("near_k_any_m") for c in cands.values()},
    )
    logged_cands = row.get("floor_cands") or {}
    # Wi-Fi and habit factors are as logged: neither is in the row's inputs.
    scores = {f: s * core._floor_bias(lay, f, solved[f]["fix"]) * (logged_cands.get(f) or {}).get("wifi", 1.0)
              * (logged_cands.get(f) or {}).get("habit", 1.0) for f, s in prox.items()}
    out = {"floors": {f: {"fix": [float(s["fix"][0]), float(s["fix"][1])], "conf": s["conf"], "rms_m": s["rms_m"],
                          "prox": prox[f], "score": scores[f]} for f, s in solved.items()},
           "probs": {}, "pick": None, "floor": None, "xo": (rp.get("el") or {}).get("xo"),
           "cross_on": cross_was_on(layout, row)}
    if not el or not scores:
        return out
    now = el["now"]
    state = core.EngineState()
    state.floor_probability[ent] = dict(el.get("p") or {})
    if el.get("pa") is not None:
        state.floor_probability_at[ent] = el["pa"]
    probs = core._update_floor_probabilities(state, ent, scores, {f.get("name") for f in lay.get("floor") or []}, now=now,
                   smoothing=core._class_tuning(lay, ent, "floor_smoothing_class", core.FLOOR_PROB_SMOOTHING))
    since = el.get("since")
    margin, switch_secs = core._floor_margin(lay, ent, max(0.0, now - (now if since is None else since)), el.get("door"))
    pick, _challenge = core._elect_floor(probs, el.get("inc"), solved, el.get("ch"), now=now, switch_secs=switch_secs,
                                         margin=margin, scores=scores, held=bool(el.get("held")),
                                         shut_in=bool(el.get("door") or el.get("comp") or el.get("collar")), parked=bool(el.get("park")))
    out.update(probs=probs, pick=pick, floor=pick)
    return out


def resolve_rows(core, rows, tuning=None, edit=None, rematch=False):
    """(row, resolve's result) for each row with replay inputs, in log order,
    under the ``settings`` line in force at it (rows before the first one are
    skipped). ``edit(layout)`` changes a copy of each settings layout first
    (a correction, a vote); ``rematch`` matches the fingerprint again from the
    ``fp`` lines instead of blending the logged match.

        rows = election_log.iter_rows(log_dir)
        for row, got in resolve_rows(sextant, rows, edit=lambda lay: ...):
            ...
    """
    layout = marks = None
    vectors = {}
    for r in rows:
        if "settings" in r:
            settings = r["settings"] if isinstance(r["settings"], dict) else {}
            layout, marks = settings.get("layout"), settings.get("mark_refs")
            if edit is not None and layout:
                layout = edit(copy.deepcopy(layout)) or layout
            continue
        if "fp" in r:
            vectors = r["fp"].get("vectors") or {}
            continue
        if not layout or not r.get("rp"):
            continue
        refs = None
        if rematch:
            lay = {**layout, "tuning": {**(layout.get("tuning") or {}), **(tuning or {})}}
            refs = fp_references(core, lay, r["ent"], r["rp"].get("g", 1.0), vectors, marks)
        yield r, resolve(core, layout, r, tuning, refs)
