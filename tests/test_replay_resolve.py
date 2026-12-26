"""replay.resolve: a logged cycle re-solved from the election log's replay inputs."""
import copy
import math

import sextant
from sextant import election_log, replay
from sextant import fingerprint as fp
from conftest import make_hass
from test_fingerprint import ADDR, _ranging
from test_positioning import _Sensor, _reset_thing_state, _square_layout, run

SLAB_M = 3.0


def _layout():
    """Two floors of the 10 m square: F with fingerprint references, one
    corrected receiver and a reading-quality cut; U above with ceiling-height
    receivers, one that does not vote, one heard by its slug alone (no address)
    and one kept out of the solve."""
    layout = _square_layout({"position_estimator": "fused", "election_log_hours": 24.0, "zone_hysteresis": False,
                             "floor_switch_secs": 20.0, "distance_estimator": "median"})
    ground = layout["floor"][0]
    for i, rx in enumerate(ground["receivers"]):
        rx["address"] = list(ADDR.values())[i]
    ground["receivers"][1]["correction"] = 0.9
    up = copy.deepcopy(ground)
    up["name"] = "U"
    for i, rx in enumerate(up["receivers"]):
        rx.update(entity_id=f"u{i}", address=f"bb:00:00:00:00:0{i}", height=2.4)
        rx.pop("correction", None)
    up["receivers"][2]["floor_vote"] = False
    del up["receivers"][1]["address"]
    up["receivers"].append({"entity_id": "u_off", "address": "bb:00:00:00:00:09", "solve": False, "cords": {"x": 500.0, "y": 500.0}})
    for z in up["zones"]:
        z["entity_id"] += " Up"
        z["zone_id"] += "u"
    layout["floor"].append(up)
    return layout


def _cycle(hass, layout, x_m, y_m, on, k, heard):
    """One cycle through update_receiver_radii: Bermuda's ranges (with some
    noise, one reading rated 0.8 by the median) by address, or by slug for the
    receiver without one."""
    heard.clear()
    for floor in layout["floor"]:
        for i, rx in enumerate(floor["receivers"]):
            d = math.hypot(rx["cords"]["x"] / 100.0 - x_m, rx["cords"]["y"] / 100.0 - y_m)
            if floor["name"] != on:
                d = math.hypot(d, SLAB_M)
            reading = {"distance": max(0.3, d * (1.0 + 0.08 * math.sin(3 * k + 7 * i + len(floor["name"])))),
                       "age": 1.0, "q": 0.8 if i == 3 else 1.0}
            heard[("e", rx["address"]) if "address" in rx else ("slug", rx["entity_id"])] = reading
    eids = {"entity": "e", "data": sextant._thing_layout(layout)}
    run(sextant.update_receiver_radii(hass, eids))
    run(sextant.update_trilateration_and_zone(sextant._engine, hass, [eids], "e"))


def _logged(tmp_path, monkeypatch):
    """A walk from the ground floor up to U, through the election log and back."""
    _reset_thing_state()
    hass = make_hass(tmp_path)
    hass.data["sextant_sensors"] = {f"sensor.e_sextant_{k}": _Sensor() for k in ("zone", "nearest_zone", "floor", "sub_zone")}
    monkeypatch.setattr(sextant, "_fingerprint_db", fp.ReferenceDB())
    sextant._fingerprint_db.ingest(_ranging())
    sextant._election_log_settings.__dict__.pop("fp", None)
    heard = {}
    monkeypatch.setattr(sextant.bermuda_source, "async_get_readings_by_address",
                        lambda _h, **_kw: {key: r for key, r in heard.items() if key[0] == "e"})
    monkeypatch.setattr(sextant.bermuda_source, "async_get_readings",
                        lambda _h, **_kw: {("e", key[1]): r for key, r in heard.items() if key[0] == "slug"})
    monkeypatch.setattr(sextant, "_median_distance", lambda reading, _w, _n: (reading["distance"], reading["q"]))
    clock = {"t": 1_800_000_000.0}
    monkeypatch.setattr(sextant.time, "time", lambda: clock["t"])
    layout = _layout()
    log = election_log.get(hass)
    path = [(2.0 + 0.3 * k, 5.0, "F") for k in range(8)] + [(4.5, 5.0 + 0.2 * k, "U") for k in range(10)]
    for k, (x, y, on) in enumerate(path):
        clock["t"] += 5.0
        _cycle(hass, layout, x, y, on, k, heard)
        run(log.flush(24.0, now=clock["t"], settings=lambda: sextant._election_log_settings(layout, 7)))
    return layout, list(election_log.iter_rows(log.dirpath))


def test_every_logged_cycle_replays_to_its_published_floor_and_fixes(tmp_path, monkeypatch):
    layout, rows = _logged(tmp_path, monkeypatch)
    assert "settings" in rows[0] and "fp" in rows[1] and rows[0]["settings"]["layout"]["floor"][1]["name"] == "U"
    things = [r for r in rows if r.get("ent")]
    assert len(things) == 18 and {r["floor"] for r in things} == {"F", "U"}
    for rematch in (False, True):
        got = list(replay.resolve_rows(sextant, rows, rematch=rematch))
        assert len(got) == len(things)
        for row, out in got:
            assert out["floor"] == row["floor"]
            assert set(out["floors"]) == set(row["floor_cands"])
            for f, cand in row["floor_cands"].items():
                assert abs(out["floors"][f]["conf"] - cand["conf"]) < 2e-3, (row["t"], f, rematch)
                assert math.dist(out["floors"][f]["fix"], cand["fix"]) < 1.0   # px: 1 cm
                assert abs(out["floors"][f]["score"] - cand["score"]) < 2e-3
            assert all(abs(out["probs"][f] - p) < 2e-3 for f, p in row["floors"].items())
    # Both halves really ran: fused on F, and the elector moved floors from logged state.
    assert any(r["rp"]["f"].get("F", {}).get("fpm") for r in things)
    # The slug-only receiver's reading and the median's rating were logged and used.
    assert all("u1" in r["rp"]["raw"] and r["rp"]["q"] for r in things)
    assert any("u1" in dict(r["floor_cands"].get("U", {}).get("heard") or []) for r in things)
    assert any(r["rp"]["el"]["inc"] == "F" and r["floor"] == "U" for r in things)


def test_a_fingerprint_match_with_no_gain_ratio_still_positions_and_replays(tmp_path, monkeypatch):
    # 2026.12.4.6: float(None) on the logged ratio failed every cycle for things whose match shared too few receivers.
    real = fp.match
    monkeypatch.setattr(fp, "match", lambda *a, **kw: {**real(*a, **kw), "ratio": None})
    _layout_, rows = _logged(tmp_path, monkeypatch)
    things = [r for r in rows if r.get("ent")]
    assert len(things) == 18 and {r["floor"] for r in things} == {"F", "U"}
    assert any(r["rp"]["f"].get("F", {}).get("fpm", [0] * 4)[3] is None for r in things)
    for row, out in replay.resolve_rows(sextant, rows):
        assert out["floor"] == row["floor"]


def test_a_changed_correction_or_vote_changes_the_replay(tmp_path, monkeypatch):
    _layout_, rows = _logged(tmp_path, monkeypatch)

    def stretch(lay):
        for rx in lay["floor"][0]["receivers"]:
            rx["correction"] = 1.6
        return lay

    def no_votes(lay):
        for rx in lay["floor"][1]["receivers"]:
            rx["floor_vote"] = False
        return lay

    base = {r["t"]: out for r, out in replay.resolve_rows(sextant, rows, rematch=True)}
    stretched = {r["t"]: out for r, out in replay.resolve_rows(sextant, rows, edit=stretch, rematch=True)}
    t = next(t for t, out in base.items() if "F" in out["floors"])
    assert math.dist(base[t]["floors"]["F"]["fix"], stretched[t]["floors"]["F"]["fix"]) > 5.0
    unvoted = {r["t"]: out for r, out in replay.resolve_rows(sextant, rows, edit=no_votes)}
    assert any(unvoted[t]["floors"].get("U", {}).get("prox") != out["floors"].get("U", {}).get("prox") for t, out in base.items())


def test_rows_without_replay_inputs_or_settings_are_skipped():
    assert replay.resolve(sextant, {"floor": []}, {"ent": "e"}) is None
    assert list(replay.resolve_rows(sextant, [{"t": 1.0, "ent": "e", "rp": {"raw": {}, "f": {}}}])) == []


def test_an_edit_changes_which_floors_are_solved(tmp_path, monkeypatch):
    _layout_, rows = _logged(tmp_path, monkeypatch)

    def two_left_upstairs(lay):
        for rx in lay["floor"][1]["receivers"][:2]:
            rx["solve"] = False
        return lay

    got = list(replay.resolve_rows(sextant, rows, edit=two_left_upstairs))
    assert got and all("U" not in out["floors"] and out["floor"] == "F" for _r, out in got)


def test_a_proxy_on_two_floors_corrected_on_one_keys_the_mark_basis():
    layout = _layout()
    layout["floor"][1]["receivers"][0]["address"] = layout["floor"][0]["receivers"][1]["address"]
    assert sextant._mark_basis(layout)   # 0.9 against None: sorted by repr, no TypeError


def test_settings_that_fail_cost_the_line_not_the_rows(tmp_path):
    log = election_log.ElectionLog(str(tmp_path))
    log.add({"ent": "e", "floor": "F", "floor_cands": {"F": {}}}, 100.0)

    def broken():
        raise TypeError("'<' not supported")

    assert run(log.flush(24.0, now=100.0, settings=broken)) == 1
    assert [r.get("ent") for r in election_log.iter_rows(str(tmp_path))] == ["e"]


def test_settings_lines_survive_a_mid_hour_start_and_a_clear(tmp_path):
    log = election_log.ElectionLog(str(tmp_path))
    settings = {"settings": (1, lambda: {"layout": {"floor": []}})}
    hour = 1_800_000_000.0 // 3600 * 3600
    for t in (hour + 10, hour + 1800):
        log.add({"ent": "e", "floor": "F", "floor_cands": {"F": {}}}, t)
        run(log.flush(24.0, now=t, settings=lambda: settings))
    assert [("settings" in r, r.get("ent")) for r in election_log.iter_rows(str(tmp_path), since=hour + 900)] \
        == [(True, None), (False, "e")]
    run(election_log.clear(str(tmp_path)))
    log.add({"ent": "e", "floor": "F", "floor_cands": {"F": {}}}, hour + 1900)
    run(log.flush(24.0, now=hour + 1900, settings=lambda: settings))
    assert "settings" in next(election_log.iter_rows(str(tmp_path)))


def test_a_still_collar_holds_the_floor_like_a_shut_door_and_replays(tmp_path, monkeypatch):
    # The call site: a collar that holds (_collar_holds_floor) reaches _elect_floor as shut_in and the log.
    asked = []
    elect = sextant._elect_floor
    monkeypatch.setattr(sextant, "_collar_holds_floor", lambda state, layout, ent, now: True)
    monkeypatch.setattr(sextant, "_elect_floor", lambda *a, **kw: asked.append(kw["shut_in"]) or elect(*a, **kw))
    _layout_, rows = _logged(tmp_path, monkeypatch)
    things = [r for r in rows if r.get("ent")]
    assert asked and all(asked)
    assert all(r["rp"]["el"]["collar"] for r in things if r["rp"]["el"]["inc"] is not None)
    assert things[-1]["floor"] == "U"   # the walk upstairs is a lead over the margin: it still wins after the dwell
    for row, out in replay.resolve_rows(sextant, rows):
        assert out["floor"] == row["floor"]


def test_a_cycle_logged_with_a_cross_over_floor_says_so(tmp_path, monkeypatch):
    """A log made while the cross-over elector pulled floors: the pull is not replayed, and the row's own floor is handed back."""
    _layout_, rows = _logged(tmp_path, monkeypatch)
    for row in rows:
        if row.get("ent"):
            row["rp"]["el"]["xo"] = "U"
    got = list(replay.resolve_rows(sextant, rows))
    assert got and all(out["xo"] == "U" and out["floor"] == out["pick"] == row["floor"] for row, out in got)
    assert all(out["xo"] is None for _row, out in replay.resolve_rows(sextant, _logged(tmp_path, monkeypatch)[1]))


def test_a_cycle_logged_with_the_cross_over_on_says_so_without_a_floor_pull(tmp_path, monkeypatch):
    """Codex review: on one floor the elector moved rooms and never wrote ``xo``. The settings line and the row's ``cross`` field tell."""
    _layout_, rows = _logged(tmp_path, monkeypatch)
    assert all(out["cross_on"] is False for _row, out in replay.resolve_rows(sextant, rows))
    for row in rows:
        if "settings" in row:
            row["settings"]["layout"]["tuning"] = {**(row["settings"]["layout"].get("tuning") or {}), "zone_cross_secs": 4, "zone_hysteresis": True}
            row["settings"]["layout"]["thing_classes"] = {"e": "phone"}
    assert all(out["cross_on"] is False for _row, out in replay.resolve_rows(sextant, rows))   # stored, but rows written since it went
    for row in rows:
        if row.get("ent"):
            row["cross"] = None
    got = list(replay.resolve_rows(sextant, rows))
    assert got and all(out["cross_on"] is True and out["xo"] is None for _row, out in got)
