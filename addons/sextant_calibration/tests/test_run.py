"""The heart of a run (calibration.py): the window of samples, a round through the core's interface, and the solve."""
import asyncio
import json
import math
import random
import time
from collections import deque
from pathlib import Path

import pytest

import sextant.api
import sextant.bermuda_source
from house import ADDR, POS, dump, house
from sextant import calibration as core_cal
from sextant import storage as st
from sextant_calibration import calibration, solver_numpy

run = asyncio.run
# What the core's own calibration answered to the same input, taken down before it left the core (Sextant 2026.12.25.4).
CORE = json.loads((Path(__file__).parent / "core_results.json").read_text(encoding="utf-8"))


def plain(value):
    """As JSON makes it, to set against CORE."""
    return json.loads(json.dumps(value))
HONEST = dict.fromkeys(ADDR, 1.0)


def _bermuda_dumps(monkeypatch, rounds):
    """The core gets these from Bermuda's dump_devices, one a round; an exception is raised."""
    feed = iter(rounds)

    async def next_dump(hass):
        devices = next(feed)
        if isinstance(devices, Exception):
            raise devices
        return devices

    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_ranging", lambda hass, max_age=None: None)
    monkeypatch.setattr(core_cal, "_dump_devices", next_dump)


def _change_layout(hass, change):
    layout = st.get_layout_for_edit(hass)
    change(layout["floor"])
    run(st.save_layout(hass, layout))


def test_the_add_on_solves_what_the_core_solves_from_the_same_rounds(tmp_path, monkeypatch):
    hass = house(tmp_path)
    rng, bias = random.Random(3), {**HONEST, "r2": 1.3}
    rounds = [dump(bias, rng, 1000.0 + k) for k in range(12)]
    # The core's own ingest, which it keeps, on the same dumps.
    theirs = {"samples": {}, "receivers": core_cal._build_receiver_map(st.get_layout(hass), "F"), "all_placed_slugs": set(ADDR)}
    for devices in rounds:
        core_cal._ingest_dump(theirs, devices)
    _bermuda_dumps(monkeypatch, rounds)
    mine = calibration.get_state(hass)
    mine["receivers"] = calibration.receiver_map(sextant.api.get(hass).proxies(), "F")
    for _ in rounds:
        assert run(calibration.round_once(hass, mine)) == "dump"
    a, b = calibration.solve(calibration.solve_snapshot(mine), "F"), CORE["solve"]
    assert a["pairs_used"] == b["pairs_used"] == 20 and a["receivers"] == pytest.approx(b["receivers"])
    assert plain({**a, "solved_at": None}) == b
    assert set(mine["matched_placed"]) == set(ADDR)
    assert mine["sample_source"] == "dump"
    assert calibration.window(hass) == {pair: list(values) for pair, values in theirs["samples"].items()}


def test_the_state_starts_with_the_core_s_keys(tmp_path):
    hass = house(tmp_path)
    assert calibration.get_state(hass) == CORE["state"]
    assert calibration.get_state(hass) is hass.data["sextant_calibration"]


def test_a_round_while_the_core_reloads_is_skipped_not_failed(tmp_path):
    hass = house(tmp_path)
    cal = calibration.get_state(hass)
    hass.data["sextant"].pop("api")
    before = dict(cal)
    assert run(calibration.round_once(hass, cal)) is None and cal["samples"] == {} and cal["error"] is None
    assert cal == before


def test_the_receiver_map_is_the_core_s_without_the_identities(tmp_path):
    hass = house(tmp_path)

    def change(floors):
        recs = floors[0]["receivers"]
        recs[0]["height"], recs[1]["calibrate"], recs[2]["cords"] = 2.2, False, {}
        floors.append({"name": "G", "scale": 50.0, "receivers": [{"entity_id": "g0", "cords": {"x": 0, "y": 0}}]})
        floors.append({"name": "No scale", "receivers": [{"entity_id": "n0", "cords": {"x": 0, "y": 0}}]})
    _change_layout(hass, change)
    proxies = sextant.api.get(hass).proxies()
    for floor, slugs in ((None, {"r0", "r3", "r4", "g0"}), (" f ", {"r0", "r3", "r4"}), ("G", {"g0"})):
        theirs = core_cal._build_receiver_map(st.get_layout(hass), floor)
        mine = calibration.receiver_map(proxies, floor)
        assert set(mine) == slugs
        assert mine == {s: {k: v for k, v in r.items() if k not in ("address", "uid")} for s, r in theirs.items()}


def test_a_manual_window_holds_only_its_floor_s_pairs(tmp_path, monkeypatch):
    hass = house(tmp_path)
    for i in range(2):
        monkeypatch.setitem(ADDR, f"g{i}", f"bb:bb:bb:bb:bb:{i:02x}")
        monkeypatch.setitem(POS, f"g{i}", (3 + 4 * i, 5))
    _change_layout(hass, lambda floors: floors.append({"name": "G", "scale": 100.0, "receivers": [
        {"entity_id": s, "address": ADDR[s], "cords": {"x": POS[s][0] * 100, "y": POS[s][1] * 100}} for s in ("g0", "g1")]}))
    devices = dump(dict.fromkeys(ADDR, 1.0), random.Random(1), 1000.0)
    _bermuda_dumps(monkeypatch, [devices, devices])
    proxies = sextant.api.get(hass).proxies()
    cal = calibration.get_state(hass)
    cal["receivers"] = calibration.receiver_map(proxies, "F")
    run(calibration.round_once(hass, cal))
    assert len(cal["samples"]) == 20 and not any("g" in pair for pair in cal["samples"])
    assert set(cal["matched_placed"]) == {"r0", "r1", "r2", "r3", "r4"}
    cal["receivers"] = calibration.receiver_map(proxies)   # every floor: the pairs of G are there to be had
    run(calibration.round_once(hass, cal))
    assert "g0|g1" in cal["samples"]


def test_a_proxy_out_of_calibration_is_in_no_pair(tmp_path, monkeypatch):
    hass = house(tmp_path)
    _change_layout(hass, lambda floors: floors[0]["receivers"][4].update(calibrate=False))
    _bermuda_dumps(monkeypatch, [dump(HONEST, random.Random(1), 1000.0)])
    cal = calibration.get_state(hass)
    cal["receivers"] = calibration.receiver_map(sextant.api.get(hass).proxies())
    run(calibration.round_once(hass, cal))
    assert len(cal["samples"]) == 12 and not any("r4" in pair for pair in cal["samples"])


def test_a_failed_round_is_paced_as_a_dump(tmp_path, monkeypatch):
    hass = house(tmp_path)
    _bermuda_dumps(monkeypatch, [TimeoutError("no answer")])
    cal = calibration.get_state(hass)
    cal["receivers"] = calibration.receiver_map(sextant.api.get(hass).proxies())
    with pytest.raises(TimeoutError, match="no answer"):
        run(calibration.round_once(hass, cal))
    assert cal["sample_attempt"] == "dump" and cal["samples"] == {}

    # Bermuda's own table is there again: the next round is paced as one of those.
    r0, r1 = ADDR["r0"], ADDR["r1"]
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_ranging",
                        lambda hass, max_age=None: {"scanners": {r0: {r1: {"age": 1.0, "distance_raw": 8.5}}}})
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_directory",
                        lambda hass: {r0: {"name": "Proxy r0"}, r1: {"name": "Proxy r1"}})
    assert run(calibration.round_once(hass, cal)) == "ranging"
    assert cal["sample_attempt"] == cal["sample_source"] == "ranging"
    assert calibration.window(hass) == {"r0|r1": [8.5]} and set(cal["matched_placed"]) == {"r0", "r1"}


def test_the_window_survives_a_restart_in_the_same_file(tmp_path):
    hass = house(tmp_path)
    run(calibration.save(hass))   # no state: nothing is written over the file
    assert "sextant_calibration_state" not in hass._store_backing
    cal = calibration.get_state(hass)
    cal["samples"]["r0|r1"] = calibration.SampleWindow(range(150))
    cal["results"], cal["applied"] = {"F": {"pairs_used": 20}}, {"F": {"r2": 0.8}}
    run(calibration.save(hass))
    assert len(hass._store_backing["sextant_calibration_state"]["samples"]["r0|r1"]) == 100
    del hass.data["sextant_calibration"]
    run(calibration.restore(hass))
    cal = calibration.get_state(hass)
    assert isinstance(cal["samples"]["r0|r1"], calibration.SampleWindow)
    assert calibration.window(hass) == {"r0|r1": [float(i) for i in range(50, 150)]}
    assert cal["results"] == {"F": {"pairs_used": 20}} and cal["applied"] == {"F": {"r2": 0.8}}


def test_it_starts_with_the_window_the_core_saved(tmp_path):
    hass = house(tmp_path)
    hass._store_backing["sextant_calibration_state"] = {**CORE["saved"], "saved_at": time.time()}
    run(calibration.restore(hass))
    assert calibration.window(hass) == {"r0|r1": [8.1, 8.2]}


def test_an_old_or_unreadable_file_and_a_failed_save_do_no_harm(tmp_path, monkeypatch, caplog):
    hass = house(tmp_path)
    hass._store_backing["sextant_calibration_state"] = {"saved_at": 0, "results": {"F": {}}, "samples": {"r0|r1": [8.1]}}
    run(calibration.restore(hass))
    assert calibration.window(hass) == {} and calibration.get_state(hass)["results"] == {"F": {}}
    hass._store_raise_on_load.add("sextant_calibration_state")
    run(calibration.restore(hass))
    assert "starting cold" in caplog.text
    calibration.get_state(hass)["results"] = {"F": {"matrix": object()}}   # not JSON
    run(calibration.save(hass))
    assert "Could not persist calibration state" in caplog.text


# Ported from the core's tests/test_calibration_chain.py and tests/test_calibration_target.py.

def test_solve_refuses_too_little_data(tmp_path, monkeypatch):
    hass = house(tmp_path)
    _bermuda_dumps(monkeypatch, [dump(HONEST, random.Random(1), 1000.0)])   # one sample per pair
    cal = calibration.get_state(hass)
    cal["receivers"] = calibration.receiver_map(sextant.api.get(hass).proxies(), "F")
    run(calibration.round_once(hass, cal))
    with pytest.raises(ValueError, match="Only 0 usable proxy pairs"):
        calibration.solve(calibration.solve_snapshot(cal), "F")
    with pytest.raises(ValueError, match="Only 0 usable proxy pairs"):
        run(calibration._solve_judged(hass, cal, "F"))


def test_true_distance_is_3d_only_when_both_heights_are_known():
    cal = {"receivers": {
        "a": {"x": 0.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": 0.3},
        "b": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": 2.2},
        "c": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": None},
        "d": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "Other", "height": 2.2},
    }}
    assert calibration._true_distance_m(cal, "a", "b") == pytest.approx(math.hypot(3.0, 1.9))
    assert calibration._true_distance_m(cal, "a", "c") == pytest.approx(3.0)
    assert calibration._true_distance_m(cal, "a", "d") is None


def test_split_holdout_keeps_the_newest_third_out_of_the_fit():
    fit, held = calibration.split_holdout({"a|b": list(range(30)), "a|c": list(range(7))})
    assert fit["a|b"] == list(range(17)) and held["a|b"] == list(range(20, 30))   # three dropped between
    # Too short to split: both sides get the whole window, as before.
    assert fit["a|c"] == held["a|c"] == list(range(7))


def test_sample_window_is_bounded_packed_and_listable():
    w = calibration.SampleWindow(maxlen=3)
    assert len(w) == 0 and list(w) == []
    for v in (1.0, 2.5, 3.0, 4.0):
        w.append(v)
    assert list(w) == [2.5, 3.0, 4.0]  # oldest dropped at the cap
    assert len(w) == 3 and w[-1] == 4.0 and list(w[-2:]) == [3.0, 4.0]
    assert w.maxlen == 3 and "SampleWindow" in repr(w)
    assert calibration.SampleWindow([0.1, 0.2]).__len__() == 2 and list(calibration.SampleWindow([0.1, 0.2])) == [0.1, 0.2]
    over = calibration.SampleWindow(range(1000))
    assert len(over) == calibration.SAMPLES_MAXLEN and over[0] == 1000 - calibration.SAMPLES_MAXLEN
    assert w._buf.itemsize == 8  # packed doubles, not float objects


def test_calibration_solve_matches_scipy_without_needing_it():
    """The receiver-correction solve now runs on solver_numpy; against a
    synthetic house it must land on the same corrections scipy found."""

    rng = random.Random(7)
    # Eight receivers on a 12 m square, 100 px/m; receiver r2 reads 30% long,
    # r5 reads 15% short, the rest are honest; a little noise on every pair.
    slugs = [f"r{i}" for i in range(8)]
    pos = {s: (rng.uniform(0, 12), rng.uniform(0, 12)) for s in slugs}
    bias = {s: 1.0 for s in slugs}
    bias["r2"], bias["r5"] = 1.3, 0.85
    receivers = {s: {"x": x * 100, "y": y * 100, "scale": 100.0, "floor": "F", "height": None,
                     "address": None, "uid": None} for s, (x, y) in pos.items()}
    samples = {}
    for tx in slugs:
        for rx in slugs:
            if tx == rx:
                continue
            true = math.hypot(pos[tx][0] - pos[rx][0], pos[tx][1] - pos[rx][1])
            dq = deque(maxlen=50)
            for _ in range(12):
                dq.append(true * bias[rx] * rng.uniform(0.95, 1.05))
            samples[f"{tx}|{rx}"] = dq
    cal = {"receivers": receivers, "samples": samples, "all_placed_slugs": set(slugs)}
    result = calibration.solve(cal, "F")
    corr = result["receivers"]
    # The long-reading receiver gets a factor below 1, the short one above.
    assert corr["r2"] < 0.9 and corr["r5"] > 1.05
    honest = [corr[s] for s in slugs if s not in ("r2", "r5")]
    assert max(honest) - min(honest) < 0.12
    # Same problem through scipy, when it happens to be installed: same answer.
    scipy_opt = pytest.importorskip("scipy.optimize")

    def via_scipy(fun, x0, bounds, **_kw):
        fit = scipy_opt.least_squares(fun, x0, bounds=bounds)
        return solver_numpy.SolverResult(x=fit.x, success=True, nfev=fit.nfev, cost=fit.cost)

    original = calibration.least_squares_bounded
    calibration.least_squares_bounded = via_scipy
    try:
        ref_result = calibration.solve(cal, "F")
        ref = ref_result["receivers"]
    finally:
        calibration.least_squares_bounded = original
    for s in slugs:
        assert abs(corr[s] - ref[s]) < 0.02, (s, corr[s], ref[s])
