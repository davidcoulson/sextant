"""Truth marks (truth.py) and the per-thing blend weight."""
import math

import sextant
from sextant import truth, fingerprint as fp


def _sample(t, floor="F", vec=None, gain=1.0, x=500.0, y=500.0):
    # Four proxies on a 10 m square (100 px/m) ranging a thing at (x, y), exactly.
    pts = [(0.0, 0.0), (1000.0, 0.0), (1000.0, 1000.0), (0.0, 1000.0)]
    weighted = [(px, py, math.hypot(px - x, py - y), 1.0, math.hypot(px - x, py - y)) for px, py in pts]
    jobs = [{"floor": floor, "weighted": weighted, "bounds": (-100, -100, 1100, 1100), "min_wr": 50.0, "scale": 100.0}]
    return jobs, vec or {"a": 1.0}, gain


def test_buffer_keeps_recent_cycles_per_thing_and_floor():
    b = truth.Buffer(maxlen=3)
    for i in range(5):
        jobs, vec, gain = _sample(i)
        b.remember("phone", jobs, vec, gain, "fused", now=100 + i)
    assert len(b.samples("phone")) == 3                         # ring
    assert [s["t"] for s in b.samples("phone", since=103)] == [103, 104]
    assert b.samples("phone", floor="G") == []                  # not solved on that floor
    assert b.samples("nobody") == []
    b.forget("phone")
    assert b.samples("phone") == []


def test_estimator_for_weight():
    assert truth.estimator_for(0.0) == "geometric" and truth.estimator_for(1.0) == "fingerprint"
    assert truth.estimator_for(0.4) == "fused" and truth.estimator_for(None) is None


def test_evaluate_scores_the_geometric_fit_against_the_mark():
    b = truth.Buffer()
    for i in range(4):
        jobs, vec, gain = _sample(i, x=500.0, y=500.0)
        b.remember("phone", jobs, vec, gain, "geometric", now=i)
    rows = truth.evaluate(b.samples("phone"), "F", (500.0, 500.0), 100.0, lambda p: "room" if 400 <= p[0] <= 600 else None,
                          sextant._solve_floor_jobs, lambda gain: None)
    assert rows and rows[0]["estimator"] == "geometric" and rows[0]["samples"] == 4
    assert rows[0]["mean_m"] < 0.2 and rows[0]["room_ok"] == 1.0
    # With no references only the geometric row exists; a mark elsewhere reads the error honestly.
    far = truth.evaluate(b.samples("phone"), "F", (900.0, 500.0), 100.0, lambda p: None, sextant._solve_floor_jobs, lambda gain: None)
    assert far[0]["mean_m"] > 3.5


def test_evaluate_sweeps_blend_and_gain_when_references_exist():
    b = truth.Buffer()
    for i in range(3):
        jobs, vec, gain = _sample(i, vec={"a": 2.0, "b": 8.0}, gain=1.0)
        b.remember("tag", jobs, vec, gain, "fused", now=i)
    refs = [{"slug": "r1", "address": "a", "x": 500.0, "y": 500.0, "vector": {"a": 0.5, "b": 8.0}}]
    rows = truth.evaluate(b.samples("tag"), "F", (500.0, 500.0), 100.0, lambda p: None, sextant._solve_floor_jobs, lambda gain: refs)
    weights = {r["weight"] for r in rows}
    assert weights == {0.0, 0.25, 0.5, 0.75, 1.0}
    assert len([r for r in rows if r["weight"] == 0.0]) == 1              # gain is meaningless for geometric
    assert len([r for r in rows if r["weight"] == 0.5]) == len(truth.GAIN_STEPS)
    assert rows == sorted(rows, key=lambda r: (r["mean_m"], -r["room_ok"]))


def test_mark_reference_is_the_median_vector_in_probe_scale():
    mark = {"id": 7, "floor": "F", "x": 1.0, "y": 2.0, "samples": [
        {"gain": 2.0, "thing_vec": {"a": 4.0, "b": 6.0, "c": 1.0}},
        {"gain": 2.0, "thing_vec": {"a": 6.0, "b": 6.0}},
        {"gain": 2.0, "thing_vec": {"a": 5.0, "b": 6.0}},
    ]}
    ref = truth.mark_reference(mark)
    assert ref["slug"] == "mark:7" and ref["floor"] == "F" and ref["address"] is None
    assert ref["vector"] == {"a": 2.5, "b": 3.0}                          # median / gain; "c" read once -> dropped
    assert truth.mark_reference({"id": 1, "floor": "F", "x": 0, "y": 0, "samples": []}) is None
    layout = {"floor": [{"name": "F", "scale": 100.0, "receivers": []}]}
    refs = fp.build_references(layout, {}, gain=3.0, extra=[ref])
    assert refs["F"][0]["vector"] == {"a": 7.5, "b": 9.0} and refs["F"][0]["slug"] == "mark:7"


def test_summarize_averages_marks_per_thing():
    out = truth.summarize({1: ("a", {"mean_m": 1.0, "room_ok": 1.0}), 2: ("a", {"mean_m": 3.0, "room_ok": 0.5}), 3: ("b", None)})
    assert out == {"a": {"marks": 2, "mean_m": 2.0, "room_ok": 0.75}}


def test_blend_weight_decides_the_estimator_and_is_validated():
    layout = {"tuning": {"position_estimator": "fused"}, "thing_fp_weights": {"tile": 0.0, "watch": 1.0, "cat": 0.3, "bad": 7}, "thing_estimators": {"bad": "geometric"}}
    assert sextant._thing_fp_weight(layout, "cat") == 0.3 and sextant._thing_fp_weight(layout, "bad") is None
    assert sextant._thing_estimator(layout, "tile") == "geometric"
    assert sextant._thing_estimator(layout, "watch") == "fingerprint"
    assert sextant._thing_estimator(layout, "cat") == "fused"
    assert sextant._thing_estimator(layout, "bad") == "geometric"      # invalid weight: the override still counts
    assert sextant._fingerprint_wanted({"tuning": {"position_estimator": "geometric"}, "thing_fp_weights": {"cat": 0.3}})
    db = fp.ReferenceDB()
    saved = sextant._fingerprint_db
    sextant._fingerprint_db = db
    try:
        sextant._seed_thing_gain({"thing_fp_gains": {"tile": 1.8}}, "tile")
        assert db.gain_for("tile") == 1.8
        db.thing_gain["tile"] = 1.2
        sextant._seed_thing_gain({"thing_fp_gains": {"tile": 1.8}}, "tile")
        assert db.gain_for("tile") == 1.2                                  # a learned gain is not overwritten
    finally:
        sextant._fingerprint_db = saved


# --- rebase: marks follow the corrections in force now --------------------- #
def _rebase_sample(raw=True):
    # Receiver "a" at (0, 0) stretched x2 when the mark was made, "b" at (300, 0) x1.
    s = {"t": 1.0, "gain": 1.0, "estimator": "geometric",
         "thing_vec": {"a": 2.0, "b": 3.0},
         "floors": {"F": {"weighted": [[0.0, 0.0, 200.0, 1.0, 200.0], [300.0, 0.0, 300.0, 1.0, 300.0]],
                          "bounds": None, "min_wr": 50.0, "scale": 100.0}}}
    if raw:
        s["raw_vec"] = {"a": 1.0, "b": 3.0}
    return s


def _fns(corr):
    def mult(rx, raw):
        return corr.get(rx)
    def rx_at(_floor, x, _y):
        return ("a", None) if x == 0.0 else ("b", None)
    return mult, rx_at


def test_rebase_applies_todays_corrections_to_the_raw_readings():
    mult, rx_at = _fns({"a": 1.5, "b": 1.0})
    (s,) = truth.rebase([_rebase_sample()], mult, rx_at, 0.5)
    assert s["thing_vec"] == {"a": 1.5, "b": 3.0}
    assert s["floors"]["F"]["weighted"][0] == [0.0, 0.0, 150.0, 1.0, 150.0]
    assert s["floors"]["F"]["weighted"][1][2] == 300.0
    assert _rebase_sample()["thing_vec"]["a"] == 2.0  # the stored mark is not touched


def test_rebase_recovers_raw_from_an_old_mark_with_the_correction_it_ran_with():
    # No raw_vec: divide out the full correction (mult(rx, None)), then apply
    # the one in force now for that raw range - here faded to nothing.
    def mult(rx, raw):
        full = {"a": 2.0, "b": 1.0}[rx]
        return full if raw is None or raw > 2.5 else 1.0
    _m, rx_at = _fns({})
    (s,) = truth.rebase([_rebase_sample(raw=False)], mult, rx_at, 0.5)
    assert s["thing_vec"]["a"] == 1.0
    assert s["floors"]["F"]["weighted"][0][2] == 100.0


def test_rebase_keeps_what_it_cannot_place():
    (s,) = truth.rebase([_rebase_sample()], lambda rx, raw: None, lambda *a: None, 0.5)
    assert s["thing_vec"] == {"a": 2.0, "b": 3.0}
    assert s["floors"]["F"]["weighted"][0][2] == 200.0


def test_rebase_takes_the_vertical_leg_off_again():
    mult = lambda rx, raw: 1.0  # noqa: E731
    rx_at = lambda _f, x, _y: ("a", 1.2) if x == 0.0 else ("b", None)  # noqa: E731
    s = _rebase_sample()
    s["raw_vec"] = {"a": 2.0, "b": 3.0}
    (out,) = truth.rebase([s], mult, rx_at, 0.5)
    assert abs(out["floors"]["F"]["weighted"][0][2] - 100.0 * (2.0 ** 2 - 1.2 ** 2) ** 0.5) < 1e-9
    assert out["floors"]["F"]["weighted"][0][4] == 200.0  # the slant stays the slant


def test_the_buffer_holds_its_points_as_tuples_the_collector_ignores():
    """A tuple that holds only numbers is dropped from the cyclic collector's
    books at its first collection; a list never is. The buffer is 48 samples
    per thing of these, replaced continuously."""
    import gc

    from sextant import truth as truth_mod

    buf = truth_mod.Buffer()
    buf.remember("e", [{"floor": "F", "weighted": [[1, 2, 3, 0.5], [4.0, 5.0, 6.0, 1.0]], "bounds": [0, 0, 10, 10],
                        "min_wr": 0.001, "scale": 100.0}], {"rx": 1.5}, 1.0, "fused", now=100.0)
    fj = buf.samples("e")[0]["floors"]["F"]
    assert fj["weighted"] == ((1.0, 2.0, 3.0, 0.5), (4.0, 5.0, 6.0, 1.0))
    assert fj["bounds"] == (0.0, 0.0, 10.0, 10.0)
    gc.collect()
    assert not gc.is_tracked(fj["weighted"]) and not gc.is_tracked(fj["weighted"][0])
    assert not gc.is_tracked(fj["bounds"])


def test_a_mark_scores_the_fit_with_the_other_floors_proxies_beside_it():
    """Borrowed points are kept with the sample and re-solved as one extra,
    unappliable row; only when asked, so "current settings" stays rows[0]."""
    b = truth.Buffer()
    S = 100.0
    own = [(0.0, 0.0, 5.0 * S, 1.0, 5.0 * S), (600.0, 0.0, 5.0 * S, 1.0, 5.0 * S), (300.0, 800.0, 5.0 * S, 1.0, 5.0 * S)]
    job = {"floor": "F", "weighted": own, "bounds": (-200, -200, 1000, 1000), "min_wr": 50.0, "scale": S}
    below = ((300.0, 300.0, 0.5 * S, 0.5, 1.0 * S),)          # a light under the floor, right at the mark
    for i in range(4):
        b.remember("cat", [job], {}, 1.0, "geometric", now=i, cross={"F": (below, [["light", 0.5]])} if i else None)
    samples = b.samples("cat")
    assert "cross" not in samples[0]["floors"]["F"] and samples[1]["floors"]["F"]["cross"] == below
    args = (samples, "F", (300.0, 300.0), S, lambda p: None, sextant._solve_floor_jobs, lambda gain: None)
    assert all(not r.get("cross") for r in truth.evaluate(*args))
    rows = truth.evaluate(*args, cross=True)
    shadow = next(r for r in rows if r.get("cross"))
    plain = next(r for r in rows if not r.get("cross"))
    assert shadow["estimator"] == "cross-floor" and shadow["samples"] == 3 and plain["samples"] == 4
    assert shadow["alone_m"] is not None and 0 <= shadow["alone_room_ok"] <= 1   # same three cycles, no borrowing
    assert shadow["mean_m"] <= plain["mean_m"]


def test_influencers_are_the_pins_the_match_leans_on():
    refs = [{"slug": "mark:7", "address": None, "x": 100.0, "y": 100.0, "vector": {"a": 2.0, "b": 8.0}},
            {"slug": "mark:9", "address": None, "x": 900.0, "y": 900.0, "vector": {"a": 8.0, "b": 2.0}},
            {"slug": "r1", "address": "a", "x": 0.0, "y": 0.0, "vector": {"a": 0.5, "b": 7.0}}]
    near7 = [{"thing_vec": {"a": 2.0, "b": 8.0}}] * 10 + [{"thing_vec": None}]
    assert truth.influencers(near7, refs, k=3) == [7]           # 9 scores too far behind to be a neighbour
    between = [{"thing_vec": {"a": 4.0, "b": 4.0}}] * 3
    assert truth.influencers(between, refs, k=3) == [7, 9]      # receivers' own references are never pins
    # A pin matched in one cycle out of eleven does not guide the thing.
    assert truth.influencers(near7 + [{"thing_vec": {"a": 8.0, "b": 2.0}}], refs, k=1) == [7]
    assert truth.influencers([], refs) == [] and truth.influencers(near7, None) == []


def test_pin_health_flags_copies_far_pins_and_pins_that_hurt_their_neighbours():
    def mark(i, entity="phone", x=1.0, took=10.0):
        return {"id": i, "entity": entity, "floor": "F", "x": x, "y": 1.0, "t": took + 5, "samples": [{"t": took}]}
    marks = [mark(1), mark(2),                  # 2 is 1 again, from the same cycles
             mark(3, took=90.0),                # the same point another day is a second opinion, not a copy
             mark(4, "tag", 2.0), mark(5, x=3.0), mark(6, x=4.0), mark(7, x=5.0), mark(8, x=6.0)]
    effects = {
        4: {"own_m": 7.0, "without": {}},                    # its own ranges solve 7 m away
        6: {"own_m": 1.0, "without": {5: 1.2, 8: 0.6}},      # worse with 5 and with 8
        7: {"own_m": 2.0, "without": {5: 0.4, 8: -0.6}},     # worse with 5, better with 8
    }
    rows = truth.pin_health(marks, effects)
    assert [r["id"] for r in rows] == [5, 4, 2]              # 8 hurts one and helps one: not flagged
    hurts, far, copy = rows
    assert hurts["reasons"] == ["hurts"] and hurts["net_m"] == 0.8 and (hurts["hurts"], hurts["helps"], hurts["used_by"]) == (2, 0, 2)
    assert hurts["worst"] == {"id": 6, "m": 1.2}
    assert far["reasons"] == ["far"] and far["own_m"] == 7.0
    assert copy["reasons"] == ["duplicate"] and copy["duplicate_of"] == 1
    assert "samples" not in copy
    # With few proxies every pin reads far: none stands out, so none is "far".
    assert truth.pin_health(marks[3:5], {4: {"own_m": 7.0, "without": {}}, 5: {"own_m": 6.5, "without": {}}}) == []
    # With two pins the usual error is the lower one, so the far one of the pair still shows.
    assert [r["id"] for r in truth.pin_health(marks[3:5], {4: {"own_m": 10.0, "without": {}}, 5: {"own_m": 1.0, "without": {}}})] == [4]
    assert truth.pin_health([], {}) == []


def _raw(t, scale=1.0, **over):
    vec = {"a": 1.0, "b": 2.0, "c": 3.0, "d": 4.0, **over}
    return {"t": t, "gain": 1.0, "thing_vec": dict(vec), "raw_vec": {k: v * scale for k, v in vec.items()}, "floors": {"F": {}}}


def test_drift_is_the_median_log_ratio_over_shared_proxies():
    old = [_raw(0), _raw(1)]
    assert truth.drift(old, [_raw(2)]) == 0.0
    assert math.isclose(truth.drift(old, [_raw(2, scale=1.5)]), math.log(1.5))
    # Fewer than three proxies in common says nothing.
    assert truth.drift([{"raw_vec": {"a": 1.0, "b": 2.0}}], [{"raw_vec": {"a": 1.0, "b": 2.0}}]) is None


def test_drift_falls_back_to_thing_vec_and_ignores_the_reference_gain():
    # A pin from before raw_vec: compared on the thing's ranges, which the gain does not touch.
    old = [{"gain": 1.0, "thing_vec": {"a": 1.0, "b": 2.0, "c": 3.0}}]
    new = [{"gain": 1.4, "thing_vec": {"a": 1.0, "b": 2.0, "c": 3.0}, "raw_vec": {"a": 9.0, "b": 9.0, "c": 9.0}}]
    assert truth.drift(old, new) == 0.0


def test_a_slow_walk_is_caught_by_the_origin():
    mark = {"id": 1, "samples": [_raw(0)]}
    mark["origin"] = truth.origin(mark["samples"])
    scale, t = 1.0, 0
    while "stale" not in mark and t < 20:
        t += 1
        scale *= 1.2              # each step passes on its own
        truth.refresh(mark, [_raw(t, scale=scale)], now=t)
    assert "stale" in mark and scale <= math.exp(truth.KEEP_MAX_TOTAL) * 1.2 + 1e-9
    assert mark["refreshed"] < t


def test_refresh_takes_matching_samples_and_marks_a_moved_thing_stale():
    mark = {"id": 1, "samples": [_raw(0)]}
    assert truth.refresh(mark, [_raw(10, scale=1.1)], now=10) < truth.KEEP_MAX_DRIFT
    assert mark["refreshed"] == 10 and mark["samples"][0]["t"] == 10 and "stale" not in mark
    kept = mark["samples"]
    assert truth.refresh(mark, [_raw(20, scale=2.0)], now=20) > truth.KEEP_MAX_DRIFT
    assert mark["samples"] is kept and mark["stale"] == 20 and mark["refreshed"] == 10
    truth.refresh(mark, [_raw(30, scale=2.0)], now=30)
    assert mark["stale"] == 20   # first seen stays
    truth.refresh(mark, [_raw(40, scale=1.05)], now=40)
    assert "stale" not in mark and mark["refreshed"] == 40


class _Hass:
    def __init__(self):
        self.tasks = []

    def async_create_task(self, coro):
        self.tasks.append(coro)


def test_kept_pins_refresh_only_when_due_and_still_a_whole_window(monkeypatch):
    monkeypatch.setattr(sextant, "_truth_marks", [{"id": 7, "entity": "w", "floor": "F", "keep": True}, {"id": 8, "entity": "w", "floor": "F"}, {"id": 9, "entity": "x", "floor": "F", "keep": True}, {"id": 10, "entity": "w", "floor": "G", "keep": True}])
    monkeypatch.setattr(sextant, "_kept_pin_tried", {})
    monkeypatch.setattr(sextant, "_zone_state", {"w": {"still_since": 1000.0}})
    hass = _Hass()
    sextant._keep_pins_fresh(hass, "w", "F", 1000.0 + truth.DEFAULT_WINDOW_SECS - 1)
    assert not hass.tasks                      # not still long enough
    sextant._keep_pins_fresh(hass, "w", "F", 1000.0 + truth.DEFAULT_WINDOW_SECS)
    assert len(hass.tasks) == 1 and sextant._kept_pin_tried == {7: 1000.0 + truth.DEFAULT_WINDOW_SECS}
    sextant._keep_pins_fresh(hass, "w", "F", 2000.0)
    assert len(hass.tasks) == 1                # tried within the hour
    sextant._zone_state["w"]["still_since"] = None
    sextant._keep_pins_fresh(hass, "w", "F", 1000.0 + truth.KEEP_EVERY_S + truth.DEFAULT_WINDOW_SECS)
    assert len(hass.tasks) == 1                # moving
    for c in hass.tasks:
        c.close()


def test_refresh_kept_pins_saves_fresh_samples(monkeypatch, hass):
    store = {"marks": [{"id": 7, "entity": "w", "floor": "F", "x": 0, "y": 0, "keep": True, "samples": [_raw(0)]},
                       {"id": 8, "entity": "w", "floor": "F", "x": 0, "y": 0, "samples": [_raw(0)]}]}
    saved = []

    async def load(_h):
        return store

    async def save(_h, s):
        saved.append(s)
    monkeypatch.setattr(sextant, "load_truth", load)
    monkeypatch.setattr(sextant, "save_truth", save)
    buf = truth.Buffer()
    monkeypatch.setattr(sextant, "_truth_buffer", buf)
    for t in (100.0, 110.0, 120.0):
        buf._by_entity.setdefault("w", __import__("collections").deque()).append(_raw(t, scale=1.1))
    __import__("asyncio").run(sextant._refresh_kept_pins(hass, "w", [7, 8], 130.0))
    assert saved and store["marks"][0]["refreshed"] == 130.0 and len(store["marks"][0]["samples"]) == 3
    assert "refreshed" not in store["marks"][1]   # not kept
    assert sextant._truth_marks == store["marks"]


def _run(vals, t0=0.0):
    return [{"t": t0 + 15 * i, "thing_vec": v} for i, v in enumerate(vals)]


A = {"k": 0.5, "h": 7.0, "a": 4.0}
B = {"k": 7.0, "h": 0.6, "a": 3.0}


def test_trailing_run_cuts_the_walk_and_keeps_the_stand():
    kept, moved_t = truth.trailing_run(_run([A] * 4 + [B] * 5))
    assert len(kept) == 5 and moved_t == 45.0


def test_trailing_run_stand_only_keeps_everything():
    v = [{"k": 3.0, "h": 4.0, "a": 5.0}, {"k": 3.2, "h": 3.9, "a": 5.1}, {"k": 2.9, "h": 4.1, "a": 4.9}, {"k": 3.1, "h": 4.0, "a": 5.0}]
    kept, moved_t = truth.trailing_run(_run(v))
    assert len(kept) == 4 and moved_t is None


def test_trailing_run_leaves_too_few_after_a_fresh_move():
    kept, moved_t = truth.trailing_run(_run([A] * 6 + [B] * 2))
    assert len(kept) == 2 < truth.MIN_SAMPLES and moved_t == 75.0


def test_a_transition_cycle_does_not_hide_the_move():
    # Six at the old spot, one halfway, one at the new spot: anchored to the newest, only the last two agree.
    old, mid, new = {"a": 2.0, "b": 4.0, "c": 2.0}, {"a": 2.8, "b": 2.8, "c": 2.8}, {"a": 4.0, "b": 2.0, "c": 4.0}
    kept, _ = truth.trailing_run(_run([old] * 6 + [mid, new]))
    assert len(kept) == 2


def test_receiver_turnover_still_shows_a_move():
    # Only two receivers shared (drift() is None for fewer than three), both ranges doubled or halved.
    kept, _ = truth.trailing_run(_run([{"a": 2.0, "b": 4.0, "c": 2.0}] * 6 + [{"a": 4.0, "b": 2.0, "d": 4.0}] * 3))
    assert len(kept) == 3
    kept, _ = truth.trailing_run(_run([{"a": 2.0}] * 4 + [{"z": 2.0}] * 3))     # nothing shared: a boundary too
    assert len(kept) == 3


def test_pin_samples_finds_the_move_over_cycles_from_other_floors():
    b = truth.Buffer()
    for i in range(6):
        jobs, vec, gain = _sample(i, floor="F")
        b.remember("phone", jobs, {"a": 2.0, "b": 4.0, "c": 2.0}, gain, "fused", now=100 + i)
    for i in range(3):
        jobs, vec, gain = _sample(i, floor="G")
        b.remember("phone", jobs, {"a": 4.0, "b": 2.0, "c": 4.0}, gain, "fused", now=110 + i)
    kept, moved_t = truth.pin_samples(b, "phone", "F", since=0)
    assert kept == [] and moved_t == 105          # back on F, but the earlier F visit is not this spot
    jobs, vec, gain = _sample(0, floor="F")
    for i in range(3):
        b.remember("phone", jobs, {"a": 4.0, "b": 2.0, "c": 4.0}, gain, "fused", now=120 + i)
    kept, _ = truth.pin_samples(b, "phone", "F", since=0)
    assert [s["t"] for s in kept] == [120, 121, 122]


def test_truth_marks_score_candidate_corrections():
    # Four proxies on a 10 m square; the thing sits at the centre. Proxy "a"
    # reads 1.5x long, so a correction of 1/1.5 on it should put the mark right.
    corners = {"a": (0.0, 0.0), "b": (1000.0, 0.0), "c": (1000.0, 1000.0), "d": (0.0, 1000.0)}
    layout = {"floor": [{"name": "F", "scale": 100.0, "receivers": [
        {"entity_id": f"sensor.{k}", "address": k, "cords": {"x": x, "y": y}} for k, (x, y) in corners.items()]}]}
    true_m = math.hypot(500.0, 500.0) / 100.0
    raw = {k: true_m * (1.5 if k == "a" else 1.0) for k in corners}
    weighted = [(x, y, raw[k] * 100.0, 1.0, raw[k] * 100.0) for k, (x, y) in corners.items()]
    sample = {"t": 0, "gain": 1.0, "thing_vec": dict(raw), "raw_vec": dict(raw),
              "floors": {"F": {"weighted": weighted, "bounds": (-100, -100, 1100, 1100), "min_wr": 50.0, "scale": 100.0}}}
    mark = {"id": 1, "entity": "phone", "floor": "F", "x": 500.0, "y": 500.0, "samples": [sample] * 4}
    other_floor = {**mark, "id": 2, "floor": "G"}
    slugs = [f"sensor.{k}" for k in corners]
    out = sextant.truth_errors_by_corrections(layout, [mark, other_floor], "F", {
        "none": {s: 1.0 for s in slugs},
        "new": {s: (1 / 1.5 if s == "sensor.a" else 1.0) for s in slugs},
    })
    assert out["marks"] == 1
    assert out["new_m"] < 0.05 < out["none_m"]
    assert sextant.truth_errors_by_corrections(layout, [other_floor], "F", {"none": {}}) is None
    # A mark from before raw readings were kept cannot tell the candidates apart: left out.
    legacy = {**mark, "samples": [{k: v for k, v in sample.items() if k != "raw_vec"}] * 4}
    assert sextant.truth_errors_by_corrections(layout, [legacy], "F", {"none": {}, "new": {}}) is None
