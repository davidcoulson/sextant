"""Real engine passes with a recording open, read back from the files."""
import asyncio
import json
from collections import Counter

import pytest

import sextant
import cycle_house as house
from sextant import cycle_log, cycle_recorder, world
from test_cycle_recorder import _absent, _always_off, _folders, _lines  # noqa: F401 - the fixture is used by being here


def test_what_real_engine_passes_leave_on_disk(tmp_path, monkeypatch, caplog):
    async def scenario():
        hass, bermuda, asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        for x in (2.0, 2.2):
            bermuda(True, x)
            assert not await sextant._cycle_once(hass)
        bermuda(False)   # an older Bermuda, or none: the engine reads the distance sensors
        monkeypatch.setattr(sextant.asyncio, "sleep", _at_once)
        await sextant._cycle_once(hass)
        assert world.mode == "record"
        bermuda(True, 2.2)   # else the last pass is not written
        await cycle_recorder.async_close(hass)
        return asked.reads

    asked = asyncio.run(scenario())
    assert not [r for r in caplog.records if r.levelname in ("WARNING", "ERROR")]
    lines = _lines(tmp_path)
    assert {line["n"] for line in lines if line["k"] == "tick"} == {"start.layout", "platform.sensor", "cycle"}
    reads = [line for line in lines if line["k"] == "read"]
    assert {"store.layout", "bermuda.async_get_readings", "state", "entity_ids"} <= {line["n"] for line in reads}

    # Each answer once a tick.
    assert [key for key, n in Counter((line["i"], line["n"], json.dumps(line["a"])) for line in reads).items() if n > 1] == []

    # Nothing of the house that the engine did not ask for by domain and name.
    for line in reads:
        if line["n"] in ("states", "entity_ids"):
            domain, contains = [*line["a"]["__t"], ""][:2]
            assert domain and line["v"] != [], line["a"]
            for found in line["v"] if isinstance(line["v"], list) else ():
                entity_id = found["e"] if isinstance(found, dict) else found
                assert entity_id.startswith(f"{domain}.") and contains in entity_id

    assert _absent(tmp_path, house.PHONE_ID, house.UNRELATED_KEY, house.CAMERA_KEY)

    # And the reader answers all that the engine asked.
    reader = cycle_log.Reader(str(_folders(tmp_path)[0]))
    left = {i: [read for read in asked if read[0] == i] for i, *_ in asked}
    for tick in reader.ticks():
        for i, name, args in left.pop(tick["i"], ()):
            reader.answer(i, name, args, None)
    assert reader.misses == {} and set(left) <= {None}


@pytest.mark.parametrize("recording", [False, True])
@pytest.mark.parametrize("tracked", [set(), {"phone"}], ids=["no devices", "too few readings"])
def test_a_quiet_pass_says_it_has_waited(tmp_path, monkeypatch, tracked, recording):
    """Else the loop waits a cycle more on top."""
    async def scenario():
        hass, _bermuda, _asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        if not recording:
            world.off()
        monkeypatch.setattr(sextant.bermuda_source, "async_get_tracked_device_prefixes", lambda hass: tracked)
        monkeypatch.setattr(sextant.bermuda_source, "async_get_readings", lambda hass, **_kw: {})
        waits = []

        async def sleep(secs, result=None):
            waits.append(secs)

        with monkeypatch.context() as quiet:
            quiet.setattr(sextant.asyncio, "sleep", sleep)
            assert await sextant._cycle_once(hass) is True
        assert waits == [10]

    asyncio.run(scenario())


async def _at_once(_secs, result=None):
    return result
