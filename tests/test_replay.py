"""replay.py: the room election replayed over the election log with other tuning."""
import json

import sextant
from sextant import replay

SCALE = 100.0
LAYOUT = {"floor": [{"name": "F", "scale": SCALE, "receivers": [{"entity_id": "p1", "cords": {"x": 50, "y": 50}}], "zones": [
    {"entity_id": "A", "cords": [{"x": 0, "y": 0}, {"x": 300, "y": 0}, {"x": 300, "y": 300}, {"x": 0, "y": 300}]},
    {"entity_id": "B", "cords": [{"x": 300, "y": 0}, {"x": 600, "y": 0}, {"x": 600, "y": 300}, {"x": 300, "y": 300}]},
]}], "tuning": {"zone_switch_secs": 0, "zone_switch_margin": 0.05, "zone_prob_smoothing": 1.0,
                    "far_move_secs": 0, "far_move_margin": 0, "zone_lock_warmup_secs": 3600,
                    "zone_clear_secs": 0}}   # no far-move dwell, stationary lock or clear-move fast path: the dwell alone


def _rows(t0=1000.0):
    """A thing well inside A, then hopping to B and back every 60 s."""
    rows = []
    for i in range(120):
        in_b = (i // 12) % 2 == 1
        rows.append({"t": t0 + 5 * i, "ent": "cat", "floor": "F", "cords": [450 if in_b else 150, 150],
                     "zone_raw": "B" if in_b else "A", "zone": "B" if in_b else "A", "anchor": None, "rms_m": 0.2, "speed": 0.0})
    return rows


def test_a_longer_dwell_replays_as_fewer_bounces_and_leaves_the_live_state_alone():
    sextant._zone_state.clear()
    out = replay.compare(sextant, LAYOUT, _rows(), {"zone_switch_secs": 120})
    assert out["rows"] == 120 and out["things"] == 1
    assert out["logged"]["bounces"] > 3
    # At the tuning as it is the replay follows the log (a few cycles behind: the log here is the instant room); a 120 s dwell rides the hops out.
    assert out["base"]["agree"] > 0.7 and out["base"]["bounces"] > 3
    assert out["trial"]["switches"] == 0 and out["trial"]["bounces"] == 0
    assert out["things_changed"]["cat"]["trial"] == {"switches": 0, "bounces": 0}
    assert sextant._zone_state == {}                       # ran on its own state
    assert replay.compare(sextant, LAYOUT, [], {}) == {"rows": 0}


def test_a_room_drawn_with_a_spike_replays():
    """Such an outline repairs to a polygon plus a stray line: the replay keeps the polygon, as the live loop does."""
    spiked = json.loads(json.dumps(LAYOUT))
    spiked["floor"][0]["zones"][1]["cords"][3:3] = [{"x": 650, "y": 350}, {"x": 600, "y": 300}]
    # A dwell longer than the hops: only the clear move, which measures depth on the repaired outline, can switch.
    out = replay.compare(sextant, spiked, _rows(), {"zone_switch_secs": 120, "zone_clear_secs": 5, "zone_clear_inset_m": 0.5})
    assert out["rows"] == 120 and out["trial"]["switches"] > 3


def test_load_rows_keeps_the_window_and_skips_what_cannot_be_replayed(tmp_path):
    now = 1795000000.0
    name = sextant.election_log.file_for(now - 600)
    good = {"t": now - 600, "ent": "cat", "floor": "F", "cords": [1, 2], "zone_raw": "A", "zone": "A", "radii_n": 4}
    lines = [json.dumps(good), json.dumps({**good, "t": now - 7 * 3600}), json.dumps({**good, "cords": None}), '{"t": 17']
    (tmp_path / name).write_text("\n".join(lines) + "\n")
    (tmp_path / "notes.txt").write_text("not a log")
    rows = replay.load_rows(str(tmp_path), 6, now=now)
    assert [r["t"] for r in rows] == [now - 600] and "radii_n" not in rows[0]
    assert replay.load_rows(str(tmp_path / "missing"), 6, now=now) == []
    assert all("beacon" in r for r in rows)   # what the tag's motion slot said (_slot_says)


def test_cross_floor_replay_measures_both_fixes():
    """tools/replay_cross_floor.py: the three measures, own beside cross."""
    import importlib.util
    import pathlib
    spec = importlib.util.spec_from_file_location("rcf", pathlib.Path(__file__).parent.parent / "tools" / "replay_cross_floor.py")
    rcf = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rcf)
    layout = {"floor": [{"name": "G", "scale": 100.0,
                         "zones": [{"entity_id": "Den", "poly": True, "cords": [{"x": 0, "y": 0}, {"x": 200, "y": 0}, {"x": 200, "y": 200}, {"x": 0, "y": 200}]}],
                         "receivers": [{"entity_id": "rx", "cords": {"x": 100, "y": 100}}]}]}

    def row(t, own, cross):
        return {"t": t, "ent": "cat", "floor": "G", "speed": 0.0, "zone": "Den", "anchor": "rx",
                "floor_cands": {"G": {"fix": [0, 0], "cross": {"fix": cross, "own": own}}}}
    rows = [row(0, [300, 100], [100, 100]), row(10, [100, 100], [100, 100]), {"t": 20, "ent": "cat", "floor": "G", "floor_cands": {"G": {"fix": [1, 1]}}},
            row(30, [900, 900], [900, 900])]             # after a dropped cycle: not a still step
    rows.append({**row(5, [0, 0], [0, 0]), "ent": "dog"})
    by_thing = rcf.pairs(rows, rcf.floors_of(layout))
    assert rcf.measure(by_thing["dog"] + by_thing["cat"][:1])["still"][2] == 0   # never a step from one thing to another
    s = rcf.measure(by_thing["cat"][:2])
    assert len(by_thing["cat"]) == 3 and s["like"] == 2  # the row without a cross fix is left out
    assert s["still"] == (2.0, 0.0, 1)                   # own jumped 2 m between still cycles, cross none
    assert s["room"] == (0.5, 1.0, 2)                    # own was outside the Den once
    assert s["anchor"] == (1.0, 0.0, 2)                  # median distance to the proxy it sat on


def test_receiver_report_ranks_the_receiver_that_reads_long(tmp_path):
    """tools/receiver_report.py: bias and spread per receiver, from a gzipped hour as well as a plain one."""
    import gzip
    import importlib.util
    import json
    import pathlib
    spec = importlib.util.spec_from_file_location("rr", pathlib.Path(__file__).parent.parent / "tools" / "receiver_report.py")
    rr = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(rr)
    layout = {"floor": [{"name": "G", "scale": 100.0, "receivers": [
        {"entity_id": "good", "height": 1.0, "cords": {"x": 300, "y": 0}},
        {"entity_id": "long", "height": 1.0, "cords": {"x": 0, "y": 400}},
        {"entity_id": "unheard", "cords": {"x": 9, "y": 9}}]}]}

    def row(t):
        return {"t": t, "ent": "cat", "floor": "G", "floor_cands": {"G": {"fix": [0, 0], "heard": [["good", 3.0], ["long", 5.5], ["elsewhere", 1.0]]}}}
    (tmp_path / "2026-11-20T01Z.jsonl.gz").write_bytes(gzip.compress((json.dumps(row(1)) + "\n").encode()))
    (tmp_path / "2026-11-20T02Z.jsonl").write_text(json.dumps(row(2)) + "\n")
    (tmp_path / "2026-11-20T03Z.jsonl.gz.tmp").write_bytes(b"half a gzip")
    rows = rr.load_rows(str(tmp_path))
    assert [r["t"] for r in rows] == [1, 2]
    assert rr.report(rows, layout) == [("G", "long", 2, 1.5, 1.5), ("G", "good", 2, 0.0, 0.0)]
    # Heights as the live solve: a robot runs at 0.1 m, so a receiver 4 m above it reads 5 m at 3 m along.
    robot = {**layout, "thing_classes": {"cat": "robot"}}
    robot["floor"] = [{**layout["floor"][0], "receivers": [{"entity_id": "good", "height": 4.1, "cords": {"x": 300, "y": 0}}]}]
    assert rr.report([{**row(1), "floor_cands": {"G": {"fix": [0, 0], "heard": [["good", 5.0]]}}}], robot) == [("G", "good", 1, 0.0, 0.0)]
    assert rr.thing_height({"thing_heights": {"cat": 0}, "thing_height": 2}, "cat") == 0.0 and rr.thing_height({"thing_height": 2}, "cat") == 2.0


def test_a_log_from_before_the_cross_over_went_still_replays():
    """Rows written while the cross-over elector existed carry ``cross``, and their layout its settings: both are ignored."""
    lay = {**LAYOUT, "tuning": {**LAYOUT["tuning"], "zone_cross_secs": 4, "zone_cross_floor": True, "zone_cross_stay_secs": 120, "zone_cross_still_secs": 20},
           "thing_classes": {"cat": "phone"}}
    rows = [{**r, "cross": ["F", "B"], "floor_cands": {"F": {"heard": [["p1", 1.0]]}}} for r in _rows()]
    assert replay.run(sextant, lay, rows) == replay.run(sextant, {**lay, "tuning": LAYOUT["tuning"]}, _rows_heard())
    out = replay.compare(sextant, lay, rows, {"zone_switch_secs": 120})
    assert out["rows"] == 120 and "cross-over" in out["note"]      # said once, in the result: this log is replayed without it
    assert "note" not in replay.compare(sextant, LAYOUT, _rows(), {"zone_switch_secs": 120})


def _rows_heard():
    return [{**r, "floor_cands": {"F": {"heard": [["p1", 1.0]]}}} for r in _rows()]


def test_the_replayed_room_election_keeps_its_own_door_and_collar_tables():
    """Codex review of PR 427: the walking-pet rule read and wrote the live collar activity, floor
    odds and window from inside a replay; each replay has its own, filled from the rows."""
    elect = replay._elector(sextant, {})
    g = elect.__globals__
    for name in ("_door_out", "_away_since", "_shut_in", "_let_out", "_worn_read", "_held_out", "_habits_step"):
        assert g[name] is not getattr(sextant, name)
    assert g["_engine"] is not sextant._engine
    assert g["_engine"].tag_activity is not sextant._engine.tag_activity
    assert g["_pet_door_out"].__globals__ is g and g["_phone_with_watch_out"].__globals__ is g
    g["_pet_door_out"]("socks", ("F", "Hall", None), 0.0, True, True, 600.0)
    assert "socks" in g["_door_out"] and "socks" not in sextant._door_out


def test_the_phone_beside_watch_window_and_dot_are_not_saved():
    """Codex review of PR 428: a dot is metres in the frame of the day and seconds old at most; the
    window would come back with its shutting as a list, never equal to the restored tuple."""
    from sextant import runtime
    snap = runtime.snapshot(1000.0, zones={"dphone": {"zone": "Office", "floor": "F", "dot": (2.0, 1.0, 990.0),
                                                      "with_watch": ((("F", "Office", None), "dwatch"), 980.0, 990.0, True)}})
    zone = json.dumps(snap)
    assert '"Office"' in zone and "dot" not in zone and "with_watch" not in zone


def test_the_replay_takes_cross_over_from_the_logs_own_settings_not_todays_layout(tmp_path):
    """Codex review: an hour logged at zone_cross_secs 4, then Apply (the key is gone from the layout); or the key
    still stored and only cycles logged since the elector went. The log says which rows had it: its settings lines,
    and the ``cross`` field every row carried while the elector existed."""
    t0 = 1795000000.0
    was = {**LAYOUT, "tuning": {**LAYOUT["tuning"], "zone_cross_secs": 4}, "thing_classes": {"phone": "phone", "cat": "cat"}}
    row = lambda t, ent, **more: json.dumps({"t": t, "ent": ent, "floor": "F", "cords": [150, 150], "zone_raw": "A", "zone": "A", **more})  # noqa: E731
    lines = [json.dumps({"t": t0, "settings": {"layout": was}}),
             row(t0 + 1, "phone", cross=["F", "A"]), row(t0 + 2, "phone", cross=None), row(t0 + 3, "cat", cross=None),   # the old code's rows
             row(t0 + 4, "phone")]                                                                                     # after the update, the key still stored
    (tmp_path / sextant.election_log.file_for(t0)).write_text("\n".join(lines) + "\n")
    rows = replay.load_rows(str(tmp_path), 6, now=t0 + 600)
    assert [r["crossed"] for r in rows] == [True, True, False, False]     # a cat's room was never the elector's; nor a row written since
    out = replay.compare(sextant, LAYOUT, rows, {"zone_switch_secs": 120})   # today's layout no longer has the key
    assert out["rows"] == 4 and "2 of 4" in out["note"] and "cross-over" in out["note"]
    assert "note" not in replay.compare(sextant, was, rows[3:], {"zone_switch_secs": 120})   # stored still, but no row had it
    # A log that does not say (rows from before the settings lines): today's layout is the only hint, and the note says so.
    (tmp_path / sextant.election_log.file_for(t0)).write_text("\n".join(lines[1:]) + "\n")
    rows = replay.load_rows(str(tmp_path), 6, now=t0 + 600)
    assert [r["crossed"] for r in rows] == [None, None, None, False]
    assert "may have been" in replay.compare(sextant, was, rows, {"zone_switch_secs": 120})["note"]
    assert "note" not in replay.compare(sextant, LAYOUT, rows, {"zone_switch_secs": 120})


def test_the_cross_over_note_needs_the_room_hysteresis_the_elector_needed():
    """CodeRabbit on PR 452: with zone_hysteresis off the elector never acted, whatever zone_cross_secs said."""
    lay = {"tuning": {"zone_cross_secs": 4}, "thing_classes": {"phone": "phone"}}
    row = {"ent": "phone", "cross": None}
    assert replay.cross_was_on(lay, row) is True      # on unless switched off
    assert replay.cross_was_on({**lay, "tuning": {"zone_cross_secs": 4, "zone_hysteresis": False}}, row) is False


def test_a_settings_line_that_is_no_dict_does_not_stop_the_log(tmp_path):
    t0 = 1795000000.0
    row = {"t": t0 + 1, "ent": "phone", "floor": "F", "cords": [150, 150], "zone_raw": "A", "zone": "A", "cross": None}
    lines = [{"t": t0, "settings": 5}, row]
    (tmp_path / sextant.election_log.file_for(t0)).write_text("".join(json.dumps(line) + "\n" for line in lines))
    assert [r["crossed"] for r in replay.load_rows(str(tmp_path), 6, now=t0 + 600)] == [None]
    assert list(replay.resolve_rows(sextant, lines)) == []


def _steady_replay(monkeypatch, tuning=None, heard=0.3, **extra):
    """The anchor_steady each of ten rows on proxy p1, 5 s apart, gave the election."""
    seen = []

    def elector(core, habits):
        def elect(*a, anchor_steady, **k):
            seen.append(anchor_steady)
            return "A", False, 0.0
        scope = {**elect.__globals__, "_engine": sextant.EngineState()}
        fn = type(elect)(elect.__code__, scope, "elect", None, elect.__closure__)
        fn.__kwdefaults__ = elect.__kwdefaults__
        return fn

    monkeypatch.setattr(replay, "_elector", elector)
    monkeypatch.setattr(sextant, "secToUpdate", 5)
    rows = [{**r, "anchor": "p1", "floor_cands": {"F": {"heard": [["p1", heard], ["p2", 3.0]]}}, **extra} for r in _rows()[:10]]
    replay.run(sextant, LAYOUT, rows, {"anchor_secs": 20, **(tuning or {})})
    return seen


def test_the_replay_takes_the_steady_anchor_from_the_row_not_the_rounded_distances(monkeypatch):
    assert not any(_steady_replay(monkeypatch, anchor_steady_s=None))      # live said not steady, whatever 0.30 suggests
    assert all(_steady_replay(monkeypatch, anchor_steady_s=20.0))
    assert not any(_steady_replay(monkeypatch, {"anchor_secs": 30}, anchor_steady_s=20.0))   # a trial's own dwell


def test_an_older_logs_steady_anchor_does_not_count_the_release_dwell(monkeypatch):
    assert _steady_replay(monkeypatch) == [False] * 4 + [True] * 6
    assert not any(_steady_replay(monkeypatch, {"anchor_max_m": 0.8, "anchor_release_m": 0.5}, heard=0.6))


def test_the_steady_anchor_reaches_the_replays_rows(tmp_path):
    now = 1795000000.0
    row = {"ent": "cat", "floor": "F", "cords": [1, 2], "zone_raw": "A", "zone": "A", "anchor": "p1"}
    recs = [sextant.election_log.slim({**row, "anchor_steady_s": 12.5}, now - 600), sextant.election_log.slim(row, now - 590)]
    (tmp_path / sextant.election_log.file_for(now - 600)).write_text("\n".join(json.dumps(r) for r in recs) + "\n")
    new, old = replay.load_rows(str(tmp_path), 6, now=now)
    assert new["anchor_steady_s"] == 12.5 and "anchor_steady_s" not in old
