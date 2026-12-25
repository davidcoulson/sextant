"""sensor.<thing>_sextant_nearest_proxy: the closest placed proxy, held against near-ties."""
from custom_components import sextant as core
from custom_components.sextant import bermuda_source


def test_nearest_proxy_name_and_hold(monkeypatch):
    said, asked = [], []
    directory = {"aa": {"name": "Hall Proxy aa1111"}, "bb": {"name": "Porch Proxy bb2222"}}
    monkeypatch.setattr(bermuda_source, "async_get_scanner_directory", lambda hass: asked.append(1) or directory)
    monkeypatch.setattr(core, "update_sextant_sensor_state", lambda hass, entity, state: said.append((entity, state)))
    monkeypatch.setattr(core, "_nearest_proxy", {})

    def cycle(a=None, b=None):
        receivers = [{"entity_id": slug, "address": address, **({} if d is None else {"distance": d})}
                     for slug, address, d in (("hall", "aa", a), ("porch", "bb", b))]
        core._publish_nearest_proxy(None, {"entity": "cat", "data": {"floor": [{"receivers": receivers}]}})
        return said[-1]

    assert cycle(2.0, 3.0) == ("sensor.cat_sextant_nearest_proxy", "Hall Proxy aa1111")
    assert cycle(2.0, 1.7)[1] == "Hall Proxy aa1111"      # closer, but not by 20%: held
    assert cycle(2.0, 1.5)[1] == "Porch Proxy bb2222"
    assert cycle(2.0, 1.5)[1] == "Porch Proxy bb2222" and len(asked) == 2   # asked on changes only
    assert cycle(a=4.0)[1] == "Hall Proxy aa1111"         # the held one stopped hearing it
    assert cycle()[1] == "unknown"
    directory.clear()
    assert cycle(a=1.0)[1] == "hall"                       # no directory: the placement's label
    directory["aa"] = {"name": "Hall Proxy aa1111"}
    assert cycle(a=1.0)[1] == "Hall Proxy aa1111"         # and the name once there is one
