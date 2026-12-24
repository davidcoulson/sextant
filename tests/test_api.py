"""hass.data["sextant"]["api"], what an add-on integration gets of Sextant (api.py)."""
import asyncio
import json

import pytest

import sextant
import cycle_house as house
from sextant import api, cycle_recorder
from conftest import make_hass
from test_cycle_recorder import _always_off  # noqa: F401 - the fixture is used by being here
from test_setup import _Entry, _full_hass


def _with_layout(tmp_path, layout):
    hass = make_hass(tmp_path)
    hass.data["sextant"] = {"layout": layout}
    hass.data["sextant"]["api"] = api.SextantApi(hass)
    return hass


def test_the_api_is_there_while_set_up_and_gone_when_unloaded(tmp_path, monkeypatch):
    async def register_panel(_hass, **_kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    assert api.get(hass) is None

    async def scenario():
        for _ in range(2):   # a reload brings it back
            assert await sextant.async_setup_entry(hass, entry) is True
            assert api.get(hass) is hass.data["sextant"]["api"]
            assert api.get(hass).interface == api.INTERFACE == 1
            assert api.get(hass).release == sextant._CODE_VERSION
            assert "layout_version" in hass.data["sextant"]   # added to what was there
            assert await sextant.async_unload_entry(hass, entry) is True
            assert api.get(hass) is None and "layout_version" in hass.data["sextant"]

    asyncio.run(scenario())


def test_release_is_the_code_that_made_the_object(tmp_path, monkeypatch):
    monkeypatch.setattr(sextant, "_CODE_VERSION", "1.2.3")
    held = api.SextantApi(make_hass(tmp_path))
    monkeypatch.setattr(sextant, "_CODE_VERSION", "1.2.4")
    assert held.release == "1.2.3"


def test_pet_activity_is_a_copy_joined_with_class_and_owner(tmp_path, monkeypatch):
    layout = {"thing_classes": {"socks": "cat", "bag": "tag"}, "thing_owners": {"socks": "person.socks"}}
    hass = _with_layout(tmp_path, layout)
    monkeypatch.setattr(sextant, "_cat_activity", {"socks": {"3600": 2.5}, "forgotten": {"3600": 1.0}})
    got = api.get(hass).pet_activity()
    assert got["fast_weight"] == sextant.activity_mod.FAST_WEIGHT
    assert got["things"] == {"socks": {"class": "cat", "owner": "person.socks", "buckets": {"3600": 2.5}},
                             "bag": {"class": "tag", "owner": None, "buckets": {}}}
    got["things"]["socks"]["buckets"]["3600"] = 99
    got["things"]["bag"]["buckets"]["3600"] = 99
    assert sextant._cat_activity == {"socks": {"3600": 2.5}, "forgotten": {"3600": 1.0}}


@pytest.mark.parametrize("layout", [[], {}])
def test_pet_activity_before_there_is_a_layout(tmp_path, layout):
    assert api.get(_with_layout(tmp_path, layout)).pet_activity()["things"] == {}


def test_pet_activity_never_carries_a_secret_device_id(tmp_path):
    made_up = "A1B2C3D4E5F60718293A4B5C6D7E8F90"
    hass = _with_layout(tmp_path, {"thing_classes": {"socks": "cat"}, "thing_ids": {"socks": made_up}})
    text = json.dumps(api.get(hass).pet_activity())
    assert "socks" in text and made_up not in text


def test_after_cycle_callbacks_survive_a_core_reload_and_one_that_raises_is_contained(tmp_path):
    hass = _with_layout(tmp_path, {})
    calls = []

    def bad():
        raise ValueError("an add-on's bug")

    def cancelled():
        raise asyncio.CancelledError   # not an Exception: it would end the positioning loop

    api.get(hass).after_cycle(bad)
    api.get(hass).after_cycle(cancelled)
    remove = api.get(hass).after_cycle(lambda: calls.append("good"))
    api.run_after_cycle(hass)
    assert calls == ["good"]

    asyncio.run(sextant._reset_runtime_state(hass))   # what reload_code clears between the old code and the new
    assert api.get(hass) is None
    hass.data["sextant"] = {"api": api.SextantApi(hass)}
    api.run_after_cycle(hass)
    assert calls == ["good", "good"]

    remove()   # the remover from before the reload
    api.run_after_cycle(hass)
    assert calls == ["good", "good"]


def test_a_remover_takes_out_only_its_own_registration(tmp_path):
    hass = _with_layout(tmp_path, {})
    calls = []

    def once():
        calls.append("once")
        remove_once()   # while the callbacks are being called

    def twice():
        calls.append("twice")

    remove_once = api.get(hass).after_cycle(once)
    remove_twice = api.get(hass).after_cycle(twice)
    api.get(hass).after_cycle(twice)
    remove_twice()
    remove_twice()   # a second call does nothing
    api.run_after_cycle(hass)
    api.run_after_cycle(hass)
    assert calls == ["once", "twice", "twice"]


def test_a_pass_calls_them_after_its_push_and_a_quiet_pass_does_not(tmp_path, monkeypatch):
    async def scenario():
        hass, _bermuda, _asked = await house.open_house(tmp_path, monkeypatch)
        await house.start(hass)
        order = []

        def bad():
            order.append("bad")
            raise ValueError("an add-on's bug")

        sextant.async_dispatcher_connect(hass, sextant.SIGNAL_BPS_UPDATE, lambda _payload: order.append("push"))
        api.SextantApi(hass).after_cycle(bad)
        api.SextantApi(hass).after_cycle(lambda: order.append("good"))
        errors = sextant._cycle_error_at
        assert not await sextant._cycle_once(hass)
        assert order == ["push", "bad", "good"] and sextant._cycle_error_at == errors

        async def at_once(_secs, result=None):
            pass

        monkeypatch.setattr(sextant.bermuda_source, "async_get_readings", lambda hass, **_kw: {})
        for tracked in (set(), {"phone"}):   # no devices, then too few readings
            monkeypatch.setattr(sextant.bermuda_source, "async_get_tracked_device_prefixes", lambda hass, t=tracked: t)
            with monkeypatch.context() as quiet:
                quiet.setattr(sextant.asyncio, "sleep", at_once)
                assert await sextant._cycle_once(hass) is True
        assert order == ["push", "bad", "good"]
        await cycle_recorder.async_close(hass)

    asyncio.run(scenario())
