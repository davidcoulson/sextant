"""Judging a solve, auto mode and the actions (calibration.py), on the core's real interface."""
import asyncio
import copy
import types

import pytest

import sextant.api
import sextant.bermuda_source
from house import ADDR, house, rounds, sampled
from sextant import calibration as core_cal
from sextant import storage as st
from sextant_calibration import calibration

run = asyncio.run
NONE_IN_PLACE = {"none_m": 2.0, "current_m": None, "new_m": 1.5, "solved": 5, "current_auto": False}


def _floor(hass, index=0):
    return st.get_layout(hass)["floor"][index]


def _corrections(hass, index=0):
    return {r["entity_id"]: r.get("correction") for r in _floor(hass, index)["receivers"]}


def _change(hass, change):
    layout = st.get_layout_for_edit(hass)
    change(layout)
    run(st.save_layout(hass, layout))


def _says(monkeypatch, verdict, seen=None):
    """The judge answers this verdict; ``seen`` gets the samples it was handed."""
    async def fake(hass, proxies, floor, result, samples):
        if seen is not None:
            seen.update(samples)
        return dict(verdict)
    monkeypatch.setattr(calibration, "judge", fake)


def _no_tasks(hass):
    """Runs are started but never run."""
    hass.async_create_task = lambda coro: coro.close()
    hass.async_create_background_task = lambda coro, name: coro.close()


def _background(hass):
    """Runs are real tasks; the names they were given."""
    names = []

    def create(coro, name):
        names.append(name)
        return asyncio.get_running_loop().create_task(coro)
    hass.async_create_background_task = create
    return names


def _clock(monkeypatch, module=calibration):
    """time.time() moves only when a loop sleeps: the seconds slept."""
    now, slept, real_sleep = [1_000_000.0], [], asyncio.sleep

    async def sleep(seconds):
        slept.append(seconds)
        now[0] += seconds
        await real_sleep(0)
    monkeypatch.setattr(module, "time", types.SimpleNamespace(time=lambda: now[0]))
    monkeypatch.setattr(module, "asyncio", types.SimpleNamespace(**{**vars(asyncio), "sleep": sleep}))
    return slept


def _saves(hass):
    return [key for key, _data in hass._store_saves].count("sextant_calibration_state")


def _appliable(cal):
    return calibration.status(cal)["appliable"]


def _bermuda(monkeypatch):
    """Offsets go to a Bermuda that takes them: each push."""
    pushes = []
    monkeypatch.setattr(sextant.bermuda_source, "async_get_rssi_offsets", lambda hass: {"attenuation": 3.0, "offsets": {}})
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_addresses_by_slug", lambda hass: ADDR)
    monkeypatch.setattr(sextant.bermuda_source, "async_set_rssi_offsets", lambda hass, offsets: pushes.append(dict(offsets)))
    return pushes


SOLVE = {"action": "solve", "floor": "F"}


# --- a result is applied once ---------------------------------------------------

def test_a_result_is_pushed_to_bermuda_once(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch, target="bermuda")
    pushes = _bermuda(monkeypatch)
    run(calibration.action(hass, SOLVE))
    assert _appliable(cal) == ["F"]

    async def two_clicks():
        return await asyncio.gather(calibration.apply(hass, "F"), calibration.apply(hass, " f "), return_exceptions=True)
    first, second = run(two_clicks())
    assert first > 0 and "solve again" in str(second)
    with pytest.raises(ValueError, match="applied already.*solve again"):
        run(calibration.action(hass, {"action": "apply", "floor": "F"}))
    assert len(pushes) == 1 and _appliable(cal) == [] and "F" in cal["results"]   # still shown


def test_what_auto_applied_is_not_offered_again_and_what_it_held_back_is(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _says(monkeypatch, {**NONE_IN_PLACE, "new_m": 2.4})
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "hold" and _appliable(cal) == ["F"]   # "Apply anyway" is the user's
    _says(monkeypatch, NONE_IN_PLACE)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "apply" and _appliable(cal) == []
    before = _floor(hass)["calibration"]["applied_at"]
    with pytest.raises(ValueError, match="solve again"):
        run(calibration.apply(hass, "F"))
    assert _floor(hass)["calibration"]["applied_at"] == before


def test_a_manual_apply_is_refused_when_the_layout_moved_on_when_it_was_refused_and_after_a_restart(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    run(calibration.action(hass, SOLVE))
    _change(hass, lambda layout: layout["floor"][0]["receivers"][0]["cords"].update(x=150))
    with pytest.raises(ValueError, match="layout changed.*solve again"):
        run(calibration.apply(hass, "F"))
    assert set(_corrections(hass).values()) == {None} and cal["applied"] == {} and _appliable(cal) == []

    run(calibration.action(hass, SOLVE))
    with monkeypatch.context() as patch:
        async def refuse(floor, factors, **kw):
            raise ValueError("not these")
        patch.setattr(sextant.api.get(hass), "apply_corrections", refuse)
        with pytest.raises(ValueError, match="not these"):
            run(calibration.apply(hass, "F"))
    assert _appliable(cal) == []

    run(calibration.action(hass, SOLVE))
    run(calibration.save(hass))
    hass.data.pop("sextant_calibration")
    again = calibration.get_state(hass)
    run(calibration.restore(hass))
    assert "F" in again["results"] and _appliable(again) == []
    with pytest.raises(ValueError, match="solve again"):
        run(calibration.apply(hass, "F"))
    assert set(_corrections(hass).values()) == {None}


# --- auto ---------------------------------------------------------------------

def test_auto_holds_when_the_layout_moved_on_during_the_solve(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    a = sextant.api.get(hass)

    async def verdict_after_a_save(samples, corrections=None, floors=None):
        layout = st.get_layout_for_edit(hass)
        layout["floor"][0]["receivers"][0]["cords"]["x"] += 50          # the editor moved r0
        await st.save_layout(hass, layout)
        return {"receivers": [{"error_m": e} for e in ((0.2, 0.2, 0.2) if corrections and corrections.get("r2", 1.0) < 0.95 else (1.0, 1.0, 1.0))]}
    monkeypatch.setattr(a, "selftest", verdict_after_a_save)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "hold" and "layout changed" in cal["auto_decisions"]["F"]["reason"]
    assert all("correction" not in r for r in st.get_layout(hass)["floor"][0]["receivers"])
    assert cal["applied"] == {} and _appliable(cal) == []   # nor by hand: it was solved for a layout that is gone


def test_windows_of_proxies_pushed_to_bermuda_start_over(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch, target="bermuda")

    async def pushed(floor, factors, **kw):
        return {"updated": 1, "restart": ["r2"], "stale": False}
    monkeypatch.setattr(sextant.api.get(hass), "apply_corrections", pushed)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert not [k for k in cal["samples"] if k.endswith("|r2")] and len(cal["samples"]) == 16


def test_a_manual_apply_to_bermuda_starts_those_windows_over_too(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch, target="bermuda")
    written = {}
    monkeypatch.setattr(sextant.bermuda_source, "async_get_rssi_offsets", lambda hass: {"attenuation": 3.0, "offsets": {}})
    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_addresses_by_slug", lambda hass: ADDR)
    monkeypatch.setattr(sextant.bermuda_source, "async_set_rssi_offsets", lambda hass, offsets: written.update(offsets))
    run(calibration.action(hass, {"action": "solve", "floor": "F"}))
    assert "selftest" not in cal["results"]["F"]   # offsets that live in Bermuda cannot be judged
    updated = run(calibration.apply(hass, "F"))
    restarted = {slug for slug, address in ADDR.items() if address in written}
    assert updated == len(written) and "r2" in restarted
    assert {k.rpartition("|")[2] for k in cal["samples"]} == set(ADDR) - restarted


def test_auto_leaves_a_small_residual_in_bermuda_alone(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch, target="bermuda")
    cal["applied"]["F"] = {"r2": 0.8}

    async def near_one(hass, cal, floor, snap=None):
        return {"floor": floor, "solved_at": "now", "receivers": dict.fromkeys(ADDR, 1.005)}
    monkeypatch.setattr(calibration, "async_solve", near_one)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["reason"] == "residual within 1 %" and len(cal["samples"]) == 20


def test_auto_applies_only_what_the_self_test_confirms(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    worse = {**NONE_IN_PLACE, "new_m": 2.4}
    _says(monkeypatch, worse)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert set(_corrections(hass).values()) == {None}
    assert cal["auto_decisions"]["F"]["action"] == "hold" and "F" not in cal["applied"]
    assert cal["results"]["F"]["selftest"] == worse
    _says(monkeypatch, {**NONE_IN_PLACE, "new_m": 1.7})
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "apply"
    assert _corrections(hass)["r2"] < 0.9 and _floor(hass)["calibration"]["auto"] is True
    assert cal["applied"]["F"] == cal["results"]["F"]["receivers"] == _corrections(hass)
    # The same solve again: nothing to judge.
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["reason"] == "no factor moved more than 1 %"


def _applied_by_auto(hass, cal, monkeypatch):
    """Auto has applied; its next solve will differ, and the self-test now prefers no corrections."""
    _says(monkeypatch, NONE_IN_PLACE)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "apply"
    _says(monkeypatch, {"none_m": 1.2, "current_m": 1.5, "new_m": 1.6, "solved": 5, "current_auto": True})
    cal["applied"]["F"] = {k: v * 1.5 for k, v in cal["applied"]["F"].items()}  # make the new solve differ by >1 %


def test_auto_takes_its_own_corrections_out_when_none_beats_them(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _applied_by_auto(hass, cal, monkeypatch)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["auto_decisions"]["F"]["action"] == "revert" and "F" not in cal["applied"]
    stamp = _floor(hass)["calibration"]
    assert set(_corrections(hass).values()) == {None} and stamp["reverted"] is True
    # The stamp says why and keeps what was taken out.
    assert "no corrections beat" in stamp["reason"] and stamp["selftest"]["none_m"] < stamp["selftest"]["current_m"] and stamp["removed"]


@pytest.mark.parametrize("meanwhile", ["the layout moved on", "taken out before"])
def test_auto_holds_when_nothing_was_taken_out(tmp_path, monkeypatch, meanwhile):
    hass, cal = sampled(tmp_path, monkeypatch)
    _applied_by_auto(hass, cal, monkeypatch)
    if meanwhile == "taken out before":
        _change(hass, lambda layout: layout["floor"][0]["calibration"].update(reverted=True))   # and typed in again since
        reason = "not automatic"
    else:
        verdict = calibration.judge

        async def and_a_save(*args):
            layout = st.get_layout_for_edit(hass)
            layout["floor"][0]["receivers"][0]["cords"]["x"] += 50
            await st.save_layout(hass, layout)
            return await verdict(*args)
        monkeypatch.setattr(calibration, "judge", and_a_save)
        reason = "layout changed"
    run(calibration.auto_solve_and_apply(hass, cal))
    decision = cal["auto_decisions"]["F"]
    assert decision["action"] == "hold" and reason in decision["reason"]
    assert _corrections(hass)["r2"] < 0.9 and "F" in cal["applied"]


def test_auto_judges_on_readings_the_fit_never_saw(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    for pair, values in cal["samples"].items():   # 15 in each window, no two alike
        cal["samples"][pair] = calibration.SampleWindow([*values, *[v + 0.001 * (k + 1) for k, v in enumerate(list(values)[:3])]])
    fitted, seen, solve = {}, {}, calibration.solve

    def fit(snap, floor):   # what the executor is handed
        fitted.update(snap["samples"])
        return solve(snap, floor)
    monkeypatch.setattr(calibration, "solve", fit)
    _says(monkeypatch, {**NONE_IN_PLACE, "new_m": 2.4}, seen)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert set(fitted) == set(seen) == set(cal["samples"]) and len(seen) == 20
    for pair, values in cal["samples"].items():
        window = list(values)
        assert len(set(window)) == 15
        # The oldest seven to the fit, the newest five to the judge, and the three between them to neither.
        assert fitted[pair] == window[:7] and seen[pair] == window[-5:]
        assert not set(fitted[pair]) & set(seen[pair])
    assert {row["samples"] for row in cal["results"]["F"]["matrix"]} == {7}


def test_auto_decision_rules():
    fit_ok = {"error_factor_before": 1.4, "error_factor_after": 1.3}
    fit_bad = {"error_factor_before": 1.4, "error_factor_after": 1.5}

    def decide(judge, result):
        assert calibration.auto_decision(judge, result) == core_cal._auto_decision(judge, result)
        return calibration.auto_decision(judge, result)[0]
    assert decide(None, fit_ok) == "apply"
    assert decide(None, fit_bad) == "hold"
    # Nothing in place: apply when the new set beats none by the margin.
    assert decide({**NONE_IN_PLACE, "new_m": 1.8}, fit_bad) == "apply"
    assert decide({**NONE_IN_PLACE, "new_m": 1.99}, fit_ok) == "hold"
    # Corrections in place: the new set must beat them, not just none.
    in_place = {"none_m": 2.0, "current_m": 1.5, "solved": 5, "current_auto": True}
    assert decide({**in_place, "new_m": 1.6}, fit_ok) == "hold"
    assert decide({**in_place, "new_m": 1.4}, fit_ok) == "apply"
    # Auto's own corrections are taken out when none beats them; a person's are not touched.
    beaten = {"none_m": 1.5, "current_m": 2.0, "new_m": 2.1, "solved": 5}
    assert decide({**beaten, "current_auto": True}, fit_ok) == "revert"
    assert decide({**beaten, "current_auto": False}, fit_ok) == "hold"
    for truth in (None, {"marks": 3, "none_m": 1.0, "new_m": 0.8}, {"marks": 3, "none_m": 1.0, "current_m": 0.9, "new_m": 0.8}):
        assert calibration._truth_note({"truth": truth}) == core_cal._truth_note({"truth": truth})


def test_auto_writes_again_what_the_layout_lost(tmp_path, monkeypatch):
    """An older copy of the layout saved over auto's corrections: the next solve writes them again instead of
    concluding that nothing moved."""
    hass, cal = sampled(tmp_path, monkeypatch)
    run(calibration.auto_solve_and_apply(hass, cal))
    first = _corrections(hass)
    assert first["r2"] < 0.9 and cal["applied"]["F"] == cal["results"]["F"]["receivers"]
    _change(hass, lambda layout: [r.pop("correction", None) for r in layout["floor"][0]["receivers"]])
    run(calibration.auto_solve_and_apply(hass, cal))
    assert _corrections(hass)["r2"] == pytest.approx(first["r2"], abs=0.05)


def _two_floors(hass, cal):
    """A second floor G, a copy of F with its own proxies and windows."""
    def add(layout):
        first = layout["floor"][0]
        layout["floor"].append({**first, "name": "G", "receivers": [
            {"entity_id": r["entity_id"].replace("r", "g"), "cords": dict(r["cords"])} for r in first["receivers"]]})
    _change(hass, add)
    cal["samples"].update({pair.replace("r", "g"): calibration.SampleWindow(values) for pair, values in cal["samples"].items()})


def test_auto_applies_every_floor_of_one_cycle(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _two_floors(hass, cal)
    _says(monkeypatch, NONE_IN_PLACE)
    run(calibration.auto_solve_and_apply(hass, cal))   # the first apply moves the layout's version on
    assert {f: d["action"] for f, d in cal["auto_decisions"].items()} == {"F": "apply", "G": "apply"}
    assert _corrections(hass)["r2"] < 0.9 and _corrections(hass, 1)["g2"] < 0.9


def test_auto_goes_on_with_the_next_floor_after_a_refusal(tmp_path, monkeypatch, caplog):
    hass, cal = sampled(tmp_path, monkeypatch)
    _two_floors(hass, cal)
    _says(monkeypatch, NONE_IN_PLACE)
    api = sextant.api.get(hass)
    write = api.apply_corrections

    async def refuses_f(floor, factors, **kw):
        if floor == "F":
            raise ValueError("not this one")
        return await write(floor, factors, **kw)
    monkeypatch.setattr(api, "apply_corrections", refuses_f)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert set(cal["applied"]) == {"G"} and "Auto-calibration could not apply for F: not this one" in caplog.text
    assert (cal["auto_decisions"]["F"]["action"], cal["auto_decisions"]["F"]["reason"]) == ("hold", "not this one")
    assert cal["auto_decisions"]["G"]["action"] == "apply"


@pytest.mark.parametrize("refusal", ["not this one", "Sextant is not running. Try again in a moment."])
def test_a_refused_revert_is_a_hold(tmp_path, monkeypatch, refusal):
    hass, cal = sampled(tmp_path, monkeypatch)
    _applied_by_auto(hass, cal, monkeypatch)
    if refusal == "not this one":
        async def refuses(floor, **kw):
            raise ValueError(refusal)
        monkeypatch.setattr(sextant.api.get(hass), "revert_corrections", refuses)
    else:
        verdict = calibration.judge

        async def and_the_core_leaves(*args):
            hass.data["sextant"].pop("api")
            return await verdict(*args)
        monkeypatch.setattr(calibration, "judge", and_the_core_leaves)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert (cal["auto_decisions"]["F"]["action"], cal["auto_decisions"]["F"]["reason"]) == ("hold", refusal)
    assert _corrections(hass)["r2"] < 0.9 and "F" in cal["applied"]


def test_auto_leaves_the_corrections_of_proxies_out_of_calibration(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)

    def only_r4s(layout):
        layout["floor"][0]["receivers"][4].update(correction=0.7, calibrate=False)
        layout["floor"][0]["calibration"] = {"auto": True}
    _change(hass, only_r4s)
    _says(monkeypatch, {"none_m": 1.2, "current_m": 1.5, "new_m": 1.6, "solved": 5, "current_auto": True})
    run(calibration.auto_solve_and_apply(hass, cal))
    decision = cal["auto_decisions"]["F"]
    assert (decision["action"], decision["reason"]) == ("hold", "only proxies left out of calibration have corrections")
    assert _corrections(hass)["r4"] == 0.7 and _floor(hass)["calibration"] == {"auto": True}


def test_auto_does_nothing_while_the_core_is_away_and_solves_after_a_failed_round(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    api = hass.data["sextant"].pop("api")
    run(calibration.auto_solve_and_apply(hass, cal))
    assert cal["results"] == {} and cal["auto_decisions"] == {}
    hass.data["sextant"]["api"] = api

    async def no_answer():
        raise TimeoutError
    monkeypatch.setattr(api, "proxy_ranges", no_answer)
    run(calibration.auto_solve_and_apply(hass, cal))
    assert set(cal["results"]) == {"F"}


@pytest.mark.parametrize("in_place", [False, True])
def test_the_verdict_is_the_core_s(tmp_path, monkeypatch, in_place):
    hass, cal = sampled(tmp_path, monkeypatch)
    _two_floors(hass, cal)   # G's proxies are not in F's verdict
    if in_place:
        def put(layout):
            layout["floor"][0]["receivers"][2]["correction"] = 0.9
            layout["floor"][0]["calibration"] = {"auto": True}
        _change(hass, put)
    scored = []

    def marks(layout, marks, floor, candidates):
        scored.append(candidates)
        return {"marks": 1, **{f"{name}_m": 1.0 for name in candidates}}
    monkeypatch.setattr(sextant, "truth_errors_by_corrections", marks)
    hass._store_backing[st.STORAGE_KEY_TRUTH] = {"marks": [{"floor": "F"}]}
    result, held = run(calibration._solve_judged(hass, cal, "F"))
    mine = run(calibration.judge(hass, sextant.api.get(hass).proxies(), "F", result, held))
    layout = st.get_layout(hass)
    theirs = run(core_cal._judge_by_selftest(hass, cal, layout, layout["floor"][0], result, held))
    assert mine == theirs and scored[0] == scored[1]
    assert mine["current_auto"] is in_place and ("current_m" in mine["truth"]) is in_place and mine["solved"] == 5


def test_no_verdict_from_too_few_proxies_and_none_lost_to_the_pins(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    api = sextant.api.get(hass)
    result, held = run(calibration._solve_judged(hass, cal, "F"))

    async def broken(floor, candidates):
        raise RuntimeError
    monkeypatch.setattr(api, "truth_errors", broken)
    verdict = run(calibration.judge(hass, api.proxies(), "F", result, held))
    assert verdict["solved"] == 5 and "truth" not in verdict
    assert run(calibration.judge(hass, api.proxies(), "F", result, {})) is None


# --- the loops ------------------------------------------------------------------

def _scripted_rounds(monkeypatch, answers):
    """round_once gives these, one a round, then "dump" for ever."""
    feed, count = iter(answers), [0]

    async def next_round(hass, cal):
        count[0] += 1
        answer = next(feed, "dump")
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(calibration, "round_once", next_round)
    return count


def test_a_manual_run_samples_solves_and_saves(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    windows = {pair: calibration.SampleWindow(values) for pair, values in cal["samples"].items()}
    names, slept = _background(hass), _clock(monkeypatch)

    async def scenario():
        assert await calibration.start(hass, " f ", 60) is cal
        assert (cal["state"], cal["mode"], cal["floor"], cal["samples"]) == ("sampling", "manual", "F", {})
        cal["samples"] = windows
        with pytest.raises(ValueError, match="A calibration is already running."):
            await calibration.start(hass, "F", 60)
        await cal["task"]
    run(scenario())
    assert names == ["sextant_calibration run"] and slept == [40, 40]   # stock Bermuda's dump: four times further apart
    assert (cal["state"], cal["mode"], cal["error"]) == ("done", "off", None) and "F" in cal["results"]
    assert _appliable(cal) == ["F"]
    assert "F" in hass._store_backing["sextant_calibration_state"]["results"]


def test_a_round_without_the_core_is_neither_a_sample_nor_a_failure(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _clock(monkeypatch)
    cal.update(state="sampling", mode="manual", floor="F", ends_at=calibration.time.time() + 3600)
    count = _scripted_rounds(monkeypatch, [*[TimeoutError("no answer")] * 3, None, *[TimeoutError("no answer")] * 3])
    run(calibration._sample_loop(hass, cal))
    assert count[0] == 7 and cal["state"] == "error"   # six failures; the round between them did not start the count over
    assert cal["error"] == ("Bermuda sampling kept failing — is the Bermuda integration installed and current? "
                            "Last error: no answer")
    cal.update(state="sampling", mode="manual", ends_at=calibration.time.time() + 3600)
    _scripted_rounds(monkeypatch, [None] * 1000)
    run(calibration._sample_loop(hass, cal))
    assert cal["state"] == "done"


def test_auto_waits_for_its_window_and_for_the_core(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _clock(monkeypatch)
    began, solved = calibration.time.time(), []

    async def solve(hass, cal):
        solved.append(calibration.time.time() - began)
        if len(solved) == 2:
            raise asyncio.CancelledError
    monkeypatch.setattr(calibration, "auto_solve_and_apply", solve)
    cal["sample_attempt"] = "ranging"
    # A failure is shown until a round succeeds; the core is away when the first solve is due, at 300 s.
    errors = []
    answers = iter([TimeoutError("no answer"), None, *["ranging"] * 8, None, None])

    async def next_round(hass, cal):
        errors.append(cal["error"])
        answer = next(answers, "ranging")
        if isinstance(answer, Exception):
            raise answer
        return answer
    monkeypatch.setattr(calibration, "round_once", next_round)
    with pytest.raises(asyncio.CancelledError):
        run(calibration._auto_loop(hass, cal))
    assert errors[:4] == [None, "Bermuda sampling failing: no answer", "Bermuda sampling failing: no answer", None]
    assert solved == [360, 1260]   # each floor's solve saves (auto_solve_and_apply)


def test_auto_goes_on_after_a_failed_solve(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _clock(monkeypatch)
    failures = iter([RuntimeError("broken"), asyncio.CancelledError()])

    async def solve(hass, cal):
        raise next(failures)
    monkeypatch.setattr(calibration, "auto_solve_and_apply", solve)
    with pytest.raises(asyncio.CancelledError):
        run(calibration._auto_loop(hass, cal))
    assert cal["error"] == "broken"


# --- the actions ------------------------------------------------------------------

def test_the_status_says_when_the_window_started(tmp_path):
    cal = calibration.get_state(house(tmp_path))
    cal.update({"state": "sampling", "mode": "auto", "started_at": 1234.5})
    payload = calibration.status(cal)
    assert payload["started_at"] == 1234.5 and payload["first_solve_after"] == calibration.AUTO_MIN_WINDOW
    assert payload["mode"] == "auto" and "seconds_left" not in payload  # only a manual run has an end


def _without_times(answer):
    if isinstance(answer, dict):
        return {k: _without_times(v) for k, v in answer.items() if k not in ("started_at", "last_solved_at", "solved_at", "seconds_left")}
    return answer


def test_every_action_answers_as_the_core_s_does(tmp_path, monkeypatch):
    mine, my_cal = sampled(tmp_path / "mine", monkeypatch)
    theirs = house(tmp_path / "theirs")
    their_cal = core_cal.get_calibration_state(theirs)
    layout = st.get_layout(theirs)
    their_cal["receivers"], their_cal["all_placed_slugs"] = core_cal._build_receiver_map(layout), set(ADDR)
    for devices in rounds():
        core_cal._ingest_dump(their_cal, devices)
    their_cal["sample_source"] = "dump"
    # and the same tuning, which sampled() writes
    _change(theirs, lambda layout: layout["tuning"].update(calibration_target="sextant"))
    for hass in (mine, theirs):
        _no_tasks(hass)

    offered = []

    def both(**msg):
        answers = []
        for act, hass in ((calibration.action, mine), (core_cal.async_calibration_action, theirs)):
            try:
                answers.append(_without_times(run(act(hass, dict(msg)))))
            except ValueError as err:
                answers.append(str(err))
        # The add-on's own: which results can still be applied. The core applies any result, any number of times.
        offered.append(answers[0].pop("appliable") if isinstance(answers[0], dict) else None)
        assert answers[0] == answers[1], msg
        layouts = [st.get_layout_for_edit(hass) for hass in (mine, theirs)]
        for floor in (f for lay in layouts for f in lay["floor"] if "calibration" in f):
            assert floor["calibration"].pop("applied_at")
        assert layouts[0] == layouts[1], msg
        return answers[0]

    assert both(action="apply", floor="F") == "No calibration result to apply for this floor."
    assert both(action="solve", floor="F")["results"]["F"]["selftest"]["solved"] == 5
    assert both(action="apply", floor=" f ")["applied"] == 5
    assert offered == [None, ["F"], []]
    assert my_cal["applied"] == their_cal["applied"] and set(my_cal["applied"]) == {"F"}
    assert both(action="solve", floor=" f ")["results"][" f "]["selftest"]["current_m"] is not None
    assert both(action="reset", floor=" f ")["reset"] == 5
    assert my_cal["applied"] == their_cal["applied"] == {}
    assert both(action="reset", floor="Attic") == 'No floor named "Attic".'
    assert "Only 0 usable proxy pairs" in both(action="solve", floor="Attic")
    assert both(action="start", floor="Attic") == 'No floor named "Attic".'
    assert both(action="auto", enabled=True)["mode"] == "auto"
    assert both(action="start", floor="F") == "Auto calibration is running; turn it off for a manual run."
    assert both(action="cancel")["mode"] == "off" and st.get_layout(mine)["auto_calibration"] is False
    assert both(action="auto", enabled=True)["mode"] == "auto"
    assert both(action="auto", enabled=False)["state"] == "idle"
    started = both(action="start", floor="F", duration=5)
    assert (started["state"], started["duration"], started["pair_counts"]) == ("sampling", 60, {})
    assert both(action="start", floor="F") == "A calibration is already running."
    assert "Only 0 usable proxy pairs" in both(action="solve")   # of the run's floor
    assert both(action="cancel")["state"] == "idle"
    assert both(action="dance") == "Unknown action 'dance'"

    for hass in (mine, theirs):
        _change(hass, lambda layout: layout["floor"][0].update(receivers=layout["floor"][0]["receivers"][:2]))
    assert both(action="start", floor="F") == "At least three placed proxies are needed to calibrate."
    for hass in (mine, theirs):
        _change(hass, lambda layout: layout["floor"][0].update(scale=None))
    assert both(action="start", floor="F") == "The floor has no scale; set it before calibrating."
    my_cal["results"]["Old"] = {**my_cal["results"]["F"], "floor": "Old"}
    their_cal["results"]["Old"] = {**their_cal["results"]["F"], "floor": "Old"}
    my_cal["appliable"]["Old"] = sextant.api.get(mine).proxies()["version"]   # the add-on applies only a result it solved
    assert both(action="apply", floor="Old") == 'Floor "Old" no longer exists.'


def test_the_actions_refuse_without_a_layout_or_the_core(tmp_path):
    hass = house(tmp_path)
    _no_tasks(hass)
    api = hass.data["sextant"].pop("api")
    calibration.get_state(hass)["results"]["F"] = {"floor": "F"}
    for msg in ({"action": "start"}, {"action": "auto", "enabled": True}, {"action": "solve"}, {"action": "apply"}, {"action": "reset"}):
        with pytest.raises(ValueError, match="Sextant is not running"):
            run(calibration.action(hass, {"floor": "F", **msg}))
    run(st.save_layout(hass, {}))
    hass.data["sextant"]["api"] = api
    for msg in ({"action": "start", "floor": "F"}, {"action": "auto", "enabled": True}):
        with pytest.raises(ValueError, match="No Sextant data saved yet."):
            run(calibration.action(hass, msg))


def test_an_action_after_a_shutdown_or_on_another_state_does_nothing(tmp_path, monkeypatch):
    """The add-on was unloaded, and a call still comes."""
    hass, cal = sampled(tmp_path, monkeypatch)
    names = _background(hass)
    cal["results"]["F"], cal["appliable"] = {"floor": "F", "receivers": {"r2": 0.8}}, {"F": sextant.api.get(hass).proxies()["version"]}
    run(calibration.shutdown(hass))
    before = copy.deepcopy(st.get_layout(hass))
    for msg in ({"action": "start", "floor": "F"}, {"action": "auto", "enabled": True}, {"action": "cancel"},
                {"action": "apply", "floor": "F"}, {"action": "reset", "floor": "F"}):
        with pytest.raises(ValueError, match="starting or stopping"):
            run(calibration.action(hass, msg))
    assert names == [] and cal["state"] == "idle" and st.get_layout(hass) == before   # the saved auto flag too
    # Nor does it write over the window of the state that came after it.
    hass._store_backing.clear()
    hass.data.pop("sextant_calibration")
    calibration.get_state(hass)
    run(calibration.save(hass, cal))
    assert "sextant_calibration_state" not in hass._store_backing


def test_auto_starts_a_run_keeps_the_window_and_stops_it(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    names = _background(hass)

    async def scenario():
        await calibration.set_auto(hass, True)
        first = cal["task"]
        await asyncio.sleep(0)
        await calibration.set_auto(hass, True)   # again: the old run ends
        assert first.done() and not cal["task"].done()
        assert st.get_layout(hass)["auto_calibration"] is True and len(cal["samples"]) == 20
        second = cal["task"]
        await asyncio.sleep(0)
        await calibration.shutdown(hass)
        assert second.done() and (cal["state"], cal["mode"], cal["task"]) == ("idle", "off", None)
    run(scenario())
    assert names == ["sextant_calibration run"] * 2
    assert st.get_layout(hass)["auto_calibration"] is True   # a shutdown is not a change of the setting
    assert len(hass._store_backing["sextant_calibration_state"]["samples"]) == 20


def _runs():
    return [t for t in asyncio.all_tasks() if t.get_coro().__name__ in ("_auto_loop", "_sample_loop")]


def test_overlapping_auto_ons_leave_one_run(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _background(hass)

    async def scenario():
        await calibration.set_auto(hass, True)
        await asyncio.sleep(0)
        await asyncio.gather(*[calibration.set_auto(hass, True) for _ in range(3)])
        assert _runs() == [cal["task"]] and cal["mode"] == "auto"
        await calibration.cancel(hass)
        assert _runs() == [] and cal["mode"] == "off"
    run(scenario())


@pytest.mark.parametrize("shutdown_first", [False, True])
def test_a_shutdown_overlapping_an_auto_on_leaves_no_run(tmp_path, monkeypatch, shutdown_first):
    hass, cal = sampled(tmp_path, monkeypatch)
    _background(hass)

    async def scenario():
        await calibration.set_auto(hass, True)
        await asyncio.sleep(0)
        calls = [calibration.set_auto(hass, True), calibration.shutdown(hass)]
        await asyncio.gather(*(reversed(calls) if shutdown_first else calls), return_exceptions=True)
        assert _runs() == [] and (cal["state"], cal["mode"]) == ("idle", "off")
        # One that comes only now, before the state is dropped, starts nothing either.
        with pytest.raises(ValueError, match="starting or stopping"):
            await calibration.set_auto(hass, True)
        with pytest.raises(ValueError, match="starting or stopping"):
            await calibration.start(hass, "F", 60)
        assert _runs() == []
    run(scenario())


def test_a_shutdown_during_an_auto_on_s_save_lets_it_finish_and_leaves_no_run(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _background(hass)
    api = sextant.api.get(hass)
    write = api.set_auto_flag

    async def scenario():
        written = asyncio.Event()

        async def slow(enabled):
            await written.wait()
            await write(enabled)
        monkeypatch.setattr(api, "set_auto_flag", slow)
        turning_on = asyncio.create_task(calibration.set_auto(hass, True))
        await asyncio.sleep(0)
        shutting_down = asyncio.create_task(calibration.shutdown(hass))
        await asyncio.sleep(0.01)
        assert not shutting_down.done()   # it waits: what was let in is not refused halfway, with the flag written
        written.set()
        await turning_on
        await shutting_down
        assert _runs() == [] and cal["mode"] == "off" and st.get_layout(hass)["auto_calibration"] is True
    run(scenario())


def test_a_core_that_cannot_answer_leaves_the_flag_and_the_old_run(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _background(hass)
    api = sextant.api.get(hass)

    def away():
        raise ValueError("Sextant is not running. Try again in a moment.")

    async def scenario():
        await calibration.set_auto(hass, True)
        task = cal["task"]
        monkeypatch.setattr(api, "proxies", away)
        with pytest.raises(ValueError, match="Sextant is not running"):
            await calibration.set_auto(hass, True)
        assert cal["mode"] == "auto" and cal["task"] is task and not task.done()
        await calibration.cancel(hass)
        with pytest.raises(ValueError, match="Sextant is not running"):
            await calibration.set_auto(hass, True)
        assert st.get_layout(hass)["auto_calibration"] is False and cal["mode"] == "off" and _runs() == []   # they agree
    run(scenario())


@pytest.mark.parametrize("first", ["auto on", "cancel"])
def test_a_cancel_overlapping_an_auto_on_leaves_the_flag_and_the_run_agreeing(tmp_path, monkeypatch, first):
    hass, cal = sampled(tmp_path, monkeypatch)
    _background(hass)

    async def scenario():
        await calibration.start(hass, "F", 600)
        await asyncio.sleep(0)
        calls = [calibration.set_auto(hass, True), calibration.cancel(hass)]
        await asyncio.gather(*[asyncio.create_task(call) for call in (calls if first == "auto on" else reversed(calls))])
        flag = st.get_layout(hass)["auto_calibration"]
        assert flag is (first == "cancel") and cal["mode"] == ("auto" if flag else "off")
        assert _runs() == ([cal["task"]] if flag else []) and (cal["task"] is None) is not flag
        await calibration.shutdown(hass)
    run(scenario())


def test_a_solve_that_ends_after_a_newer_run_started_publishes_nothing(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _no_tasks(hass)
    solve = calibration.async_solve

    async def scenario():
        entered, go_on = asyncio.Event(), asyncio.Event()

        async def slow(hass, cal, floor, snap=None):
            result = await solve(hass, cal, floor, snap)
            entered.set()
            await go_on.wait()
            return result
        monkeypatch.setattr(calibration, "async_solve", slow)
        old = asyncio.create_task(calibration.action(hass, SOLVE))
        await entered.wait()
        await calibration.start(hass, "F", 60)
        cal["error"] = "the new run's"
        go_on.set()
        with pytest.raises(ValueError, match="dropped"):
            await old
        assert cal["results"] == {} and cal["error"] == "the new run's" and _appliable(cal) == []
    run(scenario())


def test_a_save_writes_the_state_as_it_was_when_it_was_asked(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    cal["results"]["F"], cal["applied"]["F"] = {"floor": "F", "receivers": {"r2": 0.8}}, {"r2": 0.8}
    written = []

    async def behind_another(payload):
        await asyncio.sleep(0)
        written.append(copy.deepcopy(payload))
    calibration._store(hass).async_save = behind_another

    async def scenario():
        saving = asyncio.create_task(calibration.save(hass))
        await asyncio.sleep(0)
        cal["results"]["F"]["selftest"] = {"new_m": 1.0}   # a verdict, and a push, that came after
        cal["results"]["G"] = {}
        cal["applied"]["F"]["r2"] = 0.5
        del cal["samples"]["r0|r2"]
        await saving
    run(scenario())
    [payload] = written
    assert payload["results"] == {"F": {"floor": "F", "receivers": {"r2": 0.8}}} and payload["applied"] == {"F": {"r2": 0.8}}
    assert len(payload["samples"]) == 20


def test_a_cycle_saves_once_and_builds_what_it_writes_off_the_event_loop(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _two_floors(hass, cal)
    _says(monkeypatch, NONE_IN_PLACE)
    inline, built = hass.async_add_executor_job, []

    async def executor(func, *args):
        built.append(func.__name__)
        return await inline(func, *args)
    hass.async_add_executor_job = executor
    del hass._store_saves[:]
    run(calibration.auto_solve_and_apply(hass, cal))
    assert _saves(hass) == 1 and built.count("_payload") == 1
    assert hass._store_backing["sextant_calibration_state"]["samples"]["r0|r1"] == [round(v, 3) for v in cal["samples"]["r0|r1"]]


def test_a_save_built_late_does_not_write_over_a_newer_one(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    inline = hass.async_add_executor_job

    async def scenario():
        slow, first = asyncio.Event(), []

        async def executor(func, *args):
            if not first:
                first.append(1)
                await slow.wait()   # the first one's thread is the slower
            return await inline(func, *args)
        hass.async_add_executor_job = executor
        older = asyncio.create_task(calibration.save(hass))
        await asyncio.sleep(0)
        cal["applied"]["F"] = {"r2": 0.8}
        await calibration.save(hass)
        slow.set()
        await older
    run(scenario())
    assert hass._store_backing["sextant_calibration_state"]["applied"] == {"F": {"r2": 0.8}} and _saves(hass) == 1


def test_a_failure_on_a_later_floor_does_not_lose_what_the_earlier_one_saved(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch, target="bermuda")
    _two_floors(hass, cal)
    run(calibration.save(hass))   # the store from before: every window

    async def pushed(floor, factors, **kw):
        if floor == "G":
            raise OSError("the layout could not be read back")
        return {"updated": 1, "restart": ["r2"], "stale": False}
    monkeypatch.setattr(sextant.api.get(hass), "apply_corrections", pushed)
    del hass._store_saves[:]
    with pytest.raises(OSError):
        run(calibration.auto_solve_and_apply(hass, cal))
    assert _saves(hass) == 1   # one for the cycle, not one a floor: each writes every window
    saved = hass._store_backing["sextant_calibration_state"]
    assert len(saved["samples"]) == 36 and not [pair for pair in saved["samples"] if pair.endswith("|r2")]
    assert set(saved["applied"]) == {"F"} and set(saved["results"]) == {"F", "G"}   # G was solved, not written


def test_a_shutdown_with_nothing_to_keep_writes_nothing(tmp_path):
    hass = house(tmp_path)
    run(calibration.shutdown(hass))
    calibration.get_state(hass)
    run(calibration.shutdown(hass))
    assert "sextant_calibration_state" not in hass._store_backing


def test_a_running_window_follows_the_layout(tmp_path, monkeypatch):
    hass, cal = sampled(tmp_path, monkeypatch)
    _change(hass, lambda layout: layout["floor"][0]["receivers"][0]["cords"].update(x=333))
    calibration.refresh(hass)
    assert cal["receivers"]["r0"]["x"] == 100   # no run: nothing to keep up
    cal.update(state="sampling", mode="auto")
    calibration.refresh(hass)
    assert cal["receivers"]["r0"]["x"] == 333
    # The floor of a manual run is gone: it goes on with the proxies it started with.
    cal.update(mode="manual", floor="F")
    _change(hass, lambda layout: layout["floor"][0].update(name="Renamed"))
    calibration.refresh(hass)
    assert len(cal["receivers"]) == 5
    monkeypatch.setattr(sextant.api.get(hass), "proxies", lambda: 1 / 0)
    calibration.refresh(hass)
    hass.data["sextant"].pop("api")
    calibration.refresh(hass)
    assert len(cal["receivers"]) == 5


def test_the_window_has_one_store(tmp_path, monkeypatch):
    hass, made = house(tmp_path), []
    real = calibration.Store
    monkeypatch.setattr(calibration, "Store", lambda *args: made.append(args[1:]) or real(*args))
    calibration.get_state(hass)
    run(calibration.restore(hass))
    run(calibration.save(hass))
    run(calibration.save(hass))
    assert made == [(1, "sextant_calibration_state")]
