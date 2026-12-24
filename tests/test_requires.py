"""The dependency check: parent present and new enough, or a Repairs notice (sextant/requires.py)."""
import asyncio
import types

import pytest

import sextant
from sextant import bermuda_source, requires
from sextant.const import MIN_BERMUDA_FORK

from conftest import make_hass
from test_setup import _Entry, _full_hass, run

KW = dict(domain="sextant", needs="bermuda", name="Bermuda", url="https://example.invalid", minimum="2026.12.18.1")


def issues(hass):
    return hass.data.get("issues", {})


def test_versions_compare_by_number_not_by_text():
    assert requires.parse_version("2026.12.9.1") < requires.parse_version("2026.12.24.2")
    assert requires.parse_version("v2026.12.24.2") == (2026, 12, 24, 2)
    assert requires.parse_version("0.8.1-beta") is None and requires.parse_version(None) is None


def test_the_verdict():
    assert requires.verdict(False, None, "2026.12.26.1") == "missing"
    assert requires.verdict(True, "2026.12.24.2", "2026.12.26.1") == "too_old"
    assert requires.verdict(True, "2026.12.26.1", "2026.12.26.1") == "ok"
    assert requires.verdict(True, "dev", "2026.12.26.1") == "ok", "a development build is not refused"


def test_report_raises_then_clears_the_issue(tmp_path):
    hass = make_hass(tmp_path)
    assert requires.report(hass, state="too_old", installed="2026.12.1.1", **KW) is False
    issue = issues(hass)[("sextant", "needs_bermuda")]
    assert issue["translation_key"] == "needs_too_old" and issue["translation_placeholders"]["installed"] == "2026.12.1.1"
    assert issue["severity"] == "warning" and issue["is_fixable"] is False
    assert requires.report(hass, state="ok", installed="2026.12.18.1", **KW) is True
    assert ("sextant", "needs_bermuda") not in issues(hass)


def test_report_of_a_missing_parent_is_an_error(tmp_path):
    hass = make_hass(tmp_path)
    assert requires.report(hass, state="missing", installed=None, **KW) is False
    issue = issues(hass)[("sextant", "needs_bermuda")]
    assert issue["translation_key"] == "needs_missing" and issue["severity"] == "error"
    assert issue["translation_placeholders"] == {
        "name": "Bermuda", "installed": "", "minimum": "2026.12.18.1", "url": "https://example.invalid"}


def test_read_manifest_version(tmp_path):
    manifest = tmp_path / "manifest.json"
    assert requires.read_manifest_version(str(manifest)) is None
    for text, version in (('{"version": "1.2.3"}', "1.2.3"), ("{}", None), ("[]", None), ("not json", None)):
        manifest.write_text(text)
        assert requires.read_manifest_version(str(manifest)) == version


# --- The core's own check of Bermuda ------------------------------------------ #

NOTICE = ("sextant", "needs_bermuda")


@pytest.fixture
def house(tmp_path, monkeypatch):
    """Sextant's setup on a fake Home Assistant with the fork loaded, its manifest at `house.version`."""
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    hass.data["sextant"] = {}
    house = types.SimpleNamespace(hass=hass, entry=entry, version=MIN_BERMUDA_FORK, listeners={})
    hass.bus.async_listen = lambda event, cb: (house.listeners.update({event: cb}) or (lambda: house.listeners.pop(event, None)))

    async def register_panel(_hass, **kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    monkeypatch.setattr(bermuda_source, "_bermuda_api", lambda: types.SimpleNamespace(async_get_coordinator=lambda hass: None))
    monkeypatch.setattr(requires, "read_manifest_version", lambda path: house.version)
    yield house
    if hass.data.get("sextant_initialized"):
        run(sextant.async_unload_entry(hass, entry))


def test_no_bermuda_is_an_error_notice(house):
    house.hass.config_entries.async_entries = lambda domain: []
    run(sextant._check_bermuda(house.hass))
    issue = issues(house.hass)[NOTICE]
    assert issue["translation_key"] == "needs_missing" and issue["severity"] == "error"


def test_an_old_fork_is_a_warning_and_sextant_still_sets_up(house):
    house.version = "2026.12.15.1"
    assert run(sextant.async_setup_entry(house.hass, house.entry)) is True
    issue = issues(house.hass)[NOTICE]
    assert issue["translation_key"] == "needs_too_old" and issue["severity"] == "warning"
    assert issue["translation_placeholders"]["installed"] == "2026.12.15.1"
    assert issue["translation_placeholders"]["minimum"] == MIN_BERMUDA_FORK


def test_a_new_enough_fork_raises_nothing(house):
    run(sextant._check_bermuda(house.hass))
    assert issues(house.hass) == {}


def test_upstream_bermuda_raises_nothing(house, monkeypatch):
    house.version = "0.8.1"
    run(sextant._check_bermuda(house.hass))
    assert NOTICE in issues(house.hass)
    monkeypatch.setattr(bermuda_source, "_bermuda_api", lambda: None)
    run(sextant._check_bermuda(house.hass))
    assert issues(house.hass) == {}


def test_a_bermuda_hot_reload_checks_again(house):
    house.version = "2026.12.15.1"
    run(sextant.async_setup_entry(house.hass, house.entry))
    house.version = MIN_BERMUDA_FORK
    on_reload = house.listeners["hot_reload"]
    run(on_reload(types.SimpleNamespace(data={"domain": "sextant", "ok": True})))
    assert NOTICE in issues(house.hass), "another integration's reload is not ours to act on"
    run(on_reload(types.SimpleNamespace(data={"domain": "bermuda", "ok": True})))
    assert issues(house.hass) == {}
    for stop in house.entry.on_unload:
        stop()
    assert "hot_reload" not in house.listeners


def test_a_check_that_fails_does_not_stop_setup(house, monkeypatch):
    def broken():
        raise RuntimeError("half-loaded Bermuda")

    monkeypatch.setattr(sextant.requires, "report", lambda *a, **k: broken())
    assert run(sextant.async_setup_entry(house.hass, house.entry)) is True
    assert issues(house.hass) == {}


def test_setup_does_not_wait_for_the_check(house):
    house.version = "2026.12.15.1"
    inline = house.hass.async_add_executor_job

    async def slow_manifest(func, *args):
        if func is requires.read_manifest_version:
            await asyncio.sleep(0)   # the fake background task is dropped at its first real wait
        return await inline(func, *args)

    house.hass.async_add_executor_job = slow_manifest
    assert run(sextant.async_setup_entry(house.hass, house.entry)) is True
    assert issues(house.hass) == {}, "setup sat through the check"
