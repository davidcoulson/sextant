"""What the core keeps of calibration (sextant.calibration): a Bermuda dump or the fork's ranging table is
ingested, scanners are matched to placed proxies, and factors are written to the layout and reset again.
The runs and the solve are Sextant Calibration's (addons/sextant_calibration/tests).

The synthetic house has five proxies on a 10 m square; every proxy hears every other's beacon in every dump.
"""
import asyncio
import math
import random
import types

import pytest

import sextant  # noqa: F401
from sextant import calibration as cal_mod
from sextant import storage as st

from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


ADDR = {f"r{i}": f"aa:aa:aa:aa:aa:{i:02x}" for i in range(5)}
POS = {"r0": (1, 1), "r1": (9, 1), "r2": (9, 9), "r3": (1, 9), "r4": (5, 5)}  # metres


def _layout():
    recs = [{"entity_id": s, "address": ADDR[s], "cords": {"x": x * 100, "y": y * 100}} for s, (x, y) in POS.items()]
    return {"floor": [{"name": "F", "scale": 100.0, "receivers": recs, "zones": [], "subzones": []}], "tuning": {}}


def _hass(tmp_path):
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {}
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [])
    run(st.save_layout(hass, _layout()))
    return hass


def _prepared(hass):
    """A round's window, as collect_round makes it."""
    coords = st.get_layout(hass)
    return {"samples": {}, "receivers": cal_mod._build_receiver_map(coords, "F"), "all_placed_slugs": cal_mod._all_placed_slugs(coords)}


def _dump(bias, rng, stamp):
    """A bermuda.dump_devices payload: each scanner advertises its beacon and
    the other scanners' readings of it live on its own device."""
    devices = {}
    for tx, a in ADDR.items():
        adverts = {}
        for rx, b in ADDR.items():
            if rx == tx:
                continue
            true = math.hypot(POS[tx][0] - POS[rx][0], POS[tx][1] - POS[rx][1])
            adverts[b] = {"scanner_address": b, "stamp": stamp, "rssi_distance_raw": true * bias[rx] * rng.uniform(0.95, 1.05)}
        devices[a] = {"_is_scanner": True, "name": f"Proxy {tx}", "address": a, "adverts": adverts}
    return devices


RESULT = {"receivers": {"r0": 1.05, "r1": 1.05, "r2": 0.82, "r3": 1.05, "r4": 1.05}, "pairs_used": 20,
          "error_factor_before": 1.3, "error_factor_after": 1.1}


def _write(hass, result=RESULT, auto=False):
    async def write():
        async with st.LAYOUT_LOCK:
            layout = st.get_layout_for_edit(hass)
            return await cal_mod._write_floor_corrections(hass, layout, layout["floor"][0], result, auto=auto)
    return run(write())


def test_ingest_apply_reset_round_trip(tmp_path):
    hass = _hass(tmp_path)
    cal = _prepared(hass)
    rng = random.Random(3)
    for k in range(12):
        cal_mod._ingest_dump(cal, _dump({s: 1.0 for s in ADDR}, rng, stamp=1000.0 + k))
    assert len(cal["samples"]) == 20 and all(len(v) == 12 for v in cal["samples"].values())
    assert all(type(v) is float for values in cal["samples"].values() for v in values)
    assert set(cal["matched_placed"]) == set(ADDR)  # every placement matched by its address

    assert _write(hass) == (5, [])
    floor = st.get_layout(hass)["floor"][0]
    assert {r["entity_id"]: r.get("correction") for r in floor["receivers"]} == RESULT["receivers"]
    assert floor["calibration"]["auto"] is False and floor["calibration"]["pairs_used"] == 20

    assert run(cal_mod.reset_corrections(hass, "F")) == 5
    floor = st.get_layout(hass)["floor"][0]
    assert all("correction" not in r for r in floor["receivers"]) and "calibration" not in floor


def test_stale_adverts_strangers_and_self_readings_are_ignored(tmp_path):
    hass = _hass(tmp_path)
    cal = _prepared(hass)
    dump = _dump({s: 1.0 for s in ADDR}, random.Random(2), 1000.0)
    dump[ADDR["r0"]]["adverts"][ADDR["r1"]]["stamp"] = 900.0  # 100 s older than the newest advert
    dump[ADDR["r0"]]["adverts"][ADDR["r0"]] = {"scanner_address": ADDR["r0"], "stamp": 1000.0, "rssi_distance_raw": 0.4}
    dump["ff:ff:ff:ff:ff:ff"] = {"_is_scanner": True, "name": "Stranger", "address": "ff:ff:ff:ff:ff:ff",
                                 "adverts": {ADDR["r0"]: {"scanner_address": ADDR["r0"], "stamp": 1000.0, "rssi_distance_raw": 3.0}}}
    cal_mod._ingest_dump(cal, dump)
    assert "r0|r1" not in cal["samples"] and "r1|r0" in cal["samples"]
    assert not any("r0|r0" in k or "stranger" in k.lower() for k in cal["samples"])
    assert len(cal["samples"]) == 19


def test_scanner_matching_by_address_then_name_then_mac_tail():
    def rec(address=None):
        return {"address": address, "x": 0.0, "y": 0.0, "scale": 100.0, "floor": "F", "uid": None, "height": None}

    cal = {"receivers": {"office": rec("bb:bb:bb:bb:bb:02"), "kitchen_rrn00_aaaa01": rec(), "hall_rrn00_cccc10": rec()},
           "all_placed_slugs": {"office", "kitchen_rrn00_aaaa01", "hall_rrn00_cccc10"}}
    devices = {
        # Tier 0: the placement carries the scanner's address; the name is irrelevant.
        "bb:bb:bb:bb:bb:02": {"_is_scanner": True, "name": "Whatever", "address": "BB:BB:BB:BB:BB:02"},
        # Tier 1: the device name (slugified) is the placed slug.
        "aa:aa:aa:aa:aa:01": {"_is_scanner": True, "name": "kitchen_rrn00_aaaa01", "address": "aa:aa:aa:aa:aa:01"},
        # Tier 2: renamed, but its Bluetooth MAC sits within +3 of the slug's hex tail.
        "cc:cc:cc:cc:cc:12": {"_is_scanner": True, "name": "Renamed Hall", "address": "cc:cc:cc:cc:cc:12"},
        # Not a scanner at all.
        "dd:dd:dd:dd:dd:dd": {"_is_scanner": False, "name": "hall_rrn00_cccc10", "address": "dd:dd:dd:dd:dd:dd"},
    }
    matched = cal_mod._match_scanners(cal, devices)
    assert matched == {"bb:bb:bb:bb:bb:02": "office", "aa:aa:aa:aa:aa:01": "kitchen_rrn00_aaaa01", "cc:cc:cc:cc:cc:12": "hall_rrn00_cccc10"}
    assert set(cal["matched_placed"]) == {"office", "kitchen_rrn00_aaaa01", "hall_rrn00_cccc10"}


def test_ambiguous_mac_tail_matches_nothing():
    cal = {"receivers": {"hall_rrn00_cccc10": {"address": None, "x": 0.0, "y": 0.0, "scale": 100.0, "floor": "F", "uid": None, "height": None}},
           "all_placed_slugs": {"hall_rrn00_cccc10"}}
    devices = {a: {"_is_scanner": True, "name": "Proxy", "address": a} for a in ("cc:cc:cc:cc:cc:11", "cc:cc:cc:cc:cc:12")}
    assert cal_mod._match_scanners(cal, devices) == {}


def test_true_distance_is_3d_only_when_both_heights_are_known():
    cal = {"receivers": {
        "a": {"x": 0.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": 0.3},
        "b": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": 2.2},
        "c": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "F", "height": None},
        "d": {"x": 300.0, "y": 0.0, "scale": 100.0, "floor": "Other", "height": 2.2},
    }}
    assert cal_mod._true_distance_m(cal, "a", "b") == pytest.approx(math.hypot(3.0, 1.9))
    assert cal_mod._true_distance_m(cal, "a", "c") == pytest.approx(3.0)
    assert cal_mod._true_distance_m(cal, "a", "d") is None


def test_a_proxy_can_keep_its_own_correction(tmp_path):
    """The laundry tablet, 2026-09-22: its distances read long up close and far
    too short across the room, so one multiplier cannot describe it.
    "calibrate": false leaves the correction its owner set, whatever is handed in."""
    hass = _hass(tmp_path)
    layout = st.get_layout(hass)
    for r in layout["floor"][0]["receivers"]:
        if r["entity_id"] == "r2":
            r["calibrate"] = False
            r["correction"] = 1.0
    run(st.save_layout(hass, layout))
    assert _write(hass, auto=True) == (4, [])
    after = {r["entity_id"]: r.get("correction") for r in st.get_layout(hass)["floor"][0]["receivers"]}
    assert after == {**RESULT["receivers"], "r2": 1.0}                      # left exactly as set


# --- sampling from the fork's scanner-ranging table ---------------------------


def _ranging(bias, rng, age=1.0):
    """The fork's scanner-ranging table for the same synthetic house as _dump."""
    scanners = {}
    for tx, a in ADDR.items():
        heard_by = {}
        for rx, b in ADDR.items():
            if rx == tx:
                continue
            true = math.hypot(POS[tx][0] - POS[rx][0], POS[tx][1] - POS[rx][1])
            heard_by[b] = {"distance": None, "distance_raw": true * bias[rx] * rng.uniform(0.95, 1.05), "rssi": -70, "age": age}
        scanners[a] = heard_by
    return {"version": 1, "stamp": 1000.0, "scanners": scanners}


def _directory():
    return {a: {"slug": f"proxy_{s}", "name": f"Proxy {s}", "unique_id": None, "address_wifi_mac": None, "last_seen_age": 1.0} for s, a in ADDR.items()}


def test_ranging_ingest_yields_the_same_samples_as_a_dump(tmp_path):
    hass = _hass(tmp_path)
    cal = _prepared(hass)
    bias = {s: 1.0 for s in ADDR}
    cal_mod._ingest_dump(cal, _dump(bias, random.Random(7), 1000.0))
    from_dump = {k: list(v) for k, v in cal["samples"].items()}

    cal["samples"] = {}
    cal_mod._ingest_ranging(cal, _ranging(bias, random.Random(7)), _directory())
    from_ranging = {k: list(v) for k, v in cal["samples"].items()}

    assert from_ranging == from_dump  # same pairs, same values, same rng draw order
    assert len(from_ranging) == 20  # five proxies hearing each other both ways


def test_ranging_ingest_drops_stale_unknown_and_bad_readings(tmp_path):
    hass = _hass(tmp_path)
    cal = _prepared(hass)
    bias = {s: 1.0 for s in ADDR}
    table = _ranging(bias, random.Random(1))
    a0, a1, a2 = ADDR["r0"], ADDR["r1"], ADDR["r2"]
    table["scanners"][a0][a1]["age"] = cal_mod.STALE_ADVERT_SECS + 1  # too old
    table["scanners"][a0][a2]["distance_raw"] = 0  # no range
    table["scanners"][a1]["ff:ff:ff:ff:ff:ff"] = {"distance_raw": 3.0, "age": 1.0}  # not a placed scanner
    table["scanners"]["ee:ee:ee:ee:ee:ee"] = {a0: {"distance_raw": 3.0, "age": 1.0}}
    table["scanners"][a1][a1] = {"distance_raw": 3.0, "age": 1.0}  # hears itself

    cal_mod._ingest_ranging(cal, table, _directory())

    assert "r0|r1" not in cal["samples"] and "r0|r2" not in cal["samples"]
    assert "r1|r1" not in cal["samples"]
    assert not any("ff:ff" in k or "ee:ee" in k for k in cal["samples"])
    assert len(cal["samples"]) == 18
    # Garbage shapes are ignored rather than raised.
    cal_mod._ingest_ranging(cal, None, _directory())
    cal_mod._ingest_ranging(cal, {"scanners": "nope"}, _directory())
    cal_mod._ingest_ranging(cal, {"scanners": {a0: "nope"}}, None)
    assert len(cal["samples"]) == 18


def test_collect_samples_prefers_ranging_and_falls_back_to_dump(tmp_path, monkeypatch):
    hass = _hass(tmp_path)
    cal = _prepared(hass)
    bias = {s: 1.0 for s in ADDR}
    dumps = []

    async def fake_dump(_hass):
        dumps.append(1)
        return _dump(bias, random.Random(2), 1000.0)

    monkeypatch.setattr(cal_mod, "_dump_devices", fake_dump)
    monkeypatch.setattr(cal_mod.bermuda_source, "async_get_scanner_ranging", lambda _h, max_age=None: _ranging(bias, random.Random(2)))
    monkeypatch.setattr(cal_mod.bermuda_source, "async_get_scanner_directory", lambda _h: _directory())

    assert run(cal_mod._collect_samples(hass, cal)) == "ranging"
    assert dumps == [] and len(cal["samples"]) == 20

    # Stock Bermuda: no ranging table, so the dump service is used.
    monkeypatch.setattr(cal_mod.bermuda_source, "async_get_scanner_ranging", lambda _h, max_age=None: None)
    assert run(cal_mod._collect_samples(hass, cal)) == "dump"
    assert dumps == [1]

    # A table without a directory to name the scanners also falls back.
    monkeypatch.setattr(cal_mod.bermuda_source, "async_get_scanner_ranging", lambda _h, max_age=None: _ranging(bias, random.Random(2)))
    monkeypatch.setattr(cal_mod.bermuda_source, "async_get_scanner_directory", lambda _h: None)
    assert run(cal_mod._collect_samples(hass, cal)) == "dump"
    assert dumps == [1, 1]
