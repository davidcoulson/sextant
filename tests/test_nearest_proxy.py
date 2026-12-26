"""sensor.<thing>_sextant_nearest_proxy: the closest placed proxy, held against near-ties."""
import asyncio
import time

import pytest

import sextant as core
from sextant import bermuda_source
from conftest import make_hass


def test_nearest_proxy_name_and_hold(monkeypatch):
    said = []
    directory = {"aa": {"name": "Hall Proxy aa1111"}, "bb": {"name": "Porch Proxy bb2222"}}
    monkeypatch.setattr(bermuda_source, "async_get_scanner_directory", lambda hass: directory)
    monkeypatch.setattr(core, "get_layout", lambda hass: {"floor": []})
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda hass, entity, state: said.append((entity, state)))
    monkeypatch.setattr(core._engine, "nearest_proxy", {})
    monkeypatch.setattr(core, "_proxy_names", {})

    def names():   # the liveness tick, which asks Bermuda what each proxy is called
        asyncio.run(core.async_resolve_receiver_addresses(make_hass()))

    def cycle(*readings):   # (slug, address, metres), each on a floor of its own
        floors = [{"receivers": [{"entity_id": s, "address": a, "distance": d}]} for s, a, d in readings]
        core._publish_nearest_proxy(core._engine, None, {"entity": "cat", "data": {"floor": floors, "tuning": {"nearest_proxy_secs": 0}}})
        return said[-1][1]

    hall, porch = lambda d: ("hall", "aa", d), lambda d: ("porch", "bb", d)
    assert cycle(hall(2.0)) == "hall" and said[-1][0] == "sensor.cat_sextant_nearest_proxy"   # no names yet
    names()
    assert cycle(hall(2.0), porch(3.0)) == "Hall Proxy aa1111"
    assert cycle(hall(2.0), porch(1.7)) == "Hall Proxy aa1111"     # closer, but not by 20%: held
    assert cycle(hall(2.0), porch(1.5)) == "Porch Proxy bb2222"
    directory["bb"] = {"name": "Deck Proxy bb2222"}
    names()
    assert cycle(hall(2.0), porch(1.5)) == "Deck Proxy bb2222"     # a rename, the same proxy still nearest
    assert cycle(hall(1.5), porch(2.0), hall(3.0)) == "Hall Proxy aa1111"   # placed twice: its nearer reading
    assert cycle() == "unknown"
    # A placement without an address keeps its hold too.
    assert cycle(("shed", None, 2.0), ("gate", None, 2.1)) == "shed"
    assert cycle(("shed", None, 2.0), ("gate", None, 1.9)) == "shed"


def _held(monkeypatch, secs=None):
    """cycle(t, proxy=metres, ...) -> what the sensor says at second t; until= repeats it every 4 s up to then."""
    said = []
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda hass, entity, state: said.append(state))
    for table in ("nearest_proxy", "nearest_proxy_challenge"):
        monkeypatch.setattr(core._engine, table, {})
    monkeypatch.setattr(core, "_proxy_names", {})
    tuning = {} if secs is None else {"nearest_proxy_secs": secs}

    def cycle(t, until=None, placed=("hall", "porch", "shed"), rows=(), **metres):   # the placed ones it does not name are not heard
        receivers = [{"entity_id": s, "cords": {"x": 1, "y": 1}} for s in placed if s not in metres] \
            + [{"entity_id": s, "distance": d} for s, d in metres.items()] + list(rows)
        for at in [t] if until is None else [*range(t, until, 4), until]:
            monkeypatch.setattr(core.time, "monotonic", lambda: 1000.0 + at)
            core._publish_nearest_proxy(core._engine, None, {"entity": "cat", "data": {"floor": [{"receivers": receivers}], "tuning": tuning}})
        return said[-1]

    return cycle


@pytest.mark.parametrize(("setting", "secs"), [(None, 120), (30, 30)])
def test_another_proxy_takes_over_only_after_the_hold(monkeypatch, setting, secs):
    cycle = _held(monkeypatch, setting)
    assert cycle(0, hall=2.0, porch=3.0) == "hall"      # a first pick is immediate
    assert cycle(10, until=9 + secs, hall=2.0, porch=1.4) == "hall"
    assert cycle(10 + secs, hall=2.0, porch=1.4) == "porch"
    assert cycle(11 + secs, hall=1.4, porch=2.0) == "porch"   # the way back waits too


@pytest.mark.parametrize("lapse", [{"hall": 2.0, "porch": 1.9}, {"hall": 2.0}, {"hall": 2.0, "porch": 1.4, "shed": 1.0}])
def test_a_challenger_that_drops_out_starts_over(monkeypatch, lapse):
    cycle = _held(monkeypatch)
    cycle(0, hall=2.0)
    cycle(10, until=69, hall=2.0, porch=1.4)
    assert cycle(70, **lapse) == "hall"
    assert cycle(71, until=190, hall=2.0, porch=1.4) == "hall"    # 119 s since it came back
    assert cycle(191, hall=2.0, porch=1.4) == "porch"


def test_cycles_that_never_reach_the_sensor_start_the_challenger_over(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(-1, hall=2.0)
    cycle(0, hall=2.0, porch=1.4)
    assert cycle(130, until=249, hall=2.0, porch=1.4) == "hall"
    assert cycle(250, hall=2.0, porch=1.4) == "porch"


def test_the_held_proxy_missing_a_cycle_keeps_its_name(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(0, hall=2.0)
    assert cycle(10, porch=5.0, shed=6.0) == "hall"
    assert cycle(14, hall=2.0, porch=5.0) == "hall"
    assert cycle(18, until=133, porch=5.0) == "hall"
    assert cycle(134, porch=5.0) == "porch"    # 120 s since the hall was last heard


def test_the_held_proxy_unheard_for_the_whole_hold_goes_to_whichever_is_nearest(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(0, hall=2.0)
    for t in range(4, 116, 8):    # two rivals take turns: neither lasts
        assert cycle(t, porch=5.0, shed=6.0) == cycle(t + 4, porch=6.0, shed=4.0) == "hall"
    assert cycle(120, porch=5.0, shed=6.0) == "porch"


def test_the_held_proxy_no_longer_placed_switches_at_once(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(0, hall=2.0)
    assert cycle(4, placed=(), porch=5.0) == "porch"
    assert cycle(8, placed=(), rows=[{"entity_id": "porch"}], shed=5.0) == "shed"    # its row stays, without a place


def test_a_challenge_goes_on_while_the_held_proxy_is_unheard(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(-1, hall=2.0)
    cycle(0, until=59, hall=2.0, porch=1.4)
    assert cycle(60, until=119, porch=1.4) == "hall"
    assert cycle(120, porch=1.4) == "porch"
    assert cycle(124, until=239, hall=2.0) == "porch"    # held from its own last reading
    assert cycle(240, hall=2.0) == "hall"


def test_the_name_is_that_of_the_nearer_placement(monkeypatch):
    cycle = _held(monkeypatch)
    old = {"entity_id": "old", "address": "aa", "cords": {"x": 1, "y": 1}}
    assert cycle(0, rows=[{"entity_id": "new", "address": "aa", "distance": 1.0}, {**old, "distance": 3.0}]) == "new"
    assert cycle(4, rows=[{"entity_id": "new", "address": "aa", "distance": 1.0}, old]) == "new"


def test_the_pick_after_a_silence_is_a_first_pick(monkeypatch):
    cycle = _held(monkeypatch)
    cycle(0, hall=2.0)
    cycle(10, hall=2.0, porch=1.4)
    assert cycle(20) == "unknown"
    assert "cat" not in core._engine.nearest_proxy and "cat" not in core._engine.nearest_proxy_challenge
    assert cycle(21, hall=2.0, porch=1.4) == "porch"


def test_no_hold_at_zero(monkeypatch):
    cycle = _held(monkeypatch, secs=0)
    assert cycle(0, hall=2.0) == "hall"
    assert cycle(1, hall=2.0, porch=1.7) == "hall"
    assert cycle(2, hall=2.0, porch=1.5) == "porch"
    assert cycle(3, hall=2.0) == "hall"


def test_a_thing_gone_quiet_reads_unknown(monkeypatch):
    said = {}
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda h, e, s, a=None: said.__setitem__(e, s))
    monkeypatch.setattr(core, "get_layout", lambda h: {"floor": []})
    monkeypatch.setattr(core, "apitricords", [{"ent": "cat", "updated": time.time() - 10_000}])
    monkeypatch.setattr(core._engine, "nearest_proxy", {"cat": ("aa", 0.0)})
    monkeypatch.setattr(core._engine, "nearest_proxy_challenge", {"cat": ("bb", 0.0, 0.0)})
    asyncio.run(core.prune_stale_positions(core._engine, make_hass()))
    assert said["sensor.cat_sextant_nearest_proxy"] == "unknown" and "cat" not in core._engine.nearest_proxy
    assert "cat" not in core._engine.nearest_proxy_challenge
