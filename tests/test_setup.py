"""Setup and unload round trip (sextant.async_setup_entry / async_unload_entry).

Everything the integration wires at start is asserted from the outside: the
HTTP views, the services in services.yaml, every websocket command, the panel
at its per-release URL, the tracking task and the stop hook; then that unload
takes it all down and a second setup works on the same hass.
"""
import asyncio
import re
import types
from pathlib import Path

import pytest

import sextant
from sextant import ws
from sextant import storage as st

from conftest import make_hass


def run(coro):
    return asyncio.new_event_loop().run_until_complete(coro)


class _Task:
    def __init__(self, coro):
        self.coro, self.cancelled = coro, False

    def cancel(self):
        self.cancelled = True
        self.coro.close()


class _Entry:
    entry_id = "entry-1"
    options = {}

    def __init__(self):
        self.forwarded, self.unloaded, self.on_unload = [], [], []
        self.tasks = []

    def async_create_task(self, hass, coro, name, eager_start=True):
        task = asyncio.create_task(coro, name=name)
        self.tasks.append(task)
        return task

    def add_update_listener(self, fn):
        return lambda: None

    def async_on_unload(self, fn):
        self.on_unload.append(fn)


def _full_hass(tmp_path, entry):
    hass = make_hass(tmp_path)
    hass.is_running = True
    hass.states = types.SimpleNamespace(async_all=lambda domain=None: [], async_remove=lambda eid: None, get=lambda eid: None)
    hass.http = types.SimpleNamespace(views=[], register_view=lambda v: hass.http.views.append(v))
    hass.services = types.SimpleNamespace(registered=[], async_register=lambda domain, name, *a, **k: hass.services.registered.append((domain, name)))
    hass.bus = types.SimpleNamespace(listeners=[], async_listen_once=lambda event, cb: hass.bus.listeners.append(event),
                                     async_listen=lambda event, cb: (hass.bus.listeners.append(event) or (lambda: None)),
                                     async_fire=lambda event, data=None: None)
    hass.tasks = []
    hass.async_create_task = lambda coro: (hass.tasks.append(_Task(coro)) or hass.tasks[-1])

    async def forward(e, platforms):
        entry.forwarded.append(list(platforms))

    async def unload_platforms(e, platforms):
        entry.unloaded.append(list(platforms))
        return True

    hass.config_entries = types.SimpleNamespace(async_entries=lambda domain: [entry], async_forward_entry_setups=forward,
                                                async_unload_platforms=unload_platforms)
    return hass


def _service_names():
    text = (Path(__file__).resolve().parents[1] / "custom_components" / "sextant" / "services.yaml").read_text()
    return sorted(re.findall(r"^([a-z_]+):", text, re.M))


def test_setup_and_unload_round_trip(tmp_path, monkeypatch):
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    captured = {}

    async def register_panel(_hass, **kw):
        captured.update(kw)

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    # A layout saved before start must be what the loop sees after it.
    hass.data["sextant"] = {}
    run(st.save_layout(hass, {"floor": [{"name": "F", "scale": 100.0, "receivers": [], "zones": [], "subzones": []}], "tuning": {}}))

    assert run(sextant.async_setup_entry(hass, entry)) is True
    assert entry.forwarded == [["sensor", "binary_sensor", "switch", "device_tracker", "button"]]
    assert {v.__class__.__name__ for v in hass.http.views} == {
        "SextantFrontendView", "SextantMapImageView", "SextantSaveAPIText", "SextantUploadThingIconAPI",
        "SextantCordsAPI", "SextantSelfTestAPI"}
    assert sorted(name for domain, name in hass.services.registered if domain == "sextant") == _service_names()
    handlers = [n for n in dir(ws) if n.startswith("ws_")]
    assert len(hass.data["_ws_commands"]) == len(handlers) + 1  # + the subscription
    assert captured["frontend_url_path"] == "sextant" and captured["webcomponent_name"] == "sextant-panel"
    # The version on disk, not the one Home Assistant cached at start (the stub says 9.9.9-test).
    assert captured["module_url"] == f"/sextant/v/{sextant._CODE_VERSION}/sextant-panel.js"
    assert ws.RUNNING_VERSION == sextant._CODE_VERSION
    assert st.get_layout(hass)["floor"][0]["name"] == "F"
    assert hass.data["sextant_update_task"] is hass.tasks[-2] and not hass.tasks[-2].cancelled
    assert hass.data["sextant_radar_task"] is hass.tasks[-1] and not hass.tasks[-1].cancelled
    assert "homeassistant_stop" in hass.bus.listeners
    assert "state_changed" in hass.bus.listeners
    assert (tmp_path / "sextant_maps").is_dir() and (tmp_path / "www" / "sextant_icons").is_dir()

    # A second setup on a running instance is a no-op, not a double registration.
    assert run(sextant.async_setup(hass, {})) is True
    assert len(hass.http.views) == 6 and len(hass.data["_ws_commands"]) == len(handlers) + 1

    hass.data["sextant_trackers"], hass.data["sextant_tracker_add"] = {"jack": object()}, object()   # as the tracker platform leaves them
    assert run(sextant.async_unload_entry(hass, entry)) is True
    assert entry.unloaded == [["sensor", "binary_sensor", "switch", "device_tracker", "button"]] and len(entry.on_unload) == 3   # options, robot (source listener + timer), and Marketplace repair listeners
    assert hass.tasks[-1].cancelled and hass.tasks[-2].cancelled
    for key in ("sextant_initialized", "sextant_sensors", "sextant_add_entities", "sextant_update_task", "sextant_radar_task",
                "sextant_trackers", "sextant_tracker_add"):
        assert key not in hass.data

    # And it comes back after an unload (a reload from the options flow).
    assert run(sextant.async_setup(hass, {})) is True
    assert hass.data["sextant_initialized"] and not hass.tasks[-1].cancelled and not hass.tasks[-2].cancelled
    hass.tasks[-1].cancel(); hass.tasks[-2].cancel()


def test_unloading_stops_the_source_listener_then_cancels_robot_reads(tmp_path, monkeypatch):
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    order = []
    hass.bus.async_listen = lambda event, cb: (lambda: order.append("listener stopped") if event == "state_changed" else None)

    async def register_panel(_hass, **kw):
        pass

    monkeypatch.setattr(sextant.panel_custom, "async_register_panel", register_panel)
    hass.data["sextant"] = {}
    run(st.save_layout(hass, {"floor": [], "tuning": {}}))
    assert run(sextant.async_setup_entry(hass, entry)) is True

    class _Read:
        def cancel(self):
            order.append("read cancelled")

    sextant._robot_state["vacuum.x"] = {"task": _Read()}
    try:
        run(sextant.async_unload_entry(hass, entry))
        assert order == ["listener stopped", "read cancelled"]
        assert "sextant_robot_tick_stop" not in hass.data
    finally:
        sextant._robot_state.pop("vacuum.x", None)


def test_unload_waits_for_the_registered_rename_commit_even_when_the_request_is_cancelled(tmp_path, monkeypatch):
    entry = _Entry()
    hass = _full_hass(tmp_path, entry)
    hass.data["sextant"] = {"_entry": entry}
    run(st.save_layout(hass, {"floor": [{"name": "F", "scale": 100}], "tuning": {}}))
    monkeypatch.setattr(sextant, "_habits", {})
    monkeypatch.setattr(sextant, "_wifi_heat", sextant.heat_mod.new_store())

    async def scenario():
        entered, release = asyncio.Event(), asyncio.Event()
        save_layout = ws.save_layout

        async def paused(hass, data):
            entered.set()
            await release.wait()
            return await save_layout(hass, data)

        monkeypatch.setattr(ws, "save_layout", paused)
        conn = types.SimpleNamespace(send_result=lambda *args: None, send_error=lambda *args: None)
        request = asyncio.create_task(ws.ws_floor_rename(hass, conn, {"id": 1, "floor": "F", "name": "Ground"}))
        await entered.wait()
        commit = hass.data["sextant"]["_floor_rename_task"]
        assert entry.tasks == [commit]
        request.cancel()
        unload = asyncio.create_task(sextant.async_unload_entry(hass, entry))
        await asyncio.sleep(0)
        assert not unload.done() and not commit.cancelled()
        assert not entry.unloaded
        release.set()
        with pytest.raises(asyncio.CancelledError):
            await request
        assert await unload is True
        assert commit.done() and not commit.cancelled()
        assert st.get_layout(hass)["floor"][0]["name"] == "Ground"
        assert "_floor_rename_task" not in hass.data["sextant"]

    run(scenario())
