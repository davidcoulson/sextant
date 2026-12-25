"""sensor.<thing>_sextant_nearest_proxy: the closest placed proxy, held against near-ties."""
import asyncio
import time

import sextant as core
from sextant import bermuda_source
from conftest import make_hass


def test_nearest_proxy_name_and_hold(monkeypatch):
    said = []
    directory = {"aa": {"name": "Hall Proxy aa1111"}, "bb": {"name": "Porch Proxy bb2222"}}
    monkeypatch.setattr(bermuda_source, "async_get_scanner_directory", lambda hass: directory)
    monkeypatch.setattr(core, "get_layout", lambda hass: {"floor": []})
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda hass, entity, state: said.append((entity, state)))
    monkeypatch.setattr(core, "_nearest_proxy", {})
    monkeypatch.setattr(core, "_proxy_names", {})

    def names():   # the liveness tick, which asks Bermuda what each proxy is called
        asyncio.run(core.async_resolve_receiver_addresses(make_hass()))

    def cycle(*readings):   # (slug, address, metres), each on a floor of its own
        floors = [{"receivers": [{"entity_id": s, "address": a, "distance": d}]} for s, a, d in readings]
        core._publish_nearest_proxy(None, {"entity": "cat", "data": {"floor": floors}})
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


def test_a_thing_gone_quiet_reads_unknown(monkeypatch):
    said = {}
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda h, e, s, a=None: said.__setitem__(e, s))
    monkeypatch.setattr(core, "get_layout", lambda h: {"floor": []})
    monkeypatch.setattr(core, "apitricords", [{"ent": "cat", "updated": time.time() - 10_000}])
    monkeypatch.setattr(core, "_nearest_proxy", {"cat": "aa"})
    asyncio.run(core.prune_stale_positions(make_hass()))
    assert said["sensor.cat_sextant_nearest_proxy"] == "unknown" and "cat" not in core._nearest_proxy
