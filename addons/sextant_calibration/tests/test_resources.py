"""The add-on's browser module: served from its own folder, and loaded on every page while it is set up."""
import asyncio
from pathlib import Path

import pytest

import sextant_calibration as calibration
from homeassistant.exceptions import ConfigEntryNotReady
from sextant_calibration import resources
from test_setup import _house, _set_up

URL = f"/sextant_calibration/{calibration._CODE_VERSION}"
MODULE = f"{URL}/sextant-calibration.js"


@pytest.fixture
def pages(monkeypatch):
    """What was added to and removed from every page, in order."""
    calls = []
    monkeypatch.setattr(resources, "add_extra_js_url", lambda hass, url: calls.append(("add", url)))
    monkeypatch.setattr(resources, "remove_extra_js_url", lambda hass, url: calls.append(("remove", url)))
    return calls


def _unload(house):
    asyncio.run(calibration.async_unload_entry(house.hass, house.entry))
    while house.entry.on_unload:   # as Home Assistant does after it
        house.entry.on_unload.pop()()


def test_only_its_own_frontend_folder_is_served(tmp_path, pages):
    house = _house(tmp_path)
    _set_up(house)
    (served,) = house.static
    assert (served.url_path, Path(served.path)) == (URL, Path(calibration.__file__).parent / "frontend")
    assert (Path(served.path) / MODULE.rpartition("/")[2]).is_file()
    assert {p.suffix for p in Path(served.path).iterdir()} == {".js"}
    assert pages == [("add", MODULE)]


def test_a_second_setup_of_the_same_version_registers_no_path_again(tmp_path, pages):
    house = _house(tmp_path)
    _set_up(house)
    _unload(house)
    _set_up(house)
    assert len(house.static) == 1
    assert pages == [("add", MODULE), ("remove", MODULE), ("add", MODULE)]


def test_new_code_gets_a_path_of_its_own_and_takes_the_old_module_off(tmp_path, pages, monkeypatch):
    house = _house(tmp_path)
    _set_up(house)
    _unload(house)
    monkeypatch.setattr(calibration, "_CODE_VERSION", "9.9.9")
    _set_up(house)
    assert [s.url_path for s in house.static] == [URL, "/sextant_calibration/9.9.9"]
    assert pages == [("add", MODULE), ("remove", MODULE), ("add", "/sextant_calibration/9.9.9/sextant-calibration.js")]


def test_while_it_waits_for_the_core_no_page_loads_it(tmp_path, pages):
    house = _house(tmp_path, release=None)
    with pytest.raises(ConfigEntryNotReady):
        _set_up(house)
    assert pages == house.static == []


def test_a_setup_that_fails_after_it_takes_the_module_off_again(tmp_path, pages):
    house = _house(tmp_path)

    async def forward(entry, platforms):
        assert pages == [("add", MODULE)]   # before the sensor
        raise RuntimeError("no")

    house.hass.config_entries.async_forward_entry_setups = forward
    with pytest.raises(RuntimeError):
        _set_up(house)
    for stop in house.entry.on_unload:   # as Home Assistant does after a failed setup too
        stop()
    assert pages == [("add", MODULE), ("remove", MODULE)]
