"""What a calibration add-on gets of the core (api.py): the placed proxies, a round of the ranges between
them, storing and removing corrections, and scoring a set of them."""
import asyncio
import json
import math
import random
import re

import pytest

import sextant
from sextant import api
from sextant import calibration as cal_mod
from sextant import storage as st
from test_calibration_chain import ADDR, POS, _directory, _dump, _hass, _layout, _ranging, run
from test_calibration_target import _FakeBermuda

STATS = {"pairs_used": 20, "error_factor_before": 1.3, "error_factor_after": 1.05}


def _api(tmp_path):
    hass = _hass(tmp_path)                    # r0..r4 on floor "F" at scale 100.0, each with an address
    hass.data["sextant"]["api"] = api.SextantApi(hass)
    return hass, api.get(hass)


def _stored(hass):
    return {r["entity_id"]: r.get("correction") for r in st.get_layout(hass)["floor"][0]["receivers"]}


def _use_dump(monkeypatch):
    async def dump(hass):
        return _dump({s: 1.0 for s in ADDR}, random.Random(1), 1000.0)

    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_ranging", lambda hass, max_age=None: None)
    monkeypatch.setattr(cal_mod, "_dump_devices", dump)


def _samples():
    return {f"{a}|{b}": [math.dist(POS[a], POS[b])] * 10 for a in POS for b in POS if a != b}


def _no_address(got):
    """No proxy's address in this answer, however it is written: with colons, underscores, dashes or none."""
    assert "aaaaaaaaaa" not in re.sub(r"[^0-9a-z]", "", json.dumps(got).lower())


def _every_answer(hass, a, monkeypatch):
    """What each method of the calibration interface answers, on a house with a pin and automatic corrections."""
    _use_dump(monkeypatch)
    raw = {address: 5.0 for address in ADDR.values()}   # a pin keeps its readings by address
    weighted = [(x * 100, y * 100, 500.0, 1.0, 500.0) for x, y in POS.values()]
    sample = {"t": 0, "gain": 1.0, "thing_vec": dict(raw), "raw_vec": dict(raw),
              "floors": {"F": {"weighted": weighted, "bounds": (-100, -100, 1100, 1100), "min_wr": 50.0, "scale": 100.0}}}
    run(st.save_truth(hass, {"marks": [{"id": 1, "entity": "phone", "floor": "F", "x": 300.0, "y": 400.0, "samples": [sample] * 4}], "next_id": 2}))
    factors = dict.fromkeys(ADDR, 0.9)
    answers = {"proxies": a.proxies(), "proxy_ranges": run(a.proxy_ranges()), "selftest": run(a.selftest(_samples())),
               "truth_errors": run(a.truth_errors("F", {"none": {}, "new": factors})),
               "apply_corrections": run(a.apply_corrections("F", factors, auto=True, stats=STATS)),
               "revert_corrections": run(a.revert_corrections("F", reason="none beat them")),
               "reset_corrections": run(a.reset_corrections("F")), "set_auto_flag": run(a.set_auto_flag(True))}
    assert answers["truth_errors"]["marks"] == 1 and len(answers["revert_corrections"]) == 5
    return answers


def test_proxies_says_what_a_run_needs_and_no_address(tmp_path):
    hass, a = _api(tmp_path)
    got = a.proxies()
    assert (got["version"], got["target"], got["auto_calibration"]) == (st.get_layout_version(hass), "sextant", False)
    assert got["floors"]["F"]["scale"] == 100.0 and got["floors"]["F"]["auto"] is False
    assert got["floors"]["F"]["proxies"]["r1"] == {"x": 900.0, "y": 100.0, "height": None, "correction": None, "calibrate": True}
    _no_address(got)


def test_proxies_names_every_placement_and_answers_with_no_layout(tmp_path):
    hass, a = _api(tmp_path)
    layout = _layout()
    layout["floor"][0]["receivers"][0].update(height=2.5, correction=1.2, calibrate=False)
    layout["floor"][0]["receivers"][1]["cords"] = {}
    layout["floor"].insert(0, {"name": "Attic", "receivers": [{"cords": {"x": 1, "y": 1}}]})   # no scale, and no entity_id
    run(st.save_layout(hass, layout))
    got = a.proxies()["floors"]
    assert list(got) == ["Attic", "F"] and got["Attic"] == {"scale": None, "auto": False, "proxies": {}}
    assert got["F"]["proxies"]["r0"] == {"x": 100.0, "y": 100.0, "height": 2.5, "correction": 1.2, "calibrate": False}
    assert got["F"]["proxies"]["r1"]["x"] is None and got["F"]["proxies"]["r1"]["y"] is None

    hass.data["sextant"]["layout"] = []   # a fresh install's
    assert a.proxies() == {"version": st.get_layout_version(hass), "target": "sextant", "auto_calibration": False, "floors": {}}


def test_a_round_is_every_pair_by_slug(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    _use_dump(monkeypatch)
    got = run(a.proxy_ranges())
    assert got["source"] == "dump" and got["matched"] == ["r0", "r1", "r2", "r3", "r4"]
    assert len(got["pairs"]) == 20 and all(len(v) == 1 for v in got["pairs"].values())
    _no_address(got)
    assert all(type(v) is float for values in got["pairs"].values() for v in values)


def test_a_round_from_the_fork_s_ranging_table_is_the_same_pairs(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    bias = {s: 1.0 for s in ADDR}
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_ranging", lambda hass, max_age=None: _ranging(bias, random.Random(1)))
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_directory", lambda hass: _directory())
    monkeypatch.setattr(cal_mod, "_dump_devices", lambda hass: pytest.fail("the dump was asked for"))
    got = run(a.proxy_ranges())
    assert got["source"] == "ranging" and got["matched"] == sorted(ADDR) and len(got["pairs"]) == 20
    _no_address(got)
    _use_dump(monkeypatch)
    assert run(a.proxy_ranges())["pairs"] == got["pairs"]


def test_a_failed_dump_reaches_the_caller(tmp_path, monkeypatch):
    _, a = _api(tmp_path)
    _use_dump(monkeypatch)

    async def slow(hass):
        raise TimeoutError

    monkeypatch.setattr(cal_mod, "_dump_devices", slow)
    with pytest.raises(TimeoutError):
        run(a.proxy_ranges())


def test_apply_stores_factors_and_stamp_and_refuses_a_layout_that_moved_on(tmp_path):
    hass, a = _api(tmp_path)
    v = a.proxies()["version"]
    assert run(a.apply_corrections("F", {"r2": 0.8}, auto=True, stats=STATS, if_version=v)) == {"updated": 1, "restart": [], "stale": False}
    floor = st.get_layout(hass)["floor"][0]
    assert _stored(hass)["r2"] == 0.8
    assert (floor["calibration"]["auto"], floor["calibration"]["pairs_used"], floor["calibration"]["target"]) == (True, 20, "sextant")
    assert a.proxies()["floors"]["F"]["auto"] is True
    assert run(a.apply_corrections("F", {"r2": 0.5}, auto=True, stats=STATS, if_version=v)) == {"updated": 0, "restart": [], "stale": True}
    assert _stored(hass)["r2"] == 0.8


def test_a_version_from_before_a_core_reload_is_refused(tmp_path):
    hass, a = _api(tmp_path)
    v = a.proxies()["version"]
    layout = st.get_layout_for_edit(hass)
    layout["floor"][0]["receivers"][2]["cords"] = {"x": 500.0, "y": 900.0}   # the solve was for another place
    run(st.save_layout(hass, layout))
    run(sextant._reset_runtime_state(hass))   # as reload_code does, and the new code loads the layout
    run(st.load_layout(hass))
    hass.data["sextant"]["api"] = api.SextantApi(hass)
    assert api.get(hass).proxies()["version"] != v
    assert run(api.get(hass).apply_corrections("F", {"r2": 0.5}, auto=True, stats=STATS, if_version=v))["stale"] is True
    assert _stored(hass)["r2"] is None


@pytest.mark.parametrize("bad", [float("nan"), float("inf"), 0, -1.0, "0.8", None, True])
def test_apply_refuses_a_factor_that_is_not_a_positive_number(tmp_path, bad):
    hass, a = _api(tmp_path)
    before, version = st.get_layout_for_edit(hass), st.get_layout_version(hass)
    with pytest.raises(ValueError, match="r2"):
        run(a.apply_corrections("F", {"r1": 0.9, "r2": bad}, auto=True, stats=STATS))
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)


def test_apply_stores_the_factors_it_checked_not_what_they_became_while_it_waited(tmp_path, layout_lock):
    hass, a = _api(tmp_path)
    factors = {"r2": 0.8}

    async def scenario():
        async with layout_lock:   # another writer
            waiting = asyncio.create_task(a.apply_corrections("F", factors, auto=True, stats=STATS))
            await asyncio.sleep(0)
            factors.update(r2=0, r1="1.2")
        return await waiting

    assert run(scenario()) == {"updated": 1, "restart": [], "stale": False}
    assert (_stored(hass)["r1"], _stored(hass)["r2"]) == (None, 0.8)


@pytest.mark.parametrize("over", [
    {"auto": "yes"}, {"auto": 1}, {"auto": None},
    {"stats": {}}, {"stats": None}, {"stats": {**STATS, "more": 1}},
    *({"stats": {**STATS, "pairs_used": bad}} for bad in (-1, 2.0, "20", True, None, [20])),
    *({"stats": {**STATS, key: bad}} for key in ("error_factor_before", "error_factor_after")
      for bad in (float("nan"), float("inf"), "1.0", None, True, 10 ** 400, {})),
    {"factors": {"r2": cal_mod.CORRECTION_MAX + 0.01}}, {"factors": {"r2": 10 ** 400}},
    {"factors": {"r2": cal_mod.CORRECTION_MIN - 0.01}}, {"factors": {"r2": 1e-300}}], ids=repr)
def test_apply_refuses_what_it_would_store_unchecked(tmp_path, over):
    hass, a = _api(tmp_path)
    before, version = st.get_layout_for_edit(hass), st.get_layout_version(hass)
    call = {"factors": {"r2": 0.8}, "auto": True, "stats": STATS, **over}
    with pytest.raises(ValueError):
        run(a.apply_corrections("F", call.pop("factors"), **call))
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)


def test_the_stamp_is_made_of_the_checked_values(tmp_path):
    hass, a = _api(tmp_path)

    class Count(int):
        """As a number type of the add-on's own."""

    run(a.apply_corrections("F", {"r2": cal_mod.CORRECTION_MAX}, auto=True,
                            stats={"pairs_used": Count(20), "error_factor_before": 2, "error_factor_after": 1.05}))
    stamp = st.get_layout(hass)["floor"][0]["calibration"]
    assert [(type(stamp[k]), stamp[k]) for k in STATS] == [(int, 20), (float, 2.0), (float, 1.05)]
    assert stamp["auto"] is True and _stored(hass)["r2"] == cal_mod.CORRECTION_MAX


def test_a_factor_is_stored_as_a_float_of_the_core_s_own_within_the_solve_s_range(tmp_path):
    hass, a = _api(tmp_path)

    class Factor(float):
        """As a number type of the add-on's own."""

    run(a.apply_corrections("F", {"r0": Factor(cal_mod.CORRECTION_MIN), "r1": 1, "r2": cal_mod.CORRECTION_MAX}, auto=True, stats=STATS))
    stored = _stored(hass)
    assert [(type(stored[s]), stored[s]) for s in ("r0", "r1", "r2")] == [
        (float, cal_mod.CORRECTION_MIN), (float, 1.0), (float, cal_mod.CORRECTION_MAX)]


def _auto_corrected(hass, a):
    run(a.apply_corrections("F", dict.fromkeys(ADDR, 0.9), auto=True, stats=STATS))
    return st.get_layout_for_edit(hass), st.get_layout_version(hass)


@pytest.mark.parametrize("over", [
    {"reason": None}, {"reason": {"why": "x"}}, {"reason": "x" * (api.REASON_MAX + 1)},
    {"selftest": [1]}, {"selftest": "x"}, {"selftest": {"none_m": float("nan")}}, {"selftest": {"none_m": object()}},
    {"selftest": {"note": "x" * api.SELFTEST_MAX}}], ids=lambda o: f"{next(iter(o))} {type(next(iter(o.values()))).__name__}")
def test_revert_refuses_what_it_would_store_unchecked(tmp_path, over):
    hass, a = _api(tmp_path)
    before, version = _auto_corrected(hass, a)
    with pytest.raises(ValueError):
        run(a.revert_corrections("F", **{"reason": "none beat them", **over}))
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)


def test_a_revert_takes_out_a_factor_set_by_hand_before_auto_wrote_the_others(tmp_path):
    """Kept behaviour, pinned: the stamp is the floor's, so once auto has written any factor every one on the floor
    is auto's to take out, and the stamp keeps each. The verdict that leads to a revert compared the floor with
    all of them against the floor with none, which is what is then stored."""
    hass, a = _api(tmp_path)
    run(a.apply_corrections("F", {"r0": 1.4}, auto=False, stats=STATS))                 # by hand
    run(a.apply_corrections("F", {"r1": 0.9, "r2": 0.8}, auto=True, stats=STATS))      # r0 not heard this time
    assert _stored(hass)["r0"] == 1.4
    assert run(a.revert_corrections("F", reason="none beat them")) == {"r0": 1.4, "r1": 0.9, "r2": 0.8}
    assert _stored(hass)["r0"] is None and st.get_layout(hass)["floor"][0]["calibration"]["removed"]["r0"] == 1.4


def test_revert_takes_out_only_what_auto_wrote_and_only_once(tmp_path):
    hass, a = _api(tmp_path)
    run(a.apply_corrections("F", dict.fromkeys(ADDR, 0.9), auto=False, stats=STATS))   # set by hand since the add-on scored
    before, version = st.get_layout_for_edit(hass), st.get_layout_version(hass)
    assert run(a.revert_corrections("F", reason="none beat them")) == {}
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)

    before, version = _auto_corrected(hass, a)
    assert run(a.revert_corrections("F", reason="none beat them", if_version=version - 1)) == {}   # the layout moved on
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)
    assert len(run(a.revert_corrections("F", reason="none beat them", if_version=version))) == 5
    before, version = st.get_layout_for_edit(hass), st.get_layout_version(hass)
    assert run(a.revert_corrections("F", reason="again")) == {}
    assert (st.get_layout(hass), st.get_layout_version(hass)) == (before, version)
    assert len(before["floor"][0]["calibration"]["removed"]) == 5


def test_apply_to_bermuda_names_the_proxies_whose_windows_start_over(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    run(st.save_layout(hass, {**_layout(), "tuning": {"calibration_target": "bermuda"}}))
    fake = _FakeBermuda().install(monkeypatch)
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_addresses_by_slug", lambda hass: dict(ADDR))
    assert a.proxies()["target"] == "bermuda"
    # r1's 1.01 is under APPLY_MIN_DB: its offset stays, so its window does too
    got = run(a.apply_corrections("F", {"r2": 0.8, "r1": 1.01}, auto=False, stats=STATS))
    assert got == {"updated": 1, "restart": ["r2"], "stale": False}
    assert fake.writes == [{ADDR["r2"]: round(-30 * math.log10(0.8), 1)}]
    assert _stored(hass)["r2"] is None


def test_the_refusals_keep_their_texts(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    with pytest.raises(ValueError, match='Floor "Loft" no longer exists.'):
        run(a.apply_corrections("Loft", {}, auto=False, stats=STATS))
    for call in (a.revert_corrections("Loft", reason="x"), a.reset_corrections("Loft")):
        with pytest.raises(ValueError, match='No floor named "Loft".'):
            run(call)

    run(st.save_layout(hass, {**_layout(), "tuning": {"calibration_target": "bermuda"}}))
    _FakeBermuda(supported=False).install(monkeypatch)
    with pytest.raises(ValueError, match="rssi_offsets API"):
        run(a.apply_corrections("F", {"r2": 0.8}, auto=False, stats=STATS))

    hass.data["sextant"]["layout"] = []
    for call in (a.apply_corrections("F", {}, auto=False, stats=STATS), a.revert_corrections("F", reason="x"),
                 a.reset_corrections("F"), a.set_auto_flag(True)):
        with pytest.raises(ValueError, match="No Sextant data saved"):
            run(call)


def test_revert_takes_out_what_auto_wrote_and_leaves_a_proxy_that_keeps_its_own(tmp_path):
    hass, a = _api(tmp_path)
    layout = _layout()
    for r in layout["floor"][0]["receivers"]:
        r["correction"] = 0.9
    layout["floor"][0]["receivers"][1].update(calibrate=False, correction=1.2)
    layout["floor"][0]["calibration"] = {"auto": True, "pairs_used": 20}
    run(st.save_layout(hass, layout))
    verdict = {"none_m": 1.0, "current_m": 1.5}
    removed = run(a.revert_corrections("F", reason="none beat them", selftest=verdict))
    assert removed == {"r0": 0.9, "r2": 0.9, "r3": 0.9, "r4": 0.9}
    assert _stored(hass) == {"r0": None, "r1": 1.2, "r2": None, "r3": None, "r4": None}
    removed.clear()   # the add-on's own copies: neither reaches the layout
    verdict.clear()
    stamp = st.get_layout(hass)["floor"][0]["calibration"]
    assert (stamp["auto"], stamp["reverted"], stamp["reason"], stamp["pairs_used"]) == (True, True, "none beat them", 20)
    assert stamp["removed"] == {"r0": 0.9, "r2": 0.9, "r3": 0.9, "r4": 0.9}
    assert stamp["selftest"] == {"none_m": 1.0, "current_m": 1.5}


def test_reset_and_the_auto_flag(tmp_path):
    hass, a = _api(tmp_path)
    run(a.apply_corrections("F", dict.fromkeys(ADDR, 0.9), auto=False, stats=STATS))
    assert run(a.reset_corrections("F")) == 5
    assert set(_stored(hass).values()) == {None} and "calibration" not in st.get_layout(hass)["floor"][0]
    run(a.set_auto_flag(True))
    assert a.proxies()["auto_calibration"] is True
    version = st.get_layout_version(hass)
    run(a.set_auto_flag(True))
    assert st.get_layout_version(hass) == version, "nothing changed, nothing saved"
    run(a.set_auto_flag(False))
    assert a.proxies()["auto_calibration"] is False


def test_no_answer_carries_a_proxy_s_address(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    for name, got in _every_answer(hass, a, monkeypatch).items():
        _no_address({name: got})
    for written in (ADDR["r1"], ADDR["r1"].upper(), ADDR["r1"].replace(":", "_"), ADDR["r1"].replace(":", "")):
        with pytest.raises(AssertionError):   # the check itself: an address in any of these forms fails it
            _no_address({"floors": {"F": {"proxies": {written: {}}}}})


def test_scoring_is_the_core_s_own_functions(tmp_path):
    hass, a = _api(tmp_path)
    layout = _layout()
    other = {**layout["floor"][0], "name": "G", "receivers": [
        {**r, "entity_id": f"g{r['entity_id'][1:]}", "address": f"bb{r['address'][2:]}"} for r in layout["floor"][0]["receivers"]]}
    run(st.save_layout(hass, {**layout, "floor": [layout["floor"][0], other]}))
    samples = _samples()
    samples.update({pair.replace("r", "g"): ranges for pair, ranges in _samples().items()})
    got = run(a.selftest(samples, {"r2": 0.8}, ["F"]))
    assert got == sextant.run_selftest(hass, samples, {"r2": 0.8}, {"F"})
    assert got["counts"] == {"placed": 5, "solved": 5, "unsolved": 0} and {r["floor"] for r in got["receivers"]} == {"F"}
    assert run(a.selftest(samples))["counts"]["solved"] == 10, "the other floor is solvable, and was left out"
    assert got != run(a.selftest(samples, None, ["F"]))

    candidates = {"none": {s: 1.0 for s in ADDR}, "new": {"r2": 0.5}}
    assert run(a.truth_errors("F", candidates)) is None
    at = (3, 4)   # metres
    raw = {ADDR[s]: math.dist(at, p) for s, p in POS.items()}   # a pin keeps its readings by address
    weighted = [(x * 100, y * 100, raw[ADDR[s]] * 100, 1.0, raw[ADDR[s]] * 100) for s, (x, y) in POS.items()]
    sample = {"t": 0, "gain": 1.0, "thing_vec": dict(raw), "raw_vec": dict(raw),
              "floors": {"F": {"weighted": weighted, "bounds": (-100, -100, 1100, 1100), "min_wr": 50.0, "scale": 100.0}}}
    pin = {"id": 1, "entity": "phone", "floor": "F", "x": 300.0, "y": 400.0, "samples": [sample] * 4}
    run(st.save_truth(hass, {"marks": [pin, {**pin, "id": 2, "floor": "G"}], "next_id": 3}))
    got = run(a.truth_errors("F", candidates))
    assert got == sextant.truth_errors_by_corrections(st.get_layout(hass), [pin], "F", candidates)
    assert got["marks"] == 1 and got["none_m"] < got["new_m"]
    assert run(a.truth_errors("Loft", candidates)) is None


def test_no_method_carries_a_secret_device_id(tmp_path, monkeypatch):
    hass, a = _api(tmp_path)
    secret = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
    run(st.save_layout(hass, {**_layout(), "thing_ids": {"socks": secret}}))
    for name, got in _every_answer(hass, a, monkeypatch).items():
        assert secret not in json.dumps(got) and "thing_ids" not in json.dumps(got), name
