"""Regression tests for the positioning maths, run against the real `sextant`
module (Home Assistant stubbed by conftest). Covers the pieces most likely to
regress silently: the trilateration solver, receiver mount-height slant
correction, 3D calibration ground truth, and the floor hypothesis-competition
election helpers.
"""
import asyncio
import types
import math

import pytest

import sextant
from sextant import api as api_mod
from sextant import calibration as cal_mod
from conftest import make_hass

SCALE = 40.0  # px per metre


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


# --------------------------------------------------------------------------- #
# Trilateration solver
# --------------------------------------------------------------------------- #
def test_trilaterate_recovers_known_point():
    d = math.hypot(5, 5)
    pts = [(0, 0, d), (10, 0, d), (0, 10, d)]
    x, y = sextant.trilaterate(pts)
    assert abs(x - 5) < 0.05 and abs(y - 5) < 0.05


def test_trilaterate_zero_radius_survives():
    # Regression: a 0 radius must not divide-by-zero and abort the solve.
    res = sextant.trilaterate([(0, 0, 0.0), (10, 0, 10.0), (0, 10, 10.0)])
    assert res is not None


def test_stable_hint_solves_once_instead_of_the_full_battery():
    """A good stable_hint must skip straight to one solve rather than paying
    for the full 3-start battery every cycle even when nothing moved."""
    d = math.hypot(5, 5)
    pts = [(0, 0, d), (10, 0, d), (0, 10, d)]
    calls = []
    real_least_squares = sextant.fit_point
    try:
        sextant.fit_point = lambda *a, **kw: calls.append(1) or real_least_squares(*a, **kw)
        x, y = sextant.trilaterate(pts, stable_hint=(5.0, 5.0))
    finally:
        sextant.fit_point = real_least_squares
    assert len(calls) == 1
    assert abs(x - 5) < 0.05 and abs(y - 5) < 0.05


def test_stable_hint_falls_back_to_full_battery_when_it_fails():
    """A hint whose solve reports non-convergence must not cost accuracy: the
    caller falls through to exactly the same multi-start result as if no hint
    were given, not the failed hint solve's own (unreliable) answer."""
    d = math.hypot(5, 5)
    pts = [(0, 0, d), (10, 0, d), (0, 10, d)]
    real_least_squares = sextant.fit_point
    calls = []

    def fake(*a, **kw):
        r = real_least_squares(*a, **kw)
        calls.append(r)
        if len(calls) == 1:
            r.success = False  # force just the hint attempt to report failure
        return r

    try:
        sextant.fit_point = fake
        x_hint, y_hint = sextant.trilaterate(pts, stable_hint=(5.0, 5.0))
    finally:
        sextant.fit_point = real_least_squares

    assert len(calls) > 1  # fell through to the full battery, not just the hint
    x_plain, y_plain = sextant.trilaterate(pts)
    assert abs(x_hint - x_plain) < 1e-6 and abs(y_hint - y_plain) < 1e-6


def test_min_weight_radius_tames_a_spuriously_short_reading():
    truth = (140.0, 140.0)
    far = [
        (400.0, 140.0, 260.0),
        (140.0, 400.0, 260.0),
        (400.0, 400.0, math.hypot(260, 260)),
    ]
    liar = (100.0, 100.0, 0.01)          # claims the thing is basically on it
    honest = (140.0, 140.0, 20.0)        # 0.5 m at 40 px/m, corroborated
    pts = far + [liar, honest]
    d_unclamped = math.dist(sextant.trilaterate(pts), truth)
    d_clamped = math.dist(sextant.trilaterate(pts, min_weight_radius=20.0), truth)
    assert d_clamped < d_unclamped - 15.0  # the clamp pulls the fit off the liar


# --------------------------------------------------------------------------- #
# Thing height + slant correction
# --------------------------------------------------------------------------- #
def test_thing_height_default_and_override():
    assert sextant._thing_height({}) == sextant.THING_HEIGHT_M
    assert sextant._thing_height({"thing_height": 0.3}) == 0.3
    assert sextant._thing_height({"thing_height": 99}) == sextant.THING_HEIGHT_M  # out of range


def test_thing_height_robot_default():
    """A thing classed as a robot vacuum sits on the floor unless a height is set."""
    layout = {"thing_classes": {"robot_x": "robot", "phone": "phone"}, "thing_height": 0.7}
    assert sextant._thing_height(layout, "robot_x") == sextant.ROBOT_HEIGHT_M
    assert sextant._thing_height(layout, "phone") == 0.7
    layout["thing_heights"] = {"robot_x": 0.4}
    assert sextant._thing_height(layout, "robot_x") == 0.4   # a set height still wins


def _run_radii(state, unit="m", height=None, thing_height=None):
    class St:
        def __init__(self):
            self.state = state
            self.attributes = {"unit_of_measurement": unit}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
    if height is not None:
        rec["height"] = height
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    if thing_height is not None:
        data["thing_height"] = thing_height
    run(sextant.update_receiver_radii(Hass(), {"entity": "phone", "data": data}))
    return rec


def test_no_height_leaves_distance_alone():
    r = _run_radii("2.3")
    assert abs(r["distance"] - 2.3) < 1e-9
    assert abs(r["cords"]["r"] - 92.0) < 1e-6


def test_height_removes_vertical_leg_from_radius_only():
    # dz = 1.2 -> horizontal sqrt(2.3^2 - 1.2^2) = 1.962 m into the radius;
    # the election "distance" stays the calibrated slant (cross-floor safe).
    r = _run_radii("2.3", height=2.2)
    assert abs(r["cords"]["r"] - 1.9621 * SCALE) < 0.1
    assert abs(r["distance"] - 2.3) < 1e-9


def test_height_underneath_floors_radius_at_min_weight_radius():
    # slant < vertical leg used to collapse to EXACTLY 0 px — the singularity
    # behind the 1.7.0 regression. Now floored at MIN_WEIGHT_RADIUS_M (0.5 m).
    # (A leg of 1 m or more drops such a reading instead; see test_bermuda_source.)
    r = _run_radii("0.5", height=1.9)
    assert abs(r["cords"]["r"] - sextant.MIN_WEIGHT_RADIUS_M * SCALE) < 1e-9


def test_nan_and_out_of_range_height_ignored():
    assert abs(_run_radii("2.3", height=float("nan"))["cords"]["r"] - 92.0) < 1e-6
    assert abs(_run_radii("2.3", height=float("inf"))["cords"]["r"] - 92.0) < 1e-6
    assert abs(_run_radii("2.3", height=25)["cords"]["r"] - 92.0) < 1e-6


# --------------------------------------------------------------------------- #
# Calibration ground truth (2D vs 3D)
# --------------------------------------------------------------------------- #
def _cal(ha=None, hb=None):
    return {"receivers": {
        "a": {"x": 0.0, "y": 0.0, "scale": SCALE, "floor": "F", "height": ha},
        "b": {"x": 120.0, "y": 0.0, "scale": SCALE, "floor": "F", "height": hb},
    }}


def test_true_distance_2d_when_heights_absent_or_partial():
    assert abs(cal_mod._true_distance_m(_cal(), "a", "b") - 3.0) < 1e-9
    assert abs(cal_mod._true_distance_m(_cal(ha=2.2), "a", "b") - 3.0) < 1e-9


def test_true_distance_3d_when_both_heights_present():
    # 3 m apart on the map, 0.3 m vs 2.2 m high -> sqrt(9 + 1.9^2) = 3.551 m.
    assert abs(cal_mod._true_distance_m(_cal(ha=0.3, hb=2.2), "a", "b") - 3.5511) < 1e-3


# --------------------------------------------------------------------------- #
# Floor election helpers
# --------------------------------------------------------------------------- #
def test_score_rewards_agreement_and_coverage():
    good = [(x, y, math.hypot(x - 400, y - 400), 1.0)
            for (x, y) in [(0, 0), (800, 0), (0, 800), (800, 800), (400, 0)]]
    conf, rms, cov = sextant._score_floor_fit((400.0, 400.0), good, SCALE)
    assert rms < 1e-6 and cov == 1.0 and conf > 0.99

    bad = [(0, 0, 40.0, 1.0), (800, 0, 40.0, 1.0), (0, 800, 40.0, 1.0)]
    conf_bad, rms_bad, _ = sextant._score_floor_fit((400.0, 400.0), bad, SCALE)
    assert rms_bad > 5.0 and conf_bad < conf


def test_probabilities_converge_and_drop_renamed():
    sextant._floor_probability.clear()
    for _ in range(30):
        probs = sextant._update_floor_probabilities("e", {"a": 0.8, "b": 0.2})
    assert abs(probs["a"] - 0.8) < 0.02
    probs = sextant._update_floor_probabilities("e", {"c": 1.0}, valid_floors={"c"})
    assert "a" not in probs and "b" not in probs


def test_elect_hysteresis_and_dwell():
    # No incumbent: adopt the best immediately.
    floor, ch = sextant._elect_floor({"a": 0.6, "b": 0.4}, None, {"a", "b"}, None, now=0.0)
    assert floor == "a" and ch is None
    # Incumbent holds within the margin.
    floor, _ = sextant._elect_floor({"a": 0.52, "b": 0.48}, "b", {"a", "b"}, None, now=0.0)
    assert floor == "b"
    # A leading challenger must persist for switch_secs of WALL CLOCK before
    # switching - however many cycles that takes.
    ch, incumbent = None, "b"
    seen = []
    for t in (0.0, 10.0, 20.0, 59.0, 60.0, 70.0):
        incumbent, ch = sextant._elect_floor({"a": 0.7, "b": 0.3}, incumbent, {"a", "b"}, ch, now=t, switch_secs=60.0)
        seen.append(incumbent)
    assert seen == ["b", "b", "b", "b", "a", "a"]
    # A lapse in the lead ends the challenge; the clock restarts.
    ch = None
    _, ch = sextant._elect_floor({"a": 0.7, "b": 0.3}, "b", {"a", "b"}, ch, now=0.0, switch_secs=60.0)
    _, ch = sextant._elect_floor({"a": 0.5, "b": 0.5}, "b", {"a", "b"}, ch, now=30.0, switch_secs=60.0)
    assert ch is None
    floor, ch = sextant._elect_floor({"a": 0.7, "b": 0.3}, "b", {"a", "b"}, ch, now=61.0, switch_secs=60.0)
    assert floor == "b" and ch["since"] == 61.0
    # A wider margin (incumbent tenure bonus) can hold off the same lead.
    floor, ch = sextant._elect_floor({"a": 0.56, "b": 0.44}, "b", {"a", "b"}, None, now=0.0, margin=0.15)
    assert floor == "b" and "since" not in ch


def test_a_still_thing_in_a_locked_room_keeps_its_floor_against_a_small_lead():
    # Fry on the catwalk: Ground led by 0.01-0.08 and won the floor every few minutes.
    small, ch = {"a": 0.44, "b": 0.36}, None
    for t in (0.0, 240.0, 299.0):
        floor, ch = sextant._elect_floor(small, "b", {"a", "b"}, ch, now=t, switch_secs=60.0, margin=0.10, held=True)
        assert floor == "b"
    # Moving (the lock gone), the lead that has lasted all along wins at once.
    assert sextant._elect_floor(small, "b", {"a", "b"}, ch, now=290.0, switch_secs=60.0, margin=0.10)[0] == "a"
    # Held, a lead that lasts 5 min still wins: David's watch, up from the basement, read Basement for 9 min at 15.
    assert sextant._elect_floor(small, "b", {"a", "b"}, ch, now=300.0, switch_secs=60.0, margin=0.10, held=True)[0] == "a"
    # A small lead that has lasted and then grows past the margin wins at once, as before.
    assert sextant._elect_floor({"a": 0.6, "b": 0.4}, "b", {"a", "b"}, ch, now=290.0, switch_secs=60.0,
                                margin=0.10, held=True)[0] == "a"
    # A lead over the margin still wins while held.
    big, ch = {"a": 0.6, "b": 0.4}, None
    for t in (0.0, 60.0):
        floor, ch = sextant._elect_floor(big, "b", {"a", "b"}, ch, now=t, switch_secs=60.0, margin=0.10, held=True)
    assert floor == "a"


def test_a_parked_thing_keeps_its_floor_against_a_small_lead_for_a_quarter_hour():
    # The MacBook on the Kitchen peninsula: Second Floor led by 0.02 for up to 7 min, and won.
    small, ch = {"a": 0.38, "b": 0.36}, None
    for t in (0.0, 300.0, 899.0):
        floor, ch = sextant._elect_floor(small, "b", {"a", "b"}, ch, now=t, switch_secs=60.0, margin=0.10,
                                         held=True, parked=True)
        assert floor == "b"
    assert sextant._elect_floor(small, "b", {"a", "b"}, ch, now=900.0, switch_secs=60.0, margin=0.10,
                                held=True, parked=True)[0] == "a"
    # One noisy cycle over the margin after a long weak lead waits out the dwell first.
    big = {"a": 0.6, "b": 0.4}
    _, ch2 = sextant._elect_floor(small, "b", {"a", "b"}, None, now=0.0, switch_secs=60.0, margin=0.10, parked=True)
    assert sextant._elect_floor(big, "b", {"a", "b"}, ch2, now=600.0, switch_secs=60.0, margin=0.10, parked=True)[0] == "b"
    # A lead over the margin (carried upstairs) still wins after the dwell.
    big, ch = {"a": 0.6, "b": 0.4}, None
    for t in (0.0, 60.0):
        floor, ch = sextant._elect_floor(big, "b", {"a", "b"}, ch, now=t, switch_secs=60.0, margin=0.10, parked=True)
    assert floor == "a"


def test_a_small_lead_that_lasts_wins_the_floor():
    probs, ch, seen = {"a": 0.46, "b": 0.40}, None, []
    for t in (0.0, 100.0, 239.0, 240.0):
        floor, ch = sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=t, switch_secs=60.0, margin=0.15)
        seen.append(floor)
    assert seen == ["b", "b", "b", "a"]   # 4 x switch_secs of unbroken lead
    # Any lapse restarts the clock.
    _, ch = sextant._elect_floor(probs, "b", {"a", "b"}, None, now=0.0, switch_secs=60.0, margin=0.15)
    _, ch = sextant._elect_floor({"a": 0.4, "b": 0.46}, "b", {"a", "b"}, ch, now=200.0, switch_secs=60.0, margin=0.15)
    floor, ch = sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=250.0, switch_secs=60.0, margin=0.15)
    assert floor == "b" and ch["led"] == 250.0
    # A short switch_secs still waits FLOOR_LASTING_LEAD_MIN_S; the scores must agree.
    _, ch = sextant._elect_floor(probs, "b", {"a", "b"}, None, now=0.0, switch_secs=0.0, margin=0.15)
    assert sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=60.0, switch_secs=0.0, margin=0.15)[0] == "b"
    floor, vetoed = sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=120.0, switch_secs=0.0, margin=0.15,
                                         scores={"a": 0.5, "b": 0.6})
    assert floor == "b" and "since" not in vetoed   # a vetoed small lead must not hold the room
    assert sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=120.0, switch_secs=0.0, margin=0.15)[0] == "a"
    # Two challengers trading first place: the incumbent has still been behind all along.
    ch, three = None, {"a", "b", "c"}
    for t, p in ((0.0, {"a": 0.40, "b": 0.34, "c": 0.26}), (100.0, {"a": 0.33, "b": 0.30, "c": 0.37}),
                 (239.0, {"a": 0.40, "b": 0.34, "c": 0.26})):
        floor, ch = sextant._elect_floor(p, "b", three, ch, now=t, switch_secs=60.0, margin=0.15)
        assert floor == "b"
    assert sextant._elect_floor({"a": 0.40, "b": 0.34, "c": 0.26}, "b", three, ch, now=240.0, switch_secs=60.0, margin=0.15)[0] == "a"


# --------------------------------------------------------------------------- #
# Receiver leave-one-out self-localization (run_selftest)
# --------------------------------------------------------------------------- #
def _hass_with(receivers, samples, scale=SCALE, floor="F"):
    """Fake hass carrying a Sextant layout + calibration samples for run_selftest."""
    hass = make_hass()
    recs = []
    for r in receivers:
        d = {"entity_id": r[0], "cords": {"x": r[1], "y": r[2]}}
        if len(r) > 3 and r[3] is not None:
            d["height"] = r[3]
        recs.append(d)
    hass.data.setdefault("sextant", {})["layout"] = {
        "floor": [{"name": floor, "scale": scale, "receivers": recs}]
    }
    api_mod._registered(hass, "window")[object()] = lambda: samples   # as Sextant Calibration gives its window
    return hass


def _exact_samples(receivers, scale=SCALE):
    """samples["target|rx"] = the true slant distance, so a faithful solve
    recovers each receiver exactly (heights, when set, are corrected back out)."""
    pos = {r[0]: (r[1], r[2], (r[3] if len(r) > 3 else None)) for r in receivers}
    s = {}
    for a in pos:
        for b in pos:
            if a == b:
                continue
            ax, ay, ah = pos[a]
            bx, by, bh = pos[b]
            horiz = math.hypot(ax - bx, ay - by) / scale
            dz = (bh - ah) if (ah is not None and bh is not None) else 0.0
            slant = math.hypot(horiz, dz)
            s[f"{a}|{b}"] = [slant, slant, slant]
    return s


SQUARE = [("r1", 0, 0), ("r2", 100, 0), ("r3", 0, 100), ("r4", 100, 100)]


def test_selftest_recovers_receivers():
    res = sextant.run_selftest(_hass_with(SQUARE, _exact_samples(SQUARE)))
    assert res["counts"]["solved"] == 4
    assert all(r["error_m"] < 0.5 for r in res["receivers"])


def test_selftest_recovers_with_mount_heights():
    recs = [("r1", 0, 0, 1.0), ("r2", 100, 0, 3.0), ("r3", 0, 100, 2.0), ("r4", 100, 100, 3.0)]
    res = sextant.run_selftest(_hass_with(recs, _exact_samples(recs)))
    assert res["counts"]["solved"] == 4          # slant correction round-trips
    assert all(r["error_m"] < 0.5 for r in res["receivers"])


def test_selftest_names_the_proxy_drawn_in_the_wrong_place():
    # Seven proxies really here; the plan has r7 drawn 6 m from where it is.
    real = [("r1", 0, 0), ("r2", 10 * SCALE, 0), ("r3", 0, 10 * SCALE), ("r4", 10 * SCALE, 10 * SCALE),
            ("r5", 5 * SCALE, 0), ("r6", 0, 5 * SCALE), ("r7", 5 * SCALE, 5 * SCALE)]
    drawn = real[:6] + [("r7", 5 * SCALE, 11 * SCALE)]
    res = sextant.run_selftest(_hass_with(drawn, _exact_samples(real)))
    flagged = [r for r in res["receivers"] if r.get("misplaced")]
    assert [r["entity"] for r in flagged] == ["r7"]
    r7 = flagged[0]
    assert math.hypot(r7["est"][0] - 5 * SCALE, r7["est"][1] - 5 * SCALE) / SCALE < 1.0
    assert r7["fit_m"] < r7["placed_fit_m"]
    # Placed right, nothing is flagged.
    assert not any(r.get("misplaced") for r in sextant.run_selftest(_hass_with(real, _exact_samples(real)))["receivers"])


def test_selftest_unsolved_when_too_few_neighbors():
    recs = SQUARE + [("r5", 200, 200)]           # r5 has no samples at all
    res = sextant.run_selftest(_hass_with(recs, _exact_samples(SQUARE)))
    solved = {r["entity"] for r in res["receivers"]}
    unsolved = {u["entity"] for u in res["unsolved"]}
    assert solved == {"r1", "r2", "r3", "r4"} and "r5" in unsolved


def test_selftest_error_grows_with_bad_distance():
    s = _exact_samples(SQUARE)
    for o in ("r2", "r3", "r4"):                  # inflate only r1's incoming links
        s[f"r1|{o}"] = [v * 1.6 for v in s[f"r1|{o}"]]
    res = sextant.run_selftest(_hass_with(SQUARE, s))
    err = {r["entity"]: r["error_m"] for r in res["receivers"]}
    # Only the distorted receiver is dragged off; the others still solve clean.
    assert err["r1"] > 0.2 and max(err["r2"], err["r3"], err["r4"]) < 0.05


def test_selftest_empty_layout_is_safe():
    res = sextant.run_selftest(make_hass())
    assert res["counts"]["placed"] == 0 and res["counts"]["solved"] == 0


def test_selftest_bounds_include_left_out_perimeter_receiver():
    # A receiver far outside the OTHER receivers' hull must still be recoverable:
    # the solver bounds cover ALL placed receivers (mirroring the live path), not
    # just the ones feeding this solve — otherwise it would clamp and over-report.
    recs = [("a", 0, 0), ("b", 50, 0), ("c", 0, 50), ("r", 200, 200)]
    res = sextant.run_selftest(_hass_with(recs, _exact_samples(recs)))
    err = {x["entity"]: x["error_m"] for x in res["receivers"]}
    assert err["r"] < 0.5   # not clamped to the a/b/c bounding box


def test_selftest_summary_reports_cep_and_worst():
    result = {
        "counts": {"placed": 3, "solved": 2, "unsolved": 1},
        "receivers": [
            {"entity": "a", "floor": "F", "error_m": 1.0},
            {"entity": "b", "floor": "F", "error_m": 3.0},
        ],
        "unsolved": [{"entity": "c"}],
    }
    state, attrs = sextant._selftest_summary(result)
    assert abs(state - attrs["cep95_m"]) < 1e-9        # state is CEP95
    assert abs(attrs["cep50_m"] - 2.0) < 1e-9          # median of [1, 3]
    assert abs(attrs["max_m"] - 3.0) < 1e-9 and abs(attrs["mean_m"] - 2.0) < 1e-9
    assert attrs["solved"] == 2 and attrs["placed"] == 3
    assert attrs["worst"].startswith("b")
    assert "F" in attrs["per_floor_cep95_m"]


def test_selftest_summary_unknown_when_none_solved():
    state, attrs = sextant._selftest_summary(
        {"counts": {"placed": 4, "solved": 0, "unsolved": 4}, "receivers": [], "unsolved": []})
    assert state is None and "cep95_m" not in attrs and attrs["solved"] == 0


def test_selftest_summary_end_to_end_near_zero():
    res = sextant.run_selftest(_hass_with(SQUARE, _exact_samples(SQUARE)))
    state, attrs = sextant._selftest_summary(res)
    assert state is not None and state < 0.5 and attrs["solved"] == 4


def test_selftest_accepts_explicit_samples_snapshot():
    # The executor path passes a pre-snapshotted samples dict; run_selftest must
    # use it instead of reading the (possibly concurrently-mutated) live deques.
    hass = _hass_with(SQUARE, {})            # empty LIVE samples
    res = sextant.run_selftest(hass, samples=_exact_samples(SQUARE))
    assert res["counts"]["solved"] == 4      # solved from the snapshot, not live state


def _linear_fit(points):
    """A plain (non-robust) weighted least-squares fit with trilaterate's exact
    objective, to prove soft_l1 does better on the SAME points."""
    import numpy as np
    import pytest
    least_squares = pytest.importorskip("scipy.optimize").least_squares

    def obj(X):
        x, y = X
        res = [math.hypot(xi - x, yi - y) - ri for xi, yi, ri in points]
        w = [1.0 / max(ri, 1e-3) ** 2 for _xi, _yi, ri in points]
        return np.sqrt(np.array(w)) * np.array(res)

    c = [float(np.mean([p[0] for p in points])), float(np.mean([p[1] for p in points]))]
    return least_squares(obj, c, method="trf").x


def test_robust_loss_beats_linear_on_an_outlier():
    # Four good receivers pin (200,200); one comparably-weighted outlier at
    # (400,400) reports ~141 px when it is really ~283 px away (a ~2x short,
    # through-wall-style read). soft_l1 must pull the fit off it more than plain
    # linear least-squares does — measured against a linear fit on identical pts.
    truth = (200.0, 200.0)
    good = [(0.0, 200.0, 200.0), (400.0, 200.0, 200.0),
            (200.0, 0.0, 200.0), (200.0, 400.0, 200.0)]
    pts = good + [(400.0, 400.0, 141.0)]
    d_soft = math.dist(sextant.trilaterate(pts), truth)
    d_linear = math.dist(_linear_fit(pts), truth)
    assert d_soft < d_linear              # robust loss helps...
    assert d_soft < 0.75 * d_linear       # ...by a clear margin (here ~0.62x)


# --------------------------------------------------------------------------- #
# Slant-singularity regression (the 1.7.0 accuracy collapse)
# --------------------------------------------------------------------------- #
def test_collapsed_radius_cannot_hijamie_the_fix():
    # THE 1.7.0 regression scenario: a height-corrected receiver whose filtered
    # slant latched below dz collapses its projected radius to the 0.5 m floor
    # while the thing is really ~5.7 m away. In a realistic mesh (8 honest
    # receivers at 1.5-5 m), weighting by the PROJECTION (old, 4-tuple
    # behaviour) hands the collapsed receiver dominant 1/r^2 weight and drags
    # the fix ~3 m toward it — the observed live swings. Weighting by the
    # measured SLANT (5th element) keeps the fix on the honest majority.
    truth = (200.0, 200.0)
    recs = [(140, 200), (260, 200), (200, 120), (200, 300),
            (80, 80), (340, 100), (100, 340), (360, 300)]
    honest = [(x, y, math.dist((x, y), truth)) for (x, y) in recs]
    liar_at = (360.0, 360.0)
    r_floor = sextant.MIN_WEIGHT_RADIUS_M * SCALE   # collapsed projection (20 px)
    slant_px = 1.5 * SCALE                      # measured slant ~ dz = 1.5 m
    min_wr = sextant.MIN_WEIGHT_RADIUS_M * SCALE

    old = [(x, y, r, 1.0) for (x, y, r) in honest]
    old.append((liar_at[0], liar_at[1], r_floor, 1.0))            # weight from projection
    new = [(x, y, r, 1.0, r) for (x, y, r) in honest]             # honest: slant == radius
    new.append((liar_at[0], liar_at[1], r_floor, 1.0, slant_px))  # weight from slant

    d_old = math.dist(sextant.trilaterate(old, min_weight_radius=min_wr), truth)
    d_new = math.dist(sextant.trilaterate(new, min_weight_radius=min_wr), truth)
    assert d_old > 2.0 * SCALE      # the old weighting really was hijacked (~3 m)
    assert d_new < 1.0 * SCALE      # the fix now stays within 1 m of truth


def test_jump_weight_ignores_sub_clamp_noise():
    min_wr = 20.0  # 0.5 m at 40 px/m
    # First sighting: fully trusted.
    assert sextant._jump_weight(10.0, None, min_wr) == 1.0
    # Steady radius: fully trusted (above or below the clamp).
    assert sextant._jump_weight(100.0, 100.0, min_wr) == 1.0
    assert sextant._jump_weight(2.0, 2.0, min_wr) == 1.0
    # Sub-clamp bouncing is RSSI noise, not motion: a thing genuinely next
    # to a receiver (readings jittering 0.05 <-> 0.45 m) must keep its most
    # informative receiver at full weight — the clamp exists to protect this.
    # (The slant-collapse case needs no gate: the projection floor keeps a
    # collapsed radius constant, and the slant weight radius bounds its pull.)
    assert sextant._jump_weight(2.0, 18.0, min_wr) == 1.0
    assert sextant._jump_weight(0.0, 18.0, min_wr) == 1.0
    # Genuine above-clamp jumps register as before.
    assert sextant._jump_weight(100.0, 150.0, min_wr) < 1.0
    assert sextant._jump_weight(100.0, 102.0, min_wr) > 0.9
    # A sub-clamp <-> far transition still reads as a big jump.
    assert sextant._jump_weight(10.0, 200.0, min_wr) < 0.05


def test_projection_floor_never_exceeds_raw_slant():
    # A receiver at ~thing height (dz ~ 0) has no singularity: an honest
    # 0.2 m reading must stay 0.2 m, not get inflated to the 0.5 m floor.
    r = _run_radii("0.2", height=1.0)  # thing_height default 1.0 -> dz = 0
    assert abs(r["cords"]["r"] - 0.2 * SCALE) < 1e-9


# --------------------------------------------------------------------------- #
# Per-thing height
# --------------------------------------------------------------------------- #
def test_thing_height_per_thing_precedence():
    data = {"thing_height": 0.7, "thing_heights": {"ankle": 0.1, "bogus": 99}}
    # Per-thing entry wins over the global override.
    assert sextant._thing_height(data, "ankle") == 0.1
    # Unknown / no entity falls back to the global override.
    assert sextant._thing_height(data, "phone") == 0.7
    assert sextant._thing_height(data) == 0.7
    # Out-of-range per-thing value falls through to the global.
    assert sextant._thing_height(data, "bogus") == 0.7
    # Nothing configured at all: the 1.0 m default.
    assert sextant._thing_height({}, "ankle") == sextant.THING_HEIGHT_M
    assert sextant._thing_height({"thing_heights": "junk"}, "ankle") == sextant.THING_HEIGHT_M
    # Bools are ints in Python: a hand-edited true/false must fall through,
    # not read as a valid 1.0/0.0 m height (frontend rejects them too).
    assert sextant._thing_height({"thing_height": 0.7,
                                "thing_heights": {"x": False}}, "x") == 0.7
    assert sextant._thing_height({"thing_height": True}) == sextant.THING_HEIGHT_M


def test_per_thing_height_feeds_slant_correction():
    # Same reading, receiver at 2.2 m: an ankle beacon (0.1 m) has a larger
    # vertical leg than the default 1.0 m, so its horizontal radius is shorter.
    class St:
        state = "2.3"
        attributes = {"unit_of_measurement": "m"}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    def radius(data):
        rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}, "height": 2.2}
        d = dict(data)
        d["floor"] = [{"name": "F", "scale": SCALE, "receivers": [rec]}]
        run(sextant.update_receiver_radii(Hass(), {"entity": "ankle", "data": d}))
        return rec["cords"]["r"]

    r_default = radius({})                                   # dz = 1.2
    r_ankle = radius({"thing_heights": {"ankle": 0.1}})    # dz = 2.1
    assert abs(r_default - math.sqrt(2.3**2 - 1.2**2) * SCALE) < 0.1
    assert abs(r_ankle - math.sqrt(2.3**2 - 2.1**2) * SCALE) < 0.1
    assert r_ankle < r_default


# --------------------------------------------------------------------------- #
# Per-thing ref-power trim (issue #92)
# --------------------------------------------------------------------------- #
def test_ref_offset_reads_and_validates():
    data = {"thing_ref_offsets": {"cat": -6.0, "big": 99, "boolish": True, "txt": "3"}}
    assert sextant._thing_ref_offset(data, "cat") == -6.0
    assert sextant._thing_ref_offset(data, "big") == 0.0        # out of range
    assert sextant._thing_ref_offset(data, "boolish") == 0.0    # bool is not a number here
    assert sextant._thing_ref_offset(data, "txt") == 0.0        # wrong type
    assert sextant._thing_ref_offset(data, "unknown") == 0.0    # no entry
    assert sextant._thing_ref_offset({}, "cat") == 0.0
    assert sextant._thing_ref_offset({"thing_ref_offsets": "junk"}, "cat") == 0.0


def test_ref_offset_distance_factor_matches_path_loss_model():
    # delta dB scales distance by 10 ** (delta / (10 * attenuation)).
    n = sextant.PATH_LOSS_EXPONENT
    assert sextant._thing_distance_factor({}, "cat") == 1.0     # unset = no-op
    f_up = sextant._thing_distance_factor({"thing_ref_offsets": {"cat": 6.0}}, "cat")
    f_dn = sextant._thing_distance_factor({"thing_ref_offsets": {"cat": -6.0}}, "cat")
    assert abs(f_up - 10 ** (6.0 / (10 * n))) < 1e-12
    assert f_up > 1.0 and f_dn < 1.0                          # + reads farther, - nearer
    assert abs(f_up * f_dn - 1.0) < 1e-12                     # symmetric in dB


def test_ref_trim_scales_the_live_radius():
    # A -6 dB trim must shrink the radius by the model's factor; the election
    # distance is scaled the same way (a per-thing constant).
    class St:
        state = "4.0"
        attributes = {"unit_of_measurement": "m"}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    def run_with(offsets):
        rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
        data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
        if offsets is not None:
            data["thing_ref_offsets"] = offsets
        run(sextant.update_receiver_radii(Hass(), {"entity": "cat", "data": data}))
        return rec

    plain = run_with(None)
    trimmed = run_with({"cat": -6.0})
    factor = 10 ** (-6.0 / (10 * sextant.PATH_LOSS_EXPONENT))
    assert abs(plain["cords"]["r"] - 4.0 * SCALE) < 1e-6
    assert abs(trimmed["cords"]["r"] - 4.0 * factor * SCALE) < 1e-6
    assert abs(trimmed["distance"] - 4.0 * factor) < 1e-9
    # Another thing's trim must not leak onto this one.
    other = run_with({"dog": -6.0})
    assert abs(other["cords"]["r"] - 4.0 * SCALE) < 1e-6


# --------------------------------------------------------------------------- #
# Stale distance readings (stuck values from a scanner that stopped hearing)
# --------------------------------------------------------------------------- #
class _Stamp:
    """Minimal stand-in for a state's tz-aware timestamp."""

    def __init__(self, age_secs):
        import time as _t
        self._ts = _t.time() - age_secs

    def timestamp(self):
        return self._ts


def _run_radii_aged(state, age_secs, max_age=None, stamp_attr="last_updated"):
    class St:
        def __init__(self):
            self.state = state
            self.attributes = {"unit_of_measurement": "m"}
            setattr(self, stamp_attr, _Stamp(age_secs))

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    if max_age is not None:
        data["reading_max_age"] = max_age
    run(sextant.update_receiver_radii(Hass(), {"entity": "cat", "data": data}))
    return rec


def test_fresh_reading_is_used():
    rec = _run_radii_aged("3.0", age_secs=2)
    assert abs(rec["distance"] - 3.0) < 1e-9
    assert abs(rec["cords"]["r"] - 3.0 * SCALE) < 1e-6


def test_stuck_reading_is_dropped_from_the_solve():
    # Older than READING_MAX_AGE_SECS: no "distance" key, so
    # extract_candidate_floors leaves this receiver out of the fix entirely.
    rec = _run_radii_aged("3.0", age_secs=sextant.READING_MAX_AGE_SECS + 10)
    assert "distance" not in rec


def test_stale_receiver_is_excluded_from_candidates():
    fresh = {"entity_id": "a", "cords": {"x": 0, "y": 0, "r": 40.0}, "distance": 1.0}
    stale = {"entity_id": "b", "cords": {"x": 80, "y": 0, "r": 40.0}}  # gate popped it
    data = [{"entity": "cat", "data": {"floor": [
        {"name": "F", "scale": SCALE, "receivers": [fresh, stale]}]}}]
    cands = sextant.extract_candidate_floors(data, "cat")
    assert len(cands) == 1 and len(cands[0]["cords"]) == 1   # only the fresh one


def test_reading_max_age_override_and_disable():
    # A tighter override drops a reading the default would have accepted.
    assert "distance" not in _run_radii_aged("3.0", age_secs=10, max_age=5)
    # 0 disables the gate: even an ancient reading is used (opt-out).
    assert _run_radii_aged("3.0", age_secs=9999, max_age=0)["distance"] == 3.0
    # Garbage override falls back to the default (still gates).
    assert "distance" not in _run_radii_aged("3.0", age_secs=9999, max_age=True)


def test_age_falls_back_to_last_changed_and_fails_open():
    # Only last_changed available: still gated.
    assert "distance" not in _run_radii_aged(
        "3.0", age_secs=9999, stamp_attr="last_changed")

    # No usable timestamp at all: fail OPEN (never blank the map on an
    # unexpected state object).
    class St:
        state = "3.0"
        attributes = {"unit_of_measurement": "m"}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}}
    run(sextant.update_receiver_radii(
        Hass(), {"entity": "cat", "data": {"floor": [
            {"name": "F", "scale": SCALE, "receivers": [rec]}]}}))
    assert rec["distance"] == 3.0


# --------------------------------------------------------------------------- #
# The vectorised objective + analytic Jacobian
# --------------------------------------------------------------------------- #
def _weighted_cost(pts, x, y, min_weight_radius=1e-3):
    """The cost trilaterate() minimises, written independently of it.

    Mirrors scipy's soft_l1: rho(z) = 2*(sqrt(1+z) - 1) applied to the squared
    residual scaled by f_scale.
    """
    total = 0.0
    fs = sextant.SOLVER_ROBUST_F_SCALE
    for pt in pts:
        xi, yi, ri = pt[0], pt[1], pt[2]
        wi = pt[3] if len(pt) > 3 else 1.0
        wri = pt[4] if len(pt) > 4 else ri
        w = wi / max(wri, min_weight_radius) ** 2
        res = (w ** 0.5) * (math.hypot(xi - x, yi - y) - ri)
        z = (res / fs) ** 2
        total += 2.0 * ((1.0 + z) ** 0.5 - 1.0)
    return total


def test_the_fit_is_a_local_minimum_of_the_weighted_cost():
    # Implementation-independent: whatever the objective and Jacobian are
    # written in, the point that comes back must be a minimum of the cost the
    # docstring describes. This is what protects the analytic Jacobian — a
    # wrong derivative still converges, just to the wrong place.
    cases = [
        [(0.0, 0.0, 141.4), (200.0, 0.0, 141.4), (100.0, 200.0, 100.0)],
        [(120.0, 120.0, 210.0, 0.9, 210.0), (640.0, 140.0, 300.0, 0.8, 300.0),
         (380.0, 420.0, 190.0, 1.0, 190.0), (80.0, 400.0, 330.0, 0.7, 330.0)],
        [(50.0, 50.0, 90.0), (400.0, 60.0, 260.0), (240.0, 380.0, 180.0),
         (600.0, 300.0, 400.0), (120.0, 300.0, 130.0)],
    ]
    for pts in cases:
        got = sextant.trilaterate(pts)
        assert got is not None
        x, y = got
        here = _weighted_cost(pts, x, y)
        for dx, dy in ((1.0, 0), (-1.0, 0), (0, 1.0), (0, -1.0),
                       (0.7, 0.7), (-0.7, -0.7)):
            assert _weighted_cost(pts, x + dx, y + dy) >= here - 1e-9, (
                f"moving by ({dx}, {dy}) lowered the cost: not a minimum")


def test_a_fit_sitting_exactly_on_a_receiver_is_finite():
    # The analytic Jacobian divides by the distance from the fit to each
    # receiver, which is 0 when the fit lands exactly on one. Without the floor
    # that row is NaN and poisons the whole step.
    pts = [(100.0, 100.0, 0.0), (300.0, 100.0, 200.0), (100.0, 300.0, 200.0)]
    got = sextant.trilaterate(pts)
    assert got is not None
    x, y = got
    assert math.isfinite(x) and math.isfinite(y)
    assert abs(x - 100.0) < 1.0 and abs(y - 100.0) < 1.0


def test_the_weight_radius_override_still_governs_the_weight():
    # The 5th element must keep overriding the radius used in the 1/r^2 weight
    # after vectorisation — this is the 1.7.0 regression guard.
    truth = [(0.0, 0.0, 300.0), (600.0, 0.0, 300.0), (300.0, 500.0, 250.0)]
    # A receiver whose projected radius collapsed to ~0 but whose MEASURED
    # slant was large must not be allowed to dominate.
    hijack = truth + [(600.0, 500.0, 0.001, 1.0, 400.0)]
    naive = truth + [(600.0, 500.0, 0.001)]
    with_override = sextant.trilaterate(hijack)
    without = sextant.trilaterate(naive)
    assert with_override is not None and without is not None
    # Without the override the fit is dragged onto the collapsed receiver.
    assert math.hypot(without[0] - 600.0, without[1] - 500.0) < \
        math.hypot(with_override[0] - 600.0, with_override[1] - 500.0)


def test_multistart_never_worse_than_centroid_only_and_sometimes_better():
    """trilaterate() solves from several starts and keeps the lowest cost.

    The soft_l1 objective is multi-modal once gross outliers are present, so a
    single descent from the receiver centroid can settle in a worse basin. This
    asserts the invariant that makes multi-start safe — it is never worse than
    the centroid-only fit it replaced — and that it does actually escape a
    worse basin on at least some inputs, so the extra solves are earning their
    keep rather than silently doing nothing.
    """
    import numpy as np

    rng = np.random.default_rng(4)
    # A deliberately awkward ring of receivers: symmetric layouts are where
    # multiple minima live.
    ang = np.linspace(0, 2 * np.pi, 9, endpoint=False)
    recv = np.column_stack((500 + 400 * np.cos(ang), 500 + 400 * np.sin(ang)))
    bounds = (recv[:, 0].min(), recv[:, 1].min(), recv[:, 0].max(), recv[:, 1].max())

    strictly_better = 0
    for _ in range(60):
        truth = rng.uniform([bounds[0], bounds[1]], [bounds[2], bounds[3]])
        d = np.hypot(recv[:, 0] - truth[0], recv[:, 1] - truth[1])
        meas = d * np.exp(rng.normal(0, 0.25, size=len(recv)))
        # Two gross outliers, which is what creates the extra minima.
        meas[rng.choice(len(recv), size=2, replace=False)] *= rng.uniform(2.5, 6.0)
        known = [(float(p[0]), float(p[1]), float(r)) for p, r in zip(recv, meas)]

        got = sextant.trilaterate(known, bounds=bounds, min_weight_radius=0.5 * 100)
        assert got is not None

        # Rebuild the same residual to score both fits on one objective.
        px, py = recv[:, 0], recv[:, 1]
        pr = np.array([k[2] for k in known])
        sqrt_w = np.sqrt(1.0 / np.maximum(pr, 0.5 * 100) ** 2)

        def obj(X, px=px, py=py, pr=pr, sqrt_w=sqrt_w):
            return sqrt_w * (np.hypot(px - X[0], py - X[1]) - pr)

        centroid = np.array([px.mean(), py.mean()])

        def jac(X, px=px, py=py, sqrt_w=sqrt_w):
            dx, dy = X[0] - px, X[1] - py
            dd = np.maximum(np.hypot(dx, dy), 1e-9)
            return np.column_stack((sqrt_w * dx / dd, sqrt_w * dy / dd))

        # Same solver, single start from the centroid: the comparison must be
        # apples to apples, or a solver's own convergence tolerance (scipy's
        # trf polishes ~1e-5 tighter than the numpy LM) masquerades as a
        # multi-start regression.
        single = sextant.solver_numpy.least_squares_bounded_soft_l1(
            obj, centroid, jac,
            ([bounds[0], bounds[1]], [bounds[2], bounds[3]]),
            f_scale=sextant.SOLVER_ROBUST_F_SCALE, xtol=sextant.SOLVER_XTOL,
        )

        def cost(res):
            z = (res / sextant.SOLVER_ROBUST_F_SCALE) ** 2
            return 0.5 * float(np.sum(sextant.SOLVER_ROBUST_F_SCALE ** 2
                                      * 2.0 * (np.sqrt(1.0 + z) - 1.0)))

        c_multi = cost(obj(np.array(got)))
        c_single = cost(obj(single.x))

        # Never worse, beyond what stopping at SOLVER_XTOL leaves on the table:
        # two descents into one basin stop a hair apart (seen: 2.4e-4 of the cost).
        assert c_multi <= c_single * (1 + 1e-3) + 1e-9
        if c_multi < c_single * (1 - 1e-6):
            strictly_better += 1

    assert strictly_better > 0, "multi-start never improved on centroid-only"


# ---------------------------------------------------------------------------
# Sensor writes must tolerate an entity that was never added to HA
# ---------------------------------------------------------------------------


class _FakeSensor:
    def __init__(self, live):
        self.hass = object() if live else None
        self._state = None
        self._attrs = {}
        self.writes = 0

    def async_write_ha_state(self):
        self.writes += 1


def test_sensor_state_write_skips_an_entity_without_hass():
    """A sensor the user disabled in the registry is cached but never added,
    so it has no hass; writing to it raised every self-test cycle."""
    hass = make_hass()
    dead, live = _FakeSensor(False), _FakeSensor(True)
    hass.data["sextant_sensors"] = {"sensor.dead": dead, "sensor.live": live}

    sextant.update_sextant_sensor_state(hass, "sensor.dead", 1.5, {"a": 1})
    sextant.update_sextant_sensor_state(hass, "sensor.live", 2.5)

    assert dead.writes == 0
    assert dead._state == 1.5 and dead._attrs == {"a": 1}  # kept for a later enable
    assert live.writes == 1 and live._state == 2.5
    assert sextant._sensor_is_live(hass, "sensor.dead") is False
    assert sextant._sensor_is_live(hass, "sensor.live") is True
    assert sextant._sensor_is_live(hass, "sensor.missing") is False


def test_registry_device_iteration_handles_both_registry_shapes():
    """Newer HA yields DeviceEntry objects from `dev_reg.devices`; older HA
    yielded device ids from a mapping. Both must produce entries."""
    entry_a, entry_b = object(), object()
    new_style = types.SimpleNamespace(devices=[entry_a, entry_b])
    assert list(sextant._iter_registry_devices(new_style)) == [entry_a, entry_b]

    old_style = types.SimpleNamespace(devices={"id-a": entry_a, "id-b": entry_b})
    assert list(sextant._iter_registry_devices(old_style)) == [entry_a, entry_b]


# ---------------------------------------------------------------------------
# Tuning knobs (sextant.set_tuning)
# ---------------------------------------------------------------------------


def test_tuning_reads_validated_values_and_falls_back():
    layout = {"tuning": {
        "zone_switch_secs": 45, "distance_estimator": "median", "zone_hysteresis": False,
        "solver_max_receivers": 999,      # out of range -> default
        "stationary_speed": True,         # bool is not a number -> default
        "median_min_samples": "3",        # wrong type -> default
    }}
    assert sextant._tuning(layout, "zone_switch_secs") == 45.0
    assert isinstance(sextant._tuning(layout, "zone_switch_secs"), float)
    assert sextant._tuning(layout, "distance_estimator") == "median"
    assert sextant._tuning(layout, "zone_hysteresis") is False
    assert sextant._tuning(layout, "solver_max_receivers") == 8
    assert sextant._tuning(layout, "stationary_speed") == 0.3
    assert sextant._tuning(layout, "median_min_samples") == 3
    assert sextant._tuning([], "floor_switch_secs") == 60.0
    assert sextant._tuning({"tuning": "junk"}, "floor_switch_secs") == 60.0
    assert sextant._coerce_tuning("distance_estimator", "mean", None) is None
    assert sextant._coerce_tuning("zone_hysteresis", False, None) is False


def test_median_window_per_class():
    layout = {"thing_classes": {"p": "phone", "c": "cat", "t": "tag"},
              "tuning": {"median_window_secs": 20, "median_window_class_secs": {"phone": 10, "paw": 30}}}
    assert sextant._median_window(layout, "p") == 10.0   # its own class
    assert sextant._median_window(layout, "c") == 30.0   # its family
    assert sextant._median_window(layout, "t") == 20.0   # not named
    assert sextant._median_window(layout, "unclassed") == 20.0
    layout["tuning"]["median_window_class_secs"]["cat"] = 12
    assert sextant._median_window(layout, "c") == 12.0   # class beats family
    assert sextant._coerce_tuning("median_window_class_secs", {"phone": 1}, None) is None
    assert sextant._coerce_tuning("median_window_class_secs", {"phone": True}, None) is None
    assert sextant._coerce_tuning("median_window_class_secs", [10], None) is None
    assert sextant._median_window({"tuning": {"median_window_class_secs": "junk"}}, "p") == 15.0


# ---------------------------------------------------------------------------
# Nearest-receiver cap
# ---------------------------------------------------------------------------


def _entries(*distances):
    return [(d, ("pt", d), f"proxy_{d}") for d in distances]


def test_select_receivers_keeps_near_plus_nearest_k_and_drops_far():
    kept, heard = sextant._select_receivers(_entries(1, 2, 2.5, 4, 5, 6, 7, 9, 14, 20), 4, 12.0, 3.0)
    assert [p[1] for p in kept] == [1, 2, 2.5, 4]           # near-always + nearest 4
    kept, heard = sextant._select_receivers(_entries(0.5, 2.9, 2.95, 4, 5, 6), 3, 12.0, 3.0)
    assert [p[1] for p in kept] == [0.5, 2.9, 2.95]          # K coincides with the near set
    kept, heard = sextant._select_receivers(_entries(9, 14, 20, 30), 8, 12.0, 3.0)
    assert [p[1] for p in kept] == [9, 14, 20]               # never starved below three
    kept, heard = sextant._select_receivers(_entries(1, 2, 3, 14, 20), 8, 12.0, 3.0)
    assert [p[1] for p in kept] == [1, 2, 3]                 # beyond range dropped once 3 kept
    kept, heard = sextant._select_receivers(_entries(5, 4, 3, 2, 1), 0, 0.0, 0.0)
    assert [p[1] for p in kept] == [1, 2, 3, 4, 5]           # 0 = unlimited, sorted nearest-first
    kept, heard = sextant._select_receivers(_entries(1, 2, 3, 4, 5), 1, 0.0, 0.0)
    assert [p[1] for p in kept] == [1, 2, 3]                 # K clamps to the solver minimum
    # Which proxy said what rides along with the points it kept, nearest-first:
    # the points are anonymous coordinates, and a floor election that goes
    # wrong is diagnosed by who stopped being heard.
    assert heard == [("proxy_1", 1.0), ("proxy_2", 2.0), ("proxy_3", 3.0)]
    kept, heard = sextant._select_receivers([(2.0, ("pt", 2.0))], 0, 0.0, 0.0)
    assert heard == [(None, 2.0)]                            # a pair with no name still works


def test_extract_candidate_floors_applies_the_cap_and_carries_quality():
    floor = {"name": "F", "scale": SCALE, "receivers": []}
    for i, d in enumerate([1.0, 2.0, 4.0, 6.0, 8.0, 15.0, 30.0]):
        floor["receivers"].append({"entity_id": f"r{i}", "cords": {"x": i * 100.0, "y": 0.0, "r": d * SCALE},
                                   "distance": d, "quality": 0.5 if i == 0 else None})
    layout = {"floor": [floor], "tuning": {"solver_max_receivers": 4, "solver_max_range": 12.0}}
    cands = sextant.extract_candidate_floors([{"entity": "e", "data": layout}], "e")
    assert len(cands) == 1 and cands[0]["nearest_m"] == 1.0
    pts = cands[0]["cords"]
    assert [p[0] for p in pts] == [0.0, 100.0, 200.0, 300.0]
    assert pts[0][4] == 0.5 and pts[1][4] == 1.0


# ---------------------------------------------------------------------------
# Median RSSI estimator
# ---------------------------------------------------------------------------


def _reading(history, age=1.0, ref_power=-55.0, attenuation=3.0, offset=0):
    return {"distance": 9.9, "age": age, "history": history,
            "ref_power": ref_power, "attenuation": attenuation, "rssi_offset": offset}


def test_median_distance_matches_bermudas_path_loss_model():
    hist = [[-65, 100.0], [-67, 99.0], [-63, 98.0], [-90, 97.0], [-65, 96.5]]
    dist, quality = sextant._median_distance(_reading(hist), 15.0, 3)
    # median rssi is -65 -> 10 ** ((-55 + 65) / 30)
    assert abs(dist - 10 ** (10 / 30)) < 1e-9
    assert quality == 1.0                                    # 5 samples saturate
    # The per-scanner rssi offset is added before conversion, like Bermuda.
    dist_off, _ = sextant._median_distance(_reading(hist, offset=2), 15.0, 3)
    assert abs(dist_off - 10 ** ((-55 + 63) / 30)) < 1e-9


def test_median_distance_ignores_androids_127_no_rssi():
    hist = [[127, 100.0], [-65, 99.5], [127, 99.0], [-65, 98.5], [-65, 98.0]]
    dist, _q = sextant._median_distance(_reading(hist), 15.0, 3)
    assert abs(dist - 10 ** (10 / 30)) < 1e-9
    assert sextant._median_distance(_reading([[127, 100.0], [127, 99.0], [-65, 98.0]]), 15.0, 2) is None


def test_median_distance_respects_window_and_minimum():
    # age 1 s; samples at 100, 99 are fresh, 80 is 21 s old.
    hist = [[-60, 100.0], [-62, 99.0], [-99, 80.0]]
    assert sextant._median_distance(_reading(hist), 15.0, 3) is None          # only 2 fresh
    dist, quality = sextant._median_distance(_reading(hist), 15.0, 2)
    assert abs(dist - 10 ** ((-55 + 61) / 30)) < 1e-9                    # median of -60,-62
    assert quality == 2 / 5
    assert sextant._median_distance(_reading([]), 15.0, 1) is None
    assert sextant._median_distance({"history": hist, "age": 0}, 15.0, 1) is None  # no parameters


def test_median_quality_falls_with_a_jumpy_signal_but_not_one_glitch():
    tight = [[-65, 100.0], [-67, 99.0], [-63, 98.0], [-90, 97.0], [-65, 96.5]]   # one glitch
    jumpy = [[-55, 100.0], [-75, 99.0], [-62, 98.0], [-80, 97.0], [-66, 96.5]]
    assert sextant._median_distance(_reading(tight), 15.0, 3)[1] == 1.0
    _, q = sextant._median_distance(_reading(jumpy), 15.0, 3)
    assert 0.2 < q < 0.6


def test_stale_limit_follows_how_often_the_proxy_hears_the_thing():
    every_second = _reading([[-60, 100.0 - i] for i in range(8)])
    every_ten = _reading([[-60, 100.0 - 10 * i] for i in range(4)])
    assert sextant._stale_limit(every_second, 45.0, 5.0) == 10.0      # 5 x 1 s, floored
    assert sextant._stale_limit(every_ten, 45.0, 5.0) == 45.0         # 5 x 10 s, capped
    assert sextant._stale_limit(_reading([[-60, 100.0 - 3 * i] for i in range(5)]), 45.0, 5.0) == 15.0
    assert sextant._stale_limit(every_second, 45.0, 0) == 45.0        # off
    assert sextant._stale_limit(None, 45.0, 5.0) == 45.0              # entity path, no history
    assert sextant._stale_limit(_reading([[-60, 100.0]]), 45.0, 5.0) == 45.0  # too thin
    assert sextant._stale_limit(every_second, 0, 5.0) == 0            # max age disabled


# ---------------------------------------------------------------------------
# Zone election: hysteresis, dwell, stationary lock
# ---------------------------------------------------------------------------

from shapely.geometry import Point, Polygon  # noqa: E402


def _two_rooms():
    # Kitchen x in [0, 100), Dining x in [100, 200]; boundary at x = 100. One
    # pixel = 1 cm (scale 100 px/m).
    kitchen = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    dining = Polygon([(100, 0), (200, 0), (200, 100), (100, 100)])
    return [("Kitchen", kitchen, 5.0, False), ("Dining", dining, 5.0, False)]


def _kf(x, y, vx=0.0, vy=0.0, sigma_px=10.0, floor="F"):
    import numpy as np
    return {"x": np.array([x, y, vx, vy], float), "P": np.diag([sigma_px ** 2] * 2 + [1.0, 1.0]), "ts": 0.0, "floor": floor}


def _elect(entity, x, t, vx=0.0, layout=None, sigma=10.0):
    layout = layout if layout is not None else {}
    # These tests start the clock at 0; the warm-up has its own test below.
    tuning = {"zone_lock_warmup_secs": 0.0, **(layout.get("tuning") or {})}
    layout = {**layout, "tuning": tuning}
    zone, locked, _speed = sextant._elect_zone(
        entity, "F", "Kitchen" if x < 100 else "Dining", Point(x, 50.0),
        _kf(x, 50.0, vx=vx, sigma_px=sigma), _two_rooms(), 100.0, layout, now=t,
    )
    return zone, locked


def test_zone_election_ignores_a_brief_excursion_and_follows_a_sustained_one():
    sextant._zone_state.clear()
    layout = {"tuning": {"stationary_secs": 600.0}}  # keep the lock out of this test
    assert _elect("e", 50, 0.0, layout=layout) == ("Kitchen", False)
    # One cycle across the line: not published.
    assert _elect("e", 130, 10.0, layout=layout)[0] == "Kitchen"
    assert _elect("e", 50, 20.0, layout=layout)[0] == "Kitchen"
    # Sustained on the other side: switches once the dwell has elapsed.
    seen = [_elect("e", 140, t, layout=layout)[0] for t in (30.0, 40.0, 50.0, 60.0, 70.0)]
    assert seen[0] == "Kitchen" and seen[-1] == "Dining"


def test_zone_election_off_publishes_the_instant_zone():
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_hysteresis": False}}
    assert _elect("e", 50, 0.0, layout=layout) == ("Kitchen", False)
    assert _elect("e", 130, 10.0, layout=layout) == ("Dining", False)


def test_stationary_lock_holds_the_zone_and_releases_when_clearly_away():
    sextant._zone_state.clear()
    assert _elect("e", 90, 0.0)[0] == "Kitchen"          # resting 10 cm from the boundary
    for t in (10.0, 20.0, 30.0):
        zone, locked = _elect("e", 90, t)
    assert zone == "Kitchen" and locked is True            # still for 30 s (> stationary_secs)
    # Boundary jitter: the fix wanders 30 cm into Dining and back. Locked, so
    # nothing changes, however long it wanders within the unlock margin (1 m).
    for t in (40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0):
        zone, locked = _elect("e", 130, t)
        assert (zone, locked) == ("Kitchen", True)
    # Now genuinely gone: 2.5 m into Dining. Unlocks after zone_unlock_secs
    # and the switch follows at once (the time away counts toward the dwell).
    seen = [_elect("e", 250 - 100 + 100, t) for t in (110.0, 120.0, 130.0, 140.0, 150.0)]
    assert seen[0] == ("Kitchen", True)
    assert seen[-1] == ("Dining", False)


def test_stationary_lock_releases_when_the_thing_keeps_moving():
    sextant._zone_state.clear()
    for t in (0.0, 10.0, 20.0, 30.0):
        zone, locked = _elect("e", 50, t)
    assert locked is True
    # Walking (1 m/s) inside the same room for longer than stationary_secs.
    for t in (40.0, 50.0, 60.0, 70.0):
        zone, locked = _elect("e", 50, t, vx=100.0)
    assert (zone, locked) == ("Kitchen", False)


def test_a_zone_election_survives_a_trip_through_the_restart_store():
    """The election carries on from a restored state, rather than raising on it.

    Every None in that dict - no challenger, not moving since - used to be
    dropped on the way to disk, and the first st["still_since"] after a restart
    raised KeyError inside a handler that logged at INFO. Every thing went back
    to a cold start and nothing said so.
    """
    import json

    sextant._zone_state.clear()
    for t in (0.0, 10.0, 20.0, 30.0):
        zone, locked = _elect("e", 90, t)
    assert (zone, locked) == ("Kitchen", True)
    since, born = sextant._zone_state["e"]["since"], sextant._zone_state["e"]["born"]

    def round_trip(at, now):
        saved = json.loads(json.dumps(sextant.runtime_mod.snapshot(at, zones=sextant._zone_state)))
        back = sextant.runtime_mod.restore(saved, now)
        sextant._zone_state.clear()
        for entity, state in back["zone"].items():
            sextant._zone_state[entity] = {**sextant._new_zone_state(state.get("floor"), now), **state}

    round_trip(30.0, 40.0)
    # Back on its shelf 10 cm from the boundary, still locked, still since then.
    assert _elect("e", 90, 50.0) == ("Kitchen", True)
    assert sextant._zone_state["e"]["since"] == since and sextant._zone_state["e"]["born"] == born

    # And the other way round: carried through the door when the snapshot was
    # taken, put down after the restart. That is the case that actually broke -
    # a thing on the move has no still_since to write.
    sextant._zone_state.clear()
    _elect("e", 50, 100.0, vx=100.0)
    _elect("e", 50, 110.0, vx=100.0)
    round_trip(110.0, 120.0)
    assert _elect("e", 50, 130.0)[0] == "Kitchen"


def _three_rooms():
    # Kitchen [0,100), Hall [100,400), Office [400,500]: Kitchen and Office are
    # 3 m apart (scale 100 px/m), beyond kpi.NEIGHBOUR_REACH_M, so a Kitchen
    # -> Office switch is a far move; Kitchen -> Hall is not.
    kitchen = Polygon([(0, 0), (100, 0), (100, 100), (0, 100)])
    hall = Polygon([(100, 0), (400, 0), (400, 100), (100, 100)])
    office = Polygon([(400, 0), (500, 0), (500, 100), (400, 100)])
    return [("Kitchen", kitchen, 5.0, False), ("Hall", hall, 5.0, False), ("Office", office, 5.0, False)]


def _elect3(entity, x, t, layout=None):
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, **((layout or {}).get("tuning") or {})}}
    instant = "Kitchen" if x < 100 else "Hall" if x < 400 else "Office"
    return sextant._elect_zone(entity, "F", instant, Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0), _three_rooms(), 100.0, layout, now=t)[0]


def test_a_floor_challenge_holds_the_room_but_not_its_clock():
    """On the way from the bedroom to the office below, the room election on
    the old floor switched to the landing 16 s before the floor flipped: a
    room the thing was about to lose anyway."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}

    def elect(x, t, hold):
        instant = "Kitchen" if x < 100 else "Hall"
        return sextant._elect_zone("e", "F", instant, Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0), _three_rooms(), 100.0,
                                   layout, now=t, hold=hold)[0]

    assert elect(50, 0.0, False) == "Kitchen"
    for t in (1.0, 21.0, 60.0):           # dwell long passed, floor under challenge: held
        assert elect(250, t, True) == "Kitchen"
    assert elect(250, 61.0, False) == "Hall"  # challenge lapsed: the clock had run, no new dwell


def test_far_move_detection_uses_the_kpi_reach():
    polys = _three_rooms()
    assert sextant._far_move(polys, "Kitchen", "Office", 100.0)
    assert not sextant._far_move(polys, "Kitchen", "Hall", 100.0)
    assert not sextant._far_move(polys, "Kitchen", "Office", None)      # no scale: no judgement
    assert not sextant._far_move(polys, "Kitchen", "Kitchen", 100.0)


def test_a_far_move_waits_longer_than_a_move_next_door():
    sextant._zone_state.clear()
    assert _elect3("e", 50, 0.0) == "Kitchen"
    # Next door: the ordinary 20 s dwell.
    for t in (1.0, 10.0, 19.0):
        assert _elect3("e", 250, t) == "Kitchen"
    assert _elect3("e", 250, 21.0) == "Hall"
    # Back to the Kitchen, settled.
    sextant._zone_state.clear()
    assert _elect3("e", 50, 100.0) == "Kitchen"
    # Straight to the Office, three metres off: held through 20 s, switches at 45.
    for t in (101.0, 121.0, 140.0):
        assert _elect3("e", 450, t) == "Kitchen"
    assert _elect3("e", 450, 146.0) == "Office"


def test_a_far_challenger_with_an_ordinary_lead_never_wins(monkeypatch):
    # The shares are pinned: the challenger leads by 0.2 - past the ordinary
    # 0.15 margin, short of the far-move 0.3. Next door that switches after
    # the dwell; three metres away it never does, however long it is held.
    real = sextant._zone_membership
    pinned = {}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: dict(pinned) or real(polys, samples))
    sextant._zone_state.clear()
    assert _elect3("e", 50, 0.0) == "Kitchen"
    pinned.update({"Kitchen": 0.4, "Office": 0.6})
    for t in (1.0, 30.0, 60.0, 300.0):
        assert _elect3("e", 450, t) == "Kitchen"
    pinned.clear()
    sextant._zone_state.clear()
    assert _elect3("e", 50, 0.0) == "Kitchen"
    pinned.update({"Kitchen": 0.4, "Hall": 0.6})
    _elect3("e", 250, 1.0)
    assert _elect3("e", 250, 22.0) == "Hall"


def test_far_move_penalty_off_at_zero():
    sextant._zone_state.clear()
    layout = {"tuning": {"far_move_secs": 0.0, "far_move_margin": 0.0}}
    assert _elect3("e", 50, 0.0, layout) == "Kitchen"
    _elect3("e", 450, 1.0, layout)
    assert _elect3("e", 450, 21.0, layout) == "Office"


def test_zone_election_resets_on_floor_change_and_prune():
    sextant._zone_state.clear()
    _elect("e", 50, 0.0)
    assert sextant._zone_state["e"]["floor"] == "F"
    zone, _, _ = sextant._elect_zone("e", "G", "Dining", Point(150, 50), _kf(150, 50, floor="G"), _two_rooms(), 100.0, {}, now=10.0)
    assert zone == "Dining" and sextant._zone_state["e"]["floor"] == "G"


# ---------------------------------------------------------------------------
# End to end: one positioning cycle through election, filter, zones, publish
# ---------------------------------------------------------------------------


class _Sensor:
    def __init__(self):
        self.hass = object()
        self._state = None
        self._attrs = {}

    def async_write_ha_state(self):
        pass


def _square_layout(tuning=None):
    # 10 m x 10 m floor at 100 px/m, receivers on the corners, Kitchen on the
    # left half and Dining on the right half.
    layout = {
        "floor": [{
            "name": "F", "scale": 100.0,
            "receivers": [
                {"entity_id": "r0", "cords": {"x": 0.0, "y": 0.0}},
                {"entity_id": "r1", "cords": {"x": 1000.0, "y": 0.0}},
                {"entity_id": "r2", "cords": {"x": 0.0, "y": 1000.0}},
                {"entity_id": "r3", "cords": {"x": 1000.0, "y": 1000.0}},
            ],
            "zones": [
                {"zone_id": "k", "entity_id": "Kitchen", "poly": True,
                 "cords": [{"x": 0, "y": 0}, {"x": 500, "y": 0}, {"x": 500, "y": 1000}, {"x": 0, "y": 1000}]},
                {"zone_id": "d", "entity_id": "Dining", "poly": True,
                 "cords": [{"x": 500, "y": 0}, {"x": 1000, "y": 0}, {"x": 1000, "y": 1000}, {"x": 500, "y": 1000}]},
            ],
            "subzones": [],
        }],
    }
    if tuning:
        layout["tuning"] = tuning
    return layout


def _cycle(hass, layout, x_m, y_m):
    """Feed exact distances for a true position and run one cycle."""
    import copy
    data = copy.deepcopy(layout)
    for rx in data["floor"][0]["receivers"]:
        d = math.hypot(rx["cords"]["x"] / 100.0 - x_m, rx["cords"]["y"] / 100.0 - y_m)
        rx["distance"] = d
        rx["cords"]["r"] = d * 100.0
    ngd = [{"entity": "e", "data": data}]
    run(sextant.update_trilateration_and_zone(hass, ngd, "e"))
    return next(item for item in sextant.apitricords if item["ent"] == "e")


def _reset_thing_state():
    for d in (sextant._floor_probability, sextant._floor_probability_at, sextant._floor_challenge, sextant._floor_dark_cycles, sextant._floor_since,
              sextant._kf_position_state, sextant._zone_state, sextant._subzone_state, sextant._last_seen):
        d.clear()
    sextant.apitricords = []
    for attr in ("last_r_values", "last_floor"):
        if hasattr(sextant.update_trilateration_and_zone, attr):
            getattr(sextant.update_trilateration_and_zone, attr).clear()


def test_full_cycle_publishes_a_stable_zone_and_the_raw_one(monkeypatch):
    _reset_thing_state()
    hass = make_hass()
    sensors = {f"sensor.e_sextant_{k}": _Sensor() for k in ("room", "nearest_room", "floor", "spot")}
    hass.data["sextant_sensors"] = sensors
    layout = _square_layout({"stationary_secs": 600.0})
    # Pin the clock so the dwell is deterministic: each cycle is 10 s.
    clock = {"t": 1000.0}
    monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])

    entry = _cycle(hass, layout, 2.0, 5.0)
    assert entry["floor"] == "F" and entry["zone"] == "Kitchen" and entry["zone_raw"] == "Kitchen"
    assert entry["zone_locked"] is False and "speed" in entry
    assert sensors["sensor.e_sextant_room"]._state == "Kitchen"
    assert sensors["sensor.e_sextant_floor"]._state == "F"

    # One cycle 1.5 m over the line: raw says Dining, published stays Kitchen.
    clock["t"] += 10
    entry = _cycle(hass, layout, 6.5, 5.0)
    assert entry["zone_raw"] == "Dining" and entry["zone"] == "Kitchen"
    assert sensors["sensor.e_sextant_nearest_room"]._state == "Dining"   # raw sensor still instant

    # Sustained on the Dining side: published follows after the dwell.
    for _ in range(6):
        clock["t"] += 10
        entry = _cycle(hass, layout, 8.0, 5.0)
    assert entry["zone"] == "Dining"
    assert sensors["sensor.e_sextant_room"]._state == "Dining"
    assert sensors["sensor.e_sextant_spot"]._attrs["room"] == "Dining"
    assert sensors["sensor.e_sextant_spot"]._attrs["presence"] == "here"   # just heard


def test_full_cycle_with_hysteresis_off_publishes_instantly(monkeypatch):
    _reset_thing_state()
    hass = make_hass()
    hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
    layout = _square_layout({"zone_hysteresis": False})
    clock = {"t": 1000.0}
    monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])
    assert _cycle(hass, layout, 2.0, 5.0)["zone"] == "Kitchen"
    clock["t"] += 10
    entry = _cycle(hass, layout, 8.0, 5.0)
    # The Kalman filter lags the raw fix, so the published point may still be
    # near the line on this cycle; what matters is that zone == zone_raw.
    assert entry["zone"] == entry["zone_raw"]


def test_proximity_weighting_favours_the_floor_with_the_nearest_receiver():
    scores = {"Ground": 0.85, "Second": 0.86}
    nearest = {"Ground": 1.5, "Second": 3.5}
    out = sextant._proximity_weighted_scores(scores, nearest, 0.5)
    assert out["Ground"] == 0.85                       # nearest floor: unchanged
    assert abs(out["Second"] - 0.86 * (0.5 + 0.5 * 1.5 / 3.5)) < 1e-12
    assert out["Ground"] > out["Second"]
    # Weight 0, a single floor, or unusable distances pass straight through.
    assert sextant._proximity_weighted_scores(scores, nearest, 0.0) == scores
    assert sextant._proximity_weighted_scores({"Ground": 0.85}, nearest, 0.5) == {"Ground": 0.85}
    assert sextant._proximity_weighted_scores(scores, {"Ground": None, "Second": float("inf")}, 0.5) == scores
    # A floor with no usable distance is not penalised, only the others are ranked.
    out = sextant._proximity_weighted_scores(scores, {"Ground": 2.0, "Second": None}, 0.5)
    assert out == scores


def test_a_floor_heard_only_by_non_voting_proxies_is_scored_on_their_ranges():
    """David's phone at 04:43, on his bedside table: the master bedroom proxy
    and three basement ceiling Lumarys (floor_vote off) hearing it through two
    slabs at 3.3-3.6 m. With no voting basement proxy the basement's near_k_m
    was inf, so it got full proximity credit and its fit (0.53) beat the
    bedroom's (0.48). Now the non-voters' slants stand in."""
    floor = {"name": "Basement", "scale": SCALE, "receivers": [
        {"entity_id": f"l{i}", "cords": {"x": i * 100.0, "y": 0.0, "r": d * SCALE}, "distance": d, "floor_vote": False}
        for i, d in enumerate([3.3, 3.4, 3.6])]}
    (cand,) = sextant.extract_candidate_floors([{"entity": "e", "data": {"floor": [floor], "tuning": {}}}], "e")
    assert cand["near_k_m"] == cand["nearest_m"] == float("inf")
    assert abs(cand["near_k_any_m"] - 3.4333) < 1e-3
    scores = {"Second Floor": 0.4844, "Ground Floor": 0.6024, "Basement": 0.5333}
    nearest = {"Second Floor": 1.64, "Ground Floor": 2.98, "Basement": cand["near_k_m"]}
    stand_in = {"Second Floor": 1.64, "Ground Floor": 2.98, "Basement": cand["near_k_any_m"]}
    for blend in ("geometric", "gated"):
        out = sextant._proximity_weighted_scores(scores, nearest, 0.5, blend, stand_in)
        assert max(out, key=out.get) == "Second Floor", blend
    # A thing really in the basement, heard only by its ceiling lights nearby,
    # still wins against a floor whose proxies are further away ...
    out = sextant._proximity_weighted_scores({"Ground": 0.4, "Basement": 0.5}, {"Ground": 3.0, "Basement": math.inf},
                                             0.5, "geometric", {"Basement": 1.2})
    assert out["Basement"] > out["Ground"]
    # ... but a through-slab 1 m stand-in never marks down the floor it is under.
    out = sextant._proximity_weighted_scores({"Bedroom": 0.6, "Basement": 0.55}, {"Bedroom": 2.0, "Basement": math.inf},
                                             0.5, "gated", {"Basement": 1.0})
    assert out == {"Bedroom": 0.6, "Basement": 0.55}
    # No voting distance anywhere: stand-ins never become the baseline.
    sc = {"A": 0.5, "B": 0.6}
    assert sextant._proximity_weighted_scores(sc, {"A": math.inf, "B": math.inf}, 0.5, "gated", {"A": 1.0, "B": 4.0}) == sc


def test_geometric_blend_lets_the_nearest_proxies_outweigh_a_poor_fit():
    """Robin's phone at 05:37: its own floor's fit was cut to 0.15 by the
    no-go penalty (a fix a metre over the foyer void) while the floor below,
    hearing it through the slab at much the same range, fitted at 0.72.
    Gated, the poor fit caps her floor (0.27 against 0.56); geometric at the
    same weight, the nearer proxies carry it (0.77 against 0.73)."""
    scores, nearest = {"Second": 0.273, "Ground": 0.717}, {"Second": 2.4, "Ground": 3.3}
    gated = sextant._proximity_weighted_scores(scores, nearest, 0.8, "gated")
    assert gated["Ground"] > gated["Second"]
    geo = sextant._proximity_weighted_scores(scores, nearest, 0.8, "geometric")
    assert geo["Second"] > geo["Ground"]
    assert abs(geo["Second"] - 0.273 ** 0.2) < 1e-9, "prox 1 on the nearest floor: conf^(1-w)"
    assert abs(geo["Ground"] - 0.717 ** 0.2 * (2.4 / 3.3) ** 0.8) < 1e-9
    # Weight 0 and a lone floor pass through under either blend; a negative
    # confidence (never produced, but never a complex number either) is floored.
    assert sextant._proximity_weighted_scores(scores, nearest, 0.0, "geometric") == scores
    assert sextant._proximity_weighted_scores({"Ground": 0.5}, nearest, 0.7, "geometric") == {"Ground": 0.5}
    assert sextant._proximity_weighted_scores({"A": -0.1, "B": 0.5}, {"A": 1.0, "B": 2.0}, 0.5, "geometric")["A"] == 0.0
    assert sextant.TUNING_SPEC["floor_proximity_blend"][0] == "gated", "the default is unchanged"


def test_full_cycle_floor_switches_on_proximity_when_fits_tie(monkeypatch):
    """Two floors explain the receivers equally well (open foyer); the one
    whose receivers are nearest must win the election within the dwell."""
    _reset_thing_state()
    hass = make_hass()
    hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
    import copy
    layout = _square_layout({"stationary_secs": 600.0, "floor_switch_secs": 60.0})
    # Second floor: same geometry, same zone names suffixed, placed 3 m "above".
    up = copy.deepcopy(layout["floor"][0]); up["name"] = "U"
    for z in up["zones"]:
        z["entity_id"] += " Up"; z["zone_id"] += "u"
    layout["floor"].append(up)
    clock = {"t": 1000.0}
    monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])

    def cycle(x_m, y_m, near_floor):
        data = copy.deepcopy(layout)
        for fl in data["floor"]:
            for rx in fl["receivers"]:
                d = math.hypot(rx["cords"]["x"] / 100.0 - x_m, rx["cords"]["y"] / 100.0 - y_m)
                if fl["name"] != near_floor:
                    d = math.hypot(d, 3.0)   # through-slab: 3 m of extra slant
                rx["distance"] = d
                rx["cords"]["r"] = d * 100.0
        run(sextant.update_trilateration_and_zone(hass, [{"entity": "e", "data": data}], "e"))
        return next(i for i in sextant.apitricords if i["ent"] == "e")

    # Start upstairs, settle there.
    for _ in range(3):
        clock["t"] += 15   # the real cycle: smoothing is per 15 s of wall clock
        entry = cycle(2.0, 5.0, "U")
    assert entry["floor"] == "U"
    # Move to the floor below: the incumbent keeps solving (all its receivers
    # still hear the thing through the slab), so only proximity separates them.
    seen = []
    for _ in range(12):
        clock["t"] += 15
        seen.append(cycle(2.0, 5.0, "F")["floor"])
    assert seen[-1] == "F", seen


def test_class_floor_settings_switch_a_phone_sooner(monkeypatch):
    """floor_switch_class_* and floor_smoothing_class reach the election: a phone
    with fast floor settings leaves the floor above in fewer cycles than the same
    thing on the global settings, and a cat (no entry) keeps the global ones."""
    import copy

    def cycles_to_switch(classes, tuning):
        _reset_thing_state()
        hass = make_hass()
        hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
        layout = _square_layout({"stationary_secs": 600.0, "floor_switch_secs": 60.0, **tuning})
        layout["thing_classes"] = classes
        up = copy.deepcopy(layout["floor"][0]); up["name"] = "U"
        for z in up["zones"]:
            z["entity_id"] += " Up"; z["zone_id"] += "u"
        layout["floor"].append(up)
        clock = {"t": 1000.0}
        monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])

        def cycle(near_floor):
            data = copy.deepcopy(layout)
            for fl in data["floor"]:
                for rx in fl["receivers"]:
                    d = math.hypot(rx["cords"]["x"] / 100.0 - 2.0, rx["cords"]["y"] / 100.0 - 5.0)
                    if fl["name"] != near_floor:
                        d = math.hypot(d, 3.0)
                    rx["distance"] = d
                    rx["cords"]["r"] = d * 100.0
            run(sextant.update_trilateration_and_zone(hass, [{"entity": "e", "data": data}], "e"))
            return next(i for i in sextant.apitricords if i["ent"] == "e")["floor"]

        for _ in range(3):
            clock["t"] += 15
            assert cycle("U") == "U"
        for n in range(1, 100):
            clock["t"] += 4
            if cycle("F") == "F":
                return n
        return None

    fast = {"floor_switch_class_secs": {"phone": 0}, "floor_switch_class_margin": {"phone": 0.0},
            "floor_smoothing_class": {"phone": 0.0}}
    slow = cycles_to_switch({"e": "phone"}, {})
    quick = cycles_to_switch({"e": "phone"}, fast)
    cat = cycles_to_switch({"e": "cat"}, fast)
    assert quick is not None and slow is not None and quick < slow, (quick, slow)
    assert cat == slow
    # Each knob on its own is wired in.
    for key, value in fast.items():
        alone = cycles_to_switch({"e": "phone"}, {key: value})
        assert alone is not None and alone < slow, (key, alone, slow)


def test_floor_odds_keep_a_scored_floor_under_one_percent():
    """A floor scored this cycle is never pruned, whatever the smoothing: at 0 a
    solved incumbent would lose its standing (and skip the dwell), at 0.95 a
    challenger's first small steps would be wiped every cycle."""
    _reset_thing_state()
    sextant._update_floor_probabilities("a", {"U": 1.0}, now=0.0, smoothing=0.0)
    probs = sextant._update_floor_probabilities("a", {"U": 0.001, "F": 1.0}, now=4.0, smoothing=0.0)
    assert "U" in probs
    _reset_thing_state()
    sextant._update_floor_probabilities("b", {"U": 1.0}, now=0.0, smoothing=0.95)
    probs = sextant._update_floor_probabilities("b", {"U": 0.1, "F": 0.9}, now=1.0, smoothing=0.95)
    assert 0 < probs["F"] < 0.01
    probs = sextant._update_floor_probabilities("b", {"U": 0.1, "F": 0.9}, now=2.0, smoothing=0.95)
    assert probs["F"] > 0.005
    # A floor with no score still decays out.
    probs = sextant._update_floor_probabilities("b", {"U": 1.0}, now=3.0, smoothing=0.95)
    assert "F" not in probs


def test_class_tuning_lookup():
    layout = {"thing_classes": {"p": "phone", "c": "cat"},
              "tuning": {"floor_switch_secs": 25, "floor_switch_class_secs": {"phone": 10, "paw": 40}}}
    secs = lambda e: sextant._class_tuning(layout, e, "floor_switch_class_secs", sextant._tuning(layout, "floor_switch_secs"))
    assert (secs("p"), secs("c"), secs("x")) == (10.0, 40.0, 25.0)
    assert sextant._coerce_tuning("floor_switch_class_margin", {"phone": 0.6}, None) is None
    assert sextant._coerce_tuning("floor_smoothing_class", {"phone": 1.0}, None) is None
    assert sextant._coerce_tuning("floor_smoothing_class", {"phone": 0.5}, None) == {"phone": 0.5}


def _void_election(monkeypatch, shape):
    """A thing beside a void: once settled on F, both floors hear it with the
    SAME distances (no slab between them), so fit and proximity tie exactly
    and the election has nothing to go on. Returns every cycle's payload."""
    import copy
    from sextant import floor_field
    _reset_thing_state()
    hass = make_hass()
    hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
    layout = _square_layout({"stationary_secs": 600.0, "floor_switch_secs": 60.0})
    up = copy.deepcopy(layout["floor"][0]); up["name"] = "U"
    for z in up["zones"]:
        z["entity_id"] += " Up"; z["zone_id"] += "u"
    layout["floor"].append(up)
    shape(layout, floor_field)
    clock = {"t": 1000.0}
    monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])
    out = []
    for n in range(16):
        clock["t"] += 15   # the real cycle: smoothing is per 15 s of wall clock
        data = copy.deepcopy(layout)
        for fl in data["floor"]:
            for rx in fl["receivers"]:
                if n < 3 and fl["name"] == "U":
                    continue                 # settle on F first: upstairs does not hear it yet
                d = math.hypot(rx["cords"]["x"] / 100.0 - 2.0, rx["cords"]["y"] / 100.0 - 5.0)
                rx["distance"] = d
                rx["cords"]["r"] = d * 100.0
        run(sextant.update_trilateration_and_zone(hass, [{"entity": "e", "data": data}], "e"))
        entry = next(i for i in sextant.apitricords if i["ent"] == "e")
        out.append({k: copy.deepcopy(entry[k]) for k in ("floor", "floors", "floor_cands", "cords")})
    return out


def test_a_flat_bias_field_leaves_a_whole_election_untouched(monkeypatch):
    """The rollout plan is "lay it flat, confirm nothing moved". Nothing must
    move: not the winner, not the odds, not one digit of any score."""
    bare = _void_election(monkeypatch, lambda layout, ff: None)

    def lay_flat(layout, ff):
        for fl in layout["floor"]:
            fl["bias_field"] = ff.flat((0, 0, 1000, 1000), fl["scale"])
    assert _void_election(monkeypatch, lay_flat) == bare
    assert {e["floor"] for e in bare} == {"F"}          # the tie never unseats the incumbent
    assert bare[-1]["floor_cands"]["U"]["bias"] == 1.0


def test_a_shaped_bias_field_breaks_a_tie_the_evidence_cannot(monkeypatch):
    """Same void, but U's field says a fix landing here is to be believed.
    That is the only difference between the floors, and it decides it."""
    def shape(layout, ff):
        up = layout["floor"][1]
        up["bias_field"] = ff.flat((0, 0, 1000, 1000), up["scale"])
        ff.paint(up, [(0, 300), (400, 300), (400, 700), (0, 700)], 1.6)   # a landing around (2, 5) m
    seen = _void_election(monkeypatch, shape)
    assert seen[2]["floor"] == "F" and seen[-1]["floor"] == "U", [e["floor"] for e in seen]
    cands = seen[-1]["floor_cands"]
    assert cands["U"]["bias"] == 1.6 and cands["F"]["bias"] == 1.0
    assert cands["U"]["score"] == pytest.approx(cands["U"]["prox"] * 1.6, abs=1e-3)
    # Each contender reports its OWN fix, in its own floor's pixels.
    assert all(abs(c["fix"][0] - 200) < 5 and abs(c["fix"][1] - 500) < 5 for c in cands.values())
    assert all("house" not in c for c in cands.values())        # no pins: no house frame claimed


def test_registered_floors_report_their_fixes_in_one_house_frame(monkeypatch):
    """With pins, each contender's fix is also published in house metres - and
    here, where both floors hear the thing equally, they must agree."""
    def shape(layout, ff):
        for fl, (dx, dy) in zip(layout["floor"], ((0, 0), (0, 0))):
            fl["pins"] = [{"pin_id": n, "name": n, "cords": {"x": x + dx, "y": y + dy}}
                          for n, (x, y) in {"NW": (0, 0), "NE": (1000, 0), "SE": (1000, 1000)}.items()]
        layout["floor"][0]["level"], layout["floor"][1]["level"] = 0, 1
        layout["floor"][1]["elevation"] = 3.66
    cands = _void_election(monkeypatch, shape)[-1]["floor_cands"]
    assert cands["F"]["house"][2] == 0.0 and cands["U"]["house"][2] == 3.66
    assert cands["F"]["house"][:2] == pytest.approx([2.0, 5.0], abs=0.05)
    assert cands["U"]["house"][:2] == pytest.approx(cands["F"]["house"][:2], abs=0.05)
# ---------------------------------------------------------------------------
# Solves run in the executor; positions are pushed over the websocket
# ---------------------------------------------------------------------------


def test_solves_run_through_the_executor(monkeypatch):
    """The per-floor fits are the cycle's CPU work and must go through
    hass.async_add_executor_job, with the election and publish staying on
    the loop (they touch hass state)."""
    _reset_thing_state()
    hass = make_hass()
    hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
    calls = []
    real = hass.async_add_executor_job

    async def spy(func, *args):
        calls.append(func.__name__)
        return await real(func, *args)

    hass.async_add_executor_job = spy
    entry = _cycle(hass, _square_layout(), 2.0, 5.0)
    assert entry["zone"] == "Kitchen"
    assert calls == ["_solve_floor_jobs"]


class _Conn:
    def __init__(self):
        self.subscriptions = {}
        self.sent = []

    def send_message(self, msg):
        self.sent.append(msg)

    def send_result(self, msg_id, result=None):
        self.sent.append({"id": msg_id, "type": "result", "result": result})


def test_websocket_subscribe_streams_each_cycle_and_unsubscribes():
    hass = make_hass()
    hass.data[sextant.DOMAIN] = {"apitricords": [{"ent": "e", "zone": "Kitchen"}], "rl_offline": ["dead_rx"]}
    conn = _Conn()

    run(sextant._ws_subscribe(hass, conn, {"id": 7, "type": "sextant/subscribe"}))

    # Result first, then an immediate event carrying the current state.
    assert conn.sent[0]["type"] == "result" and conn.sent[0]["id"] == 7
    first = conn.sent[1]
    assert first["type"] == "event" and first["id"] == 7
    assert first["event"]["positions"] == [{"ent": "e", "zone": "Kitchen"}]
    assert first["event"]["offline_receivers"] == ["dead_rx"]
    assert "stamp" in first["event"]

    # A cycle's push reaches the subscriber.
    sextant.async_dispatcher_send(hass, sextant.SIGNAL_BPS_UPDATE, {"stamp": 1, "positions": [], "offline_receivers": []})
    assert len(conn.sent) == 3 and conn.sent[2]["event"]["stamp"] == 1

    # Unsubscribing (what HA's unsubscribe_events does) stops the stream.
    conn.subscriptions[7]()
    sextant.async_dispatcher_send(hass, sextant.SIGNAL_BPS_UPDATE, {"stamp": 2})
    assert len(conn.sent) == 3


def test_push_rounds_cords_and_radii_on_a_copy_and_detail_false_sends_slim_rows():
    row = {"ent": "e", "zone": "K", "sub_zone": None, "floor": "G", "conf": 0.9, "updated": 5.0, "outside": False,
           "cords": [10.123456, 20.987654], "radii": [[1.11111, 2.22222, 3.33333, 0.123456]], "floors": {"G": 1.0}, "fp": {"x": 1}}
    hass = make_hass()
    hass.data[sextant.DOMAIN] = {"apitricords": [row]}
    sent = sextant._push_payload(hass)["positions"][0]
    assert sent["cords"] == [10.12, 20.99] and sent["radii"] == [[1.11, 2.22, 3.33, 0.12]]
    assert row["cords"] == [10.123456, 20.987654] and row["radii"][0][0] == 1.11111   # stored row untouched

    conn = _Conn()
    run(sextant._ws_subscribe(hass, conn, {"id": 3, "type": "sextant/subscribe", "detail": False}))
    slim = conn.sent[1]["event"]["positions"][0]
    assert set(slim) == {"ent", "zone", "sub_zone", "floor", "conf", "updated", "outside", "cords"}
    assert conn.sent[1]["event"]["offline_receivers"] == []
    full = _Conn()
    run(sextant._ws_subscribe(hass, full, {"id": 4, "type": "sextant/subscribe"}))
    assert "radii" in full.sent[1]["event"]["positions"][0]


def test_websocket_command_is_registered_once(monkeypatch):
    hass = make_hass()
    sextant._register_websocket(hass)
    sextant._register_websocket(hass)
    from sextant import ws as ws_module
    commands = hass.data["_ws_commands"]
    assert commands[0] is sextant._ws_subscribe
    assert len(commands) == 1 + len(ws_module.COMMANDS)          # every panel command, once
    assert all(hasattr(c, "_ws_schema") for c in commands)          # each carries its schema


def test_sensors_are_created_for_a_thing_added_after_setup(monkeypatch):
    """A device added to Bermuda while HA runs is positioned from the next
    cycle; its zone/floor sensors must appear then too, not at the next restart."""
    import sextant.sensor as sensor_mod
    hass = make_hass()
    added = []
    hass.data["sextant_sensors"] = {}
    hass.data["sextant_add_entities"] = lambda ents, update_before_add=False: added.extend(ents)
    monkeypatch.setattr(sensor_mod, "find_bermuda_via_device", lambda *a, **k: None)
    monkeypatch.setattr(sensor_mod, "normalize_sextant_registry_entity_ids_from_cache", lambda *a, **k: None)
    sensor_mod.ensure_sensors_for_things(hass, ["tile_24d1093b0211"])
    assert sorted(hass.data["sextant_sensors"]) == sorted(
        f"sensor.tile_24d1093b0211_{suffix}" for suffix, _ in sensor_mod.SENSOR_KINDS)
    assert len(added) == len(sensor_mod.SENSOR_KINDS)
    # Steady state: nothing new, nothing added, no registry work.
    sensor_mod.ensure_sensors_for_things(hass, ["tile_24d1093b0211"])
    assert len(added) == len(sensor_mod.SENSOR_KINDS)
    # Without the callback (platform not set up yet) it is a no-op.
    hass.data.pop("sextant_add_entities")
    sensor_mod.ensure_sensors_for_things(hass, ["other"])
    assert "sensor.other_sextant_room" not in hass.data["sextant_sensors"]


# ---------------------------------------------------------------------------
# Sub-zone election: smoothed membership, exit hysteresis, dwell, zone lock
# ---------------------------------------------------------------------------


def _sofa_polys():
    from shapely.geometry import Polygon
    # Living room 0..10 m; the sofa is a 2 m x 1 m box at (2..4, 2..3); the
    # desk is at (7..9, 7..8). 100 px/m.
    sofa = Polygon([(200, 200), (400, 200), (400, 300), (200, 300)])
    desk = Polygon([(700, 700), (900, 700), (900, 800), (700, 800)])
    # The fourth item is the classes the spot takes; empty means any of them.
    return [("Sofa", "Living", sofa, frozenset()), ("Desk", "Living", desk, frozenset()),
            ("Hook", "Hall", Polygon([(0, 0), (10, 0), (10, 10)]), frozenset())]


def _sub(entity, point, now, *, zone="Living", locked=False, layout=None, scale=100.0, fp=None):
    from shapely.geometry import Point
    layout = layout or {"tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6}}
    return sextant._elect_subzone(entity, "F", zone, locked, Point(*point), None, _sofa_polys(), scale, layout, now=now, fp=fp)


# The two ways a spot went wrong on 2026-09-19, end to end through the
# election rather than one helper at a time.

def test_a_still_thing_keeps_a_small_spot_while_its_fix_wanders():
    """Alex's watch on a 0.7 x 0.5 m bedside table: the fix wandered one to
    two metres all night, and 3.17.49 dropped it off the spot."""
    sextant._subzone_state.clear()
    t = 1000.0
    # The watch's real spread on 2026-09-20: 1.0 to 2.4 m from a spot 0.7 m wide.
    wander = [(300, 250), (250, 380), (380, 450), (300, 540), (120, 260), (300, 250),
              (500, 180), (260, 520), (300, 300), (350, 480)]
    for i in range(4):                        # put on the table: fixes land on it
        _sub("w", (300, 250), t + i * 10)
    assert _sub("w", (300, 250), t + 60) == ("Sofa", "Living")
    for i, pt in enumerate(wander * 3):       # half an hour of lying there
        got = _sub("w", pt, t + 100 + i * 20, locked=True)
        assert got == ("Sofa", "Living"), f"left the spot at {pt}"


def test_a_pin_in_a_spot_gets_a_blocked_thing_in_but_not_one_across_the_room():
    """A cat on the couch blocks the couch's own proxies, so its pins carry
    it in; the same pins must not hold another cat that walked away."""
    sextant._subzone_state.clear()
    t = 2000.0
    # One pin in the middle of the sofa, matched perfectly.
    sextant._set_truth_marks([{"id": 7, "entity": "cat", "floor": "F", "x": 300.0, "y": 250.0,
                               "samples": [{"t": 1.0, "gain": 1.0, "estimator": "fingerprint",
                                            "thing_vec": {"aa": 2.0}, "raw_vec": {"aa": 2.0}, "floors": {}}] * 3}])
    try:
        fp = {"refs": [("mark:7", 0.4)]}
        # On the sofa, weak membership: the pin is what gets it in.
        for dt in (0, 20, 40, 60):
            got = _sub("cat", (300, 250), t + dt, fp=fp)
        assert got == ("Sofa", "Living")
        # Three metres away, still matching that pin: it must not be held.
        for dt in (100, 120, 140, 160, 180, 200, 220):
            got = _sub("cat", (300, 900), t + dt, fp=fp)
        assert got == ("unknown", "Living")
    finally:
        sextant._set_truth_marks([])


def test_subzone_needs_smoothed_membership_and_dwell_to_enter():
    sextant._subzone_state.clear()
    t = 1000.0
    assert _sub("e", (300, 250), t) == ("unknown", "Living")        # share 0.4 after one cycle: not yet
    assert _sub("e", (300, 250), t + 10) == ("unknown", "Living")   # 0.64 >= 0.5: pending
    assert _sub("e", (300, 250), t + 29) == ("unknown", "Living")   # dwell not served
    assert _sub("e", (300, 250), t + 31) == ("Sofa", "Living")      # 20 s after the challenge began


def test_subzone_is_left_only_beyond_the_margin_and_after_the_dwell():
    sextant._subzone_state.clear()
    t = 1000.0
    for dt in (0, 10, 30, 31):
        out = _sub("e", (300, 250), t + dt)
    assert out == ("Sofa", "Living")
    # Half a metre outside the sofa polygon: within the 1 m margin, hold.
    for dt in range(40, 200, 10):
        assert _sub("e", (300, 350), t + dt) == ("Sofa", "Living")
    # Two metres away: leaves, but only after the dwell.
    assert _sub("e", (300, 500), t + 200) == ("Sofa", "Living")
    assert _sub("e", (300, 500), t + 210) == ("Sofa", "Living")
    assert _sub("e", (300, 500), t + 221) == ("unknown", "Living")


def test_subzone_holds_while_the_zone_is_locked_and_follows_the_zone():
    sextant._subzone_state.clear()
    t = 1000.0
    for dt in (0, 10, 30, 31):
        _sub("e", (300, 250), t + dt)
    # The thing is declared still by the zone election: a fix that wobbles
    # just outside (within subzone_unlock_margin) keeps the sub-zone.
    assert _sub("e", (300, 350), t + 100, locked=True) == ("Sofa", "Living")
    assert _sub("e", (300, 380), t + 200, locked=True) == ("Sofa", "Living")
    # A fix that wanders further, but not far (a watch on a bedside table
    # wanders a metre or two while it lies there), still keeps the spot.
    assert _sub("e", (300, 500), t + 250, locked=True) == ("Sofa", "Living")
    # But the room lock holds the ROOM, not the sofa: a fix well away
    # (subzone_lock_release_m) leaves, once the smoothed membership has fallen
    # and the dwell has passed. (Leela crossed the Great Room while the
    # couch's pins still matched her; she stayed on the couch.)
    for dt in (300, 320, 340, 360, 380, 400, 420):
        got = _sub("e", (300, 900), t + dt, locked=True)
    assert got == ("unknown", "Living")
    # A different elected zone: its sub-zones only, state starts over.
    assert _sub("e", (300, 250), t + 300, zone="Hall") == ("unknown", "Hall")
    # A zone with no sub-zones at all publishes unknown immediately.
    assert _sub("e", (300, 250), t + 310, zone="Kitchen") == ("unknown", "Kitchen")


def test_a_locked_spot_gives_way_to_a_neighbour_the_fix_sits_in():
    """Two bedside tables 1.8 m apart are both inside subzone_lock_release_m,
    so a fix that settles on the other table must still move the spot."""
    from shapely.geometry import Point, Polygon
    sextant._subzone_state.clear()
    polys = [("Alex", "Bed", Polygon([(463, 461), (533, 461), (533, 511), (463, 511)]), frozenset()),
             ("Sam", "Bed", Polygon([(217, 460), (287, 460), (287, 510), (217, 510)]), frozenset())]
    layout = {"tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6}}
    sub = lambda point, now, locked: sextant._elect_subzone("e", "F", "Bed", locked, Point(*point), None, polys, 100.0, layout, now=now)
    t = 1000.0
    for dt in (0, 10, 30, 31):
        sub((500, 480), t + dt, False)
    assert sub((500, 480), t + 40, True) == ("Alex", "Bed")
    # Wandering between the tables keeps the spot, as before.
    assert sub((380, 480), t + 60, True) == ("Alex", "Bed")
    seen = [sub((250, 470), t + 100 + dt, True)[0] for dt in range(0, 80, 10)]
    assert seen[0] == "Alex" and seen[-1] == "Sam"


def test_subzone_switches_to_a_clearly_better_neighbour():
    sextant._subzone_state.clear()
    t = 1000.0
    for dt in (0, 10, 30, 31):
        _sub("e", (300, 250), t + dt)
    # Straight onto the desk: the desk's share overtakes and, after the
    # dwell, wins outright without passing through unknown.
    seen = [_sub("e", (800, 750), t + 40 + dt)[0] for dt in range(0, 80, 10)]
    assert seen[0] == "Sofa" and seen[-1] == "Desk" and "unknown" not in seen


# --- Floor election: k-nearest proximity and the per-floor bias ---------------

def test_candidates_carry_the_mean_of_the_k_nearest_slants():
    def layout(k=None):
        lay = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": [
            {"entity_id": f"r{i}", "cords": {"x": i * 100.0, "y": 0.0, "r": d * 100.0}, "distance": d}
            for i, d in enumerate((1.0, 2.0, 3.0, 10.0))
        ]}]}
        if k is not None:
            lay["tuning"] = {"floor_proximity_k": k}
        return lay
    cand = sextant.extract_candidate_floors([{"entity": "e", "data": layout()}], "e")[0]
    assert cand["nearest_m"] == 1.0
    assert abs(cand["near_k_m"] - 2.0) < 1e-9            # default k = 3: (1 + 2 + 3) / 3
    cand = sextant.extract_candidate_floors([{"entity": "e", "data": layout(1)}], "e")[0]
    assert cand["near_k_m"] == 1.0                        # k = 1 is the old nearest-only behaviour
    cand = sextant.extract_candidate_floors([{"entity": "e", "data": layout(8)}], "e")[0]
    assert abs(cand["near_k_m"] - 4.0) < 1e-9             # more than the floor has: all of them


def test_a_receiver_within_floor_proximity_near_m_is_the_floors_proximity_alone():
    # A phone 0.4 m from a bedside proxy, the room's others 3 m off: the mean of
    # three read 2.4 m, the same as three ceiling relays on the floor below.
    def cands(up, down, tuning=None):
        lay = {"floor": [{"name": name, "scale": 100.0, "zones": [], "subzones": [], "receivers": [
            {"entity_id": f"{name}{i}", "cords": {"x": i * 100.0, "y": 0.0, "r": d * 100.0}, "distance": d}
            for i, d in enumerate(dists)
        ]} for name, dists in (("Up", up), ("Down", down))]}
        if tuning:
            lay["tuning"] = tuning
        return {c["name"]: c for c in sextant.extract_candidate_floors([{"entity": "e", "data": lay}], "e")}
    c = cands((0.4, 3.1, 3.7), (1.8, 2.2, 3.4))
    assert c["Up"]["near_k_m"] == 0.4
    # The stand-in for a floor heard only by position-only proxies keeps the mean:
    # one through-slab reading under 1 m must not give that floor full credit.
    assert abs(c["Up"]["near_k_any_m"] - 2.4) < 1e-9
    assert abs(c["Down"]["near_k_m"] - 7.4 / 3) < 1e-9 and "_first" not in c["Up"]
    assert abs(cands((1.2, 3.1, 3.7), (3.0, 3.0, 3.4))["Up"]["near_k_m"] - 8.0 / 3) < 1e-9   # not that near: the mean
    # A light below reading nearly as short through the slab: nobody speaks alone.
    c = cands((0.4, 3.1, 3.7), (0.7, 2.2, 3.4))
    assert abs(c["Up"]["near_k_m"] - 2.4) < 1e-9 and abs(c["Down"]["near_k_m"] - 2.1) < 1e-9
    assert abs(cands((0.4, 3.1, 3.7), (1.8, 2.2, 3.4), {"floor_proximity_near_m": 0})["Up"]["near_k_m"] - 2.4) < 1e-9   # 0 = off


def test_floor_bias_reads_the_layout_and_ignores_junk():
    layout = {"floor": [{"name": "Ground", "bias": 1.2}, {"name": "Up", "bias": "hot"}, {"name": "Down", "bias": 0}, {"name": "Attic"}]}
    assert sextant._floor_bias(layout, "Ground") == 1.2
    assert sextant._floor_bias(layout, "Up") == 1.0
    assert sextant._floor_bias(layout, "Down") == 1.0
    assert sextant._floor_bias(layout, "Attic") == 1.0
    assert sextant._floor_bias(layout, "Nowhere") == 1.0
    assert sextant._floor_bias([], "Ground") == 1.0


def test_subzone_probs_come_from_the_election_state():
    sextant._subzone_state.pop("e", None)
    assert sextant._subzone_probs("e") is None
    sextant._subzone_state["e"] = {"floor": "F", "zone": "Z", "value": ("Couch", "Z"), "probs": {"Couch": 0.66666, "unknown": 0.33334}, "pending": None}
    assert sextant._subzone_probs("e") == {"Couch": 0.667, "unknown": 0.333}
    sextant._subzone_state.pop("e", None)


# --- Near-field anchor -----------------------------------------------------------

def test_anchor_snaps_a_thing_sitting_on_one_proxy_and_releases_with_hysteresis():
    layout = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": []}], "tuning": {"anchor_secs": 20}}
    def rx(near, far=2.0, third=2.5):
        return [
            {"entity_id": "bedside", "cords": {"x": 100.0, "y": 100.0}, "distance": near},
            {"entity_id": "wall", "cords": {"x": 400.0, "y": 100.0}, "distance": far},
            {"entity_id": "door", "cords": {"x": 100.0, "y": 500.0}, "distance": third},
        ]
    sextant._anchor_state.pop("w", None)
    t = 1000.0
    assert sextant._elect_anchor("w", "F", rx(0.5), layout, now=t) is None          # first sighting: pending
    assert sextant._elect_anchor("w", "F", rx(0.5), layout, now=t + 10) is None     # dwell not met
    a = sextant._elect_anchor("w", "F", rx(0.6), layout, now=t + 21)
    assert a == {"slug": "bedside", "x": 100.0, "y": 100.0}
    # Reads open to 1.2 m (under the 1.5 m release): still anchored.
    assert sextant._elect_anchor("w", "F", rx(1.2), layout, now=t + 30)["slug"] == "bedside"
    # Past the release distance, but only for a moment: held.
    assert sextant._elect_anchor("w", "F", rx(2.0), layout, now=t + 40)["slug"] == "bedside"
    assert sextant._elect_anchor("w", "F", rx(1.0), layout, now=t + 45)["slug"] == "bedside"
    # Past the release distance for the whole dwell: released.
    assert sextant._elect_anchor("w", "F", rx(2.0), layout, now=t + 50)["slug"] == "bedside"
    assert sextant._elect_anchor("w", "F", rx(2.0), layout, now=t + 71) is None
    assert "w" not in sextant._anchor_state


def test_anchor_on_a_near_only_proxy_lets_go_as_soon_as_its_reading_drops():
    layout = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": []}], "tuning": {"anchor_secs": 0}}
    def rx(near):
        panel = {"entity_id": "panel", "cords": {"x": 100.0, "y": 100.0}, "near_only_m": 0.4}
        if near is not None:
            panel["distance"] = near
        return [panel, {"entity_id": "wall", "cords": {"x": 400.0, "y": 100.0}, "distance": 2.0},
                {"entity_id": "door", "cords": {"x": 100.0, "y": 500.0}, "distance": 2.5}]
    sextant._anchor_state.pop("p", None)
    assert sextant._elect_anchor("p", "F", rx(0.3), layout, now=1000.0)["slug"] == "panel"
    # Past its cut-off update_receiver_radii drops the reading: released at once, no dwell.
    assert sextant._elect_anchor("p", "F", rx(None), layout, now=1005.0) is None
    assert "p" not in sextant._anchor_state


def test_anchor_lets_go_when_another_proxy_reads_closer():
    # The purse case: anchored to a tablet that reads it at 1.0 m, under the
    # release distance, while the kitchen proxy reads it closer still.
    layout = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": []}], "tuning": {"anchor_secs": 20}}
    def rx(tablet, kitchen):
        return [
            {"entity_id": "tablet", "cords": {"x": 0.0, "y": 0.0}, "distance": tablet},
            {"entity_id": "kitchen", "cords": {"x": 200.0, "y": 0.0}, "distance": kitchen},
        ]
    sextant._anchor_state.pop("w", None)
    sextant._elect_anchor("w", "F", rx(0.5, 1.5), layout, now=0.0)
    assert sextant._elect_anchor("w", "F", rx(0.6, 1.5), layout, now=21.0)["slug"] == "tablet"
    assert sextant._elect_anchor("w", "F", rx(0.60, 0.59), layout, now=25.0)["slug"] == "tablet"  # a near-tie is not beaten
    assert sextant._anchor_state["w"]["away_since"] is None
    assert sextant._elect_anchor("w", "F", rx(1.0, 0.9), layout, now=30.0)["slug"] == "tablet"   # beaten, held for the dwell
    assert sextant._elect_anchor("w", "F", rx(1.0, 1.2), layout, now=35.0)["slug"] == "tablet"   # nearest again: away clock resets
    assert sextant._elect_anchor("w", "F", rx(1.0, 0.9), layout, now=40.0)["slug"] == "tablet"
    assert sextant._elect_anchor("w", "F", rx(1.0, 0.9), layout, now=61.0) is None
    assert "w" not in sextant._anchor_state
    # The live purse readings: beaten, then jittering near equal (the tablet
    # even leading by a hair). The near-ties keep the release clock running.
    sextant._elect_anchor("w", "F", rx(0.5, 1.5), layout, now=100.0)
    assert sextant._elect_anchor("w", "F", rx(0.5, 1.5), layout, now=121.0)["slug"] == "tablet"
    for t, (tab, kit) in zip((130, 136, 141, 147), ((1.04, 0.93), (1.03, 1.0), (1.03, 1.11), (1.02, 0.93))):
        assert sextant._elect_anchor("w", "F", rx(tab, kit), layout, now=float(t))["slug"] == "tablet"
    assert sextant._elect_anchor("w", "F", rx(1.02, 0.95), layout, now=151.0) is None
    # A clock the release distance started does not survive a tie once the
    # reading is back under it.
    sextant._elect_anchor("w", "F", rx(0.5, 1.5), layout, now=200.0)
    assert sextant._elect_anchor("w", "F", rx(0.5, 1.5), layout, now=221.0)["slug"] == "tablet"
    assert sextant._elect_anchor("w", "F", rx(1.60, 1.65), layout, now=225.0)["slug"] == "tablet"  # far: clock starts
    assert sextant._elect_anchor("w", "F", rx(1.00, 1.04), layout, now=230.0)["slug"] == "tablet"  # back, tied: clock stops
    assert sextant._elect_anchor("w", "F", rx(1.00, 1.04), layout, now=250.0)["slug"] == "tablet"


def test_anchor_needs_a_clear_nearest_and_can_be_disabled():
    layout = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": []}], "tuning": {"anchor_secs": 0}}
    two_close = [
        {"entity_id": "a", "cords": {"x": 0.0, "y": 0.0}, "distance": 0.5},
        {"entity_id": "b", "cords": {"x": 100.0, "y": 0.0}, "distance": 0.8},   # not twice as far: ambiguous
    ]
    sextant._anchor_state.pop("w", None)
    assert sextant._elect_anchor("w", "F", two_close, layout, now=1.0) is None
    clear = [{"entity_id": "a", "cords": {"x": 0.0, "y": 0.0}, "distance": 0.5}, {"entity_id": "b", "cords": {"x": 100.0, "y": 0.0}, "distance": 1.6}]
    assert sextant._elect_anchor("w", "F", clear, layout, now=2.0)["slug"] == "a"      # anchor_secs 0: at once
    # A second proxy earning the anchor takes over immediately.
    swapped = [{"entity_id": "a", "cords": {"x": 0.0, "y": 0.0}, "distance": 1.6}, {"entity_id": "b", "cords": {"x": 100.0, "y": 0.0}, "distance": 0.4}]
    assert sextant._elect_anchor("w", "F", swapped, layout, now=3.0)["slug"] == "b"
    # A floor change forgets the anchor.
    assert sextant._elect_anchor("w", "G", swapped, layout, now=4.0)["slug"] == "b" and sextant._anchor_state["w"]["floor"] == "G"
    off = {"floor": layout["floor"], "tuning": {"anchor_max_m": 0}}
    assert sextant._elect_anchor("w", "G", swapped, off, now=5.0) is None and "w" not in sextant._anchor_state


def test_selftest_reports_rooms_and_the_breakdown_by_floor_and_room():
    recs = SQUARE + [("r5", 300, 300)]            # r5 has no samples: unsolved
    hass = _hass_with(recs, _exact_samples(SQUARE))
    hass.data["sextant"]["layout"]["floor"][0]["zones"] = [
        {"zone_id": "z1", "entity_id": "West", "poly": True, "cords": [{"x": -10, "y": -10}, {"x": 50, "y": -10}, {"x": 50, "y": 110}, {"x": -10, "y": 110}]},
        {"zone_id": "z2", "entity_id": "East", "poly": True, "cords": [{"x": 50, "y": -10}, {"x": 110, "y": -10}, {"x": 110, "y": 110}, {"x": 50, "y": 110}]},
        {"zone_id": "z3", "entity_id": "Empty", "poly": True, "cords": [{"x": 200, "y": 0}, {"x": 250, "y": 0}, {"x": 250, "y": 50}, {"x": 200, "y": 50}]},
        {"zone_id": "z4", "entity_id": "Void", "no_go": True, "poly": True, "cords": [{"x": 290, "y": 290}, {"x": 310, "y": 290}, {"x": 310, "y": 310}, {"x": 290, "y": 310}]},
    ]
    res = sextant.run_selftest(hass)
    assert {r["entity"]: r["room"] for r in res["receivers"]} == {"r1": "West", "r3": "West", "r2": "East", "r4": "East"}
    assert res["unsolved"] and res["unsolved"][0]["entity"] == "r5" and res["unsolved"][0]["room"] is None  # a no-go area is not a room
    assert res["floors"] == ["F"] and res["rooms"] == {"F": ["West", "East", "Empty"]}

    bd = sextant.selftest_breakdown(res)
    assert [f["floor"] for f in bd["floors"]] == ["F"]
    assert bd["floors"][0]["solved"] == 4 and bd["floors"][0]["unsolved"] == 1 and bd["floors"][0]["cep95_m"] < 0.5
    by_room = {(r["floor"], r["room"]): r for r in bd["rooms"]}
    assert by_room[("F", "West")]["solved"] == 2 and by_room[("F", "East")]["solved"] == 2
    assert by_room[("F", "West")]["worst"] in ("r1", "r3")
    assert by_room[("F", "Empty")] == {"floor": "F", "room": "Empty", "solved": 0, "unsolved": 0}  # a room with no proxy
    assert by_room[("F", None)]["unsolved"] == 1 and by_room[("F", None)]["solved"] == 0
    # Rooms with proxies come before the empty one.
    assert [r["room"] for r in bd["rooms"]][-2:] == ["Empty", None] or [r["room"] for r in bd["rooms"]][-1] == "Empty"

    state, attrs = sextant._selftest_summary(res)
    assert state == attrs["cep95_m"] and set(attrs["per_room_cep95_m"]) == {"F / West", "F / East"}
    assert attrs["per_floor_cep95_m"] == {"F": attrs["cep95_m"]}


def test_selftest_breakdown_of_an_empty_result_is_empty():
    assert sextant.selftest_breakdown({"receivers": [], "unsolved": [], "counts": {}}) == {"floors": [], "rooms": []}


def test_legacy_rectangle_zone_corners_are_ordered_before_the_point_test():
    # Scan-order corners (a bow tie if joined as stored) still make a rectangle.
    coords = {"floor": [{"name": "F", "scale": 1, "receivers": [], "zones": [
        {"entity_id": "R", "poly": False, "cords": [{"x": 0, "y": 0}, {"x": 10, "y": 10}, {"x": 10, "y": 0}, {"x": 0, "y": 10}]}]}]}
    rooms = sextant._selftest_rooms(coords)
    assert sextant._room_at(rooms["F"], 5, 5) == "R" and sextant._room_at(rooms["F"], 15, 5) is None


def test_selftest_takes_candidate_corrections_and_a_floor_filter():
    base = sextant.run_selftest(_hass_with(SQUARE, _exact_samples(SQUARE)))
    assert max(r["error_m"] for r in base["receivers"]) < 0.05
    # A candidate that inflates every reading r2 takes moves the others off (never written anywhere).
    skewed = sextant.run_selftest(_hass_with(SQUARE, _exact_samples(SQUARE)), corrections={"r2": 1.6})
    assert max(r["error_m"] for r in skewed["receivers"]) > 0.2
    hass = _hass_with(SQUARE, _exact_samples(SQUARE))
    hass.data["sextant"]["layout"]["floor"].append({"name": "Up", "scale": SCALE, "receivers": [{"entity_id": "u1", "cords": {"x": 0, "y": 0}}]})
    only = sextant.run_selftest(hass, floors={"F"})
    assert {r["entity"] for r in only["receivers"]} == {"r1", "r2", "r3", "r4"} and not any(u["entity"] == "u1" for u in only["unsolved"])


# --- spots that only take certain classes ------------------------------------

def _class_polys():
    """A bedside table for a phone, a watch or keys, and a cat bed for the cat,
    a couple of metres apart in the same room."""
    from shapely.geometry import Polygon
    bedside = Polygon([(200, 200), (400, 200), (400, 300), (200, 300)])
    catbed = Polygon([(700, 700), (900, 700), (900, 800), (700, 800)])
    return [("Bedside", "Bedroom", bedside, frozenset({"phone", "watch", "keys"})),
            ("Cat bed", "Bedroom", catbed, frozenset({"cat"}))]


LAYOUT_CLASSES = {
    "tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6},
    "thing_classes": {"phone": "phone", "watch": "watch", "meg": "cat", "nameless": ""},
}


def _settle(entity, point, polys, layout=LAYOUT_CLASSES, t=1000.0):
    from shapely.geometry import Point
    sextant._subzone_state.pop(entity, None)
    out = None
    for dt in (0, 10, 20, 31, 41):
        out = sextant._elect_subzone(entity, "F", "Bedroom", False, Point(*point), None,
                                     polys, 100.0, layout, now=t + dt)
    return out


BEDSIDE, CATBED = (300, 250), (800, 750)


def test_a_spot_only_takes_the_classes_it_is_given():
    """The phone on the bedside table, the cat in her bed, and neither in the other."""
    polys = _class_polys()
    assert _settle("phone", BEDSIDE, polys) == ("Bedside", "Bedroom")
    assert _settle("meg", CATBED, polys) == ("Cat bed", "Bedroom")
    # Sitting exactly where the other's spot is still gets nothing.
    assert _settle("meg", BEDSIDE, polys) == ("unknown", "Bedroom")
    assert _settle("phone", CATBED, polys) == ("unknown", "Bedroom")


def test_a_spot_restricted_to_several_classes_takes_any_of_them():
    polys = _class_polys()
    assert _settle("watch", BEDSIDE, polys) == ("Bedside", "Bedroom")


def test_a_thing_with_no_class_only_gets_the_open_spots():
    restricted = _class_polys()
    assert _settle("nameless", BEDSIDE, restricted) == ("unknown", "Bedroom")
    # The same spot without a class list takes it, as every spot did before.
    open_spot = [("Bedside", "Bedroom", restricted[0][2], frozenset())]
    assert _settle("nameless", BEDSIDE, open_spot) == ("Bedside", "Bedroom")
    assert _settle("meg", BEDSIDE, open_spot) == ("Bedside", "Bedroom")


def test_a_family_class_takes_its_members():
    """Person on a spot means a person however they are classed; Pet the dog or cat."""
    polys = [("Sofa", "Bedroom", _class_polys()[0][2], frozenset({"person"})),
             ("Basket", "Bedroom", _class_polys()[1][2], frozenset({"paw"}))]
    layout = {"tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6},
              "thing_classes": {"dad": "man", "kid": "child", "her": "woman", "someone": "person",
                                "meg": "cat", "rex": "dog", "phone": "phone"}}
    for entity in ("dad", "kid", "her", "someone"):
        assert _settle(entity, BEDSIDE, polys, layout) == ("Sofa", "Bedroom"), entity
    for entity in ("meg", "rex"):
        assert _settle(entity, CATBED, polys, layout) == ("Basket", "Bedroom"), entity
    # The phone is in neither family, and a family member is not a family.
    assert _settle("phone", BEDSIDE, polys, layout) == ("unknown", "Bedroom")
    assert _settle("meg", BEDSIDE, polys, layout) == ("unknown", "Bedroom")


def test_person_takes_what_stands_for_a_person():
    """Issue 397: a spot asking for Person takes Paul's phone and watch, not his keys, a cat's
    collar or a phone nobody owns; a spot asking for Phone is untouched."""
    sofa = [("Sofa", "Bedroom", _class_polys()[0][2], frozenset({"person"}))]
    layout = {"tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6},
              "thing_classes": {"pauls_phone": "phone", "pauls_watch": "watch", "pauls_keys": "keys",
                                "lone_phone": "phone", "meg": "cat", "his_tag": "keys"},
              "thing_owners": {"pauls_phone": "person.paul", "pauls_watch": "person.paul",
                               "pauls_keys": "person.paul", "meg": "person.meg", "his_tag": "person.paul"},
              "thing_locates_owner": {"his_tag": True}}
    for entity in ("pauls_phone", "pauls_watch", "his_tag"):
        assert _settle(entity, BEDSIDE, sofa, layout) == ("Sofa", "Bedroom"), entity
    for entity in ("pauls_keys", "lone_phone", "meg"):
        assert _settle(entity, BEDSIDE, sofa, layout) == ("unknown", "Bedroom"), entity
    assert sextant.spot_accepts(frozenset({"man"}), "phone", True) is False
    assert sextant.spot_accepts(frozenset({"phone"}), "phone", True) is True


def test_a_specific_class_is_not_satisfied_by_the_family():
    """A spot asking for Man is not met by something classed merely Person."""
    assert sextant.spot_accepts(frozenset({"man"}), "person") is False
    assert sextant.spot_accepts(frozenset({"person"}), "man") is True
    assert sextant.spot_accepts(frozenset({"paw"}), "cat") is True
    assert sextant.spot_accepts(frozenset({"cat"}), "paw") is False
    assert sextant.spot_accepts(frozenset({"person"}), "cat") is False
    # A hook or a shelf drawn for Bag takes the backpack, the purse and the
    # suitcase; a spot drawn for Luggage takes only luggage.
    assert sextant.spot_accepts(frozenset({"bag"}), "purse") is True
    assert sextant.spot_accepts(frozenset({"bag"}), "luggage") is True
    assert sextant.spot_accepts(frozenset({"bag"}), "backpack") is True
    assert sextant.spot_accepts(frozenset({"luggage"}), "bag") is False
    assert sextant.spot_accepts(frozenset({"bag"}), "keys") is False
    # The families are exactly the three documented ones.
    assert set(sextant.CLASS_FAMILIES) == {"person", "paw", "bag"}


def test_spot_class_helpers():
    assert sextant.spot_classes({"classes": ["cat", "dog"]}) == frozenset({"cat", "dog"})
    assert sextant.spot_classes({"classes": []}) == frozenset()
    assert sextant.spot_classes({}) == frozenset() and sextant.spot_classes(None) == frozenset()
    assert sextant.spot_classes({"classes": "cat"}) == frozenset()          # a bad shape is "any"
    assert sextant.spot_classes({"classes": ["cat", "", 7]}) == frozenset({"cat"})
    assert sextant.spot_accepts(frozenset(), "anything") is True            # unrestricted
    assert sextant.spot_accepts(frozenset({"cat"}), "cat") is True
    assert sextant.spot_accepts(frozenset({"cat"}), "phone") is False
    assert sextant.thing_class({"thing_classes": {"meg": "cat"}}, "meg") == "cat"
    assert sextant.thing_class({"thing_classes": {}}, "meg") == ""
    assert sextant.thing_class(None, "meg") == "" and sextant.thing_class({}, "meg") == ""


def test_a_fix_resting_on_the_unlock_margin_still_releases():
    """
    A lock must not stall on a fix that sits exactly at the unlock margin.

    From a real case: a bag in the laundry room solved 1.02 m from the foyer
    against a 1.00 m margin, so the away clock started, and any cycle that
    wobbled a centimetre closer wiped it. The dwell never completed, the room
    sensor read foyer for as long as the bag sat there, and the map drew the
    bag in the laundry room the whole time.
    """
    sextant._zone_state.clear()
    for t in (0.0, 10.0, 20.0, 30.0):
        zone, locked = _elect("e", 90, t)
    assert (zone, locked) == ("Kitchen", True)

    # Now parked just past the margin (1 m = 100 px), jittering across it by a
    # couple of centimetres either way - never coming properly back.
    seen = []
    for i, t in enumerate((40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0, 110.0)):
        x = 202 if i % 2 else 199  # 1.02 m and 0.99 m past the boundary
        seen.append(_elect("e", x, t))
    assert seen[0] == ("Kitchen", True), "the lock should hold at first"
    assert seen[-1][0] == "Dining", f"the lock must release: {seen}"


def test_a_wrong_first_guess_is_not_locked_in():
    """
    From a real case: after a restart a watch on a couch - a metre from three
    room edges - had its first cycle land in the foyer. It was sitting still,
    so the lock froze that guess 20 s later, and the fix sitting half a metre
    into the right room could never release it (inside the 1 m margin).
    """
    sextant._zone_state.clear()
    assert _elect("e", 60, 0.0)[0] == "Kitchen"        # one noisy first fit
    seen = [_elect("e", 150, t) for t in (10.0, 20.0, 30.0, 40.0, 50.0, 60.0, 70.0)]   # really 0.5 m into Dining, still
    assert ("Kitchen", True) not in seen, f"a guess the evidence contradicts must not lock: {seen}"
    assert seen[-1][0] == "Dining"
    # ...and once it has earned the room, it locks as before.
    later = [_elect("e", 150, t) for t in (80.0, 90.0, 100.0, 110.0)]
    assert later[-1] == ("Dining", True)


def test_a_lock_yields_when_the_evidence_has_left_it_even_inside_the_margin():
    """Parked 0.7 m into the next room - inside the 1 m unlock margin, so the
    distance rule never fires - with the locked room holding almost none of
    the evidence. That is a thing that moved, not a thing jittering."""
    sextant._zone_state.clear()
    for t in (0.0, 10.0, 20.0, 30.0):
        zone, locked = _elect("e", 50, t)
    assert (zone, locked) == ("Kitchen", True)
    seen = [_elect("e", 170, 40.0 + 10 * i) for i in range(14)]   # 40 s .. 170 s
    assert seen[0] == ("Kitchen", True)                  # held at first: could be jitter
    # The smoothed share takes ~50 s to fall under 10 %, then 2 x zone_unlock_secs.
    assert ("Kitchen", True) in seen[:8], "must not give way in the first minute"
    assert seen[-1][0] == "Dining", f"the lock must yield to evidence that has left it: {seen}"


def test_boundary_jitter_well_inside_the_margin_still_holds_the_lock():
    """The hysteresis must not cost the protection it was added around."""
    sextant._zone_state.clear()
    for t in (0.0, 10.0, 20.0, 30.0):
        zone, locked = _elect("e", 90, t)
    assert locked is True
    # Wandering 30 cm over the line and back, as a resting thing's fix does.
    for i, t in enumerate((40.0, 50.0, 60.0, 70.0, 80.0, 90.0, 100.0, 110.0, 120.0)):
        zone, locked = _elect("e", 130 if i % 2 else 95, t)
        assert (zone, locked) == ("Kitchen", True)


# ---------------------------------------------------------------------------
# The fused location sensor
# ---------------------------------------------------------------------------


def test_location_publishes_the_spot_when_there_is_one():
    """In a spot, the state is the spot and the room is still available."""
    state, attrs = sextant._location_state("Master Bedroom", "Alex Bedside Table", "Master Bedroom", "Second Floor")
    assert state == "Alex Bedside Table"
    assert attrs == {
        "kind": "spot",
        "room": "Master Bedroom",
        "spot": "Alex Bedside Table",
        "floor": "Second Floor",
        "area_id": None,
        "floor_id": None,
    }


def test_location_falls_back_to_the_room():
    """Out of any spot, the room is the finest answer there is."""
    state, attrs = sextant._location_state("Kitchen", "unknown", "unknown", "Ground Floor")
    assert state == "Kitchen"
    assert attrs["kind"] == "room" and attrs["room"] == "Kitchen" and attrs["spot"] is None


def test_location_takes_a_spots_room_from_its_parent():
    """
    A spot's room comes from the spot, not from the elected room.

    The two disagree for a cycle or two while a thing crosses a boundary, and
    publishing "Couch" with the room it is not in is worse than lagging.
    """
    state, attrs = sextant._location_state("Dining Room", "Couch", "Great Room", "Ground Floor")
    assert state == "Couch" and attrs["room"] == "Great Room"


def test_a_spot_with_no_parent_room_still_reports_the_room_the_thing_is_in():
    """A spot drawn outside every room has no parent. The thing's room is
    still known from the election, and "unknown" would be a worse answer."""
    for orphan in (None, "unknown", ""):
        state, attrs = sextant._location_state("Foyer", "Shoe Rack", orphan, "Ground Floor")
        assert state == "Shoe Rack" and attrs["kind"] == "spot" and attrs["room"] == "Foyer"


def test_location_is_unknown_when_nothing_is_known():
    """A thing that has gone dark reads unknown, not blank."""
    state, attrs = sextant._location_state("unknown", "unknown", "unknown", "unknown")
    assert state == "unknown"
    assert attrs == {"kind": "room", "room": "unknown", "spot": None, "floor": "unknown", "area_id": None, "floor_id": None}


def test_location_never_publishes_an_empty_state():
    """Missing values must not reach the state machine as an empty string."""
    state, attrs = sextant._location_state(None, None, None, None)
    assert state == "unknown" and attrs["room"] == "unknown" and attrs["floor"] == "unknown"


# ---------------------------------------------------------------------------
# The cycle must not hold the event loop
# ---------------------------------------------------------------------------


def test_a_things_working_copy_isolates_what_the_cycle_writes_and_shares_the_rest():
    layout = _square_layout({"zone_switch_secs": 30})
    layout["floor"][0]["bias_field"] = {"cell_m": 1.0, "x0": 0, "y0": 0, "values": [[1.0] * 10] * 10}
    a, b = sextant._thing_layout(layout), sextant._thing_layout(layout)
    rx = a["floor"][0]["receivers"][0]
    rx["distance"], rx["quality"], rx["cords"]["r"] = 2.5, 0.8, 250.0     # everything a cycle writes
    for other in (layout, b):
        theirs = other["floor"][0]["receivers"][0]
        assert "distance" not in theirs and "quality" not in theirs and "r" not in theirs["cords"]
    # ...and nothing else is copied: that was the cost.
    assert a["floor"][0]["zones"] is layout["floor"][0]["zones"]
    assert a["floor"][0]["bias_field"] is layout["floor"][0]["bias_field"]
    assert a["tuning"] is layout["tuning"]
    # A receiver without coordinates (hand-edited file) must not break it.
    odd = {"floor": [{"name": "F", "receivers": [{"entity_id": "x"}, {"entity_id": "y", "cords": None}]}]}
    assert [r["entity_id"] for r in sextant._thing_layout(odd)["floor"][0]["receivers"]] == ["x", "y"]


def test_the_cycle_gives_the_event_loop_a_turn_between_things(monkeypatch):
    """Gathering every thing ran all their synchronous chunks back to back and
    stalled Home Assistant for a quarter of a second a cycle. Something else
    waiting on the loop must get to run between one thing and the next."""
    order = []

    async def fake_single(hass, data, eids):
        order.append(eids["entity"])        # no await inside: the worst case, a thing with nothing to solve

    monkeypatch.setattr(sextant, "process_single_entity", fake_single)

    async def bystander():
        for _ in range(3):
            await asyncio.sleep(0)
            order.append("loop")

    async def main():
        other = asyncio.ensure_future(bystander())
        await sextant.process_entities(None, [{"entity": e} for e in ("a", "b", "c", "d")])
        await other

    run(main())
    assert order[0] == "a" and "loop" in order[1:3], order   # the loop ran before thing c, not after thing d
    assert [o for o in order if o != "loop"] == ["a", "b", "c", "d"]


def test_a_failing_thing_is_named_not_dumped_and_rate_limited(monkeypatch, caplog):
    """One thing's bad data must not stop the rest - and its log line must not
    print the thing's working copy of the layout (tens of KB) every cycle."""
    monkeypatch.setattr(sextant, "_thing_error_counts", {}, raising=False)
    done = []

    async def fake_single(hass, data, eids):
        if eids["entity"] == "bad":
            raise ValueError("broken reading")
        done.append(eids["entity"])

    monkeypatch.setattr(sextant, "process_single_entity", fake_single)
    marker = "LAYOUT-PAYLOAD-" + "x" * 200
    batch = [{"entity": "bad", "data": {"floor": [{"name": marker}]}}, {"entity": "good", "data": {}}]
    caplog.set_level("ERROR")
    cycles = sextant.CYCLE_ERROR_REPEAT_EVERY + 1
    for _ in range(cycles):
        run(sextant.process_entities(None, batch))

    assert done == ["good"] * cycles, "the good thing still ran every cycle"
    lines = [r for r in caplog.records if "Positioning failed" in r.getMessage()]
    assert len(lines) == 2, "the first failure and one repeat, not one per cycle"
    assert all("bad" in r.getMessage() and marker not in r.getMessage() for r in lines)

    # Recovering resets the count, so a fresh failure is reported straight away.
    monkeypatch.setattr(sextant, "process_single_entity", lambda *a: asyncio.sleep(0))
    run(sextant.process_entities(None, batch))
    assert "bad" not in sextant._thing_error_counts


# --------------------------------------------------------------------------- #
# Close-range fade of a stretching calibration correction
# --------------------------------------------------------------------------- #
def test_close_range_fade_shape():
    f = sextant._close_range_correction
    assert f(1.7, 0.5, {}) == 1.0            # beside the proxy: no stretch
    assert f(1.7, 1.0, {}) == 1.0
    assert f(1.7, 2.5, {}) == 1.7            # across the room: all of it
    mid = f(1.7, 1.75, {})
    assert abs(mid - 1.7 ** 0.5) < 1e-9      # halfway in, geometrically
    assert f(0.8, 0.5, {}) == 0.8            # a shrinking correction is never faded
    assert f(1.7, 0.5, {"tuning": {"correction_close_fade": False}}) == 1.7
    tuned = {"tuning": {"correction_fade_near_m": 0.2, "correction_fade_far_m": 0.6}}
    assert f(1.7, 0.5, tuned) > 1.4 and f(1.7, 0.7, tuned) == 1.7
    # A far edge set inside the near one cannot divide by zero.
    assert f(1.7, 1.0, {"tuning": {"correction_fade_near_m": 2.0, "correction_fade_far_m": 1.0}}) == 1.0


def test_close_range_fade_with_hoisted_parameters_matches_the_per_call_read():
    for data in ({}, {"tuning": {"correction_close_fade": False}},
                 {"tuning": {"correction_fade_near_m": 0.2, "correction_fade_far_m": 0.6}}):
        fade = sextant._close_fade_params(data)
        for raw in (0.1, 0.5, 1.0, 1.75, 3.0):
            for corr in (0.8, 1.7):
                assert sextant._close_range_correction(corr, raw, data, fade) == sextant._close_range_correction(corr, raw, data)


def _radii_with_correction(state, correction, tuning=None):
    class St:
        def __init__(self):
            self.state = state
            self.attributes = {"unit_of_measurement": "m"}

    class Hass:
        states = type("S", (), {"get": staticmethod(lambda _eid: St())})()

    rec = {"entity_id": "probe", "cords": {"x": 0, "y": 0}, "correction": correction}
    data = {"floor": [{"name": "F", "scale": SCALE, "receivers": [rec]}]}
    if tuning is not None:
        data["tuning"] = tuning
    run(sextant.update_receiver_radii(Hass(), {"entity": "watch", "data": data}))
    return rec


def test_a_watch_beside_a_stretched_proxy_keeps_its_short_reading():
    # The bedside C5: calibration x1.73, the watch 30 cm away reads 0.9 m.
    assert abs(_radii_with_correction("0.9", 1.73)["distance"] - 0.9) < 1e-9
    assert abs(_radii_with_correction("0.9", 1.73, {"correction_close_fade": False})["distance"] - 0.9 * 1.73) < 1e-9
    assert abs(_radii_with_correction("4.0", 1.73)["distance"] - 4.0 * 1.73) < 1e-9


def test_mark_references_follow_a_change_of_correction():
    import copy
    layout = {"floor": [{"name": "F", "scale": SCALE, "receivers": [
        {"entity_id": "p", "address": "AA", "cords": {"x": 0.0, "y": 0.0}, "correction": 2.0},
        {"entity_id": "q", "address": "BB", "cords": {"x": 100.0, "y": 0.0}},
    ]}]}
    mark = {"id": 1, "entity": "watch", "floor": "F", "x": 10.0, "y": 0.0, "samples": [
        {"t": 1.0, "gain": 1.0, "estimator": "fingerprint", "thing_vec": {"aa": 8.0, "bb": 3.0},
         "raw_vec": {"aa": 4.0, "bb": 3.0},
         "floors": {"F": {"weighted": [[0.0, 0.0, 320.0, 1.0, 320.0], [100.0, 0.0, 120.0, 1.0, 120.0]],
                          "bounds": None, "min_wr": 20.0, "scale": SCALE}}}] * 3}
    sextant._set_truth_marks([mark])
    try:
        assert sextant._mark_refs(layout)[0]["vector"]["aa"] == 8.0
        recal = copy.deepcopy(layout)
        recal["floor"][0]["receivers"][0]["correction"] = 1.25
        assert sextant._mark_refs(recal)[0]["vector"]["aa"] == 5.0
        # Only the reading itself carries the fade: 4 m is past it, so no change there.
        assert sextant._mark_refs(recal)[0]["vector"]["bb"] == 3.0
    finally:
        sextant._set_truth_marks([])


# --- a proxy on the spot, and a spot's own entry share ---------------------- #
def test_spot_proxy_evidence_fades_with_distance_and_with_a_close_runner_up():
    def lay(mine, other):
        return {"floor": [{"name": "F", "receivers": [
            {"entity_id": "table", "distance": mine}, {"entity_id": "wall", "distance": other}]}]}
    ev = sextant._spot_proxy_evidence
    assert ev(lay(1.0, 3.0), "table") == 1.0                 # close, clearly nearest
    assert abs(ev(lay(1.6, 4.0), "table") - 0.5) < 1e-9      # halfway out of 1.2..2.0 m
    assert ev(lay(3.0, 9.0), "table") == 0.0                 # nearest, but ten feet away
    assert ev(lay(1.0, 1.2), "table") == 0.0                 # another proxy nearly as close
    assert 0.0 < ev(lay(1.0, 1.6), "table") < 1.0
    assert ev(lay(1.0, 3.0), "other") == 0.0 and ev(lay(1.0, 3.0), None) == 0.0


def _spot_layout(mine, other, **spot):
    return {"tuning": {"subzone_switch_secs": 20.0, "zone_prob_smoothing": 0.6},
            "floor": [{"name": "F", "subzones": [{"entity_id": "Sofa", **spot}],
                       "receivers": [{"entity_id": "sofa_px", "distance": mine}, {"entity_id": "wall", "distance": other}]}]}


def test_a_proxy_on_the_spot_puts_a_thing_there_that_the_estimate_misses():
    # The fix sits 0.2 m off the sofa: on geometry alone, never the sofa.
    sextant._subzone_state.clear()
    lay = _spot_layout(0.9, 3.0, proxy="sofa_px")
    t = 1000.0
    outs = [_sub("e", (300, 320), t + dt, layout=lay) for dt in (0, 10, 31)]
    assert outs[-1] == ("Sofa", "Living")
    # The same, with the sofa's proxy three metres off: nothing.
    sextant._subzone_state.clear()
    far = _spot_layout(3.0, 6.0, proxy="sofa_px")
    assert all(_sub("e", (300, 320), t + dt, layout=far) == ("unknown", "Living") for dt in (0, 10, 31, 60))


def test_a_spot_can_set_its_own_entry_share():
    # Half the sofa proxy's evidence (1.6 m): 0.5 smoothed up to ~0.39 over three
    # cycles - short of the default 0.5, enough for a spot that asks for 0.3.
    sextant._subzone_state.clear()
    t = 1000.0
    default = _spot_layout(1.6, 5.0, proxy="sofa_px")
    assert all(_sub("e", (300, 320), t + dt, layout=default) == ("unknown", "Living") for dt in (0, 10, 31, 60))
    sextant._subzone_state.clear()
    own = _spot_layout(1.6, 5.0, proxy="sofa_px", enter_prob=0.3)
    outs = [_sub("e", (300, 320), t + dt, layout=own) for dt in (0, 10, 20, 31, 45)]
    assert outs[-1] == ("Sofa", "Living")


def test_two_proxies_on_one_spot_are_not_each_others_runner_up():
    # A couch with an outlet at each end: a phone on it is close to both.
    lay = {"floor": [{"name": "F", "receivers": [
        {"entity_id": "left", "distance": 0.9}, {"entity_id": "right", "distance": 1.1},
        {"entity_id": "wall", "distance": 3.0}]}]}
    ev = sextant._spot_proxy_evidence
    assert ev(lay, "left") == 0.0                   # alone, "right" is its close rival
    assert ev(lay, ("left", "right")) == 1.0        # together, only "wall" is a rival
    assert ev(lay, ["right", "left"]) == 1.0
    assert sextant._spot_proxies({"proxy": ["a", "", 3, "b"]}) == ("a", "b")
    assert sextant._spot_proxies({"proxy": "a"}) == ("a",) and sextant._spot_proxies({}) == ()


def test_no_lock_in_the_first_minutes_after_a_start():
    # A phone on a kitchen counter against the foyer wall was locked into the
    # foyer by the wandering first fixes after a restart.
    sextant._zone_state.clear()
    warm = {"tuning": {"zone_lock_warmup_secs": 120.0}}
    for t in (0.0, 10.0, 20.0, 30.0, 60.0, 110.0):
        assert _elect("e", 90, t, layout=warm) == ("Kitchen", False)
    assert _elect("e", 90, 130.0, layout=warm) == ("Kitchen", True)



def test_marks_guide_their_own_thing_and_its_class_not_everything():
    # Sam's phone marked on the couch must not drag Alex's watch there.
    layout = {"thing_classes": {"m_phone": "phone", "d_phone": "phone", "d_watch": "watch", "meg": "cat", "socks": "cat"},
              "floor": [{"name": "F", "scale": SCALE, "receivers": []}]}
    sample = {"t": 1.0, "gain": 1.0, "estimator": "fingerprint", "thing_vec": {"aa": 2.0, "bb": 3.0},
              "raw_vec": {"aa": 2.0, "bb": 3.0}, "floors": {}}
    sextant._set_truth_marks([
        {"id": 1, "entity": "m_phone", "floor": "F", "x": 10.0, "y": 0.0, "samples": [sample] * 3},
        {"id": 2, "entity": "meg", "floor": "F", "x": 50.0, "y": 0.0, "samples": [sample] * 3},
    ])
    try:
        slugs = lambda ent, lay=layout: sorted(r["slug"] for r in (sextant._mark_refs(lay, ent) or []))  # noqa: E731
        assert slugs("m_phone") == ["mark:1"]          # its own
        assert slugs("d_phone") == ["mark:1"]          # same class
        assert slugs("d_watch") == []                  # a different kind of device
        assert slugs("socks") == ["mark:2"]            # the cats share Meg's
        assert slugs("unclassified") == []
        own = {**layout, "tuning": {"fingerprint_marks_scope": "own"}}
        assert slugs("d_phone", own) == [] and slugs("m_phone", own) == ["mark:1"]
        everyone = {**layout, "tuning": {"fingerprint_marks_scope": "all"}}
        assert slugs("d_watch", everyone) == ["mark:1", "mark:2"]
    finally:
        sextant._set_truth_marks([])


def test_a_room_linked_to_an_area_publishes_its_area_and_floor_ids():
    layout = {"floor": [{"name": "Ground Floor", "floor_id": "ground", "zones": [
        {"entity_id": "Kitchen", "area_id": "kitchen"},
        {"entity_id": "Hall"},
        {"entity_id": "Void", "no_go": True, "area_id": "nope"},
    ]}]}
    assert sextant.room_area(layout, "Ground Floor", "Kitchen") == ("kitchen", "ground")
    assert sextant.room_area(layout, "Ground Floor", "Hall") == (None, "ground")      # unlinked room
    assert sextant.room_area(layout, "Ground Floor", "Void") == (None, "ground")      # a no-go area is nowhere
    assert sextant.room_area(layout, "Attic", "Kitchen") == (None, None)
    assert sextant.room_area(None, "Ground Floor", "Kitchen") == (None, None)
    # On a spot, the area is the spot's room's.
    _state, attrs = sextant._location_state("Hall", "Peninsula", "Kitchen", "Ground Floor", layout)
    assert attrs["room"] == "Kitchen" and attrs["area_id"] == "kitchen" and attrs["floor_id"] == "ground"



def test_a_pin_speaks_only_for_a_thing_that_is_there():
    """Pins are shared by a class, so a cat across the room matches the couch
    pins too - without this it would be held on a couch it had left."""
    from shapely.geometry import Polygon
    couch = Polygon([(0, 0), (300, 0), (300, 300), (0, 300)])   # 100 px per metre
    pins = {"mark:1": ("Ground", 150.0, 150.0)}
    refs = [("mark:1", 0.5)]
    ev = lambda at: sextant.spot_pin_evidence({"refs": refs}, "Ground", couch, pins, at=at, margin_px=100.0)  # noqa: E731
    assert ev((150.0, 150.0)) == 1.0          # on the couch
    assert ev((320.0, 150.0)) == 0.8          # 0.2 m outside, nearly all of it
    assert ev((350.0, 150.0)) == 0.5          # half a metre outside, half
    assert ev((450.0, 150.0)) == 0.0          # a metre and a half away: nothing
    # Leela's case: 2.86 m from the couch while its pins still match.
    assert ev((586.0, 150.0)) == 0.0
    # No position given: the old behaviour, evidence wherever the match is.
    assert sextant.spot_pin_evidence({"refs": refs}, "Ground", couch, pins) == 1.0


def test_pins_inside_a_spot_are_evidence_of_being_in_it():
    """A cat on a couch blocks the couch's own proxies; the pins do not care."""
    from shapely.geometry import Polygon
    couch = Polygon([(0, 0), (300, 0), (300, 300), (0, 300)])   # pixels
    pins = {"mark:1": ("Ground", 150.0, 150.0), "mark:2": ("Ground", 900.0, 900.0),
            "mark:3": ("Second", 150.0, 150.0)}
    ev = lambda refs: sextant.spot_pin_evidence({"refs": refs}, "Ground", couch, pins)  # noqa: E731
    # The only match is a pin on the couch: all of the fix came from it.
    assert ev([("mark:1", 0.5)]) == 1.0
    # A proxy of the same quality alongside it: about half.
    assert 0.45 < ev([("mark:1", 0.5), ("great_room_rrn00", 0.5)]) < 0.55
    # A closer match counts for more (weights go as 1/(score + 0.05)^2).
    assert ev([("mark:1", 0.3), ("great_room_rrn00", 0.9)]) > 0.85
    assert ev([("mark:1", 0.9), ("great_room_rrn00", 0.3)]) < 0.15
    # Pins elsewhere, on another floor, or no pins at all say nothing.
    assert ev([("mark:2", 0.3)]) == 0.0
    assert ev([("mark:3", 0.3)]) == 0.0
    assert ev([("great_room_rrn00", 0.3)]) == 0.0
    assert sextant.spot_pin_evidence(None, "Ground", couch, pins) == 0.0
    assert sextant.spot_pin_evidence({"refs": []}, "Ground", couch, pins) == 0.0
    assert sextant.spot_pin_evidence({"refs": [("mark:1", "bad")]}, "Ground", couch, pins) == 0.0


def test_a_spot_remembers_when_it_was_entered():
    """The Live list says how long a thing has been where it is, and that has
    to survive a restart - so it comes from the election, not a sensor."""
    sextant._subzone_state.clear()
    t = 6000.0
    for i in range(4):
        _sub("e", (300, 250), t + i * 10)
    assert _sub("e", (300, 250), t + 60) == ("Sofa", "Living")
    entered = sextant._subzone_state["e"]["since"]
    assert t <= entered <= t + 60
    # Still there a while later: the time it arrived does not move.
    for dt in (100, 200, 300):
        _sub("e", (300, 250), t + dt)
    assert sextant._subzone_state["e"]["since"] == entered
    # Off the sofa, and it is a new answer with a new time.
    for dt in (400, 420, 440, 460, 480, 500):
        got = _sub("e", (300, 900), t + dt)
    assert got == ("unknown", "Living")
    assert sextant._subzone_state["e"]["since"] > entered


def test_the_floor_switch_margin_is_tunable():
    """A near-tie between two floors drifted on a half-hour period at 0.05;
    the margin has to be settable without a release."""
    assert sextant.TUNING_SPEC["floor_switch_margin"][0] == sextant.FLOOR_SWITCH_MARGIN == 0.05
    assert sextant._tuning({"tuning": {"floor_switch_margin": 0.1}}, "floor_switch_margin") == 0.1


# --- "Use in positioning" off -------------------------------------------------

def _solve_layout(idle_slug=None):
    """Three placed proxies on one floor, all hearing the thing; one may be
    kept out of positioning with "solve": false."""
    rxs = [
        {"entity_id": "a", "cords": {"x": 100.0, "y": 100.0, "r": 100.0}, "distance": 1.0},
        {"entity_id": "b", "cords": {"x": 400.0, "y": 100.0, "r": 200.0}, "distance": 2.0},
        {"entity_id": "c", "cords": {"x": 100.0, "y": 500.0, "r": 300.0}, "distance": 3.0},
    ]
    for r in rxs:
        if r["entity_id"] == idle_slug:
            r["solve"] = False
    return {"floor": [{"name": "F", "scale": 100.0, "receivers": rxs, "zones": [], "subzones": []}], "tuning": {"floor_proximity_k": 1}}


def test_a_proxy_kept_out_of_positioning_is_not_a_solver_input_nor_the_nearest():
    """The kitchen Shelly: placed and heard at 1 m, self-tested 9 m from its
    plug. Off, the solve and the proximity term no longer see it."""
    on = sextant.extract_candidate_floors([{"entity": "e", "data": _solve_layout()}], "e")[0]
    assert len(on["cords"]) == 3 and on["nearest_m"] == 1.0
    off = sextant.extract_candidate_floors([{"entity": "e", "data": _solve_layout("a")}], "e")[0]
    assert len(off["cords"]) == 2 and off["nearest_m"] == 2.0
    assert [h[0] for h in off["heard"]] == ["b", "c"]


def test_a_proxy_kept_out_of_positioning_gives_no_spot_or_anchor_evidence():
    layout = _solve_layout("a")
    assert sextant._spot_proxy_evidence(layout, "a") == 0.0, "its own spot gets nothing from it"
    layout_on = _solve_layout()
    assert sextant._spot_proxy_evidence(layout_on, "a") > 0.0
    sextant._anchor_state.pop("w", None)
    rxs = [{"entity_id": "a", "cords": {"x": 100.0, "y": 100.0}, "distance": 0.5, "solve": False},
           {"entity_id": "b", "cords": {"x": 400.0, "y": 100.0}, "distance": 2.0},
           {"entity_id": "c", "cords": {"x": 100.0, "y": 500.0}, "distance": 2.5}]
    lay = {"floor": [{"name": "F", "scale": 100.0, "zones": [], "subzones": [], "receivers": rxs}], "tuning": {"anchor_secs": 20}}
    for dt in (0, 10, 21, 30):
        assert sextant._elect_anchor("w", "F", rxs, lay, now=1000.0 + dt) is None, "never anchors to a proxy that is off"
    sextant._anchor_state.pop("w", None)
    assert sextant._solves({"entity_id": "x"}) and sextant._solves({"solve": True}) and not sextant._solves({"solve": False})


def test_outside_needs_distance_and_time(monkeypatch):
    import sextant as s
    s._outside_state.clear()
    assert s._outside_election("a", 5.0, 2.0, 45.0, 0.0) is False
    assert s._outside_election("a", 5.0, 2.0, 45.0, 46.0) is True
    assert s._outside_state["a"]["outside_at"] == 0.0                   # the spell began when it first read far
    assert s._outside_election("a", 0.5, 2.0, 45.0, 50.0) is True      # back inside, not yet for long
    assert s._outside_state["a"]["outside_at"] == 0.0
    assert s._outside_election("a", 0.5, 2.0, 45.0, 100.0) is False
    assert s._outside_state["a"]["outside_at"] is None
    assert s._outside_state["a"]["back_at"] == 50.0                      # back in since 50: the room's time starts there
    assert s._outside_election("a", 5.0, 0.0, 45.0, 200.0) is False    # margin 0 = off


def test_only_the_ground_floor_has_a_way_outside():
    """Jack, 2026-11-27: a phone fix 1.06 m past his Second Floor bedroom wall read Outside."""
    import sextant as s
    layout = {"floor": [{"name": "Ground Floor", "level": 0}, {"name": "Second Floor", "level": 1},
                        {"name": "Basement", "level": -1}, {"name": "Flat"}]}
    assert s._ground_floor(layout, "Ground Floor") is True
    assert s._ground_floor(layout, "Second Floor") is False
    assert s._ground_floor(layout, "Basement") is False
    assert s._ground_floor(layout, "Flat") is False         # no level beside a level-0 floor: not the ground
    assert s._ground_floor({"floor": [{"name": "Flat"}]}, "Flat") is True     # a one-floor plan with no level
    assert s._ground_floor({"floor": [{"name": "Up", "level": "1"}, {"name": "G", "level": "0"}]}, "Up") is False  # an old layout's text level
    s._outside_state.clear()
    assert s._outside_election("a", 5.0, 1.0, 45.0, 0.0) is False
    assert s._outside_election("a", 5.0, 1.0, 45.0, 46.0) is True
    assert s._outside_election("a", None, 1.0, 45.0, 60.0) is False          # moved upstairs: the spell ends now
    assert s._outside_state["a"]["back_at"] == 60.0 and s._outside_state["a"]["outside_at"] is None


def test_a_dog_heard_faintly_by_few_is_in_the_garden():
    """Primrose, 2026-10-21: inside 8-19 proxies hear her, the nearest within
    1.5 m; in the garden 1-6 do, the nearest 2.3-10 m away, while her fix
    still lands in the Garage polygon."""
    import sextant as s
    assert s._faint_signal(11, 0.8, 6, 3.0, 1.5) == "in"
    assert s._faint_signal(4, 4.2, 6, 3.0, 1.5) == "out"
    assert s._faint_signal(8, 4.2, 6, 3.0, 1.5) == "between"     # far, but too many hear her
    assert s._faint_signal(3, 2.0, 6, 3.0, 1.5) == "between"     # few, but not far enough
    assert s._faint_signal(0, None, 6, 3.0, 1.5) == "between"


def test_a_faint_dog_reads_outside_with_its_fix_in_a_room_and_comes_back_near_a_proxy():
    import sextant as s
    s._outside_state.clear()
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 0.0, "out") is False
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 46.0, "out") is True
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 60.0, "between") is True    # held out until a proxy is close
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 200.0, "between") is True
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 210.0, "in") is True        # near, not yet for long
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 260.0, "in") is False
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 270.0, "between") is False  # between while inside stays inside
    assert s._outside_election("dog", 0.0, 1.0, 45.0, 400.0, "between") is False
    # The distance rule still works for a dog, and the faint one with the distance rule off.
    assert s._outside_election("dog", 5.0, 1.0, 45.0, 500.0, "in") is False
    assert s._outside_election("dog", 5.0, 1.0, 45.0, 546.0, "in") is True
    s._outside_state.clear()
    assert s._outside_election("dog", None, 0.0, 45.0, 600.0, "out") is False
    assert s._outside_election("dog", None, 0.0, 45.0, 646.0, "out") is True
    assert s._outside_election("cat", None, 0.0, 45.0, 700.0, None) is False


def test_a_habit_tips_a_close_room_switch_but_a_clear_one_needs_nothing():
    from sextant import habits
    base = 1_800_000_000.0
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 600.0,
                         "zone_switch_margin": 0.6, "zone_switch_secs": 5.0, "habit_margin_gain": 0.3}}

    def run(entity, x_end):
        sextant._zone_state.clear()
        zone = None
        for i in range(30):
            x = 50.0 if i < 5 else x_end
            instant = "Kitchen" if x < 100 else "Dining"
            zone = sextant._elect_zone(entity, "F", instant, Point(x, 50.0), _kf(x, 50.0, sigma_px=10.0), _two_rooms(), 100.0,
                                       layout, now=base + i * 2.0)[0]
        return zone

    sextant._habits.clear()
    assert run("p", 103.0) == "Kitchen"                      # a close call, no routine: the incumbent holds
    for i in range(80):                                      # this hour is usually spent in the Dining room
        habits.learn(sextant._habits, "p", sextant._habit_zone("F", "Dining"), base + 30 * (i + 1), base + 30 * i, sextant._local_tz)
    assert run("p", 103.0) == "Dining"
    sextant._habits.clear()
    for i in range(80):
        habits.learn(sextant._habits, "p", sextant._habit_zone("F", "Kitchen"), base + 30 * (i + 1), base + 30 * i, sextant._local_tz)
    assert run("p", 140.0) == "Dining"                       # clear evidence beats the routine
    sextant._habits.clear()


def test_a_habit_never_makes_a_unanimous_challenger_unable_to_win():
    from sextant import habits
    base = 1_800_000_000.0
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 600.0,
                         "zone_switch_margin": 0.8, "zone_switch_secs": 5.0, "habit_margin_gain": 0.3}}
    sextant._zone_state.clear(); sextant._habits.clear()
    for i in range(80):
        habits.learn(sextant._habits, "p", sextant._habit_zone("F", "Kitchen"), base + 30 * (i + 1), base + 30 * i, sextant._local_tz)
    zone = None
    for i in range(30):
        x = 50.0 if i < 5 else 300.0
        zone = sextant._elect_zone("p", "F", "Kitchen" if x < 100 else "Dining", Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0),
                                   _two_rooms(), 100.0, layout, now=base + i * 2.0)[0]
    sextant._habits.clear()
    assert zone == "Dining"


def test_a_stale_smoothed_lead_does_not_win_the_floor_when_this_cycles_scores_disagree():
    # One cycle scored the incumbent 0, so the smoothed odds still favour the challenger after the scores recover.
    probs = {"a": 0.64, "b": 0.36}
    _, ch = sextant._elect_floor(probs, "b", {"a", "b"}, None, now=0.0, switch_secs=15.0, margin=0.15, scores={"a": 0.8, "b": 0.0})
    assert ch is not None
    floor, ch = sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=16.0, switch_secs=15.0, margin=0.15, scores={"a": 0.61, "b": 0.75})
    assert floor == "b" and ch is not None            # dwell is over but this cycle disagrees: held, challenge kept
    floor, ch = sextant._elect_floor(probs, "b", {"a", "b"}, ch, now=21.0, switch_secs=15.0, margin=0.15, scores={"a": 0.9, "b": 0.1})
    assert floor == "a"                                # a cycle that agrees completes the switch: a real move is not blocked


def test_an_anchor_moves_the_room_at_once_even_through_a_lock():
    """On a proxy, the room is that proxy's room: no smoothing lag, dwell or lock."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0}}

    def elect(x, t, anchored=False, hold=False, tuning=None, filtered=None):
        # filtered: where the lagging filter still puts it; the proxy itself is at x.
        fx = x if filtered is None else filtered
        instant = "Kitchen" if fx < 100 else "Hall" if fx < 400 else "Office"
        lay = {"tuning": {**layout["tuning"], **(tuning or {})}}
        kf = None if anchored else _kf(fx, 50.0, sigma_px=5.0)
        return sextant._elect_zone("e", "F", instant, Point(fx, 50.0), kf, _three_rooms(), 100.0, lay,
                                   now=t, hold=hold, anchor_point=Point(x, 50.0) if anchored else None)

    for t in range(0, 60, 5):
        elect(50, float(t))
    assert elect(50, 60.0)[:2] == ("Kitchen", True)          # still on the counter: locked
    assert elect(450, 61.0, anchored=True, hold=True)[0] == "Kitchen"   # floor challenge still holds it
    assert elect(450, 62.0, anchored=True, tuning={"zone_anchor_inset_m": 0.0})[0] == "Kitchen"  # off: the lock holds
    assert elect(405, 62.5, anchored=True)[0] == "Kitchen"              # a proxy on the wall: no say
    assert elect(450, 63.0, anchored=True, filtered=50)[:2] == ("Office", False)  # the proxy's room, though the filter lags in the Kitchen
    assert elect(450, 64.0)[0] == "Office"                              # anchor gone: the shares carry it


def test_a_fix_and_the_nearest_proxy_agreeing_move_the_room_without_waiting_out_the_lock():
    """David's phone, Office to Kitchen: the fix was there in 3 s and the room 56 s later."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]

    def run(x, near_x, hold=False, **tuning):
        sextant._zone_state.clear()
        lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_clear_secs": 0.0, **tuning}}

        def elect(px, t, near=None, hold=False):
            return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=250.0),
                                       rooms, 100.0, lay, now=float(t), hold=hold,
                                       near_point=None if near is None else Point(near, 200.0))
        for t in range(0, 65, 5):
            assert elect(200, t, 100)[0] == "Kitchen"
        assert elect(200, 65, 100)[1] is True                  # settled: locked
        return [elect(x, t, near_x, hold)[:2] for t in (70, 72, 75)]

    assert run(450, 600) == [("Kitchen", True), ("Kitchen", True), ("Den", False)]   # by the wall, wide uncertainty: still 4 s
    assert run(450, 100)[-1] == ("Kitchen", True)                # the nearest proxy is still the Kitchen's
    assert run(450, None)[-1] == ("Kitchen", True)               # not a phone or watch: no nearest proxy passed
    assert run(450, 600, zone_agree_secs=0)[-1] == ("Kitchen", True)   # off
    assert run(450, 600, hold=True)[-1][0] == "Kitchen"          # a floor challenge holds the room


def test_a_thing_that_just_arrived_is_not_held_on_its_floor():
    nap = {"locked": True, "still_since": 500.0, "since": 100.0}
    assert sextant._floor_held(nap, led=1000.0)
    assert not sextant._floor_held({**nap, "since": 980.0}, led=1000.0)      # locked 20 s before the lead: an arrival
    assert not sextant._floor_held({**nap, "locked": False}, led=1000.0)
    assert not sextant._floor_held({**nap, "still_since": None}, led=1000.0)
    assert not sextant._floor_held({**nap, "since": None}, led=1000.0)       # a saved state without it


def test_time_away_before_an_unlock_counts_toward_a_lead_that_comes_later():
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]
    sextant._zone_state.clear()
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_clear_secs": 0.0, "zone_switch_secs": 20.0, "zone_prob_smoothing": 0.7}}

    def elect(px, t):
        return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=5.0),
                                   rooms, 100.0, lay, now=float(t))
    for t in range(0, 65, 5):
        elect(200, t)
    assert elect(200, 65)[1] is True
    seen = {t: elect(600, t)[:2] for t in range(70, 140, 3)}     # 2 m into the Den from 70 s
    unlocked = min(t for t, (z, lk) in seen.items() if not lk)
    switched = min(t for t, (z, lk) in seen.items() if z == "Den")
    assert 100 <= unlocked <= 103                                # the lock's 30 s outside
    # Heavy smoothing: the Den had no margin yet at the unlock, and took it some cycles later.
    assert switched > unlocked and switched - unlocked < 20      # ...then it switched at once, not 20 s after the lead


def test_a_fix_clearly_in_another_room_moves_the_room_without_waiting_out_the_lock():
    """Whole uncertainty in the next room and well in from its walls, for zone_clear_secs: switch, lock or not."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]

    def run(x, hold=False, **tuning):
        sextant._zone_state.clear()
        lay = {"tuning": {"zone_lock_warmup_secs": 0.0, **tuning}}

        def elect(px, t, hold=False):
            return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=5.0),
                                       rooms, 100.0, lay, now=float(t), hold=hold)
        for t in range(0, 65, 5):
            assert elect(200, t)[0] == "Kitchen"
        assert elect(200, 65)[1] is True                       # settled: locked
        return [elect(x, t, hold)[:2] for t in (70, 75, 81)]

    assert run(600) == [("Kitchen", True), ("Kitchen", True), ("Den", False)]   # 2 m inside the Den for 10 s
    assert run(600, zone_clear_secs=0)[-1] == ("Kitchen", True)                  # off: the lock's own 30 s
    assert run(440)[-1][0] == "Kitchen"                                          # 0.4 m in: by the wall, the usual rules
    assert run(600, hold=True)[-1][0] == "Kitchen"                               # a floor challenge holds the room
    assert run(900, zone_clear_inset_m=0)[-1][0] == "Kitchen"                    # past the Den's far wall: in no room, so not clearly in one
    # A switch by another path ends the timer: one clear fix afterwards is a first sighting, not the end of the old wait.
    sextant._zone_state.clear()
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_switch_secs": 600}}
    rooms3 = rooms + [("Hall", Polygon([(0, 400), (800, 400), (800, 800), (0, 800)]), 5.0, False)]

    def at(x, y, t, anchor=None):
        zone = "Hall" if y > 400 else "Kitchen" if x < 400 else "Den"
        return sextant._elect_zone("e", "F", zone, Point(x, y), None if anchor else _kf(x, y, sigma_px=5.0), rooms3, 100.0, lay,
                                   now=float(t), anchor_point=Point(*anchor) if anchor else None)[0]
    for t in range(0, 30, 5):
        at(200, 200, t)
    assert at(600, 200, 30) == "Kitchen"                       # the Den's timer starts
    assert at(600, 200, 32, anchor=(400, 600)) == "Hall"       # an anchor takes it to the Hall
    assert at(600, 200, 45) == "Hall"                          # 15 s after that first Den fix, but the wait starts over
    assert at(600, 200, 56) == "Den"


def test_a_position_only_proxy_does_not_vote_for_its_floor():
    """floor_vote: false keeps the proxy in its floor's fix but out of proximity and fit score."""
    floor = {"name": "Basement", "scale": SCALE, "receivers": []}
    for i, d in enumerate([0.8, 3.0, 4.0, 5.0]):
        floor["receivers"].append({"entity_id": f"r{i}", "cords": {"x": i * 100.0, "y": 0.0, "r": d * SCALE},
                                   "distance": d, **({"floor_vote": False} if i == 0 else {})})
    layout = {"floor": [floor], "tuning": {"floor_proximity_k": 1}}
    (cand,) = sextant.extract_candidate_floors([{"entity": "e", "data": layout}], "e")
    assert len(cand["cords"]) == 4                       # still in the x/y solve
    assert cand["near_k_m"] == 3.0                       # proximity skips the 0.8 m ceiling light
    assert cand["no_vote"] == {"r0"} and cand["nearest_m"] == 3.0
    weighted = [(p[0], p[1], p[2], 1.0, p[3]) for p in cand["cords"]]
    job = {"weighted": weighted, "bounds": None, "min_wr": 1e-3, "stable_hint": None, "scale": SCALE,
           "zone_polys": [], "fingerprint": None, "no_vote": cand["no_vote"], "heard": cand["heard"]}
    voted = sextant._solve_floor_jobs([job])[0]
    everyone = sextant._solve_floor_jobs([{**job, "no_vote": set()}])[0]
    assert voted[0] == everyone[0]                       # same fix
    assert voted[1] < everyone[1]                        # less corroboration for the floor
    assert voted[2] == everyone[2]                       # rms_m is still the whole solve's


def test_voters_crowded_out_of_the_cap_still_score_the_floor():
    """Position-only proxies fill the solve's cap; the next voters are scored with the fit, not solved with."""
    def ring(names_d, vote=True):
        out = []
        for i, (name, d) in enumerate(names_d):
            a = 0.7 * i + (0.0 if vote else 0.3)
            out.append({"entity_id": name, "cords": {"x": d * SCALE * math.cos(a), "y": d * SCALE * math.sin(a), "r": d * SCALE},
                        "distance": d, **({} if vote else {"floor_vote": False})})
        return out
    lights = ring([(f"light{i}", 3.1 + 0.05 * i) for i in range(7)], vote=False)
    voters = ring([("near", 2.0), ("v1", 4.0), ("v2", 4.5), ("v3", 5.0), ("far", 20.0)])
    floor = {"name": "Basement", "scale": SCALE, "receivers": lights + voters}
    layout = {"floor": [floor], "tuning": {"solver_max_receivers": 8, "solver_max_range": 12.0, "solver_near_always": 3.0}}
    (cand,) = sextant.extract_candidate_floors([{"entity": "e", "data": layout}], "e")
    assert [n for n, _m in cand["heard"]] == ["near"] + [f"light{i}" for i in range(7)]   # the cap: one voter of eight
    assert cand["vote_heard"] == [("v1", 4.0), ("v2", 4.5), ("v3", 5.0)]                 # not the one beyond max range
    weighted = [(p[0], p[1], p[2], 1.0, p[3]) for p in cand["cords"]]
    job = {"weighted": weighted, "bounds": None, "min_wr": 1e-3, "stable_hint": None, "scale": SCALE, "zone_polys": [],
           "fingerprint": None, "no_vote": cand["no_vote"], "heard": cand["heard"], "vote_extra": cand["vote_extra"]}
    topped = sextant._solve_floor_jobs([job])[0]
    capped = sextant._solve_floor_jobs([{**job, "vote_extra": []}])[0]
    assert topped[0] == capped[0] and topped[2] == capped[2]   # same fix, same rms: the solve never saw them
    assert topped[1] > capped[1] + 0.25                        # four voters' coverage instead of one's
    # Every kept proxy position-only and more voters than places: exactly the cap's worth, the fit scored on them alone.
    lights8 = ring([(f"light{i}", 2.0 + 0.05 * i) for i in range(8)], vote=False)
    nine = ring([(f"v{i}", 4.0 + 0.2 * i) for i in range(9)])
    nine[2]["quality"] = 0.5
    nine[2]["cords"]["r"] += 0.5 * SCALE          # a half-weight voter half a metre out
    lay8 = {"floor": [{"name": "Basement", "scale": SCALE, "receivers": lights8 + nine}], "tuning": layout["tuning"]}
    (c8,) = sextant.extract_candidate_floors([{"entity": "e", "data": lay8}], "e")
    assert [n for n, _m in c8["vote_heard"]] == [f"v{i}" for i in range(8)]
    assert c8["vote_extra"][2][3] == 0.5 and c8["vote_extra"][0][3] == 1.0
    job8 = {**job, "weighted": [(p[0], p[1], p[2], 1.0, p[3]) for p in c8["cords"]], "no_vote": c8["no_vote"],
            "heard": c8["heard"], "vote_extra": c8["vote_extra"]}
    fix8, conf8, _rms, _fp = sextant._solve_floor_jobs([job8])[0]
    assert conf8 == sextant._score_floor_fit(fix8, c8["vote_extra"], SCALE)[0]
    # The same proxy listed twice is counted once among the extras, and kept voters are counted per point.
    dup = [(1.0, (0, 0, 1, 1, 1.0), "l"), (2.0, (0, 0, 2, 2, 1.0), "a"), (2.0, (0, 0, 2, 2, 1.0), "a"),
           (4.0, (0, 0, 4, 4, 1.0), "b"), (4.0, (0, 0, 4, 4, 1.0), "b"), (5.0, (0, 0, 5, 5, 1.0), "c")]
    assert sextant._extra_voters(dup, [("l", 1.0), ("a", 2.0), ("a", 2.0)], {"l"}, 3, 12.0)[1] == [("b", 4.0)]
    # A floor of voters only has nobody crowded out, and no cap means no top-up.
    for r in floor["receivers"]:
        r.pop("floor_vote", None)
    (cand,) = sextant.extract_candidate_floors([{"entity": "e", "data": layout}], "e")
    assert cand["vote_heard"] == [] and cand["vote_extra"] == []
    assert sextant._extra_voters([(1.0, (0, 0, 1, 1, 1.0), "a"), (2.0, (0, 0, 2, 2, 1.0), "b")], [("a", 1.0)], {"a"}, 0, 12.0) == ([], [])


def test_cross_floor_shadow_borrows_the_floor_below():
    """A basement ceiling light becomes a point on the ground floor's plan, its slant shortened by the storey."""
    frame = {"ok": True, "theta": 0.0, "tx": 0.0, "ty": 0.0, "scale": SCALE}
    frames = {"Ground": {**frame, "elevation": 0.0}, "Basement": {**frame, "tx": 1.0, "elevation": -3.0}}
    layout = {"floor": [
        {"name": "Ground", "receivers": []},
        {"name": "Basement", "receivers": [{"entity_id": "light", "cords": {"x": 200.0, "y": 0.0}, "height": 2.4},
                                           {"entity_id": "far", "cords": {"x": 0.0, "y": 0.0}}]},
    ]}
    cands = [{"name": "Ground", "heard": [("g", 2.0)]}, {"name": "Basement", "heard": [("light", 2.0), ("far", 9.0)]}]
    borrowed = sextant._cross_floor_points(layout, frames, cands[:1], cands, 0.4)
    assert list(borrowed) == ["Ground"]                  # the basement donates without being solved
    assert sextant._cross_floor_points(layout, frames, [{"name": "Ground", "heard": [("light", 1.0)]}], cands, 0.4) == {}  # placed on both: once
    points, heard = borrowed["Ground"]                   # "far" is past CROSS_FLOOR_MAX_M
    (x, y, r, w, slant), = points
    assert (round(x), round(y)) == (200 + SCALE, 0)      # 1 m east: the basement plan's offset
    assert math.isclose(r, math.sqrt(2.0 ** 2 - 1.0 ** 2) * SCALE)   # dz = -3 + 2.4 - 0.4 = -1 m
    assert w == sextant.CROSS_FLOOR_WEIGHT and slant == 2.0 * SCALE and heard == [["light", 1.73]]
    own = [(0.0, 0.0, 3.0 * SCALE, 1.0, 3.0 * SCALE), (600.0, 0.0, 3.0 * SCALE, 1.0, 3.0 * SCALE),
           (300.0, 400.0, 4.0 * SCALE, 1.0, 4.0 * SCALE)]
    job = {"floor": "Ground", "weighted": own, "bounds": None, "min_wr": 1e-3, "stable_hint": None, "scale": SCALE}
    shadow = sextant._solve_cross_floor([job], [((1.0, 2.0), 1, 1, None)], borrowed)["Ground"]
    assert shadow["own"] == [1.0, 2.0]                   # no fingerprint: the floor's own fix is the partner
    fused = sextant._solve_cross_floor([job], [((1.0, 2.0), 1, 1, {"geo": [5.0, 6.0]})], borrowed)["Ground"]
    assert fused["own"] == [5.0, 6.0]                    # fused floor: the geometric end of the blend
    assert sextant._solve_cross_floor([job], [((1.0, 2.0), 1, 1, {"geo": None})], borrowed) == {}   # fingerprint-only fix
    assert shadow["n"] == len(heard) and len(shadow["fix"]) == 2 and shadow["rms_m"] >= 0 and shadow["own_rms_m"] >= 0
    assert sextant._solve_cross_floor([job], [None], borrowed) == {}   # an unsolved floor gets no shadow


def test_a_room_with_its_door_shut_is_never_entered_but_its_occupant_stays():
    """01:04: Socks read through the wall into Eilee's Room, whose door had been
    shut since 22:22. A closed room holds what is in it and takes nothing new."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}

    def elect(entity, x, t, closed):
        instant = "Kitchen" if x < 100 else "Hall"
        return sextant._elect_zone(entity, "F", instant, Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0), _three_rooms(), 100.0,
                                   layout, now=t, closed=closed)[0]

    assert elect("cat", 50, 0.0, set()) == "Kitchen"
    for t in (1.0, 30.0, 600.0):
        assert elect("cat", 250, t, {"Hall"}) == "Kitchen"
    assert elect("cat", 250, 601.0, set()) == "Kitchen"  # the door opens: a fresh dwell starts
    assert elect("cat", 250, 622.0, set()) == "Hall"
    assert elect("eilee", 250, 0.0, {"Hall"}) == "Hall"  # no incumbent to keep: the first pick stands
    assert elect("eilee", 250, 100.0, {"Hall"}) == "Hall"


def test_closed_rooms_wait_out_the_entry_grace():
    """22:09: the door closed and Socks was placed inside 61 s later, for real.
    Only a door shut past door_entry_grace_secs (180 s) closes its room."""
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    shut = datetime.fromtimestamp(1000.0, timezone.utc)
    states = {"binary_sensor.eilee_door": NS(state="off", last_changed=shut),
              "binary_sensor.office_door": NS(state="on", last_changed=shut),
              "binary_sensor.gone": NS(state="unavailable", last_changed=shut)}
    hass = NS(states=NS(get=states.get))
    polys = sextant._FloorZones(_three_rooms())
    polys.doors = {"Hall": "binary_sensor.eilee_door", "Office": "binary_sensor.office_door", "Kitchen": "binary_sensor.gone"}
    def at(state, changed, now):
        states["binary_sensor.eilee_door"] = NS(state=state, last_changed=datetime.fromtimestamp(changed, timezone.utc))
        return "Hall" in sextant._closed_rooms(hass, polys, {}, now)
    sextant._door_seen.clear()
    assert at("off", 1000.0, 1061.0)                      # closed when Sextant starts: closed at once
    sextant._door_seen.clear()
    assert not at("on", 900.0, 990.0)
    assert not at("off", 1000.0, 1061.0)                  # seen open, then shut: the grace runs
    assert not at("off", 1000.0, 1179.0)
    assert at("off", 1000.0, 1180.0)
    assert not at("off", 2000.0, 2010.0)                  # opened and shut between cycles: a real close
    assert at("unavailable", 2100.0, 2100.0) is False
    assert at("off", 2110.0, 2111.0)                      # back from unavailable: closed at once
    sextant._door_seen.clear()
    assert not at("open", 3000.0, 3001.0)
    assert not at("closing", 3002.0, 3003.0)
    assert not at("closed", 3010.0, 3011.0)               # a cover seen closing: a real close
    sextant._door_seen.clear()
    assert sextant._closed_rooms(hass, _three_rooms(), {}, 99999.0) == set()   # no doors known


def test_a_phone_may_follow_its_owners_watch_into_a_closed_room(monkeypatch):
    """23:08: Michelle's watch made it into the Master Bedroom 134 s after the door shut; her
    phone, placed 185 s after, was held on the Catwalk until the door next opened."""
    from types import SimpleNamespace as NS
    from sextant import watch_adverts
    worn = {"watch": None}
    monkeypatch.setattr(watch_adverts, "worn_now", lambda hass, ent, stale: worn["watch"])
    states = {}
    hass = NS(states=NS(get=states.get))
    layout = {"thing_owners": {"phone": "person.m", "watch": "person.m", "bag": "person.m", "cat_tag": "person.c",
                               "cat_tag2": "person.c", "other": "person.d"},
              "thing_classes": {"phone": "phone", "watch": "watch", "bag": "tag", "cat_tag": "cat", "cat_tag2": "cat",
                                "other": "phone"},
              "thing_charging_entity": {"watch": "sensor.watch_battery_state"}}
    sextant._zone_state.clear()
    for ent, zone in (("watch", "Bedroom"), ("bag", "Closet"), ("cat_tag2", "Bedroom"), ("other", "Office")):
        sextant._zone_state[ent] = {**sextant._new_zone_state("2F", 0.0), "zone": zone, "probs_at": 100.0}

    def rooms(ent="phone", floor="2F", now=110.0):
        return sextant._companion_rooms(hass, layout, ent, floor, now)
    assert rooms() == {"Bedroom"}                        # the watch's room, not the bag's or another person's
    assert rooms(floor="1F") == set()                    # another floor
    assert rooms(now=100.0 + 121.0) == set()             # a watch not placed lately
    assert rooms("cat_tag") == set()                     # a cat is read through walls
    assert rooms("bag") == set()                         # nor a thing that does not place its owner
    states["sensor.watch_battery_state"] = NS(state="charging")
    assert rooms() == set()                              # a watch on its charger was put there
    states.clear()
    worn["watch"] = False
    assert rooms() == set()                              # so was one off a wrist
    worn["watch"] = None
    layout["thing_charging_entity"]["phone"] = "sensor.phone_battery_state"
    states["sensor.phone_battery_state"] = NS(state="charging")
    assert rooms() == set()                              # nor a phone on its own charger
    states.clear()
    sextant._outside_state["watch"] = {"outside": True}
    assert rooms() == set()                              # a watch out in the garden vouches for no room
    sextant._outside_state.pop("watch")
    sextant._zone_state["watch"]["entering"] = True
    assert rooms() == set()                              # a watch just up the stairs has no room yet
    sextant._zone_state.clear()


def test_an_open_room_challenges_when_a_shut_one_has_more_evidence(monkeypatch):
    """Codex review: 55% in a shut room, 45% in an open one, 0% where the thing was."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    sextant._elect_zone("c", "F", "Kitchen", Point(50, 50), None, _three_rooms(), 100.0, layout, now=0.0)
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Office": 0.55, "Hall": 0.45})
    got = [sextant._elect_zone("c", "F", "Office", Point(450, 50), None, _three_rooms(), 100.0, layout, now=t,
                               closed={"Office"})[0] for t in (1.0, 200.0)]
    assert got == ["Kitchen", "Hall"]


def test_after_a_floor_change_a_shut_room_is_not_the_first_pick(monkeypatch):
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    sextant._elect_zone("c", "G", "Kitchen", Point(50, 50), None, _three_rooms(), 100.0, layout, now=0.0)
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Office": 0.7, "Hall": 0.3})
    assert sextant._elect_zone("c", "F", "Office", Point(450, 50), None, _three_rooms(), 100.0, layout, now=5.0,
                               closed={"Office"})[0] == "Hall"


def test_the_caller_says_when_the_floor_changed(monkeypatch):
    """Codex review: the live path drops the old floor's state before electing, so it passes new_floor."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Office": 0.7, "Hall": 0.3})
    elect = lambda e, **kw: sextant._elect_zone(e, "F", "Office", Point(450, 50), None, _three_rooms(), 100.0, layout,
                                                now=5.0, closed={"Office"}, **kw)[0]
    assert elect("stairs", new_floor=True) == "Hall"
    assert elect("restart") == "Office"


def test_after_a_floor_change_only_shut_rooms_leave_the_room_unknown(monkeypatch):
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    shares = {"Office": 1.0}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: dict(shares))
    elect = lambda t, **kw: sextant._elect_zone("c", "F", "Office", Point(450, 50), None, _three_rooms(), 100.0, layout,
                                                now=t, closed={"Office"}, **kw)[0]
    assert elect(0.0, new_floor=True) == "unknown"
    assert elect(5.0) == "unknown"          # still filtered on the next cycle
    shares.update(Office=0.6, Hall=0.4)
    assert elect(10.0) == "Hall"


def test_the_floor_arrival_guard_outlives_a_cycle_without_evidence(monkeypatch):
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    shares = {}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: dict(shares))
    elect = lambda t, **kw: sextant._elect_zone("c", "F", "unknown", Point(450, 50), None, _three_rooms(), 100.0, layout,
                                                now=t, closed={"Office"}, **kw)[0]
    assert elect(0.0, new_floor=True) == "unknown"
    shares.update(Office=1.0)
    assert elect(5.0) == "unknown"


def _shut_room_walk(monkeypatch, plan, layout=None):
    """Elect a thing through ``plan``: (time, membership, closed rooms) per cycle; returns the rooms."""
    sextant._zone_state.clear()
    sextant._shut_in.clear()
    sextant._away_since.clear()
    layout = layout or {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    out = []
    for t, shares, closed in plan:
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, s=shares: dict(s))
        out.append(sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,
                                       now=t, closed=closed)[0])
    return out


def test_a_thing_shut_in_holds_through_a_blip_and_comes_back(monkeypatch):
    """Meg, 23:07: Eilee's Room shut with him inside, two minutes read on the Catwalk,
    then half an hour back in the room, all published as the Catwalk."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    got = _shut_room_walk(monkeypatch, [(0.0, hall, set()), (10.0, hall, {"Hall"}),
                                        (20.0, office, {"Hall"}), (150.0, office, {"Hall"}),
                                        (160.0, hall, {"Hall"}), (300.0, office, {"Hall"}), (590.0, office, {"Hall"})])
    assert got == ["Hall"] * 7   # a lead of under door_leave_secs moves nothing, and a restart of it starts the clock again


def test_a_thing_shut_in_leaves_on_a_long_clear_lead_and_may_come_back(monkeypatch):
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    got = _shut_room_walk(monkeypatch, [(0.0, hall, {"Hall"}), (10.0, office, {"Hall"}), (309.0, office, {"Hall"}),
                                        (310.0, office, {"Hall"}), (700.0, hall, {"Hall"}), (800.0, hall, {"Hall"})])
    assert got == ["Hall", "Hall", "Hall", "Office", "Office", "Hall"]


def test_a_thing_shut_in_that_stayed_away_is_shut_out_like_any_other(monkeypatch):
    """Willow, 2026-12-03 06:23: out of the Master Bedroom since 23:00, door shut all night; back
    on the Catwalk she was placed in the bedroom again and held there (a false shut-in alert)."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    got = _shut_room_walk(monkeypatch, [(0.0, hall, {"Hall"}), (10.0, office, {"Hall"}), (310.0, office, {"Hall"}),
                                        (915.0, hall, {"Hall"}), (1000.0, hall, {"Hall"})])   # no reading between: the clock runs from 310
    assert got[2] == "Office" and "Hall" not in got[3:]   # away DOOR_BACK_S: no way back in
    assert "meg" not in sextant._shut_in
    sextant._shut_in["meg"] = ("Up", "Hall", 0.0)                       # shut in on another floor, long away
    sextant._away_since["meg"] = 0.0
    sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, {"tuning": {}}, now=2000.0, closed=set())
    assert "meg" not in sextant._shut_in
    sextant._zone_state.clear(), sextant._away_since.clear()


def test_a_thing_shut_in_leaves_when_the_room_outside_keeps_changing(monkeypatch):
    """Leela, 2026-12-01 18:49: carried out as the Office door shut, then read Kitchen, Foyer
    and Great Room by turns; each change restarted the clock and she was held in 22 minutes."""
    hall, office, den = {"Hall": 1.0}, {"Office": 1.0}, {"Kitchen": 1.0}
    plan = [(0.0, hall, {"Hall"})] + [(10.0 + 30.0 * i, office if i % 2 else den, {"Hall"}) for i in range(11)]
    got = _shut_room_walk(monkeypatch, plan)
    assert got[:-1] == ["Hall"] * 11 and got[-1] == "Kitchen"   # 300 s of other rooms leading, whichever
    plan = [(0.0, hall, {"Hall"}), (10.0, den, {"Hall"}), (200.0, hall, {"Hall"}), (210.0, office, {"Hall"}), (400.0, den, {"Hall"})]
    assert _shut_room_walk(monkeypatch, plan) == ["Hall"] * 5   # a cycle back in the room restarts it


def _cat_shut_in_walking(monkeypatch, activity, tuning=None):
    """A cat shut in the Hall at t=10 whose fix is in the Office, back in the Hall one cycle in
    every 25 (so door_leave_secs never runs out); its collar says ``activity`` throughout."""
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear(), sextant._let_out.clear()
    sextant._door_out.clear()
    monkeypatch.setitem(sextant._tag_activity, "socks", activity)
    layout = {"thing_classes": {"socks": "cat"},
              "tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0, **(tuning or {})}}
    out = []
    for i in range(100):
        t = 10.0 * i
        here = "Hall" if i < 2 or i % 25 == 0 else "Office"
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, z=here: {z: 1.0})
        out.append((t, sextant._elect_zone("socks", "F", here, Point(250, 50), None, _three_rooms(), 100.0, layout,
                                           now=t, closed={"Hall"} if i else set())[0]))
    sextant._tag_activity.pop("socks", None)
    return out


def test_a_cat_shut_in_that_walks_about_outside_its_room_is_let_out(monkeypatch):
    """Socks, 2026-12-19 10:40: placed in Eilee's Room on a 0.03 floor lead three minutes before its
    door shut, though he was in the Sewing Room below. For 58 minutes his collar shook on and off,
    the fix read the Catwalk, Master Bedroom, Gillian's and Jack's Rooms by turns and now and then
    Eilee's Room again, and the Ground Floor outvoted the shut room's floor; each return restarted
    door_leave_secs. A cat walking about is not shut in a room the evidence keeps leaving."""
    got = _cat_shut_in_walking(monkeypatch, "shake")
    assert all(z == "Hall" for t, z in got if t < 600.0)              # not before door_pet_out_secs
    assert "socks" not in sextant._shut_in
    assert all(z == "Office" for t, z in got if t >= 700.0 and t % 250.0)   # let out: the Office, except its Hall cycles
    # A still collar is a cat on Eilee's bed read through the floor: it stays shut in.
    assert all(z == "Hall" for _t, z in _cat_shut_in_walking(monkeypatch, "still"))
    assert all(z == "Hall" for _t, z in _cat_shut_in_walking(monkeypatch, None))    # no collar: no evidence
    assert all(z == "Hall" for _t, z in _cat_shut_in_walking(monkeypatch, "shake", {"door_pet_out_secs": 0.0}))   # 0 is off
    # Or read inside the room while another floor outvotes the room's floor by the floor margin.
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._let_out.clear(), sextant._door_out.clear()
    monkeypatch.setitem(sextant._floor_probability, "socks", {"F": 0.35, "G": 0.5})
    monkeypatch.setitem(sextant._tag_activity, "socks", "shake")
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    layout = {"thing_classes": {"socks": "cat"}, "tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    for i in range(70):
        sextant._elect_zone("socks", "F", "Hall", Point(250, 50), None, _three_rooms(), 100.0, layout, now=10.0 * i, closed={"Hall"} if i else set())
        assert ("socks" in sextant._shut_in) == (0 < i < 62)   # first counted on the cycle after the shutting
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._let_out.clear(), sextant._door_out.clear()


def test_the_walking_pet_window_must_be_covered_and_belongs_to_one_shutting():
    """Codex review of PR 427: a window old enough is not a window covered, and a later unseen
    shutting has the same key as an earlier one."""
    sextant._door_out.clear()
    shut = ("F", "Hall", None)
    out = lambda t, o=True, m=True, secs=600.0, key=shut: sextant._pet_door_out("socks", key, t, o, m, secs)
    assert not out(0.0, False, False) and not out(10.0, False, False)
    assert not out(620.0)          # the readings stopped for ten minutes: one outside reading is not ten
    for t in range(630, 1220, 10):
        assert not out(float(t))   # covered again only from 620
    assert out(1220.0)
    sextant._door_out.clear()
    for t in range(0, 600, 10):    # 79% outside: not enough
        out(float(t), o=(t % 50 != 0))
    assert not out(600.0, o=False)
    sextant._door_out.clear()
    for t in range(0, 600, 10):    # outside throughout, but the collar moved only before the window
        out(float(t), m=(t == 0))
    assert out(600.0, m=False)     # the move at 0 is still in the window [0, 600]
    assert not out(610.0, m=False)  # and gone from it now
    assert not out(620.0, secs=0.0) and "socks" not in sextant._door_out   # 0 is off
    sextant._door_out.clear()


def test_a_pet_in_no_room_or_tied_floors_is_not_outside(monkeypatch):
    """Codex review of PR 427: a dot in no room ("unknown", a cat by an outside wall) and floors tied
    under a zero margin are no evidence the pet left; nor is a window kept from a shutting that ended."""
    for here, probs, tuning in (("unknown", {}, {}), ("Hall", {"F": 0.5, "G": 0.5}, {"floor_switch_margin": 0.0})):
        sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._let_out.clear(), sextant._door_out.clear()
        monkeypatch.setitem(sextant._floor_probability, "socks", probs)
        monkeypatch.setitem(sextant._tag_activity, "socks", "shake")
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
        layout = {"thing_classes": {"socks": "cat"}, "tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, **tuning}}
        for i in range(80):
            sextant._elect_zone("socks", "F", here, Point(250, 50), None, _three_rooms(), 100.0, layout, now=10.0 * i,
                                closed={"Hall"} if i else set())
        assert "socks" in sextant._shut_in
    sextant._shut_in.clear()   # the door opened: its window goes with it
    sextant._elect_zone("socks", "F", "Hall", Point(250, 50), None, _three_rooms(), 100.0, layout, now=900.0, closed=set())
    assert "socks" not in sextant._door_out
    sextant._zone_state.clear(), sextant._door_out.clear()


def _phone_shut_in_watch_out(monkeypatch, worn=True, read_age=0.0, phone_x=200.0, watch_x=220.0, speed=50.0,
                             tuning=None, cycles=25, step=10.0, phone_first=False):
    """David's phone shut in the Office (from the second cycle), its dot at ``phone_x``, his watch's at
    ``watch_x``, scale 100 px/m; the phone's filter says ``speed`` px/s. The person stage read the watch
    ``worn`` ``read_age`` s before each cycle. The door's shutting is unseen, so the walk-out rule never
    acts. Returns the phone's rooms [(t, room)]."""
    import numpy as np
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear(), sextant._let_out.clear()
    worn_read = {}
    monkeypatch.setattr(sextant, "_worn_read", worn_read)
    layout = {"thing_classes": {"dphone": "phone", "dwatch": "watch"},
              "thing_owners": {"dphone": "person.d", "dwatch": "person.d"},
              "tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0,
                         "zone_circle_exit_secs": 0.0, **(tuning or {})}}
    room = lambda x: "Kitchen" if x < 100 else "Hall" if x < 400 else "Office"
    kf = lambda x, v: {"floor": "F", "P": np.diag([1.0, 1.0, 1.0, 1.0]), "x": np.array([x, 50.0, v, 0.0])}
    out = []
    for i in range(cycles):
        t = step * i
        if worn is not None:
            worn_read["dwatch"] = (worn, t - read_age)
        closed = {"Office"} if i else set()
        x = 450.0 if i == 0 else phone_x
        watch = lambda: sextant._elect_zone("dwatch", "F", room(watch_x), Point(watch_x, 50), kf(watch_x, 50.0), _three_rooms(), 100.0,
                                            layout, now=t, closed=closed)
        if not phone_first:
            watch()
        out.append((t, sextant._elect_zone("dphone", "F", room(x), Point(x, 50), kf(x, speed), _three_rooms(), 100.0, layout,
                                           now=t, closed=closed)[0]))
        if phone_first:
            watch()
    return out


def test_a_phone_shut_in_a_room_its_worn_watch_walked_out_of_beside_it_is_let_out(monkeypatch):
    """David, 2026-12-19 23:42: he took his phone and watch out of the Office and shut its door
    behind him. The watch was let out as it walked (the walk-out rule); the phone, read by Office
    proxies a few times, was not, and with its fix wandering over the Foyer, Butler Pantry, Dining
    Room and Kitchen no one room led for door_leave_secs. It was held in the Office for 12 minutes,
    and speaking for the worn watch beside it, showed David there (Shut in) from the Butler Pantry.
    Beside the worn watch, outside, for DOOR_WITH_WATCH_S: it was carried out."""
    got = _phone_shut_in_watch_out(monkeypatch)
    # Shut in from the second cycle (10 s), beside the watch from the third: let out 30 s later, into the Hall at once.
    assert [z for _t, z in got[:5]] == ["Office"] * 5 and all(z == "Hall" for t, z in got if t >= 50.0)
    assert "dphone" not in sextant._shut_in and ("F", "Office", None) == sextant._let_out.get("dphone")
    # At the default 15 s cycle, with its overhead, whichever of the two is placed first.
    for first in (False, True):
        got = _phone_shut_in_watch_out(monkeypatch, step=15.1, phone_first=first)
        assert got[-1][1] == "Hall" and all(z == "Office" for t, z in got if t < 15.1 * 4), first
    # Left on the desk behind the shut door: its dot does not go with the watch.
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, phone_x=450.0))
    # Nor does a still phone whose fix has drifted through the wall next to the watch.
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, speed=0.0))
    # A watch read locked, unknown, or worn only long ago says nothing of where its owner is now.
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, worn=False))
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, worn=None))
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, read_age=600.0))
    # The watch in the shut room too: both inside.
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, phone_x=390.0, watch_x=410.0))
    # Apart by more than together_m: not beside it. together_m 0 is off.
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, watch_x=20.0, tuning={"together_m": 1.0}))
    assert all(z == "Office" for _t, z in _phone_shut_in_watch_out(monkeypatch, tuning={"together_m": 0.0}))
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._let_out.clear()


def test_a_thing_shut_in_leaves_when_the_room_outside_alternates_with_a_far_one(monkeypatch):
    """Socks, 2026-12-09 18:50: out of the shut Office, read the Foyer (next door) and the Kitchen
    (far) by turns; each change restarted the clock and she was held in."""
    hall, office, kitchen = {"Hall": 1.0}, {"Office": 1.0}, {"Kitchen": 1.0}
    plan = [(0.0, office, {"Office"})] + [(10.0 + 30.0 * i, kitchen if i % 2 else hall, {"Office"}) for i in range(11)]
    got = _shut_room_walk(monkeypatch, plan)
    assert got[:-1] == ["Office"] * 11 and got[-1] == "Hall"   # 300 s out of the shut room, whichever room led
    plan = [(0.0, office, {"Office"}), (10.0, hall, {"Office"}), (310.0, kitchen, {"Office"}),
            (320.0, kitchen, {"Office"}), (360.0, kitchen, {"Office"})]
    assert _shut_room_walk(monkeypatch, plan) == ["Office"] * 4 + ["Kitchen"]   # a far room still earns far_move_secs itself
    plan = [(0.0, office, {"Office"}), (10.0, hall, {"Office"}), (300.0, kitchen, {"Office"}),
            (310.0, kitchen, {"Office", "Kitchen"}), (400.0, kitchen, {"Office", "Kitchen"}), (610.0, kitchen, {"Office", "Kitchen"})]
    assert _shut_room_walk(monkeypatch, plan) == ["Office"] * 5 + ["Kitchen"]   # shut meanwhile: its own door_leave_secs


def test_a_shut_in_lead_does_not_carry_into_a_room_shut_unseen(monkeypatch):
    """Codex review: Kitchen led 299 s, then an unseen-shut Office took the lead; it must earn its own."""
    sextant._zone_state.clear()
    sextant._shut_in.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    got = []
    for t, shares in [(0.0, {"Hall": 1.0}), (10.0, {"Kitchen": 1.0}), (305.0, {"Office": 1.0}), (310.0, {"Office": 1.0})]:
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, s=shares: dict(s))
        got.append(sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout, now=t,
                                       closed={"Hall", "Office"}, doors_shut={"Hall": 1.0, "Office": False})[0])
    assert got == ["Hall"] * 4


def test_a_thing_shut_in_moves_into_another_shut_room_on_a_long_clear_lead(monkeypatch):
    """Michelle, 2026-12-01 22:36: placed in Eilee's Room as that door shut, she walked into the
    Master Bedroom and shut that door too; held in Eilee's Room all night."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    both = {"Hall", "Office"}
    got = _shut_room_walk(monkeypatch, [(0.0, hall, {"Hall"}), (10.0, office, both), (200.0, office, both),
                                        (309.0, office, both), (310.0, office, both)])
    assert got == ["Hall"] * 4 + ["Office"]   # door_leave_secs of clear lead, not a blip
    proxied = lambda t, s, c, p={"Hall"}: (monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: dict(s)),
                               sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0,
                                                   {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0,
                                                               "stationary_secs": 99999.0}},
                                                   now=t, closed=c, proxied=p)[0])[1]
    sextant._zone_state.clear(), sextant._shut_in.clear()
    got = [proxied(0.0, hall, {"Hall"})] + [proxied(10.0 * i, office, both) for i in range(1, 60)]
    assert got[-1] == "Office"   # a proxy in the room it was shut in hearing it through the wall does not hold it for good
    # Nor one heard every other cycle: a miss does not restart the lead (David's phone, 2026-12-05 04:07, 104 min).
    sextant._zone_state.clear(), sextant._shut_in.clear()
    got = [proxied(0.0, hall, {"Hall"})] + [proxied(10.0 * i, office, both, {"Hall"} if i % 2 else set()) for i in range(1, 60)]
    assert got[-1] == "Office" and got[40] == "Hall"   # 120 s of the proxies' hold, then door_leave_secs
    # Misses bridged for the shut Office give an open room's lead no head start (Codex review, PR 367).
    sextant._zone_state.clear(), sextant._shut_in.clear()
    got = [proxied(0.0, hall, {"Hall"})] + [proxied(10.0 * i, office, both, {"Hall"} if i % 2 else set()) for i in range(1, 13)]
    got += [proxied(10.0 * i, {"Kitchen": 1.0}, both) for i in range(13, 51)]
    assert got[-1] == "Hall"
    cat = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0},
           "thing_classes": {"meg": "cat"}}
    got = _shut_room_walk(monkeypatch, [(0.0, hall, {"Hall"})] + [(10.0 * i, office, both) for i in range(1, 60)], cat)
    assert set(got) == {"Hall"}   # a cat is read through walls: only an open room lets it out


def test_a_thing_outside_stays_out_and_the_door_opening_forgets_who_was_in(monkeypatch):
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    assert _shut_room_walk(monkeypatch, [(0.0, office, set()), (10.0, hall, {"Hall"}), (900.0, hall, {"Hall"})]) == ["Office"] * 3
    got = _shut_room_walk(monkeypatch, [(0.0, hall, {"Hall"}), (10.0, hall, set()), (20.0, office, set()),
                                        (60.0, office, set()), (70.0, hall, {"Hall"})])
    assert got == ["Hall", "Hall", "Hall", "Office", "Office"]   # let out while open: kept out once shut
    assert "meg" not in sextant._shut_in


def test_being_shut_in_outlives_a_floor_blip(monkeypatch):
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    _shut_room_walk(monkeypatch, [(0.0, hall, set()), (10.0, hall, {"Hall"})])
    sextant._zone_state.pop("meg")   # the caller drops the election on a floor change
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Office": 0.7, "Hall": 0.3})
    got = sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0,
                              {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}},
                              now=50.0, closed={"Hall"}, new_floor=True)[0]
    assert got == "Hall"


def _door_cat(monkeypatch, plan):
    """Elect a cat through ``plan``: (time, membership, closed rooms, doors_shut) per cycle; returns the rooms."""
    for table in (sextant._zone_state, sextant._shut_in, sextant._away_since, sextant._held_out):
        table.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    out = []
    for t, shares, closed, shut in plan:
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, s=shares: dict(s))
        out.append(sextant._elect_zone("leela", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,
                                       now=t, closed=closed, doors_shut=shut)[0])
    return out


def test_a_thing_held_at_a_shut_door_gets_no_entry_grace(monkeypatch):
    """Leela, 2026-12-04 06:35: read inside the shut Master Bedroom from the landing for minutes; an
    8 s opening, then the entry grace let her in and the shutting held her there."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    shut = ({"Hall"}, {"Hall": 5.0})
    plan = [(0.0, office, set(), {})] + [(t, hall, *shut) for t in range(10, 140, 10)]
    plan += [(140.0, hall, set(), {}), (148.0, hall, set(), {"Hall": 147.0}), (160.0, hall, set(), {"Hall": 147.0}),
             (200.0, hall, set(), {"Hall": 147.0}), (400.0, hall, {"Hall"}, {"Hall": 147.0})]   # shut again at 147
    assert "Hall" not in _door_cat(monkeypatch, plan)
    sextant._held_out.clear()


def test_the_entry_grace_still_lets_in_one_that_walked_in(monkeypatch):
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    brief = [(0.0, office, set(), {})] + [(t, office, set(), {}) for t in range(10, 140, 10)]
    brief += [(140.0, hall, set(), {}), (148.0, hall, set(), {"Hall": 147.0}), (160.0, hall, set(), {"Hall": 147.0})]
    assert _door_cat(monkeypatch, brief)[-1] == "Hall"
    # Read inside the shut room only briefly (under DOOR_HELD_MIN_S): someone at the door who opens it.
    brief[10:13] = [(t, hall, {"Hall"}, {"Hall": 5.0}) for t in (100, 110, 120)]
    assert _door_cat(monkeypatch, brief)[-1] == "Hall"
    sextant._held_out.clear()



def _phone_by_shut_hall(monkeypatch, layout, shut_at=lambda t: 5.0, x_at=lambda t: 250):
    """A phone published in the Office, then read (or not) in the Hall behind its shut door for 610 s."""
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    got = []
    for t in [0.0] + [10.0 * i for i in range(1, 62)]:
        x = 450 if t == 0.0 else x_at(t)
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, x=x: {"Office" if x >= 400 else "Hall": 1.0})
        got.append(sextant._elect_zone("meg", "F", None, Point(x, 50), None, _three_rooms(), 100.0, layout, now=t,
                                       closed={"Hall"} if t else set(), doors_shut={"Hall": shut_at(t)} if t else {})[0])
    return got


def test_a_phone_long_inside_a_shut_room_is_let_in(monkeypatch):
    """Jack's phone, 2026-12-13 04:45: the door shut while it was still published on the Catwalk,
    and its fix sat in his room for 2 h; the shut door kept it out the whole time."""
    phone = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0},
             "thing_classes": {"meg": "phone"}}
    got = _phone_by_shut_hall(monkeypatch, phone)
    assert got[59] == "Office" and got[-1] == "Hall"   # door_let_in_secs (600 s) inside, not before
    # A spell outside the room over DOOR_LET_IN_GAP_S starts the clock again.
    assert set(_phone_by_shut_hall(monkeypatch, phone, x_at=lambda t: 450 if 300 <= t < 380 else 250)) == {"Office"}
    # Not a pet: one is read through walls. And 0 turns it off.
    assert set(_phone_by_shut_hall(monkeypatch, {**phone, "thing_classes": {"meg": "cat"}})) == {"Office"}
    off = {**phone, "tuning": {**phone["tuning"], "door_let_in_secs": 0.0}}
    assert set(_phone_by_shut_hall(monkeypatch, off)) == {"Office"}
    # Not back into a room this shutting already let it out of (Codex review), nor across a new shutting.
    sextant._let_out["meg"] = ("F", "Hall", 5.0)
    assert set(_phone_by_shut_hall(monkeypatch, phone)) == {"Office"}
    sextant._let_out.clear()
    assert set(_phone_by_shut_hall(monkeypatch, phone, shut_at=lambda t: 5.0 if t < 300 else 300.0)) == {"Office"}
    # Opened meanwhile, even with no new shutting time to show for it (one nobody saw): the clock starts over (Codex review).
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    got = []
    for t in [0.0] + [10.0 * i for i in range(1, 62)]:
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, t=t: {"Office" if t in (0.0, 300.0) else "Hall": 1.0})
        shut = t and t != 300.0   # opened for a cycle at 300 while it stood outside
        got.append(sextant._elect_zone("meg", "F", None, Point(450 if not shut else 250, 50), None, _three_rooms(), 100.0, phone,
                                       now=t, closed={"Hall"} if shut else set(), doors_shut={"Hall": 5.0} if shut else {})[0])
    assert got == ["Office"] * 62   # the same shutting time either side: only the opening between tells
    # Just up from another floor with only the shut room's evidence: let in too, not "unknown" for good.
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    got = [sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, phone, now=10.0 * i,
                               closed={"Hall"}, doors_shut={"Hall": 5.0}, new_floor=(i == 0))[0] for i in range(62)]
    assert got[0] == "unknown" and got[-1] == "Hall"

def _elect_meg(monkeypatch, t, shares, **kw):
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: dict(shares))
    return sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0,
                               {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}, now=t, **kw)[0]


def test_a_thing_shut_in_comes_back_inside_after_a_silence(monkeypatch):
    """David's phone, 2026-12-04 05:08: quiet 7 min by the bed behind the shut door, the stale prune
    forgot its room, and its first fix back (4 proxies, none in the room) put it outside for 37 min."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    _elect_meg(monkeypatch, 0.0, hall, closed=set())
    _elect_meg(monkeypatch, 10.0, hall, closed={"Hall"}, doors_shut={"Hall": 5.0})
    sextant._zone_state.pop("meg")   # the stale prune forgets the room, not the shutting
    assert _elect_meg(monkeypatch, 500.0, office, closed={"Hall"}, doors_shut={"Hall": 5.0}) == "Hall"
    assert _elect_meg(monkeypatch, 510.0, office, closed={"Hall"}, doors_shut={"Hall": 5.0}) == "Hall"   # leaves only on door_leave_secs
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()


def test_a_thing_shut_in_unseen_is_not_put_back_after_a_silence(monkeypatch):
    """A door found shut at start (False) cannot say whether it opened while the thing was quiet."""
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    _elect_meg(monkeypatch, 0.0, hall, closed=set())
    _elect_meg(monkeypatch, 10.0, hall, closed={"Hall"}, doors_shut={"Hall": False})
    sextant._zone_state.pop("meg")
    assert _elect_meg(monkeypatch, 500.0, office, closed={"Hall"}, doors_shut={"Hall": False}) == "Office"
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()


def test_a_thing_shut_in_is_not_put_back_after_the_door_shut_again(monkeypatch):
    hall, office = {"Hall": 1.0}, {"Office": 1.0}
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    _elect_meg(monkeypatch, 0.0, hall, closed=set())
    _elect_meg(monkeypatch, 10.0, hall, closed={"Hall"}, doors_shut={"Hall": 5.0})
    assert sextant._shut_in["meg"] == ("F", "Hall", 5.0)
    sextant._zone_state.pop("meg")
    # Opened and shut while it was quiet: it may have walked out, and the opening forgets the shutting.
    assert _elect_meg(monkeypatch, 500.0, office, closed={"Hall"}, doors_shut={"Hall": 400.0}) == "Office"
    assert "meg" not in sextant._shut_in
    # Nor back from another floor with a trace of the room's evidence (the entering path).
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()
    sextant._shut_in["meg"] = ("F", "Hall", 5.0)
    got = _elect_meg(monkeypatch, 600.0, {"Office": 0.99, "Hall": 0.01}, closed={"Hall"}, doors_shut={"Hall": 400.0}, new_floor=True)
    assert got == "Office"
    sextant._zone_state.clear(), sextant._shut_in.clear(), sextant._away_since.clear()


def test_the_stale_prune_keeps_a_thing_shut_in(monkeypatch):
    import asyncio
    async def nothing(*args, **kwargs):
        return None
    monkeypatch.setattr(sextant, "get_layout", lambda hass: {})
    monkeypatch.setattr(sextant, "update_apitricords", nothing)
    monkeypatch.setattr(sextant, "update_sextant_sensor_state", lambda *args, **kwargs: None)
    monkeypatch.setattr(sextant, "get_position_history", lambda hass: None)
    monkeypatch.setattr(sextant.update_trilateration_and_zone, "last_floor", {}, raising=False)
    for zone, kept in (("Hall", True), ("Office", False)):   # quiet inside: kept; already placed outside: not
        monkeypatch.setattr(sextant, "apitricords", [{"ent": "meg", "updated": 0.0}])
        sextant._shut_in["meg"] = ("F", "Hall", 5.0)
        sextant._zone_state["meg"] = {**sextant._new_zone_state("F", 0.0), "zone": zone}
        sextant.update_trilateration_and_zone.last_floor["meg"] = "F"
        asyncio.run(sextant.prune_stale_positions(object()))
        assert "meg" not in sextant._zone_state and (sextant._shut_in.pop("meg", None) is not None) == kept


def test_being_shut_in_starts_when_the_door_shuts_not_after_the_entry_grace(monkeypatch):
    """Codex review: a blip in the 3 minutes before the room counts as closed must not let a thing out."""
    sextant._zone_state.clear()
    sextant._shut_in.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    got = []
    for t, shares, closed in [(0.0, {"Hall": 1.0}, set()), (10.0, {"Office": 1.0}, set()), (100.0, {"Office": 1.0}, set()),
                              (190.0, {"Hall": 1.0}, {"Hall"})]:
        monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, s=shares: dict(s))
        got.append(sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,
                                       now=t, closed=closed, doors_shut={"Hall"} if t else set())[0])
    assert got == ["Hall"] * 4


def test_a_room_shut_unseen_lets_a_thing_in_on_a_long_clear_lead(monkeypatch):
    """After a restart the door was already shut: if the first pick put Meg outside, five
    minutes of clear readings put him back in. A shutting seen live keeps him out."""
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    for seen, want in ((False, ["Office", "Office", "Office", "Hall"]), (True, ["Office"] * 4)):
        sextant._zone_state.clear()
        sextant._shut_in.clear()
        got = []
        for t, shares in [(0.0, {"Office": 1.0}), (10.0, {"Hall": 1.0}), (309.0, {"Hall": 1.0}), (310.0, {"Hall": 1.0})]:
            monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples, s=shares: dict(s))
            got.append(sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,
                                           now=t, closed={"Hall"}, doors_shut={"Hall": seen})[0])
        assert got == want, seen
    assert sextant._shut_in.get("meg") is None


def test_doors_shut_says_whether_the_shutting_was_seen():
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    at = datetime.fromtimestamp(1000.0, timezone.utc)
    states = {"binary_sensor.a": NS(state="off", last_changed=at), "binary_sensor.b": NS(state="on", last_changed=at)}
    hass = NS(states=NS(get=states.get))
    polys = sextant._FloorZones(_three_rooms())
    polys.doors = {"Hall": "binary_sensor.a", "Office": "binary_sensor.b"}
    sextant._door_seen.clear()
    sextant._closed_rooms(hass, polys, {}, 1001.0)
    assert sextant._doors_shut(hass, polys) == {"Hall": False}   # closed at start: unseen
    states["binary_sensor.a"] = NS(state="on", last_changed=datetime.fromtimestamp(1100.0, timezone.utc))
    sextant._closed_rooms(hass, polys, {}, 1101.0)
    states["binary_sensor.a"] = NS(state="off", last_changed=datetime.fromtimestamp(1200.0, timezone.utc))
    sextant._closed_rooms(hass, polys, {}, 1201.0)
    assert sextant._doors_shut(hass, polys) == {"Hall": 1200.0}   # seen: when it shut
    sextant._door_seen.clear()


def test_arriving_on_a_floor_into_a_room_shut_unseen_waits_out_the_long_lead(monkeypatch):
    """Codex review: only an unseen-shut room has evidence after a floor change."""
    sextant._zone_state.clear()
    sextant._shut_in.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    got = [sextant._elect_zone("meg", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout, now=t,
                               closed={"Hall"}, doors_shut={"Hall": seen}, new_floor=(t == 0.0))[0]
           for t, seen in ((0.0, False), (150.0, False), (300.0, False), (301.0, True))]
    assert got == ["unknown", "unknown", "Hall", "Hall"]


def test_a_thing_shut_in_keeps_its_floor_against_a_small_lead():
    """Meg, 02:48: Ground led by about +0.1 for 10 minutes and took him off Eilee's bed."""
    solved = {"Second": {}, "Ground": {}}
    probs, scores = {"Second": 0.45, "Ground": 0.55}, {"Second": 0.65, "Ground": 0.82}
    ch, out = None, []
    for t in (0.0, 600.0, 3600.0):
        floor, ch = sextant._elect_floor(probs, "Second", solved, ch, now=t, switch_secs=600.0, margin=0.25,
                                         scores=scores, shut_in=True)
        out.append(floor)
    assert out == ["Second"] * 3
    probs = {"Second": 0.3, "Ground": 0.7}   # a strong lead, held door_leave_secs, still moves it
    ch, out = None, []
    for t in (0.0, 599.0, 600.0):
        floor, ch = sextant._elect_floor(probs, "Second", solved, ch, now=t, switch_secs=600.0, margin=0.25,
                                         scores=scores, shut_in=True)
        out.append(floor)
    assert out == ["Second", "Second", "Ground"]
    probs = {"Second": 0.45, "Ground": 0.55}   # not shut in: the lasting lead wins as before
    ch = None
    for t in (0.0, 3600.0):
        floor, ch = sextant._elect_floor(probs, "Second", solved, ch, now=t, switch_secs=30.0, margin=0.25, scores=scores)
    assert floor == "Ground"


def test_a_thing_on_its_way_out_as_the_door_shut_is_let_out():
    """David's phone, 2026-11-29 05:23: the door shut behind him and the floor below led every
    cycle from 10 s after. Things that stayed inside saw the other floor lead 23 s at most."""
    def cycles(shut_at, behind_from, until, step=6.0, behind_until=None):
        sextant._shut_in.clear(), sextant._let_out.clear(), sextant._behind_since.clear()
        sextant._shut_in["p"] = ("Second", "Master", shut_at)
        sextant._zone_state["p"] = {"zone": "Master"}
        t = shut_at - 12.0
        while t <= until:
            behind = behind_from <= t <= (behind_until if behind_until is not None else until)
            sextant._door_let_out("p", "Second", {"Second": 0.4, "Ground": 0.6 if behind else 0.2}, t)
            t += step
        return sextant._floor_held_by_door("p", "Second")
    assert cycles(1000.0, 1010.0, 1046.0)                   # 36 s behind: still in
    assert not cycles(1000.0, 1010.0, 1058.0)               # 42 s: let out
    assert sextant._let_out["p"] == ("Second", "Master", 1000.0)
    assert cycles(1000.0, 976.0, 2000.0)                    # behind before the shutting: a cat on the bed
    assert cycles(1000.0, 1080.0, 2000.0)                   # began after DOOR_OUT_START_S: no
    assert cycles(1000.0, 1010.0, 1100.0, behind_until=1034.0)   # a 24 s run, then its floor led again
    assert cycles(1000.0, 1010.0, 1100.0) is False
    for table in (sextant._shut_in, sextant._let_out, sextant._behind_since, sextant._zone_state):
        table.clear()


def test_the_same_shutting_does_not_shut_it_in_again_but_a_new_one_does(monkeypatch):
    """Let out, it is not shut in again on the next cycle; a door opened and shut between two
    cycles (Willow, 4 s) is a new shutting, judged afresh."""
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    for table in (sextant._shut_in, sextant._let_out, sextant._zone_state):
        table.clear()
    elect = lambda t, at: sextant._elect_zone("p", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,  # noqa: E731
                                              now=t, closed=set(), doors_shut={"Hall": at})
    elect(0.0, False)
    elect(10.0, 5.0)
    assert sextant._shut_in["p"] == ("F", "Hall", 5.0)
    sextant._let_out["p"] = sextant._shut_in.pop("p")
    elect(20.0, 5.0)
    assert "p" not in sextant._shut_in
    elect(30.0, 25.0)
    assert sextant._shut_in["p"] == ("F", "Hall", 25.0)
    for table in (sextant._shut_in, sextant._let_out, sextant._zone_state):
        table.clear()


def test_a_thing_on_a_proxy_outside_just_after_the_door_shut_was_not_shut_in(monkeypatch):
    """Willow, 2026-12-02 22:53: out as the Master Bedroom door shut, anchored on a Catwalk
    proxy for five minutes, published in the bedroom all the while (a false shut-in alert)."""
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    tables = (sextant._shut_in, sextant._let_out, sextant._zone_state)

    def walk(anchor_at, letting_go=False):
        for table in tables:
            table.clear()
        sextant._anchor_state.pop("w", None)
        if letting_go:
            sextant._anchor_state["w"] = {"away_since": anchor_at - 5.0}
        elect = lambda t, **kw: sextant._elect_zone("w", "F", None, Point(250, 50), None, _three_rooms(), 100.0, layout,  # noqa: E731
                                                    now=t, closed=set(), doors_shut={"Hall": 5.0}, **kw)[0]
        elect(0.0)
        assert elect(10.0) == "Hall" and "w" in sextant._shut_in
        return elect(anchor_at, anchor_point=Point(450, 50)), elect(anchor_at + 10.0)

    assert walk(60.0) == ("Office", "Office")        # inside door_settle_secs: let out, and not shut in again
    assert sextant._let_out["w"] == ("F", "Hall", 5.0)
    assert walk(200.0) == ("Hall", "Hall")           # later, an outside proxy is a read through the wall
    assert walk(60.0, letting_go=True) == ("Hall", "Hall")   # the proxy no longer reads it close
    sextant._anchor_state.pop("w", None)
    for table in tables:
        table.clear()


def test_a_phone_claimed_away_by_the_proxies_just_after_the_door_shut_was_not_shut_in(monkeypatch):
    """David's watch, 2026-12-05 23:36: shut the Office door from the hall and walked back to the
    Kitchen; only Kitchen proxies heard it, and the shut-in held it in the Office for 8 minutes."""
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0, "stationary_secs": 99999.0}}
    monkeypatch.setattr(sextant, "_zone_membership", lambda polys, samples: {"Hall": 1.0})
    tables = (sextant._shut_in, sextant._let_out, sextant._zone_state)

    def walk(claim_at, heard_until=10.0, dot="Office", inside_until=0.0):
        for table in tables:
            table.clear()
        elect = lambda t, z=dot, **kw: sextant._elect_zone("w", "F", z, Point(250, 50), None, _three_rooms(), 100.0, layout,  # noqa: E731
                                                           now=t, closed=set(), doors_shut={"Hall": 5.0}, **kw)[0]
        elect(0.0, proxied={"Hall"})
        assert elect(10.0, proxied={"Hall"}) == "Hall" and "w" in sextant._shut_in
        t = 14.0
        while t < claim_at:   # a cycle every 4 s: heard in the Hall until heard_until, its dot in it until inside_until
            assert elect(t, "Hall" if t <= inside_until else dot, proxied={"Hall"} if t <= heard_until else set()) == "Hall"
            t += 4.0
        return elect(claim_at, claim="Office", proxied=set()), elect(claim_at + 4.0)

    assert walk(42.0) == ("Office", "Office")                    # just shut, unheard in the Hall for 20 s+: let out
    assert sextant._let_out["w"] == ("F", "Hall", 5.0) and "unheard" not in sextant._zone_state["w"]
    assert walk(42.0, heard_until=30.0) == ("Hall", "Hall")      # a few missed cycles are a dropout, not a walk
    assert walk(42.0, dot="Hall") == ("Hall", "Hall")            # its dot is still in the room
    assert walk(42.0, inside_until=38.0) == ("Hall", "Hall")     # one noisy fix outside is not a walk
    assert walk(200.0) == ("Hall", "Hall")                       # long after the shutting: a read through the wall
    for table in tables:
        table.clear()


def test_the_floor_is_held_only_while_still_in_the_shut_room():
    """Codex review: one let out into the hall may take the stairs."""
    sextant._shut_in.clear()
    sextant._zone_state.clear()
    sextant._shut_in["meg"] = ("Second", "Eilee")
    sextant._zone_state["meg"] = {"zone": "Eilee"}
    assert sextant._floor_held_by_door("meg", "Second")
    assert not sextant._floor_held_by_door("meg", "Ground")
    sextant._zone_state["meg"] = {"zone": "Hall"}
    assert not sextant._floor_held_by_door("meg", "Second")
    sextant._shut_in.clear()
    sextant._zone_state.clear()


def test_a_still_collar_keeps_its_room_until_another_leads_for_motion_hold_secs():
    """Leela sat at the Morning Room window while the fix drifted into the
    Kitchen for a minute; her collar's resting minor said she never moved. But
    the collar says still whenever it is not shaken hard, so she also walked to
    the Great Room 'still' and was held in the Sun Room for 20 min (2026-11-28)."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}

    def elect(x, t, still):
        instant = "Kitchen" if x < 100 else "Hall"
        return sextant._elect_zone("e", "F", instant, Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0), _three_rooms(), 100.0,
                                   layout, now=t, still=still)[0]

    assert elect(50, 0.0, False) == "Kitchen"
    for t in (1.0, 21.0, 60.0, 180.0):     # dwell long passed, but still: held
        assert elect(250, t, True) == "Kitchen"
    assert elect(250, 181.0, True) == "Hall"     # Hall has led for motion_hold_secs: still or not, she moved
    assert elect(50, 182.0, True) == "Hall"
    assert elect(50, 203.0, False) == "Kitchen"  # moving: the ordinary dwell, from when Kitchen first led


def test_activity_needs_a_second_minor_and_reads_the_resting_one():
    sextant._minor_counts.clear()
    assert sextant._activity("c", None) is None
    assert sextant._activity("c", {"minors": {}, "seen": []}) is None
    for _ in range(5):                     # one minor only: an ordinary beacon says nothing
        assert sextant._activity("c", {"seen": [1]}) is None
    assert sextant._activity("c", {"seen": [1, 2]}) == "moving"
    assert sextant._activity("c", {"seen": [1]}) == "still"
    assert sextant._activity("c", {"seen": [3]}) == "moving"


def test_a_holy_iot_collar_says_which_slot_fired():
    """Leela's collar sends major 10770: minor 1 at rest, 2 for Shake, 3 for Fall. Another major
    (Holy-IoT's default beacon, 10011/19641, that one collar also sends) means nothing here."""
    sextant._minor_counts.clear()
    holy = lambda *slots: {"seen": sorted({m for _, m in slots}), "slots": [list(f) for f in slots], "holy": True}
    assert sextant._activity("c", holy((10770, 1))) == "still"          # no learning needed
    assert sextant._activity("c", holy((10770, 1), (10770, 2))) == "shake"
    assert sextant._activity("c", holy((10770, 2), (10770, 3))) == "fall"   # Fall wins
    assert sextant._activity("c", holy((10011, 19641), (10770, 1))) == "still"
    # Not shown to be Holy-IoT, or a major not in the table: learned still / moving.
    assert sextant._activity("d", {"seen": [2], "slots": [[10770, 2]]}) is None
    assert sextant._activity("e", holy((44133, 1), (44133, 2))) == "moving"
    # After a code reload, before the scan response is heard again: counts learned under the
    # collar's old slots must not read its still frame as moving (Willow, 2026-12-01 17:35).
    sextant._minor_counts["w"] = __import__("collections").Counter({5: 900, 1: 300})
    assert sextant._activity("w", {"seen": [1], "slots": [[10770, 1]]}) is None
    sextant._last_moving.clear()
    layout = {"tuning": {}}
    assert not sextant._still_hold("c", "fall", 0.0, layout)
    assert not sextant._still_hold("c", "still", 30.0, layout)   # a Fall counts as moving: still settling
    assert sextant._still_hold("c", "still", 60.0, layout)


def test_the_shown_activity_outlasts_a_quiet_cycle_but_not_a_quiet_collar():
    sextant._shown_activity.clear()
    sextant._activity_at.clear()
    assert sextant._shown("c", None, 0.0) is None
    assert sextant._shown("c", "shake", 10.0) == "shake"
    assert sextant._shown("c", None, 10.0 + sextant.ACTIVITY_KEEP_S) == "shake"   # a cycle with no frame
    assert sextant._shown("c", None, 11.0 + sextant.ACTIVITY_KEEP_S) is None      # gone quiet: not shown
    assert sextant._shown("c", "moving", 500.0) == "moving"


def test_still_shows_only_after_five_minutes_of_it():
    """Leela and Lilibet, 2026-11-29: a run of still restarts at each shake, and at a collar gone quiet."""
    for t in (sextant._shown_activity, sextant._activity_at, sextant._still_since):
        t.clear()
    wait = sextant.STILL_SHOW_S
    assert sextant._shown("c", "still", 0.0) is None                # just still: nothing yet
    assert sextant._shown("c", None, 60.0) is None                  # a quiet cycle keeps the wait going
    for t in (100.0, 200.0):
        assert sextant._shown("c", "still", t) is None
    assert sextant._shown("c", "still", wait) == "still"
    assert sextant._shown("c", None, wait + 60.0) == "still"
    assert sextant._shown("c", "shake", wait + 70.0) == "shake"     # a twitch shows at once...
    assert sextant._shown("c", "still", wait + 80.0) is None        # ...and starts the wait again
    for t in (wait + 180.0, wait + 280.0, 2 * wait + 79.0):
        assert sextant._shown("c", "still", t) is None
    assert sextant._shown("c", "still", 2 * wait + 80.0) == "still"
    # Unheard past ACTIVITY_KEEP_S, with no cycle in between to notice: the next frame starts over.
    assert sextant._shown("c", "still", 2 * wait + 81.0 + sextant.ACTIVITY_KEEP_S) is None
    assert sextant._shown("c", None, 3 * wait + sextant.ACTIVITY_KEEP_S) is None   # gone quiet: not shown


def test_a_collar_given_new_slots_learns_its_new_resting_minor():
    """The counts are kept through restarts, so they halve past a cap: old minors fade out."""
    import collections
    sextant._minor_counts.clear()
    sextant._minor_counts["c"] = collections.Counter({1: sextant.MINOR_COUNTS_CAP, 2: 1})
    assert sextant._activity("c", {"seen": [1]}) is None   # halved: the lone 2 is gone, so one minor says nothing
    assert sextant._minor_counts["c"] == {1: (sextant.MINOR_COUNTS_CAP + 1) // 2}
    for _ in range(sextant.MINOR_COUNTS_CAP * 2):   # the collar now rests on minor 7
        sextant._activity("c", {"seen": [7]})
    assert sextant._activity("c", {"seen": [1, 7]}) == "moving"
    assert sextant._activity("c", {"seen": [7]}) == "still"


def test_a_still_collar_that_walks_off_is_let_go():
    """Willow walked 11 m to the litter boxes with her collar on "still"
    (2026-12-10) and was held in the Home Theater for 2 min."""
    from shapely.geometry import Point
    sextant._last_moving.clear()
    sextant._still_spot.clear()
    layout = {"tuning": {}}
    hold = lambda t, x, act="still": sextant._still_hold("w", act, t, layout, Point(x, 0), 100.0)
    assert not hold(0.0, 0, "shake")               # stopped moving at x=0
    assert hold(60.0, 0)                           # settled: the hold is on
    assert hold(70.0, 300)                         # 3 m: within the sit's wander
    assert hold(80.0, 500)                         # 5 m away, but not for 20 s yet
    assert hold(90.0, 100)                         # back within 4 m: that was noise
    assert hold(100.0, 600) and hold(110.0, 700)
    assert not hold(120.0, 900)                    # 20 s over 4 m: it walked
    assert not hold(150.0, 900)                    # settling again from there
    assert hold(180.0, 950)                        # still at the new spot: held again
    # A floor change is another plan's pixels: a new spot, not a walk.
    sextant._last_moving.clear(); sextant._still_spot.clear()
    fl = lambda t, x, f: sextant._still_hold("w", "still" if t else "shake", t, layout, Point(x, 0), 100.0, floor=f)
    assert not fl(0.0, 0, "Basement")
    assert fl(60.0, 0, "Basement")
    assert fl(70.0, 900, "Ground Floor") and fl(100.0, 900, "Ground Floor")
    # A gap in the fixes restarts the far spell; a cycle with no frame breaks it.
    assert fl(110.0, 400, "Ground Floor") and fl(200.0, 400, "Ground Floor")   # 90 s gap: not 20 s watched
    assert not sextant._still_hold("w", None, 205.0, layout, Point(400, 0), 100.0, floor="Ground Floor")
    assert fl(210.0, 400, "Ground Floor") and fl(250.0, 400, "Ground Floor")   # 40 s with no fix (15 s cycle)
    assert fl(260.0, 400, "Ground Floor")
    assert not fl(270.0, 400, "Ground Floor")   # 20 s watched far away: let go
    # motion_settle_secs 0: a walk-off still lets go, for motion_hold_release_secs.
    zero = {"tuning": {"motion_settle_secs": 0}}
    sextant._last_moving.clear(); sextant._still_spot.clear()
    z = lambda t, x: sextant._still_hold("w", "still", t, zero, Point(x, 0), 100.0)
    assert z(0.0, 0) and z(10.0, 500) and z(20.0, 500)
    assert not z(30.0, 500) and not z(45.0, 520)
    assert not z(55.0, 520)                       # off until the lock can let go: zone_unlock_secs + a cycle
    assert z(80.0, 520)
    # At the default 15 s cycle, fixes ~17 s apart are the normal cadence, not a gap.
    was = sextant.secToUpdate
    sextant.secToUpdate = 15
    try:
        sextant._last_moving.clear(); sextant._still_spot.clear()
        c = lambda t, x: sextant._still_hold("w", "still" if t else "shake", t, layout, Point(x, 0), 100.0)
        assert not c(0.0, 0) and not c(17.0, 0) and not c(34.0, 0) and c(68.0, 0)
        assert c(85.0, 600) and c(102.0, 600)            # far from 85: 17 s, not 20 yet
        assert not c(119.0, 600)                         # 34 s far on the normal cadence: let go
    finally:
        sextant.secToUpdate = was
    # A cycle with no fix breaks a far spell (the live cycle clears it; here, no position).
    sextant._last_moving.clear(); sextant._still_spot.clear()
    assert not sextant._still_hold("w", "shake", 0.0, layout, Point(0, 0), 100.0)
    assert sextant._still_hold("w", "still", 60.0, layout, Point(0, 0), 100.0)
    assert sextant._still_hold("w", "still", 70.0, layout, Point(600, 0), 100.0)
    assert sextant._still_hold("w", "still", 80.0, layout)                 # no fix this cycle: held, spell broken
    assert sextant._still_hold("w", "still", 90.0, layout, Point(600, 0), 100.0)   # 20 s, but not watched throughout
    assert not sextant._still_hold("w", "still", 110.0, layout, Point(600, 0), 100.0)   # 20 s watched from 90
    off = {"tuning": {"motion_hold_release_m": 0}}
    sextant._last_moving.clear(); sextant._still_spot.clear()
    assert not sextant._still_hold("w", "shake", 0.0, off, Point(0, 0), 100.0)
    assert sextant._still_hold("w", "still", 60.0, off, Point(0, 0), 100.0)
    assert sextant._still_hold("w", "still", 200.0, off, Point(2000, 0), 100.0)   # 0 = off: never let go


def test_the_still_hold_waits_for_the_walk_to_settle():
    """Leela walked from the pantry to the Morning Room and was still 26 s
    before the election had followed her: holding then kept her in the pantry."""
    sextant._last_moving.clear()
    layout = {"tuning": {}}
    assert not sextant._still_hold("c", "moving", 0.0, layout)
    assert not sextant._still_hold("c", "still", 30.0, layout)     # settling
    assert sextant._still_hold("c", "still", 60.0, layout)
    assert not sextant._still_hold("c", None, 90.0, layout)        # no frame this cycle: no evidence
    assert not sextant._still_hold("c", "still", 90.0, {"tuning": {"motion_hold": False}})


def test_the_still_hold_drops_the_locks_unlock_clocks():
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}
    sextant._elect_zone("e", "F", "Kitchen", Point(50, 50.0), _kf(50, 50.0, sigma_px=5.0), _three_rooms(), 100.0, layout, now=0.0)
    sextant._zone_state["e"].update(away_since=1.0, outvoted_since=1.0)
    sextant._elect_zone("e", "F", "Hall", Point(250, 50.0), _kf(250, 50.0, sigma_px=5.0), _three_rooms(), 100.0, layout,
                        now=2.0, still=True)
    assert sextant._zone_state["e"]["away_since"] is None and sextant._zone_state["e"]["outvoted_since"] is None


def test_a_still_locked_room_stays_locked_and_its_still_lead_survives_the_next_motion():
    """The subzone guard needs the lock while still; and a lead held while still goes on when the
    collar says moving, not back to the unlock clocks the still hold kept at zero."""
    sextant._zone_state.clear()
    layout = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_prob_smoothing": 0.0}}

    def elect(x, t, still):
        return sextant._elect_zone("e", "F", "Kitchen" if x < 100 else "Hall", Point(x, 50.0), _kf(x, 50.0, sigma_px=5.0),
                                   _three_rooms(), 100.0, layout, now=t, still=still)[:2]

    elect(50, 0.0, False)
    sextant._zone_state["e"]["locked"] = True
    assert elect(60, 1.0, True) == ("Kitchen", True)
    for t in (2.0, 100.0, 170.0):          # in the Hall, inside the unlock margin, held by the still hold
        assert elect(150, t, True) == ("Kitchen", True)
    assert elect(150, 171.0, False) == ("Hall", False)


def test_a_restart_is_not_a_new_shutting():
    """A door restored closed reads as it was saved through the restart: seen shut, at its old time."""
    from datetime import datetime, timezone
    from types import SimpleNamespace as NS
    def door(state, t):
        return NS(state=state, last_changed=datetime.fromtimestamp(t, timezone.utc))
    states = {}
    hass = NS(states=NS(get=states.get))
    polys = sextant._FloorZones(_three_rooms())
    polys.doors = {"Hall": "binary_sensor.a"}
    def restored():
        sextant._door_seen.clear(), sextant._door_kept.clear()
        sextant._door_seen["binary_sensor.a"] = ("off", 1000.0, True)
        sextant._door_kept["binary_sensor.a"] = ["off", 1000.0, 5000.0 + sextant.DOOR_KEPT_WAIT_S, None]
    def read(now):
        return sextant._closed_rooms(hass, polys, {}, now), sextant._doors_shut(hass, polys, now)
    restored()
    assert read(5001.0) == ({"Hall"}, {"Hall": 1000.0})               # no state yet
    states["binary_sensor.a"] = door("unavailable", 5002.0)
    assert read(5003.0) == ({"Hall"}, {"Hall": 1000.0})               # not heard from yet
    states["binary_sensor.a"] = door("off", 5010.0)
    assert read(5011.0) == ({"Hall"}, {"Hall": 1000.0})               # back closed: the same shutting, no entry grace
    states["binary_sensor.a"] = door("on", 5100.0)
    assert read(5101.0) == (set(), {})                                # opened: read as it is from here on
    states["binary_sensor.a"] = door("off", 5200.0)
    assert read(5201.0) == (set(), {"Hall": 5200.0})                  # a real shutting, with its grace
    restored()
    states["binary_sensor.a"] = door("unavailable", 5002.0)
    assert read(5000.0 + sextant.DOOR_KEPT_WAIT_S + 1) == (set(), {})  # never came back: not held closed for ever
    restored()
    states["binary_sensor.a"] = door("off", 9000.0)                   # first heard long after the wait: not the saved shutting
    assert read(9001.0) == ({"Hall"}, {"Hall": False})
    restored()
    states["binary_sensor.a"] = door("off", 1000.0)                   # a code reload: the state never changed
    assert read(5001.0) == ({"Hall"}, {"Hall": 1000.0})
    sextant._door_seen.clear(), sextant._door_kept.clear()


def test_a_put_down_thing_moves_only_on_an_unbroken_lead(monkeypatch):
    """2026-11-30 night: with nobody downstairs, AirPods and a backpack drifted a room over for 1-8 min.
    Unattended, a carried thing changes room only after unattended_move_secs of lead, no shortcuts."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0}}
    sextant._zone_state.clear()

    def elect(px, t, unattended=True):
        return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=5.0),
                                   rooms, 100.0, lay, now=float(t), unattended=unattended)[0]
    for t in range(0, 65, 5):
        assert elect(200, t) == "Kitchen"
    assert all(elect(600, t) == "Kitchen" for t in range(70, 180, 5))   # no clear-move shortcut; a lead under 2 min
    assert all(elect(200, t) == "Kitchen" for t in range(180, 200, 5))  # back home for 20 s: the lead is broken
    first = next(t for t in range(200, 600, 5) if elect(600, t) == "Den")
    assert 320 <= first <= 360                                          # 2 min after the Den leads again: it really moved
    assert elect(200, first + 5, unattended=False) == "Den"             # attended: the usual rules again
    assert elect(200, first + 25, unattended=False) == "Kitchen"


def test_a_parked_thing_leaves_only_when_its_point_moves_well_away():
    """2026-12-01 night: a laptop locked in the kitchen crept 1.3 m into the foyer with no speed and flipped
    rooms for hours. A thing that cannot move by itself keeps its locked room until its point has stayed
    park_move_m from where it parked for park_move_secs."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Foyer", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]

    def run_night(parks, **tuning):
        lay = {"tuning": {"zone_lock_warmup_secs": 0.0, **tuning}}
        sextant._zone_state.clear()

        def elect(px, t, sigma=5.0):
            return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Foyer", Point(px, 200.0),
                                       _kf(px, 200.0, sigma_px=sigma), rooms, 100.0, lay, now=float(t), parks=parks)
        assert all(elect(380, t)[0] == "Kitchen" for t in range(0, 60, 5))
        assert elect(380, 60)[1]                                          # locked (and parked) at the kitchen's edge
        # 10 min crept 1.5 m into the foyer, its 2 m of uncertainty still reaching the kitchen (as the laptop's did)
        return elect, [elect(530, t, sigma=200.0)[0] for t in range(65, 665, 5)]
    _elect, crept = run_night(parks=False)
    assert "Foyer" in crept                                               # the old lock lets the creep through
    elect, crept = run_night(parks=True)
    assert set(crept) == {"Kitchen"}
    assert all(elect(750, t)[0] == "Kitchen" for t in range(665, 720, 5))  # carried off: under a minute away yet
    first = next(t for t in range(720, 800, 5) if elect(750, t)[0] == "Foyer")
    assert first <= 730                                                   # a minute away: the switch follows at once
    _elect, crept = run_night(parks=True, park_move_m=0.0)
    assert "Foyer" in crept                                               # 0 m: off
    elect, _crept = run_night(parks=True)
    assert elect(750, 665)[0] == "Kitchen"                                # one far fix, then the creep again:
    assert all(elect(600, t)[0] == "Kitchen" for t in range(670, 750, 5))  # the clock does not keep running
    # A move under 3 m (or a wrong first lock) ends once the room has all but no evidence for 5 min.
    first = next(t for t in range(750, 1200, 5) if elect(600, t)[0] == "Foyer")
    assert 670 + sextant.PARK_OUTVOTED_SECS <= first <= 670 + sextant.PARK_OUTVOTED_SECS + 30   # from 670, 2 m over


def test_a_tags_own_motion_ends_parking_and_its_stillness_keeps_it():
    """A bag on a tag with motion slots: carried, it follows the usual rules at once; knocked, it stays;
    still, no creep takes it out of its room, but a room with no evidence left lets it go."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Foyer", Polygon([(400, 0), (1200, 0), (1200, 400), (400, 400)]), 5.0, False)]
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0}}

    def parked_bag():
        sextant._zone_state.clear()

        def elect(px, t, sigma=5.0, **tag):
            return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Foyer", Point(px, 200.0),
                                       _kf(px, 200.0, sigma_px=sigma), rooms, 100.0, lay, now=float(t), parks=True, **tag)
        for t in range(0, 65, 5):
            zone, locked, _speed = elect(300, t)
        assert (zone, locked) == ("Kitchen", True)
        return elect

    def left(elect, **tag):
        return next((t - 65 for t in range(65, 665, 5) if elect(750, t, **tag)[0] == "Foyer"), None)
    quiet, carried = left(parked_bag()), left(parked_bag(), slot="shake")
    assert 60 <= quiet <= 70 and carried <= 25                            # no motion slots: as before

    elect = parked_bag()                                                  # a knock, and one stray fix with it
    assert elect(300, 65, slot="shake")[:2] == ("Kitchen", False)
    assert elect(750, 70)[0] == "Kitchen"
    assert all(elect(300, t)[0] == "Kitchen" for t in range(75, 120, 5))
    assert elect(300, 120)[1]                                             # parked again

    elect = parked_bag()                                                  # its point 3.5 m off, split between the rooms
    assert {elect(650, t, sigma=400.0, still=True, slot="still")[0] for t in range(65, 665, 5)} == {"Kitchen"}
    elect = parked_bag()
    assert "Foyer" in {elect(650, t, sigma=400.0)[0] for t in range(65, 665, 5)}
    assert sextant.PARK_OUTVOTED_SECS <= left(parked_bag(), still=True, slot="still") <= 600   # no evidence left: let go


def _park_replay(beacon, far_px=650, moves=(), **tuning):
    """The rooms the replay gives a bag parked at 300 px whose point then sits at ``far_px``, on a tag sending
    ``beacon(moved)`` each cycle: it moved at the start and at ``moves``. Activity, still hold and election are the real ones."""
    from sextant import replay
    box = lambda a, b: [{"x": x, "y": y} for x, y in ((a, 0), (b, 0), (b, 400), (a, 400))]
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0, **tuning}, "thing_classes": {"bag": "bag"},
           "floor": [{"name": "F", "scale": 100.0, "zones": [{"entity_id": "Kitchen", "cords": box(0, 400)}, {"entity_id": "Foyer", "cords": box(400, 1200)}]}]}
    sextant._minor_counts.clear()
    rows = []
    for t in range(0, 500, 5):
        px, b = (300 if t < 200 else far_px), beacon(t < 10 or t in moves)
        rows.append({"t": float(t), "ent": "bag", "floor": "F", "cords": [px, 200], "zone_raw": "Kitchen" if px < 400 else "Foyer",
                     "anchor": None, "rms_m": 0.1 if t < 200 else 8.0, "speed": 0.0, "beacon": b, "activity": sextant._activity("bag", b)})
    return [(t, room) for t, _f, room in replay.run(sextant, lay, rows, habits={})["bag"]]


def _slot_beacon(moved):
    minor = 2 if moved else 1
    return {"seen": [minor], "slots": [[10770, minor]], "holy": True}


def _learned_beacon(moved):   # no motion slots: a tag merely heard on two minors, read as still on the usual one
    minor = 8 if moved else 7
    return {"seen": [minor], "slots": [[500, minor]]}


def test_only_a_motion_slots_still_keeps_a_parked_thing_from_the_distance_release():
    """Codex review of PR 435: still learned from a tag's changing minors held it too, so a parked
    thing with no motion slots was no longer let go by park_move_m / park_move_secs."""
    left = lambda beacon: next((t - 200 for t, room in _park_replay(beacon) if room == "Foyer"), None)
    learned = left(_learned_beacon)
    assert sextant._activity("bag", _learned_beacon(False)) == "still"   # it does read as still
    assert learned is not None and learned >= 60
    assert left(_slot_beacon) is None
    assert sextant._slot_says("shake", _slot_beacon(True)) == "shake" and sextant._slot_says("moving", _learned_beacon(True)) is None
    assert sextant._slot_says("still", None) is None


def test_park_move_m_zero_turns_the_motion_unpark_off_too():
    """Codex review of PR 435: a shake unlocked the room whatever park_move_m was."""
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False)]
    for park_m, locked in ((0.0, True), (3.0, False)):
        sextant._zone_state.clear()
        lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "park_move_m": park_m}}
        elect = lambda t, **tag: sextant._elect_zone("e", "F", "Kitchen", Point(300, 200), _kf(300, 200, sigma_px=5.0), rooms, 100.0, lay,
                                                     now=float(t), parks=True, **tag)[1]
        assert [elect(t) for t in range(0, 65, 5)][-1]
        assert elect(65, slot="shake") is locked


def test_the_nrf54_tags_frame_says_still_moving_and_fast():
    """The advert rechargeable-tag's firmware sends (home-presence-guide), battery 80 %, any movement peak."""
    from sextant import tag_battery
    for slot, kind in ((1, "still"), (2, "shake"), (3, "fall")):
        for peak in (0, 25, 255):
            data = {0x4C: bytes.fromhex("0215ca77a60054154c1590000000000000012a12") + bytes([80, slot, peak])}
            frame = tag_battery.byte_frame(data)
            assert tag_battery.byte_level(frame) == 80 and tag_battery.SLOTS[tag_battery.byte_slot(frame)] == kind


def test_a_thing_is_unattended_with_no_person_on_its_floor():
    from types import SimpleNamespace as NS
    hass = NS(states=NS(get={}.get))
    layout = {"thing_classes": {"bag": "backpack", "phone": "phone", "cat": "cat", "case": "headphones"}}
    sextant._zone_state.clear()
    sextant._zone_state["phone"] = {**sextant._new_zone_state("2F", 0.0), "zone": "Bedroom", "probs_at": 100.0}
    sextant._zone_state["cat"] = {**sextant._new_zone_state("1F", 0.0), "zone": "Kitchen", "probs_at": 100.0}

    def alone(ent="bag", floor="1F", now=110.0, **tuning):
        return sextant._unattended(hass, {**layout, "tuning": tuning}, ent, floor, now)
    assert alone()                                       # only a cat downstairs
    assert not alone(floor="2F")                         # the phone is up there
    assert alone(floor="2F", now=100.0 + 200.0)          # a phone not placed lately
    sextant._outside_state["phone"] = {"outside": True}
    assert alone(floor="2F")                             # a phone out in the garden
    sextant._outside_state.pop("phone")
    assert not alone("phone")                            # a phone is never put-down here
    assert not alone("cat")
    assert alone("case")
    assert not alone(unattended_move_secs=0)             # off


def test_the_proxies_name_the_room_once_the_distances_show_a_walk():
    """David's phone, Kitchen peninsula to Butler Pantry: a proxy at 0.6 m in 8 s, the room 57 s later."""
    K, D, U = ("F", "Kitchen"), ("F", "Den"), ("Up", "Bedroom")

    def run(steps, cur=K, secs=4.0):
        sextant._cross_state.clear()
        for t in range(0, 60, 3):   # settled in the Kitchen: its proxy at 1 m, the Den's at 4 m
            assert sextant._cross_over("e", [(1.0, K), (4.0, D)], cur, secs, float(t)) == (K, False)
        return [sextant._cross_over("e", heard, cur, secs, 60.0 + 3 * i) for i, heard in enumerate(steps)]

    walk = [(4.0, K), (0.6, D)]
    assert run([walk] * 3) == [(K, False), (K, False), (D, True)]            # crossed over, held 4 s (two 3 s cycles)
    assert run([walk, [(1.0, K), (4.0, D)], walk, walk])[-1] == (K, False)         # a lapse starts the clock again
    # A lead with no walk behind it (both proxies read what they always do) waits out the slow path, and needs twice the score.
    sextant._cross_state.clear()
    near = [(1.0, K), (0.5, D)]
    got = [sextant._cross_over("e", near, K, 4.0, float(t)) for t in range(0, 40, 3)]
    assert [fired for _room, fired in got].index(True) == 10                 # 30 s
    assert run([[(4.0, K), (0.6, U)]] * 3)[-1] == (U, True)                  # a room on another floor
    assert run([walk] * 3, cur=None)[-1] == (D, True)                        # logged only: it follows its own answer
    run([walk] * 2)
    assert sextant._cross_over("e", walk, K, 4.0, 90.0) == (K, False)        # unheard for 27 s: the challenge starts again


def test_a_claim_against_the_dot_of_a_still_thing_waits_for_the_longer_hold():
    """Michelle's phone, 2026-12-18: on the Kitchen counter, claimed for the Great Room 45 times in three hours."""
    K, D = ("F", "Kitchen"), ("F", "Den")
    walk = [(4.0, K), (0.6, D)]

    def run(t_end, still_secs=20.0, locked=True, speed=0.0, dot="Kitchen", gap_at=None):
        """When the first claim is let through, for a walk-like fade from t=60 on (a 3 s cycle)."""
        lay = {"tuning": {"zone_cross_still_secs": still_secs}}
        sextant._cross_state.clear()
        for t in range(0, 60, 3):   # settled in the Kitchen: its proxy at 1 m, the Den's at 4 m
            sextant._cross_over("e", [(1.0, K), (4.0, D)], K, 4.0, float(t))
        for t in range(60, t_end, 3):
            if gap_at and gap_at[0] <= t < gap_at[1]:
                continue
            got, fired = sextant._cross_over("e", walk, K, 4.0, float(t))
            if fired and not sextant._cross_still_hold("e", got, dot, locked, speed, lay, float(t)):
                return t
        return None

    assert run(90) == 81                                            # locked: held from 60, claimed at 20 s, not 4 s
    assert run(90, locked=False, speed=0.05) == 81                  # unlocked but still: the same
    assert run(90, locked=False, speed=None) == 81                  # on an anchor (no filter speed): still
    assert run(90, locked=False, speed=0.8) == 66                   # walking: the usual 4 s (two 3 s cycles)
    assert run(90, dot="Den") == 66                                 # the dot is already in that room: no longer hold
    assert run(90, still_secs=0.0) == 66                            # 0: off, every claim keeps zone_cross_secs
    # Unheard past CROSS_GAP_S mid-hold: the lead, and with it the hold, starts again.
    assert run(120, gap_at=(69, 87)) == 108                         # lead from 87, claimed 21 s on


def test_a_claimed_room_moves_at_once_and_the_fix_does_not_take_it_back():
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0}}

    def elect(px, t, **kw):
        return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=20.0),
                                   rooms, 100.0, lay, now=float(t), **kw)[0]
    sextant._zone_state.clear()
    for t in range(0, 65, 5):
        assert elect(200, t) == "Kitchen"                                    # locked by now
    assert elect(200, 70, claim="Den", closed={"Den"}) == "Kitchen"          # not through a shut door
    assert elect(200, 75, claim="Den") == "Den"                              # the fix is still mid-Kitchen
    for t in range(80, 195, 5):
        assert elect(200, t, proxied={"Den"}) == "Den"                       # a Den proxy hears it: the fix alone moves nothing ...
    assert "Kitchen" in [elect(200, t, proxied={"Den"}) for t in range(195, 240, 5)]   # ... for two minutes (a proxy through the wall)
    assert elect(200, 245, claim="Den", proxied={"Den"}) == "Kitchen"        # the proxies through the wall may not claim it straight back
    assert elect(200, 360, claim="Den") == "Den"                             # two minutes on, they may
    # A lead from before a gap in the readings is not a lead held: one fix after it releases nothing.
    elect(200, 365, proxied={"Den"})
    assert elect(200, 600, proxied={"Den"}) == "Den"
    lay["tuning"]["zone_cross_stay_secs"] = 0.0
    for t in range(605, 800, 5):
        assert elect(200, t, proxied={"Den"}) == "Den"                       # 0: the proxies hold for good
    assert "Kitchen" in [elect(200, t) for t in range(400, 520, 5)]          # no proxy of its room heard: the fix decides again


def test_a_dot_well_out_of_its_room_for_long_enough_takes_the_dots_room():
    rooms = [("Kitchen", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Den", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]

    def run(secs):
        lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_circle_exit_secs": secs}, "thing_classes": {"e": "phone"}}

        def elect(px, t, **kw):
            return sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=20.0),
                                       rooms, 100.0, lay, now=float(t), proxied={"Den"}, **kw)[0]
        sextant._zone_state.clear()
        for t in range(0, 65, 5):
            assert elect(600, t) == "Den"
        for t in range(65, 110, 5):
            assert elect(350, t) == "Den"                          # 0.5 m out: not clear of the wall
        for t in range(110, 155, 5):
            assert elect(150, t) == "Den"                          # 2.5 m out, the clock runs ...
        return elect(150, 155), elect(150, 160, claim="Den")

    assert run(45.0) == ("Kitchen", "Kitchen")                     # ... 45 s: out, and the Den proxy may not claim it back
    assert run(0.0) == ("Den", "Den")                              # off: the proxies hold it
    # The dot's room shut: no exit, and a proxy claim for a third room still goes through.
    rooms.append(("Hall", Polygon([(0, 400), (800, 400), (800, 800), (0, 800)]), 5.0, False))
    lay = {"tuning": {"zone_lock_warmup_secs": 0.0, "zone_circle_exit_secs": 45.0}, "thing_classes": {"e": "phone"}}
    elect = lambda px, t, **kw: sextant._elect_zone("e", "F", "Kitchen" if px < 400 else "Den", Point(px, 200.0), _kf(px, 200.0, sigma_px=20.0),
                                                    rooms, 100.0, lay, now=float(t), proxied={"Den"}, **kw)[0]
    sextant._zone_state.clear()
    for t in range(0, 65, 5):
        elect(600, t)
    for t in range(65, 115, 5):
        assert elect(150, t, closed={"Kitchen"}) == "Den"
    assert elect(150, 115, closed={"Kitchen"}, claim="Hall") == "Hall"


def test_a_room_no_proxy_speaks_for_is_not_taken_by_a_steady_neighbour():
    """Sitting in A, whose only proxy has no floor vote (so is never passed in): B's steady proxy is no walk and no lead."""
    sextant._cross_state.clear()
    for i in range(40):
        got, fired = sextant._cross_over("p", [(3.0, ("F", "B"))], ("F", "A"), 4.0, 1000.0 + 3 * i)
        assert got == ("F", "A") and not fired
    # walking up to B's proxy still claims it
    assert any(sextant._cross_over("p", [(0.5, ("F", "B"))], ("F", "A"), 4.0, 1120.0 + 3 * i)[1] for i in range(3))


def test_the_anchor_proxys_last_reading_stands_in_while_it_drops_out():
    """Michelle's watch on the Great Room lamp: the lamp missing from the readings is no walk to the Kitchen."""
    rooms = [("Great", Polygon([(0, 0), (400, 0), (400, 400), (0, 400)]), 5.0, False),
             ("Kitchen", Polygon([(400, 0), (800, 0), (800, 400), (400, 400)]), 5.0, False)]
    lay = {"floor": [{"name": "F", "receivers": [{"entity_id": "lamp", "cords": {"x": 390.0, "y": 200.0}},
                                                 {"entity_id": "xiao", "cords": {"x": 600.0, "y": 200.0}}]}]}
    G, K = ("F", "Great"), ("F", "Kitchen")

    def run(carry, slug="lamp", room="Great", t0=0.0):
        sextant._cross_state.clear()
        memo, got = {}, []
        for i in range(25):
            t = t0 + 3 * i
            heard = [("lamp", 0.5), ("xiao", 3.0)] if i < 20 else [("xiao", 1.9)]   # the lamp drops out at 60 s
            rooms_heard = [(m, G if n == "lamp" else K) for n, m in heard]
            if carry:
                rooms_heard += sextant._anchor_carry(memo, "w", slug, heard, "F", rooms, room, lay, t)
            got.append(sextant._cross_over("w", rooms_heard, G, 4.0, t))
        return got

    assert any(fired for _r, fired in run(False)[20:])                      # without it: the Kitchen, in 6 s
    held = run(True)
    assert not any(fired for _r, fired in held[20:25])                      # 12 s on the lamp's last reading
    memo = {"w": ("lamp", 0.0, 0.5)}
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 15.0) == [(0.5, G)]
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 16.0) == []      # over CROSS_GAP_S
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Kitchen", lay, 5.0) == []     # not its published room
    assert sextant._anchor_carry(memo, "w", "xiao", [("lamp", 1.9)], "F", rooms, "Great", lay, 5.0) == []       # another anchor
    assert sextant._anchor_carry({}, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 5.0, seed=(3.0, 0.4)) == [(0.4, G)]   # adopted last cycle
    lamp = lay["floor"][0]["receivers"][0]
    lamp["distance"] = 13.0
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 5.0) == []       # heard, beyond the solve's range cap
    del lamp["distance"]
    lamp["cords"] = {}
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 5.0) == []       # unplaced
    lamp["cords"] = {"x": 390.0, "y": 200.0}
    lay["floor"][0]["receivers"][0]["near_only_m"] = 1.0
    assert sextant._anchor_carry(memo, "w", "lamp", [("xiao", 1.9)], "F", rooms, "Great", lay, 5.0) == []       # a near-only proxy: no say
    sextant._anchor_carry(memo, "w", None, [], "F", rooms, "Great", lay, 5.0)
    assert memo == {}                                                       # not anchored: forgotten


def test_slot_share_is_the_last_two_minutes_of_framed_cycles():
    sextant._slot_runs.clear()
    holy = lambda *minors: {"slots": [[10770, m] for m in minors], "holy": True}
    assert sextant._slot_share("w", {"slots": [[10770, 2]]}, 0.0) is None   # not shown Holy-IoT
    assert sextant._slot_share("w", holy(), 0.0) is None                    # no frame this cycle
    sextant._slot_share("w", holy(1, 2), 0.0)
    sextant._slot_share("w", holy(1, 3), 60.0)
    assert sextant._slot_share("w", holy(1), 100.0) == {"n": 3, "shake": 0.33, "fall": 0.33}
    assert sextant._slot_share("w", holy(1), 150.0) == {"n": 3, "shake": 0.0, "fall": 0.33}   # 0 s run aged out


def test_shown_activity_comes_from_the_share():
    assert sextant._share_activity(None) is None
    assert sextant._share_activity({"n": 1, "shake": 0.0, "fall": 1.0}) is None   # one frame after a reload
    assert sextant._share_activity({"n": 30, "shake": 0.0, "fall": 0.0}) == "still"
    assert sextant._share_activity({"n": 30, "shake": 0.2, "fall": 0.0}) == "still"
    assert sextant._share_activity({"n": 30, "shake": 0.6, "fall": 0.0}) == "shake"
    assert sextant._share_activity({"n": 30, "shake": 0.9, "fall": 0.13}) == "fall"


def test_a_still_watch_keeps_the_floor_its_owners_phone_is_on(monkeypatch):
    # Michelle's watch on the couch, 2026-12-02: a 0.02 Basement lead for two minutes took her downstairs.
    layout = {"thing_classes": {"watch": "watch", "phone": "phone"}, "thing_owners": {"watch": "person.m", "phone": "person.m"},
              "tuning": {"floor_companion_secs": 60.0}}
    monkeypatch.setattr(sextant, "_zone_state", {"watch": {"floor": "Ground", "still_since": 0.0, "probs_at": 100.0},
                                                 "phone": {"floor": "Ground", "still_since": 0.0, "probs_at": 100.0}})
    monkeypatch.setattr(sextant, "_floor_challenge", {})
    monkeypatch.setattr(sextant, "_outside_state", {})
    carried = {"phone": True}
    monkeypatch.setattr(sextant, "_carried", lambda hass, layout, ent: carried[ent])
    holds = lambda: sextant._companion_holds_floor(None, layout, "watch", "Ground", 100.0)  # noqa: E731
    assert holds()
    carried["phone"] = False   # on its charger: it says nothing of where she is
    assert not holds()
    carried["phone"] = True
    layout["thing_locates_owner"] = {"phone": False}   # a spare phone does not stand for her
    assert not holds()
    del layout["thing_locates_owner"]
    # ...and a lead under the margin then never wins, however long; one over it wins after the dwell.
    assert sextant._elect_floor({"B": 0.51, "Ground": 0.49}, "Ground", {"B", "Ground"}, {"floor": "B", "led": 0.0}, now=900.0, margin=0.1, shut_in=True)[0] == "Ground"
    assert sextant._elect_floor({"B": 0.7, "Ground": 0.3}, "Ground", {"B", "Ground"}, {"floor": "B", "led": 0.0, "since": 0.0}, now=900.0, switch_secs=60.0, margin=0.1, shut_in=True)[0] == "B"
    # Not while the phone's own floor is challenged (two things on the wrong floor must not hold each other),
    # nor still too briefly, with the phone on another floor, for someone else's phone, or switched off.
    sextant._floor_challenge["phone"] = {"floor": "B", "led": 90.0}
    assert not holds()
    sextant._floor_challenge.clear()
    sextant._zone_state["watch"]["still_since"] = 80.0
    assert not holds()
    sextant._zone_state["watch"]["still_since"] = 0.0
    sextant._zone_state["phone"]["floor"] = "B"
    assert not holds()
    sextant._zone_state["phone"]["floor"] = "Ground"
    layout["thing_owners"]["phone"] = "person.d"
    assert not holds()
    layout["thing_owners"]["phone"] = "person.m"
    layout["tuning"]["floor_companion_secs"] = 0.0
    assert not holds()


def test_a_pet_whose_collar_says_still_keeps_its_floor(monkeypatch):
    # Meg on the Gingerbread House bed (Catwalk, Second Floor), 2026-12-19 03:14: his collar said still
    # throughout, and a Ground Floor lead of 0.03 held five minutes put him in the Foyer for 14 minutes.
    monkeypatch.setattr(sextant, "_collar_run", {})
    layout = {"tuning": {}}
    holds = lambda now: sextant._collar_holds_floor(layout, "meg", now)  # noqa: E731
    assert not holds(0.0)   # a collar never heard says nothing
    for t in range(0, 124, 4):
        sextant._collar_seen("meg", "still", float(t))
    assert not holds(116.0)   # still, but not yet long enough: a walk down the stairs is followed first
    assert holds(120.0)
    sextant._collar_seen("meg", None, 124.0)   # a cycle with no frame changes nothing
    assert holds(124.0)
    sextant._collar_seen("meg", "shake", 128.0)   # it moved: the floor is elected as before
    assert not holds(132.0)
    for t in range(132, 256, 4):
        sextant._collar_seen("meg", "still", float(t))
    assert not holds(250.0)
    assert holds(252.0)
    sextant._collar_seen("meg", "still", 300.0, age=48.0)   # the cached frame of a packet 48 s old is not a new hearing
    assert holds(312.0)
    assert not holds(252.0 + 61.0)   # a collar not heard for a minute says nothing
    sextant._collar_seen("meg", "still", 400.0)   # heard again: the still run starts over
    assert not holds(400.0)
    sextant._collar_seen("meg", "still", 440.0)
    sextant._collar_seen("meg", "still", 480.0)
    sextant._collar_seen("meg", "still", 520.0)
    assert holds(520.0)
    layout["tuning"]["floor_collar_still_secs"] = 0.0
    assert not holds(520.0)
    # Held, a lead under the margin never wins, however long; one over it wins after the dwell.
    assert sextant._elect_floor({"Ground": 0.53, "Second": 0.47}, "Second", {"Ground", "Second"}, {"floor": "Ground", "led": 0.0},
                                now=900.0, margin=0.1, shut_in=True)[0] == "Second"
    assert sextant._elect_floor({"Ground": 0.7, "Second": 0.3}, "Second", {"Ground", "Second"}, {"floor": "Ground", "led": 0.0, "since": 0.0},
                                now=900.0, switch_secs=60.0, margin=0.1, shut_in=True)[0] == "Ground"


def test_a_door_shut_just_before_a_floor_arrival_does_not_keep_the_thing_out(monkeypatch):
    monkeypatch.setitem(sextant._floor_arrived, "e", 1000.0)
    shut = {"Bed": 1000.0 - 242, "Long ago": 1000.0 - 400, "After": 1010.0, "Unseen": False}
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1100.0) == {"Bed"}
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1301.0) == set()
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {"door_arrival_secs": 0}}, 1100.0) == set()
    # Never a pet: Willow on the stairs was put in a bedroom shut 3.6 minutes before her floor flipped.
    for cls in ("cat", "dog", "paw"):
        assert sextant._arrived_through("e", "Up", shut, {"tuning": {}, "thing_classes": {"e": cls}}, 1100.0) == set()
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}, "thing_classes": {"e": "phone"}}, 1100.0) == {"Bed"}
    # Let out of it as that door shut: not back in through the same shutting.
    monkeypatch.setitem(sextant._let_out, "e", ("Up", "Bed", 1000.0 - 242))
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1100.0) == set()
    monkeypatch.setitem(sextant._let_out, "e", ("Up", "Bed", 1000.0 - 900))   # an older shutting
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1100.0) == {"Bed"}
    # Held at that door until just before it shut: not through it.
    monkeypatch.setitem(sextant._held_out, "e", ["Up", "Bed", 1000.0 - 400, 1000.0 - 300])
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1100.0) == set()
    assert sextant._arrived_through("e", "Down", {"Bed": 1000.0 - 242}, {"tuning": {}}, 1100.0) == {"Bed"}
    # A first sighting (or a restart) sets no arrival.
    monkeypatch.delitem(sextant._floor_arrived, "e")
    assert sextant._arrived_through("e", "Up", shut, {"tuning": {}}, 1100.0) == set()


def _columns(history, **kw):
    """The same reading as Bermuda's flat columns (feature rssi_history_columns)."""
    r = _reading(None, **kw)
    del r["history"]
    r["hist_rssi"] = tuple(h[0] for h in history)
    r["hist_stamp"] = tuple(h[1] for h in history)
    return r


def test_history_columns_read_as_the_pair_list():
    hist = [[-65, 100.0], [-67, 99.0], [-63, 98.0], [-90, 97.0], [-65, 96.5], [127, 96.0]]
    assert sextant._median_distance(_columns(hist), 15.0, 3) == sextant._median_distance(_reading(hist), 15.0, 3)
    every_second = [[-60, 100.0 - i] for i in range(8)]
    assert sextant._stale_limit(_columns(every_second), 45.0, 5.0) == sextant._stale_limit(_reading(every_second), 45.0, 5.0) == 10.0
    assert sextant._median_distance(_columns([]), 15.0, 1) is None


def test_history_pairs_tolerate_bad_samples_and_mixed_shapes():
    bad = _reading([[-65, 100.0], [-66], None, ["x", 99.0], [-64, 98.0], [-65, 97.0]])
    assert sextant._median_distance(bad, 15.0, 3) == sextant._median_distance(_reading([[-65, 100.0], [-64, 98.0], [-65, 97.0]]), 15.0, 3)
    mixed = _reading([[-60, 100.0 - i] for i in range(8)])
    mixed["hist_rssi"], mixed["hist_stamp"] = (), ()          # empty columns: the pair list still counts
    assert sextant._stale_limit(mixed, 45.0, 5.0) == 10.0


def test_trilaterate_results_are_pinned_to_the_bit():
    """trilaterate's set-up (weights, starts, the hint) feeds the fit the same
    numbers whatever it is written in: 300 seeded solves, to the last bit. If a
    change is meant to move the answers, measure it in a replay and re-pin."""
    import hashlib
    import random

    rng = random.Random(9)
    out = []
    for case in range(300):
        n = rng.randint(3, 18)
        tx, ty = rng.uniform(0, 1200), rng.uniform(0, 800)
        points = []
        for _ in range(n):
            x, y = rng.uniform(0, 1200), rng.uniform(0, 800)
            r = math.hypot(x - tx, y - ty) * rng.lognormvariate(0, 0.3) * (3 if rng.random() < 0.15 else 1)
            if rng.random() < 0.05:
                r = 0.0                                     # a slant used up by the mount height
            point = (x, y, r, rng.choice([0.2, 0.6, 1.0]), r + rng.uniform(0, 80))
            points.append(point[: 3 + case % 3])            # (x, y, r), with a weight, with a weight radius
        bounds = (0.0, 0.0, 1200.0, 800.0) if case % 2 else None
        hint = [None, (tx + 15.0, ty - 15.0), (5000.0, -5000.0)][case % 5 % 3]
        fix = sextant.trilaterate(points, bounds=bounds, min_weight_radius=30.0 if case % 4 else 1e-3, stable_hint=hint)
        out.append("None" if fix is None else f"{float(fix[0]).hex()} {float(fix[1]).hex()}")
    assert hashlib.sha1("\n".join(out).encode()).hexdigest() == PINNED_SOLVES


PINNED_SOLVES = "4f6cb520778be80df4ca07e4ee216d55fa5fa7f7"


def test_trilaterate_keeps_its_answers_on_degenerate_input():
    """Input no caller should send still gets the answer numpy's set-up gave it:
    a division by zero, a negative root, NaN and infinity anywhere."""
    nan, inf = math.nan, math.inf
    base = [(0.0, 0.0, 5.0), (10.0, 0.0, 6.0), (5.0, 8.0, 5.5), (2.0, 7.0, 4.0)]

    def swap(i, point):
        return base[:i] + [point] + base[i + 1:]

    plain = ("0x1.01c432f6f3c0bp+2", "0x1.853e184939be6p+1")
    cases = [
        (base, {}, plain),
        (swap(0, (0.0, 0.0, 0.0)), {"min_weight_radius": 0.0}, None),                # x / 0
        (swap(0, (0.0, 0.0, 5.0, 1.0, 0.0)), {"min_weight_radius": 0.0}, None),
        (swap(0, (0.0, 0.0, 5.0, 0.0, 0.0)), {"min_weight_radius": 0.0}, None),      # 0 / 0
        (swap(1, (10.0, 0.0, 6.0, -1.0)), {}, None),                                 # root of a negative weight
        (swap(1, (10.0, 0.0, 6.0, nan)), {}, None),
        (swap(2, (nan, 8.0, 5.5)), {}, None),
        (swap(2, (5.0, 8.0, nan)), {}, None),
        (swap(2, (5.0, 8.0, 5.5, 1.0, nan)), {}, None),
        (swap(2, (inf, 8.0, 5.5)), {}, None),
        (swap(2, (5.0, 8.0, inf)), {}, None),
        (base, {"min_weight_radius": nan}, None),
        (base, {"bounds": (nan, 0.0, 10.0, 10.0)}, None),
        (base, {"bounds": (0.0, 0.0, nan, 10.0), "stable_hint": (4.0, 4.0)}, None),
        (base, {"stable_hint": (nan, 4.0)}, plain),                                  # falls back to the usual starts
        (base, {"stable_hint": (inf, 4.0)}, plain),
        (base, {"stable_hint": (inf, -inf), "bounds": (0.0, 0.0, 10.0, 10.0)}, ("0x1.01c43f63abb12p+2", "0x1.853e011d931cbp+1")),
        (base, {"stable_hint": [4, 4]}, ("0x1.01c42b25dab3bp+2", "0x1.853e27336c722p+1")),
        # Clipped onto a bound, a start is the bound, its zero's sign included (a hint rounds to -0.0).
        ([(1.0, 5.0, 1.0), (6.0, 5.0, 6.0), (11.0, 5.0, 11.0)], {"stable_hint": (-0.0, 5.0), "bounds": (0.0, 0.0, 12.0, 10.0)},
         ("0x0.0p+0", "0x1.4000000000000p+2")),
        ([(3.0, 3.0, 2.0)] * 4, {}, ("0x1.8000000000000p+1", "0x1.8000000000000p+1")),
        ([(0, 0, 5), (10, 0, 6), (5, 8, 5.5), (2, 7, 4)], {"bounds": (0, 0, 10, 10)}, plain),
        (base[:2], {}, None),
    ]
    import warnings

    for points, kwargs, want in cases:
        with warnings.catch_warnings():
            warnings.simplefilter("ignore")
            fix = sextant.trilaterate(points, **kwargs)
        assert (None if fix is None else tuple(float(v).hex() for v in fix)) == want, (points, kwargs)


def _random_history(rng, n):
    """Newest first with stamps that never rise, as Bermuda keeps it, and a few bad
    samples: an rssi that is no reading, a stamp that is no number."""
    stamp, hist = 1000.0, []
    for _ in range(n):
        rssi = rng.choice([-rng.uniform(40, 95)] * 8 + [127, 0, None, "x", float("nan")])
        hist.append([rssi, rng.choice([stamp] * 30 + [None, "x", float("nan")])])
        stamp -= rng.choice([0.0, 0.25, 0.5, 1.0, 3.0, 12.0])
    return hist


def test_history_columns_match_the_pair_list_on_ordered_histories():
    """The column shortcuts (stop at the window, gaps without a Python loop) change
    no answer on a history in Bermuda's order (newest first, stamps never rise). The
    pair list takes neither shortcut, so it is the yardstick."""
    import random

    rng = random.Random(11)
    for n in (0, 1, 2, 3, 4, 16, 96) * 30:
        hist = _random_history(rng, n)
        age = rng.choice([0.0, 0.3, 4.0, 14.9, 20.0])
        cols, pairs = _columns(hist, age=age), _reading(hist, age=age)
        for window in (0.0, 1.0, 15.0, 60.0):
            for least in (1, 3):
                assert sextant._median_distance(cols, window, least) == sextant._median_distance(pairs, window, least)
        for max_age, factor in ((45.0, 5.0), (45.0, 0.5), (8.0, 5.0), (0, 5.0), (45.0, 0)):
            assert sextant._stale_limit(cols, max_age, factor) == sextant._stale_limit(pairs, max_age, factor)


def test_median_distance_stops_at_the_window_on_columns():
    """Bermuda keeps 96 samples a pair and a 15 s window holds a handful: the
    rest are not read."""
    read = []

    class Counted(tuple):
        def __iter__(self):
            for value in tuple.__iter__(self):
                read.append(value)
                yield value

    hist = [[-60 - i % 5, 100.0 - i] for i in range(96)]
    cols = _columns(hist)
    cols["hist_stamp"] = Counted(cols["hist_stamp"])
    assert sextant._median_distance(cols, 15.0, 3) == sextant._median_distance(_reading(hist), 15.0, 3)
    assert len(read) == 16      # age 1 s: the 15 samples inside the window, and the first one outside it


def test_median_distance_columns_read_past_a_stamp_that_is_no_number():
    """Only a sample really outside the window ends the walk: a NaN stamp is skipped, as before."""
    for bad in (float("nan"), None, "x"):
        hist = [[-60, 100.0], [-61, bad], [-62, 99.0], [-63, 98.0]]
        assert sextant._median_distance(_columns(hist), 15.0, 3) == sextant._median_distance(_reading(hist), 15.0, 3) is not None


def test_stale_limit_columns_fall_back_on_odd_stamps():
    # Uneven gaps over the floor (5 x 2..5 s), so leaving a stamp out moves the median gap.
    base = [[-60, stamp] for stamp in (100.0, 98.0, 95.0, 91.0, 86.0, 84.0, 81.0, 77.0)]
    assert sextant._stale_limit(_columns(base), 45.0, 5.0) == 15.0
    answers = set()
    for bad in (None, "x", "97.0", float("nan"), float("inf"), True):
        for at in (0, 3, 7):
            hist = [list(h) for h in base]
            hist[at][1] = bad
            want = sextant._stale_limit(_reading(hist), 45.0, 5.0)
            assert sextant._stale_limit(_columns(hist), 45.0, 5.0) == want
            answers.add(want)
    assert len(answers) > 2     # the bad stamps did move the answer
    as_lists = _columns(base)
    as_lists["hist_rssi"], as_lists["hist_stamp"] = list(as_lists["hist_rssi"]), list(as_lists["hist_stamp"])
    assert sextant._stale_limit(as_lists, 45.0, 5.0) == sextant._stale_limit(_reading(base), 45.0, 5.0) == 15.0
    for rssi_n, stamp_n in ((8, 5), (5, 8), (2, 8), (8, 2), (3, 3), (8, 0)):   # uneven columns: the shorter one counts
        uneven = _columns(base)
        uneven["hist_rssi"], uneven["hist_stamp"] = uneven["hist_rssi"][:rssi_n], uneven["hist_stamp"][:stamp_n]
        want = sextant._stale_limit(_reading(base[: min(rssi_n, stamp_n)]), 45.0, 5.0)
        assert sextant._stale_limit(uneven, 45.0, 5.0) == want
    assert sextant._stale_limit(_columns([[-60, 100 - 3 * i] for i in range(6)]), 45.0, 5.0) == 15.0   # whole-number stamps


def test_stale_limit_is_never_under_the_floor():
    """update_receiver_radii does not ask for the limit of a reading younger than
    min(max age, floor), because no limit is lower than that."""
    import random

    rng = random.Random(5)
    for n in (0, 1, 2, 3, 5, 16, 96) * 20:
        hist = _random_history(rng, n)
        for max_age in (3.0, 10.0, 45.0):
            for factor in (0.1, 1.0, 5.0, 50.0):
                for reading in (_columns(hist), _reading(hist), None):
                    assert sextant._stale_limit(reading, max_age, factor) >= min(max_age, sextant.STALE_FLOOR_SECS)


def test_median_distance_matches_numpys_median_and_spread():
    """The plain-Python median and MAD give numpy's answers to the last bit."""
    import random

    import numpy as np

    rng = random.Random(7)
    for n in (1, 2, 3, 6, 7, 20, 21):
        hist = [[rng.choice([-1, 1]) * 0 - rng.uniform(40, 95), 100.0 - i] for i in range(n)]
        got = sextant._median_distance(_reading(hist), 60.0, 1)
        samples = [h[0] for h in hist]
        med = float(np.median(samples))
        want = 10.0 ** ((-55.0 - med) / 30.0)
        quality = min(1.0, n / sextant.MEDIAN_TARGET_SAMPLES)
        spread = 1.4826 * float(np.median(np.abs(np.asarray(samples) - med)))
        if spread > sextant.MEDIAN_SPREAD_REF_DB:
            quality *= sextant.MEDIAN_SPREAD_REF_DB / spread
        assert got == (want, quality)


def test_floor_bounds_use_the_cached_room_box():
    from shapely.geometry import Polygon

    zones = [("a", Polygon([(0, 0), (100, 0), (100, 50), (0, 50)]), 1.0, False),
             ("b", Polygon([(120, -10), (200, -10), (200, 40), (120, 40)]), 1.0, True)]
    weighted = [(50.0, 20.0, 1.0, 1.0, 0.0), (210.0, 60.0, 1.0, 1.0, 0.0)]
    cached = sextant._FloorZones(zones)
    assert cached.zone_box == (0.0, -10.0, 200.0, 50.0)
    assert sextant._floor_bounds(weighted, cached) == sextant._floor_bounds(weighted, zones)
    assert sextant._floor_bounds(weighted, []) == (34.0, 4.0, 226.0, 76.0)   # proxies only, 10 % margin
