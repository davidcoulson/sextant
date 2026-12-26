"""A synthetic house on the core's real interface: five proxies on a 10 m square, each hearing every other's beacon.

Copied from the core's tests/test_calibration_chain.py.
"""
import asyncio
import math
import random
import types

import sextant
import sextant.api
import sextant.bermuda_source
from conftest import make_hass
from sextant import calibration as core_cal
from sextant import storage as st
from sextant_calibration import calibration

ADDR = {f"r{i}": f"aa:aa:aa:aa:aa:{i:02x}" for i in range(5)}
POS = {"r0": (1, 1), "r1": (9, 1), "r2": (9, 9), "r3": (1, 9), "r4": (5, 5)}  # metres


def layout():
    recs = [{"entity_id": s, "address": ADDR[s], "cords": {"x": x * 100, "y": y * 100}} for s, (x, y) in POS.items()]
    return {"floor": [{"name": "F", "scale": 100.0, "receivers": recs, "zones": [], "subzones": []}], "tuning": {}}


def house(tmp_path):
    """Home Assistant with that layout saved and the core's own interface."""
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {}
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [])
    asyncio.run(st.save_layout(hass, layout()))
    hass.data["sextant"]["api"] = sextant.api.SextantApi(hass)
    return hass


def dump(bias, rng, stamp):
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


def rounds(count=12):
    """The same dumps each time: every proxy honest but r2, which reads 30 % long."""
    rng, bias = random.Random(3), {**dict.fromkeys(ADDR, 1.0), "r2": 1.3}
    return [dump(bias, rng, 1000.0 + k) for k in range(count)]


def sampled(tmp_path, monkeypatch, target="sextant"):
    """(hass, cal): the house after 12 rounds, its corrections going to ``target``. Later rounds bring nothing."""
    hass = house(tmp_path)
    changed = st.get_layout_for_edit(hass)
    changed["tuning"]["calibration_target"] = target
    asyncio.run(st.save_layout(hass, changed))
    feed = iter(rounds())

    async def next_dump(hass):
        return next(feed, {})

    monkeypatch.setattr(sextant.bermuda_source, "async_get_scanner_ranging", lambda hass, max_age=None: None)
    monkeypatch.setattr(core_cal, "_dump_devices", next_dump)
    cal = calibration.get_state(hass)
    cal["receivers"] = calibration.receiver_map(sextant.api.get(hass).proxies())
    for _ in range(12):
        asyncio.run(calibration.round_once(hass, cal))
    return hass, cal
