"""A synthetic house on the core's real interface: five proxies on a 10 m square, each hearing every other's beacon.

Copied from the core's tests/test_calibration_chain.py.
"""
import asyncio
import math
import types

import sextant
import sextant.api
from conftest import make_hass
from sextant import storage as st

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
