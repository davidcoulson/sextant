"""sextant.reload_code: dropping the loaded modules makes the next import read the disk."""
import importlib
import sys
import types

import pytest

import sextant


def test_forget_code_makes_the_next_import_read_the_disk(tmp_path, monkeypatch):
    pkg = tmp_path / "reloadme"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .sub import VALUE\n")
    (pkg / "sub.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)  # same-second edits must not hit a stale .pyc
    assert importlib.import_module("reloadme").VALUE == 1
    other = sys.modules.setdefault("reloadme_other", types.ModuleType("reloadme_other"))
    hass = types.SimpleNamespace(data={
        "components": {"reloadme": object(), "reloadme.sensor": object(), "reloadme_other": object()},
        "missing_platforms": {"reloadme.switch": True},
    })

    (pkg / "sub.py").write_text("VALUE = 2\n")
    importlib.invalidate_caches()
    assert importlib.import_module("reloadme").VALUE == 1  # still the loaded copy
    sextant._forget_code(hass, "reloadme", "reloadme")

    assert importlib.import_module("reloadme").VALUE == 2
    assert hass.data == {"components": {"reloadme_other": hass.data["components"]["reloadme_other"]}, "missing_platforms": {}}
    assert sys.modules.pop("reloadme_other") is other  # a name that only starts the same is left alone



def test_setup_clears_only_the_running_versions_marketplace_repair(monkeypatch):
    monkeypatch.setattr(sextant, "_CODE_VERSION", "2026.11.27.2")
    issue = lambda domain: types.SimpleNamespace(issue_domain=domain)  # noqa: E731
    hass = types.SimpleNamespace(data={"issues": {
        ("marketplace", "restart_required_1366403240_tags/2026.11.27.2"): issue("sextant"),
        ("marketplace", "restart_required_1366403240_tags/2026.11.27.3"): issue("sextant"),  # downloaded later
        ("marketplace", "restart_required_1366403240_tags/2026.11.27.12"): issue("sextant"),
        ("marketplace", "restart_required_1365808237_tags/2026.11.27.2"): issue("ssh"),
        ("marketplace", "critical_tags/2026.11.27.2"): issue("sextant"),
        ("sextant", "restart_required_tags/2026.11.27.2"): issue("sextant"),
    }})
    sextant._clear_marketplace_restart(hass)
    assert ("marketplace", "restart_required_1366403240_tags/2026.11.27.2") not in hass.data["issues"]
    assert len(hass.data["issues"]) == 5


def test_a_frontend_only_update_clears_every_sextant_restart_repair(monkeypatch):
    import asyncio

    from sextant import ws

    monkeypatch.setattr(sextant, "_CODE_VERSION", "2026.11.27.2")
    issue = lambda domain: types.SimpleNamespace(issue_domain=domain)  # noqa: E731
    issues = {
        ("marketplace", "restart_required_1366403240_tags/2026.11.27.9"): issue("sextant"),
        ("marketplace", "restart_required_1366403240_tags/2026.11.27.10"): issue("sextant"),
        ("marketplace", "restart_required_1365808237_tags/2026.11.27.10"): issue("ssh"),
    }

    async def executor(fn, *args):
        return fn(*args)

    hass = types.SimpleNamespace(data={"issues": dict(issues)}, async_add_executor_job=executor)
    # The Python on disk differs from the running code: the repairs stay.
    monkeypatch.setattr(ws, "RUNNING_CODE", "old")
    monkeypatch.setattr(ws, "code_signature", lambda: "new")
    asyncio.run(sextant._clear_restart_if_same_code(hass))
    assert len(hass.data["issues"]) == 3
    # The same Python: only the frontend changed, so Sextant's go and the other integration's stays.
    monkeypatch.setattr(ws, "code_signature", lambda: "old")
    asyncio.run(sextant._clear_restart_if_same_code(hass))
    assert list(hass.data["issues"]) == [("marketplace", "restart_required_1365808237_tags/2026.11.27.10")]


def test_code_version_is_the_manifests():
    import json
    from pathlib import Path
    manifest = Path(sextant.__file__).parent / "manifest.json"
    assert sextant._CODE_VERSION == json.loads(manifest.read_text())["version"]


class _Entries:
    """Config entries that "set up" by importing the fake integration and calling its setup()."""

    def __init__(self, entries):
        self.entries = entries
        self.forwarded = []

    def async_entries(self, domain, **_kw):
        return self.entries

    def async_loaded_entries(self, domain):
        return [e for e in self.entries if e.state is sextant.ConfigEntryState.LOADED]

    async def async_forward_entry_unload(self, entry, platform):
        self.forwarded.append(platform)
        return True

    async def async_unload(self, entry_id):
        for e in self.entries:
            e.state = sextant.ConfigEntryState.NOT_LOADED
        return True

    async def async_setup(self, entry_id):
        for e in self.entries:
            try:
                e.running = importlib.import_module("reloadme").setup()
                e.state = sextant.ConfigEntryState.LOADED
            except Exception:  # noqa: BLE001
                e.state = sextant.ConfigEntryState.SETUP_ERROR
        return all(e.state is sextant.ConfigEntryState.LOADED for e in self.entries)


def _stub_loader(hass, monkeypatch):
    """Home Assistant's cached record of the integration: "old" until a reload swaps in the rescan."""
    hass.data[sextant.DATA_INTEGRATIONS] = {"reloadme": "old-record"}
    hass.data[sextant.DATA_CUSTOM_COMPONENTS] = {"stale": True}
    hass.invalidated = []
    hass.found = found = {"reloadme": "new-record"}

    async def rescan(h):
        assert sextant.DATA_CUSTOM_COMPONENTS not in h.data  # the cache is dropped first
        return found

    monkeypatch.setattr(sextant, "async_get_custom_components", rescan)
    monkeypatch.setattr(sextant, "async_invalidate_translations", lambda h, domains: hass.invalidated.append(domains))


def _reload_fixture(tmp_path, monkeypatch):
    """A fake integration "reloadme" that stands in for sextant, so the real files are never edited."""
    import asyncio

    pkg = tmp_path / "reloadme"
    pkg.mkdir()
    (pkg / "__init__.py").write_text("from .sub import VALUE\n\n_CODE_VERSION = 'old'\n\n\ndef setup():\n    return VALUE\n")
    (pkg / "sub.py").write_text("VALUE = 1\n")
    monkeypatch.syspath_prepend(str(tmp_path))
    monkeypatch.setattr(sys, "dont_write_bytecode", True)
    monkeypatch.setattr(sextant, "__name__", "reloadme")
    monkeypatch.setattr(sextant, "__file__", str(pkg / "__init__.py"))
    monkeypatch.setattr(sextant, "DOMAIN", "reloadme")
    monkeypatch.setattr(sextant, "_CODE_VERSION", "old")  # the running action's own version
    monkeypatch.setattr(sextant, "_import_code", lambda package: importlib.import_module(package))
    monkeypatch.setattr(sextant.ir, "async_get", lambda hass: types.SimpleNamespace(issues={}), raising=False)
    monkeypatch.delitem(sys.modules, "reloadme", raising=False)
    monkeypatch.delitem(sys.modules, "reloadme.sub", raising=False)
    entry = types.SimpleNamespace(entry_id="x", title="Sextant", state=sextant.ConfigEntryState.NOT_LOADED, running=None)

    async def run(fn, *args):
        return fn(*args)

    events = []
    bus = types.SimpleNamespace(async_fire=lambda event_type, data, context=None: events.append((event_type, data, context)))
    hass = types.SimpleNamespace(data={"components": {}, "missing_platforms": {}}, config_entries=_Entries([entry]),
                                 async_add_executor_job=run, async_add_import_executor_job=run, bus=bus, events=events)
    asyncio.run(hass.config_entries.async_setup("x"))
    assert entry.running == 1
    old = sys.modules["reloadme"]
    _stub_loader(hass, monkeypatch)

    def reload():
        asyncio.run(sextant._reload_code_once(hass))
        importlib.invalidate_caches()

    def write(name, text):
        (pkg / name).write_text(text)
        importlib.invalidate_caches()

    return hass, entry, old, reload, write


def test_a_syntax_error_unloads_nothing(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("sub.py", "VALUE = (\n")
    with pytest.raises(Exception, match=r"sub\.py line 1.*unchanged"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED
    assert sys.modules["reloadme"] is old


def test_an_import_error_puts_the_previous_code_back(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(Exception, match="previous code is running again"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED
    assert entry.running == 1
    assert sys.modules["reloadme"] is old
    assert hass.config_entries.forwarded == []  # an import error left no entry in SETUP_ERROR

    write("sub.py", "VALUE = 3\n")  # the action still works once the code is fixed
    reload()
    assert entry.state is sextant.ConfigEntryState.LOADED and entry.running == 3


def test_a_failed_reload_notifies_and_the_next_good_one_clears_it(tmp_path, monkeypatch):
    import asyncio

    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    notes = {}
    monkeypatch.setattr(sextant, "persistent_notification", types.SimpleNamespace(
        async_create=lambda hass, message, title, notification_id: notes.__setitem__(notification_id, message),
        async_dismiss=lambda hass, notification_id: notes.pop(notification_id, None)))
    write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(Exception, match="previous code is running again"):
        asyncio.run(sextant.reload_code(hass, "ctx-1"))
    assert "previous code is running again" in notes[sextant.RELOAD_NOTICE]
    assert "sextant_reloading" not in hass.data
    error = notes[sextant.RELOAD_NOTICE]

    write("__init__.py", "from .sub import VALUE\n\n_CODE_VERSION = 'new'\n\n\ndef setup():\n    return VALUE\n")
    write("sub.py", "VALUE = 3\n")
    asyncio.run(sextant.reload_code(hass, "ctx-2"))
    assert notes == {} and entry.running == 3
    # The rolled-back call reports the old code still running, the fixed one the new code.
    assert hass.events == [
        ("hot_reload", {"domain": "reloadme", "ok": False, "version": "old", "previous_version": "old", "error": error}, "ctx-1"),
        ("hot_reload", {"domain": "reloadme", "ok": True, "version": "new", "previous_version": "old", "error": None}, "ctx-2"),
    ]


def test_an_overlapping_call_is_refused_with_an_event(tmp_path, monkeypatch):
    import asyncio

    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    hass.data["sextant_reloading"] = True
    with pytest.raises(sextant.HomeAssistantError, match="already reloading"):
        asyncio.run(sextant.reload_code(hass, "ctx"))
    assert hass.data["sextant_reloading"] is True  # the running call's flag is left alone
    assert hass.events == [("hot_reload", {"domain": "reloadme", "ok": False, "version": "old",
                                           "previous_version": "old",
                                           "error": "Sextant is already reloading its code"}, "ctx")]


def test_a_setup_error_puts_the_previous_code_back(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("__init__.py", "from .sub import VALUE\n\n\ndef setup():\n    if VALUE != 1:\n        raise RuntimeError\n    return VALUE\n")
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="did not set up.*previous code"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED
    assert entry.running == 1
    assert sys.modules["reloadme"] is old


def test_a_rollback_starts_the_old_code_from_clean_flags(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    seen = []
    real_setup = hass.config_entries.async_setup

    async def setup(entry_id):
        seen.append(hass.data.get("sextant_initialized"))
        ok = await real_setup(entry_id)
        hass.data["sextant_initialized"] = True  # what the real setup sets before it can fail
        return ok

    hass.config_entries.async_setup = setup
    write("__init__.py", "from .sub import VALUE\n\n\ndef setup():\n    if VALUE != 1:\n        raise RuntimeError\n    return VALUE\n")
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="previous code"):
        reload()
    assert seen == [None, None]  # the new setup, then the old one: neither saw a leftover flag
    assert entry.state is sextant.ConfigEntryState.LOADED and entry.running == 1


def test_a_rollback_with_nothing_loaded_says_there_is_no_previous_code(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    entry.state = sextant.ConfigEntryState.NOT_LOADED
    write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(Exception, match="no previous code"):
        reload()


def test_a_rollback_unloads_the_platforms_of_an_entry_whose_setup_failed(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("__init__.py", "from .sub import VALUE\n\n\ndef setup():\n    if VALUE != 1:\n        raise RuntimeError\n    return VALUE\n")
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="previous code"):
        reload()
    assert hass.config_entries.forwarded == list(sextant._PLATFORMS)


def _per_entry(hass, refuse=None, when=lambda: True):
    """Make the fake entries unload and set up one by one; `refuse` is an entry id (or None)
    whose unload returns False once `when()` says so."""
    entries = hass.config_entries
    by_id = {e.entry_id: e for e in entries.entries}

    async def unload(entry_id):
        if entry_id == refuse and when():
            return False
        by_id[entry_id].state = sextant.ConfigEntryState.NOT_LOADED
        return True

    async def setup(entry_id):
        e = by_id[entry_id]
        try:
            fn = importlib.import_module("reloadme").setup
            e.running = fn(e) if fn.__code__.co_argcount else fn()  # the old code's takes no entry
            e.state = sextant.ConfigEntryState.LOADED
        except Exception:  # noqa: BLE001
            e.state = sextant.ConfigEntryState.SETUP_ERROR
        return e.state is sextant.ConfigEntryState.LOADED

    entries.async_unload = unload
    entries.async_setup = setup


def _two_entries(tmp_path, monkeypatch):
    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    second = types.SimpleNamespace(entry_id="y", title="Second", state=sextant.ConfigEntryState.LOADED, running=1)
    hass.config_entries.entries.append(second)
    _per_entry(hass)
    # The new code fails for the second entry only
    new_init = "from .sub import VALUE\n\n\ndef setup(entry=None):\n    if VALUE == 2 and entry.title == 'Second':\n        raise RuntimeError\n    return VALUE\n"
    return hass, entry, second, old, reload, write, new_init


def test_a_refused_unload_sets_the_earlier_entries_up_again(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    _per_entry(hass, refuse="y")
    with pytest.raises(Exception, match="Second did not unload"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED and second.state is sextant.ConfigEntryState.LOADED
    assert sys.modules["reloadme"] is old


def test_an_unload_that_raises_sets_the_earlier_entries_up_again(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    real = hass.config_entries.async_unload

    async def unload(entry_id):
        if entry_id == "y":
            raise RuntimeError("not allowed")
        return await real(entry_id)

    hass.config_entries.async_unload = unload
    with pytest.raises(Exception, match="not allowed"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED


def test_an_entry_that_stays_down_is_named(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    _per_entry(hass, refuse="y")
    real = hass.config_entries.async_setup

    async def setup(entry_id):
        if entry_id == "x":
            raise RuntimeError("boom")
        return await real(entry_id)

    hass.config_entries.async_setup = setup
    with pytest.raises(Exception, match=r"\['Sextant'\] did not set up again either"):
        reload()


def test_a_rollback_puts_the_config_flow_handler_back(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    old_flow = object()
    monkeypatch.setitem(sextant.config_entries.HANDLERS, "reloadme", old_flow)
    # What importing config_flow does: register the new class
    write("sub.py", "from homeassistant import config_entries\nconfig_entries.HANDLERS['reloadme'] = 'new'\nVALUE = no_such_name\n")
    with pytest.raises(Exception, match="previous code"):
        reload()
    assert sextant.config_entries.HANDLERS["reloadme"] is old_flow


def test_a_rollback_removes_a_handler_that_was_not_registered(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    monkeypatch.delitem(sextant.config_entries.HANDLERS, "reloadme", raising=False)
    write("sub.py", "from homeassistant import config_entries\nconfig_entries.HANDLERS['reloadme'] = 'new'\nVALUE = no_such_name\n")
    with pytest.raises(Exception, match="previous code"):
        reload()
    assert "reloadme" not in sextant.config_entries.HANDLERS


def test_a_refused_unload_in_the_rollback_keeps_the_new_code(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, new_init = _two_entries(tmp_path, monkeypatch)
    _per_entry(hass, refuse="y", when=lambda: sys.modules["reloadme"] is not old)
    write("__init__.py", new_init)
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match=r"\['Second'\] did not unload") as raised:
        reload()
    assert "did not set up again" not in str(raised.value)
    assert entry.state is sextant.ConfigEntryState.LOADED  # back, on the new code
    new = sys.modules["reloadme"]
    assert new is not old
    with pytest.raises(Exception, match="restart Home Assistant"):
        reload_again = sextant.reload_code(hass)
        import asyncio
        asyncio.run(reload_again)
    assert sys.modules["reloadme"] is new


def test_failed_platform_cleanup_keeps_the_new_code(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, new_init = _two_entries(tmp_path, monkeypatch)

    async def forward(e, platform):
        return not (e is second and sys.modules["reloadme"] is not old)

    hass.config_entries.async_forward_entry_unload = forward
    setups = []
    real = hass.config_entries.async_setup

    async def setup(entry_id):
        setups.append(entry_id)
        return await real(entry_id)

    hass.config_entries.async_setup = setup
    write("__init__.py", new_init)
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="new code is still running"):
        reload()
    assert sys.modules["reloadme"] is not old
    assert setups.count("y") == 1  # the new code's failed setup; the fallback does not repeat it


def test_a_retrying_entry_is_set_up_again_when_the_new_code_is_kept(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    retrying = types.SimpleNamespace(entry_id="z", title="Retrying", state=sextant.ConfigEntryState.LOADED, running=1)
    hass.config_entries.entries.append(retrying)
    _per_entry(hass, refuse="y", when=lambda: sys.modules["reloadme"] is not old)
    by_id = {e.entry_id: e for e in hass.config_entries.entries}
    real = hass.config_entries.async_setup

    async def setup(entry_id):
        ok = await real(entry_id)
        if entry_id == "z" and sys.modules["reloadme"] is not old:
            by_id["z"].state = sextant.ConfigEntryState.SETUP_RETRY  # the new code asks to retry
        return ok

    hass.config_entries.async_setup = setup
    write("__init__.py", "from .sub import VALUE\n\n\ndef setup(entry=None):\n    if VALUE == 2 and entry.title == 'Second':\n        raise RuntimeError\n    return VALUE\n")
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="new code is still running") as raised:
        reload()
    assert "did not set up again" not in str(raised.value)
    assert retrying.state is sextant.ConfigEntryState.SETUP_RETRY  # unloaded, then set up again


def test_a_refused_unload_blocks_the_next_reload(tmp_path, monkeypatch):
    import asyncio

    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    hass.config_entries.entries.remove(second)
    failed_unload = object()  # Home Assistant's FAILED_UNLOAD: not loaded, entities still running

    async def unload(entry_id):
        entry.state = failed_unload
        return False

    hass.config_entries.async_unload = unload
    with pytest.raises(Exception, match="Sextant did not unload"):
        reload()
    with pytest.raises(Exception, match="restart Home Assistant"):
        asyncio.run(sextant.reload_code(hass))
    assert sys.modules.get("reloadme") is old  # nothing was dropped under the half-unloaded entry


def test_a_rollback_unloads_a_platform_only_the_new_code_has(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("__init__.py", "from .sub import VALUE\n\n_PLATFORMS = ('sensor', 'lawn_mower')\n\n\ndef setup():\n    raise RuntimeError\n")
    with pytest.raises(Exception, match="previous code"):
        reload()
    assert "lawn_mower" in hass.config_entries.forwarded


ADDON = "sextant_pets_toybox"
PACKAGE = f"custom_components.{ADDON}"


class _FamilyEntries:
    """Config entries of several integrations; setting one up imports that integration's package."""

    def __init__(self, packages):
        self.packages, self.entries, self.calls, self.forwarded, self.scheduled = packages, [], [], [], []

    def async_entries(self, domain, include_ignore=True, include_disabled=True):
        return [e for e in self.entries if e.domain == domain and (include_disabled or not getattr(e, "disabled_by", None))]

    def async_loaded_entries(self, domain):
        return [e for e in self.async_entries(domain) if e.state is sextant.ConfigEntryState.LOADED]

    def _entry(self, entry_id):
        return next(e for e in self.entries if e.entry_id == entry_id)

    async def async_unload(self, entry_id):
        self.calls.append(("unload", entry_id))
        entry = self._entry(entry_id)
        if entry.state is not sextant.ConfigEntryState.NOT_LOADED:
            importlib.import_module(self.packages[entry.domain])   # as Home Assistant does, before it looks at the other states
        entry.state = sextant.ConfigEntryState.NOT_LOADED
        return True

    async def async_setup(self, entry_id):
        self.calls.append(("setup", entry_id))
        entry = self._entry(entry_id)
        try:
            entry.running = importlib.import_module(self.packages[entry.domain]).setup()
            entry.state, entry.reason = sextant.ConfigEntryState.LOADED, None
        except Exception as err:  # noqa: BLE001
            retry = type(err).__name__ == "ConfigEntryNotReady"
            entry.state = sextant.ConfigEntryState.SETUP_RETRY if retry else sextant.ConfigEntryState.SETUP_ERROR
            entry.reason = str(err) or None
        return entry.state is sextant.ConfigEntryState.LOADED

    async def async_reload(self, entry_id):
        """Unload what there is, then set up. As in Home Assistant, a package that does not import raises out of the
        unload of an entry that failed or waits, whose state then stays as it was."""
        await self.async_unload(entry_id)
        return await self.async_setup(entry_id)

    async def async_forward_entry_unload(self, entry, platform):
        self.forwarded.append((entry.entry_id, platform))
        return True

    def async_schedule_reload(self, entry_id):
        self.scheduled.append(entry_id)


def _addon_fixture(tmp_path, monkeypatch):
    """A stand-in core ("reloadme") and add-on side by side on disk, both loaded, and the action's handler."""
    import asyncio
    import enum
    import json

    hass, core, core_module, _reload, _write = _reload_fixture(tmp_path, monkeypatch)
    root = tmp_path / ADDON
    root.mkdir()

    def write(name, text):
        (root / name).write_text(text)
        importlib.invalidate_caches()

    def write_version(version):
        write("manifest.json", json.dumps({"domain": ADDON, "version": version}))

    write("__init__.py", "from .sub import VALUE\n\n\ndef setup():\n    return VALUE\n")
    write("sub.py", "VALUE = 1\n")
    write("sensor.py", "")
    write("diagnostics.py", "")
    write_version("1.0.0")
    parent = types.ModuleType("custom_components")
    parent.__path__ = [str(tmp_path)]
    monkeypatch.setitem(sys.modules, "custom_components", parent)
    for name in ("", ".sub", ".sensor", ".diagnostics"):
        monkeypatch.delitem(sys.modules, PACKAGE + name, raising=False)
    loader = types.ModuleType("homeassistant.loader")
    loader.BASE_PRELOAD_PLATFORMS = ["diagnostics"]
    monkeypatch.setitem(sys.modules, "homeassistant.loader", loader)
    monkeypatch.setattr(sys.modules["homeassistant.const"], "Platform",
                        enum.Enum("Platform", {"SENSOR": "sensor", "SWITCH": "switch"}), raising=False)
    monkeypatch.setattr(sextant, "_import_code", _REAL_IMPORT_CODE)
    notes = {}
    monkeypatch.setattr(sextant, "persistent_notification", types.SimpleNamespace(
        async_create=lambda hass, message, title, notification_id: notes.__setitem__(notification_id, (title, message)),
        async_dismiss=lambda hass, notification_id: notes.pop(notification_id, None)))

    entries = hass.config_entries = _FamilyEntries({"reloadme": "reloadme", ADDON: PACKAGE})
    core.domain = "reloadme"
    addon = types.SimpleNamespace(entry_id="toy", title="Toybox", domain=ADDON, running=None,
                                  state=sextant.ConfigEntryState.NOT_LOADED)
    entries.entries += [core, addon]
    asyncio.run(entries.async_setup("toy"))
    entries.calls.clear()
    assert addon.running == 1
    hass.data.update({
        "components": {"reloadme": object(), ADDON: object(), f"{ADDON}.sensor": object(), f"{ADDON}_two": object()},
        "integrations": {"reloadme": "old-record", ADDON: types.SimpleNamespace(version="1.0.0")},   # Home Assistant's, from its start
        "sextant": {"api": object()}, "sextant_sensors": {}, ADDON: "its own", f"{ADDON}_x": "its own"})

    hass.found[ADDON] = types.SimpleNamespace(version="rescanned")
    del hass.data[sextant.DATA_CUSTOM_COMPONENTS]   # a cache of the whole folder's scan: any reload drops it

    handlers = {}
    monkeypatch.setattr(sextant, "async_register_admin_service",
                        lambda hass, domain, name, handler, **_kw: handlers.__setitem__(name, handler))
    sextant._register_calibration_services(hass)

    def call(**data):
        asyncio.run(handlers["reload_code"](types.SimpleNamespace(data=data, context="ctx")))

    return types.SimpleNamespace(hass=hass, core=core, core_module=core_module, addon=addon, entries=entries, call=call,
                                 write=write, write_version=write_version, notes=notes, root=root,
                                 module=sys.modules[PACKAGE])


_REAL_IMPORT_CODE = sextant._import_code


def _core_untouched(house, data):
    """Nothing of the core moved: its entry, its modules, and every hass.data key but the import caches."""
    assert not [c for c in house.entries.calls if c[1] == "x"]
    assert house.core.state is sextant.ConfigEntryState.LOADED
    assert sys.modules["reloadme"] is house.core_module
    assert "reloadme" in house.hass.data["components"]
    caches = ("components", "missing_platforms")
    assert {k: v for k, v in house.hass.data.items() if k not in caches} == {k: v for k, v in data.items() if k not in caches}


def test_an_integration_named_reloads_only_that_add_on(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    closed = []

    async def close(hass):
        closed.append(hass)

    monkeypatch.setattr(sextant.cycle_recorder, "async_close", close)
    before = dict(house.hass.data)
    kept = house.hass.data["components"][f"{ADDON}_two"]
    house.write("sub.py", "VALUE = 2\n")
    house.write_version("1.1.0")
    house.call(integration=ADDON)
    assert house.entries.calls == [("unload", "toy"), ("setup", "toy")]
    assert house.addon.running == 2 and sys.modules[PACKAGE] is not house.module
    assert f"{PACKAGE}.sensor" in sys.modules and f"{PACKAGE}.diagnostics" in sys.modules   # imported off the event loop
    assert set(house.hass.data["components"]) == {"reloadme", f"{ADDON}_two"}
    assert house.hass.data["components"][f"{ADDON}_two"] is kept   # a name that only starts the same
    assert closed == []   # a recording goes on
    _core_untouched(house, before)


def test_an_add_on_reload_fires_its_own_domain_and_version(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    for version in ("1.1.0", "1.2.0"):
        house.write_version(version)
        house.call(integration=ADDON)
    house.write_version("1.3.0")
    house.write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(sextant.HomeAssistantError):
        house.call(integration=ADDON)
    said = [(e, d["domain"], d["ok"], d["previous_version"], d["version"], c) for e, d, c in house.hass.events]
    assert said == [("hot_reload", ADDON, True, "1.0.0", "1.1.0", "ctx"),
                    ("hot_reload", ADDON, True, "1.1.0", "1.2.0", "ctx"),
                    ("hot_reload", ADDON, False, "1.2.0", "1.2.0", "ctx")]   # the old code runs, whatever the disk says


@pytest.mark.parametrize("name", ["bermuda", "sextant_pets", "../sextant_pets_toybox", ""])
def test_an_unknown_integration_is_refused_before_anything_is_unloaded(tmp_path, monkeypatch, name):
    house = _addon_fixture(tmp_path, monkeypatch)
    before = dict(house.hass.data)
    with pytest.raises(sextant.HomeAssistantError) as raised:
        house.call(integration=name)
    assert str(raised.value) == f"{name} is not a Sextant integration"
    assert house.entries.calls == [] and sys.modules[PACKAGE] is house.module
    _core_untouched(house, before)


def test_no_integration_reloads_the_core_and_leaves_the_add_on(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(sextant, "_import_code", lambda package: importlib.import_module(package))   # the stand-in core has no platforms
    (tmp_path / "reloadme" / "sub.py").write_text("VALUE = 2\n")
    house.call()
    assert house.entries.calls == [("unload", "x"), ("setup", "x")]
    assert house.core.running == 2 and sys.modules["reloadme"] is not house.core_module
    assert sys.modules[PACKAGE] is house.module and f"{ADDON}.sensor" in house.hass.data["components"]
    assert house.hass.data[ADDON] == house.hass.data[f"{ADDON}_x"] == "its own"
    assert "sextant_sensors" not in house.hass.data
    assert [(d["domain"], d["ok"]) for _e, d, _c in house.hass.events] == [("reloadme", True)]


def test_a_core_reset_keeps_the_add_ons_own_data():
    import asyncio

    hass = types.SimpleNamespace(data=dict.fromkeys(
        ("sextant", "sextant_sensors", "sextant_pets", "sextant_pets_toyboxes", "sextant_reloading", ADDON, f"{ADDON}_x"), 1))
    asyncio.run(sextant._reset_runtime_state(hass))
    assert set(hass.data) == {"sextant_reloading", ADDON, f"{ADDON}_x"}


@pytest.mark.parametrize("missing", ["package", "entry"])
def test_an_add_on_that_is_not_there_changes_nothing(tmp_path, monkeypatch, missing):
    house = _addon_fixture(tmp_path, monkeypatch)
    if missing == "package":
        house.root.rename(tmp_path / "elsewhere")
    else:
        house.entries.entries.remove(house.addon)
    before = dict(house.hass.data)
    components = dict(house.hass.data["components"])
    with pytest.raises(sextant.HomeAssistantError, match="not installed" if missing == "package" else "no enabled config entry"):
        house.call(integration=ADDON)
    assert house.entries.calls == [] and sys.modules[PACKAGE] is house.module
    assert house.hass.data["components"] == components
    _core_untouched(house, before)


@pytest.mark.parametrize("name, text, error", [
    ("sub.py", "VALUE = (\n", r"^sextant_pets_toybox was not reloaded: sub\.py line 1.*unchanged"),
    ("sub.py", "VALUE = no_such_name\n", "previous code is running again"),
    ("__init__.py", "def setup():\n    raise RuntimeError\n", "did not set up.*previous code"),
])
def test_a_failed_add_on_reload_puts_its_old_code_back(tmp_path, monkeypatch, name, text, error):
    house = _addon_fixture(tmp_path, monkeypatch)
    before = dict(house.hass.data)
    components = dict(house.hass.data["components"])
    house.write(name, text)
    with pytest.raises(sextant.HomeAssistantError, match=error):
        house.call(integration=ADDON)
    assert house.addon.state is sextant.ConfigEntryState.LOADED and house.addon.running == 1
    assert sys.modules[PACKAGE] is house.module is sys.modules["custom_components"].sextant_pets_toybox
    assert house.hass.data["components"] == components
    # Only a setup that failed can have forwarded platforms, and only the entity platforms it has files for.
    assert house.entries.forwarded == ([("toy", "sensor")] if name == "__init__.py" else [])
    _core_untouched(house, before)
    assert list(house.notes) == [f"{ADDON}_reload_code"]   # its own notice: a good core reload does not clear it


def test_a_stuck_add_on_blocks_only_itself(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)

    async def refuse(entry_id):
        return False

    with monkeypatch.context() as stuck:
        stuck.setattr(house.entries, "async_unload", refuse)
        with pytest.raises(sextant.HomeAssistantError, match="Toybox did not unload"):
            house.call(integration=ADDON)
    monkeypatch.setattr(sextant, "_import_code", lambda package: importlib.import_module(package))
    house.call()   # the core still reloads
    assert house.core.state is sextant.ConfigEntryState.LOADED
    with pytest.raises(sextant.HomeAssistantError, match="restart Home Assistant"):   # and does not lift the block
        house.call(integration=ADDON)
    assert sys.modules[PACKAGE] is house.module


@pytest.mark.parametrize("state", ["SETUP_RETRY", "SETUP_ERROR"])
def test_an_import_error_does_not_lock_out_an_add_on_that_was_waiting(tmp_path, monkeypatch, state):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.addon.state = sextant.ConfigEntryState[state]
    before = dict(house.hass.data)
    house.write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(sextant.HomeAssistantError, match="no_such_name") as raised:
        house.call(integration=ADDON)
    assert "restart" not in str(raised.value)
    assert f"{ADDON}_reload_blocked" not in house.hass.data
    _core_untouched(house, before)
    house.write("sub.py", "VALUE = 2\n")
    house.call(integration=ADDON)
    assert house.addon.state is sextant.ConfigEntryState.LOADED and house.addon.running == 2


def test_an_add_on_that_may_be_partly_torn_down_is_blocked(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)

    async def fail(entry_id):
        raise RuntimeError("not allowed")

    house.entries.async_unload = fail
    with pytest.raises(sextant.HomeAssistantError, match="not allowed; restart Home Assistant"):
        house.call(integration=ADDON)
    assert house.hass.data[f"{ADDON}_reload_blocked"] is True


BUSY = f"^{ADDON} is being set up or unloaded; try again in a moment$"
STUCK = f"^{ADDON} was not reloaded: Toybox failed to migrate or to unload earlier. Restart Home Assistant"


@pytest.mark.parametrize("state, says", [("SETUP_IN_PROGRESS", BUSY), ("UNLOAD_IN_PROGRESS", BUSY),
                                         ("MIGRATION_ERROR", STUCK), ("FAILED_UNLOAD", STUCK)])
@pytest.mark.parametrize("disabled", [False, True])
def test_an_add_on_mid_operation_or_stuck_is_refused_with_nothing_dropped(tmp_path, monkeypatch, state, says, disabled):
    house = _addon_fixture(tmp_path, monkeypatch)
    entry = house.addon
    if disabled:   # Home Assistant unloads an entry the user disables, and that takes a while too
        entry = types.SimpleNamespace(entry_id="off", title="Toybox", domain=ADDON, disabled_by="user")
        house.entries.entries.append(entry)
    entry.state = sextant.ConfigEntryState[state]
    before = dict(house.hass.data)
    components = dict(house.hass.data["components"])
    with pytest.raises(sextant.HomeAssistantError, match=says):
        house.call(integration=ADDON)
    assert house.entries.calls == [] and sys.modules[PACKAGE] is house.module
    assert house.hass.data["components"] == components and f"{ADDON}_reload_blocked" not in house.hass.data
    _core_untouched(house, before)
    assert [d["ok"] for _e, d, _c in house.hass.events] == [False]


IDLE = ["NOT_LOADED", "SETUP_ERROR", "SETUP_RETRY"]


def _idle(tmp_path, monkeypatch, state):
    """The add-on installed and enabled, but not running; its modules are the old version's."""
    house = _addon_fixture(tmp_path, monkeypatch)
    house.addon.state = sextant.ConfigEntryState[state]
    house.write_version("1.1.0")
    return house


def _said(house):
    (_event, data, _context), = house.hass.events
    return data["ok"], data["previous_version"], data["version"]


@pytest.mark.parametrize("state", IDLE)
def test_an_add_on_that_was_not_running_starts_on_the_new_code(tmp_path, monkeypatch, state):
    house = _idle(tmp_path, monkeypatch, state)
    before = dict(house.hass.data)
    house.write("sub.py", "VALUE = 2\n")
    house.call(integration=ADDON)
    assert house.addon.state is sextant.ConfigEntryState.LOADED and house.addon.running == 2
    assert _said(house) == (True, "1.0.0", "1.1.0") and house.notes == {}
    _core_untouched(house, before)


FAILED = ["SETUP_ERROR", "SETUP_RETRY"]


@pytest.mark.parametrize("state", FAILED)
@pytest.mark.parametrize("new_version_has_it", [True, False])
def test_what_a_failed_add_on_setup_left_is_unloaded_before_the_new_code_starts(tmp_path, monkeypatch, state, new_version_has_it):
    house = _idle(tmp_path, monkeypatch, state)
    calls_before = []
    real = house.entries.async_forward_entry_unload

    async def forward(entry, platform):
        calls_before.append(list(house.entries.calls))
        return await real(entry, platform)

    house.entries.async_forward_entry_unload = forward
    if not new_version_has_it:
        house.root.joinpath("sensor.py").unlink()   # only the failed version's loaded module tells of it
    house.call(integration=ADDON)
    assert house.entries.forwarded == [("toy", "sensor")] and calls_before == [[]]
    assert house.addon.state is sextant.ConfigEntryState.LOADED


def test_a_platform_that_never_got_set_up_is_no_failure(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "SETUP_ERROR")
    asked = []

    async def forward(entry, platform):
        asked.append(platform)
        raise ValueError("Config entry was never loaded!")

    house.entries.async_forward_entry_unload = forward
    house.call(integration=ADDON)
    assert asked == ["sensor"] and house.addon.state is sextant.ConfigEntryState.LOADED
    assert f"{ADDON}_reload_blocked" not in house.hass.data


def test_a_left_over_platform_that_will_not_unload_asks_for_a_restart(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "SETUP_ERROR")

    async def forward(entry, platform):
        return False

    house.entries.async_forward_entry_unload = forward
    with pytest.raises(sextant.HomeAssistantError, match="Toybox.*[Rr]estart Home Assistant"):
        house.call(integration=ADDON)
    assert house.hass.data[f"{ADDON}_reload_blocked"] is True
    assert house.entries.calls == []
    assert _said(house) == (False, "1.0.0", "1.1.0")


@pytest.mark.parametrize("state", IDLE)
def test_an_add_on_that_still_waits_is_no_failure(tmp_path, monkeypatch, state):
    house = _idle(tmp_path, monkeypatch, state)
    house.write("__init__.py", "class ConfigEntryNotReady(Exception):\n    pass\n\n\ndef setup():\n    raise ConfigEntryNotReady('no Sextant yet')\n")
    house.call(integration=ADDON)
    assert house.addon.state is sextant.ConfigEntryState.SETUP_RETRY
    assert _said(house) == (True, "1.0.0", "1.1.0")
    (_title, note), = house.notes.values()
    assert "Toybox was still waiting (no Sextant yet)" in note and "tries again by itself" in note
    assert f"{ADDON}_reload_blocked" not in house.hass.data


@pytest.mark.parametrize("state", IDLE)
@pytest.mark.parametrize("name, text, why", [
    ("sub.py", "VALUE = no_such_name\n", "no_such_name"),
    ("sensor.py", "import no_such_module\n", "no_such_module"),
    ("__init__.py", "def setup():\n    raise RuntimeError('no board')\n", r"not running for Toybox \(no board; see the log\)"),
    ("__init__.py", "def setup():\n    raise RuntimeError\n", r"not running for Toybox \(no reason given; see the log\)"),
])
def test_an_add_on_that_does_not_start_has_nothing_to_go_back_to(tmp_path, monkeypatch, caplog, state, name, text, why):
    house = _idle(tmp_path, monkeypatch, state)
    before = dict(house.hass.data)
    old = house.root.joinpath(name).read_text()
    house.write(name, text)
    with pytest.raises(sextant.HomeAssistantError, match=why) as raised:
        house.call(integration=ADDON)
    said = str(raised.value)
    assert said.startswith(f"{ADDON} is not running") and f"with integration: {ADDON}" in said
    assert "previous code" not in said and "unchanged" not in said
    # Only what an earlier failed setup may have left is unloaded, never the failed code of this call.
    assert house.entries.forwarded == ([] if state == "NOT_LOADED" else [("toy", "sensor")])
    if name != "__init__.py":
        assert "the log has the cause" in said and any(r.exc_info for r in caplog.records)
    assert sys.modules.get(PACKAGE) is not house.module   # the old code is not put back
    assert _said(house) == (False, "1.0.0", "1.1.0")
    assert f"{ADDON}_reload_blocked" not in house.hass.data
    _core_untouched(house, before)
    house.write(name, old)
    house.call(integration=ADDON)
    assert house.addon.state is sextant.ConfigEntryState.LOADED and house.notes == {}


def test_a_typo_in_an_add_on_that_was_not_running_does_not_speak_of_running_code(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "SETUP_ERROR")
    house.write("sub.py", "VALUE = (\n")
    with pytest.raises(sextant.HomeAssistantError, match=f"It was not running. Fix it and .* with integration: {ADDON}$"):
        house.call(integration=ADDON)
    assert sys.modules[PACKAGE] is house.module and house.entries.calls == []


def test_a_new_version_that_cannot_migrate_asks_for_a_restart_not_another_call(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "NOT_LOADED")

    async def reload(entry_id):
        house.addon.state = sextant.ConfigEntryState.MIGRATION_ERROR

    house.entries.async_reload = reload
    with pytest.raises(sextant.HomeAssistantError, match="not running for Toybox.*Fix it and restart Home Assistant") as raised:
        house.call(integration=ADDON)
    assert "reload_code" not in str(raised.value)


def test_an_entry_home_assistant_would_not_reload_is_named_and_the_others_still_are(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "SETUP_RETRY")
    second = types.SimpleNamespace(entry_id="toy2", title="Second", domain=ADDON, running=None,
                                   state=sextant.ConfigEntryState.SETUP_RETRY)
    house.entries.entries.append(second)
    real = house.entries.async_reload

    async def reload(entry_id):
        if entry_id == "toy":
            raise RuntimeError("not allowed")   # its retry was cancelled first: it no longer waits
        return await real(entry_id)

    house.entries.async_reload = reload
    with pytest.raises(sextant.HomeAssistantError, match=r"not running for Toybox \(not allowed; see the log\)\."):
        house.call(integration=ADDON)
    assert second.state is sextant.ConfigEntryState.LOADED


def test_a_waiting_entry_that_will_not_unload_beside_a_running_one(tmp_path, monkeypatch):
    """It began to set up while the running one was unloaded. No new code was read, and nothing is torn down."""
    house = _addon_fixture(tmp_path, monkeypatch)
    second = types.SimpleNamespace(entry_id="toy2", title="Second", domain=ADDON, running=None,
                                   state=sextant.ConfigEntryState.SETUP_RETRY)
    house.entries.entries.append(second)
    real = house.entries.async_unload

    async def unload(entry_id):
        if entry_id == "toy2":
            raise RuntimeError("not allowed")
        return await real(entry_id)

    house.entries.async_unload = unload
    with pytest.raises(sextant.HomeAssistantError) as raised:
        house.call(integration=ADDON)
    assert str(raised.value) == f"{ADDON} was not reloaded (not allowed). Call sextant.reload_code again with integration: {ADDON}"
    assert house.addon.state is sextant.ConfigEntryState.LOADED and sys.modules[PACKAGE] is house.module
    assert f"{ADDON}_reload_blocked" not in house.hass.data


def test_the_new_codes_import_error_says_which_add_on_to_call_and_where_the_cause_is(tmp_path, monkeypatch, caplog):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(sextant.HomeAssistantError) as raised:
        house.call(integration=ADDON)
    assert str(raised.value) == (
        f"{ADDON}'s new code did not load (name 'no_such_name' is not defined; the log has the cause), so the previous code "
        f"is running again. Fix it and call sextant.reload_code again with integration: {ADDON}")
    assert [r.exc_info[0] for r in caplog.records if r.exc_info] == [NameError]


def test_the_cores_import_error_reads_as_before(tmp_path, monkeypatch):
    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(sextant.HomeAssistantError) as raised:
        reload()
    assert str(raised.value) == ("Sextant's new code did not load (name 'no_such_name' is not defined), so the previous code is "
                                 "running again. Fix it and call sextant.reload_code again")


def test_an_import_in_another_thread_does_not_break_the_walk(monkeypatch):
    class Busy(dict):
        """A cache that another thread adds to while its names are looked at."""

    cache = Busy({"reloadme": 1, "other": 2})

    class Name(str):
        def startswith(self, *a):
            cache.setdefault("added", 3)
            return super().startswith(*a)

    cache[Name("watched")] = 4
    hass = types.SimpleNamespace(data={"components": cache})
    sextant._forget_code(hass, "no_such_package", "reloadme")
    assert set(cache) == {"other", "watched", "added"}


def test_an_add_on_waits_for_the_core_but_never_holds_it_up(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.hass.data["sextant_reloading"] = True
    with pytest.raises(sextant.HomeAssistantError, match="Sextant is already reloading"):
        house.call(integration=ADDON)
    del house.hass.data["sextant_reloading"]
    house.hass.data[f"{ADDON}_reloading"] = True
    with pytest.raises(sextant.HomeAssistantError, match=f"{ADDON} is already reloading"):
        house.call(integration=ADDON)
    monkeypatch.setattr(sextant, "_import_code", lambda package: importlib.import_module(package))
    house.call()   # the recorder's start is a core reload
    assert house.entries.calls == [("unload", "x"), ("setup", "x")]


OWED = "sextant_reload_owed"


def _core_house(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    monkeypatch.setattr(sextant, "_import_code", lambda package: importlib.import_module(package))
    return house


def _owe_during(house, name):
    """The add-on's entry goes just after this step of the core's reload, and _on_entry_change notes it."""
    real = getattr(house.entries, name)

    async def step(entry_id):
        result = await real(entry_id)
        house.hass.data[OWED] = True
        return result

    setattr(house.entries, name, step)


def test_a_reload_still_owed_at_the_end_is_scheduled_once(tmp_path, monkeypatch):
    house = _core_house(tmp_path, monkeypatch)
    _owe_during(house, "async_setup")
    flags = []
    monkeypatch.setattr(house.entries, "async_schedule_reload",
                        lambda entry_id: (flags.append("sextant_reloading" in house.hass.data), house.entries.scheduled.append(entry_id)))
    house.call()
    assert house.hass.events[-1][1]["ok"] is True
    assert house.entries.scheduled == ["x"] and flags == [False]
    assert OWED not in house.hass.data


def test_a_removal_before_the_reset_owes_nothing(tmp_path, monkeypatch):
    house = _core_house(tmp_path, monkeypatch)
    _owe_during(house, "async_unload")
    house.call()
    assert house.core.state is sextant.ConfigEntryState.LOADED   # by a setup that saw the entry gone
    assert house.entries.scheduled == [] and OWED not in house.hass.data


def test_an_owed_reload_survives_a_refused_code_reload(tmp_path, monkeypatch):
    house = _core_house(tmp_path, monkeypatch)
    (tmp_path / "reloadme" / "sub.py").write_text("VALUE = (\n")
    real = sextant._syntax_error

    def check(root):
        house.hass.data[OWED] = True
        return real(root)

    monkeypatch.setattr(sextant, "_syntax_error", check)
    with pytest.raises(sextant.HomeAssistantError, match="The running code is unchanged"):
        house.call()
    assert house.entries.calls == [] and house.entries.scheduled == ["x"]
    assert OWED not in house.hass.data


def test_a_core_that_is_not_loaded_is_not_reloaded_for_it(tmp_path, monkeypatch):
    house = _core_house(tmp_path, monkeypatch)
    _owe_during(house, "async_setup")
    (tmp_path / "reloadme" / "__init__.py").write_text("def setup():\n    raise RuntimeError\n")
    monkeypatch.setattr(sextant, "_restore_code", lambda *a: None)   # the old code does not set up again either
    with pytest.raises(sextant.HomeAssistantError):
        house.call()
    assert house.core.state is sextant.ConfigEntryState.SETUP_ERROR
    assert house.entries.scheduled == [] and OWED not in house.hass.data


def test_an_add_ons_own_reload_leaves_the_cores_debt_alone(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.hass.data[OWED] = True
    house.call(integration=ADDON)
    assert house.entries.scheduled == [] and house.hass.data[OWED] is True


def test_the_action_offers_every_integration_of_the_family():
    from pathlib import Path

    from sextant.const import FAMILY
    text = (Path(sextant.__file__).parent / "services.yaml").read_text()
    section = text.partition("\nreload_code:")[2].partition("\nrecord_cycles:")[0]
    assert [line.strip()[2:] for line in section.splitlines() if line.strip().startswith("- ")] == list(FAMILY)


def test_a_reload_swaps_in_the_rescanned_integration_record(tmp_path, monkeypatch):
    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("sub.py", "VALUE = 2\n")
    reload()
    assert hass.data[sextant.DATA_INTEGRATIONS]["reloadme"] == "new-record"
    assert hass.invalidated == [{"reloadme"}]


def test_a_domain_missing_from_the_rescan_changes_nothing(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    hass.found.clear()
    with pytest.raises(Exception, match="does not accept the files"):
        reload()
    assert entry.state is sextant.ConfigEntryState.LOADED and sys.modules["reloadme"] is old
    assert hass.data[sextant.DATA_INTEGRATIONS]["reloadme"] == "old-record"


def test_a_rollback_restores_the_old_integration_record(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)
    write("sub.py", "VALUE = no_such_name\n")
    with pytest.raises(Exception, match="previous code is running again"):
        reload()
    assert hass.data[sextant.DATA_INTEGRATIONS]["reloadme"] == "old-record"


def _records(house):
    return dict(house.hass.data[sextant.DATA_INTEGRATIONS])


def _watch_scans(house, monkeypatch, during=lambda: None):
    """Count the rescans; ``during`` is what else happens in Home Assistant meanwhile."""
    scans = []

    async def rescan(hass):
        assert sextant.DATA_CUSTOM_COMPONENTS not in hass.data
        scans.append(1)
        during()
        return house.hass.found

    house.hass.data[sextant.DATA_CUSTOM_COMPONENTS] = {"stale": True}
    monkeypatch.setattr(sextant, "async_get_custom_components", rescan)
    return scans


@pytest.mark.parametrize("state", ["LOADED", *IDLE])
def test_an_add_on_reload_swaps_in_its_own_rescanned_record(tmp_path, monkeypatch, state):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.addon.state = sextant.ConfigEntryState[state]
    old = _records(house)
    scans = _watch_scans(house, monkeypatch)
    seen = []
    real = sextant._import_code
    monkeypatch.setattr(sextant, "_import_code", lambda package: (seen.append((_records(house), list(house.hass.invalidated))), real(package)))
    house.call(integration=ADDON)
    new = {**old, ADDON: house.hass.found[ADDON]}
    assert scans == [1] and seen == [(new, [{ADDON}])]   # in place before the new code is imported
    assert _records(house) == new and house.hass.invalidated == [{ADDON}]


def test_an_add_on_with_no_record_yet_gets_one(tmp_path, monkeypatch):
    house = _idle(tmp_path, monkeypatch, "SETUP_ERROR")
    del house.hass.data[sextant.DATA_INTEGRATIONS][ADDON]   # Home Assistant drops the record of one it did not find
    house.call(integration=ADDON)
    assert _records(house) == {"reloadme": "old-record", ADDON: house.hass.found[ADDON]}


@pytest.mark.parametrize("name, text", [("sub.py", "VALUE = no_such_name\n"), ("__init__.py", "def setup():\n    raise RuntimeError\n")])
def test_a_failed_add_on_reload_puts_its_old_record_back(tmp_path, monkeypatch, name, text):
    house = _addon_fixture(tmp_path, monkeypatch)
    old = _records(house)
    during = []
    real = house.entries.async_setup

    async def setup(entry_id):
        during.append(_records(house))
        return await real(entry_id)

    house.entries.async_setup = setup
    house.write(name, text)
    with pytest.raises(sextant.HomeAssistantError, match="previous code is running again"):
        house.call(integration=ADDON)
    assert during[-1] == _records(house) == old   # back before the old code is set up
    assert house.hass.invalidated == [{ADDON}, {ADDON}]


@pytest.mark.parametrize("why", ["SETUP_IN_PROGRESS", "UNLOAD_IN_PROGRESS", "MIGRATION_ERROR", "FAILED_UNLOAD", "package", "entry"])
def test_a_refused_add_on_reload_rescans_nothing(tmp_path, monkeypatch, why):
    house = _addon_fixture(tmp_path, monkeypatch)
    if why == "package":
        house.root.rename(tmp_path / "elsewhere")
    elif why == "entry":
        house.entries.entries.remove(house.addon)
    else:
        house.addon.state = sextant.ConfigEntryState[why]
    old = _records(house)
    scans = _watch_scans(house, monkeypatch)
    with pytest.raises(sextant.HomeAssistantError):
        house.call(integration=ADDON)
    assert scans == [] and house.hass.data[sextant.DATA_CUSTOM_COMPONENTS] == {"stale": True}
    assert _records(house) == old and house.hass.invalidated == []


def test_an_add_on_that_gets_busy_during_the_rescan_is_refused_with_nothing_dropped(tmp_path, monkeypatch):
    house = _addon_fixture(tmp_path, monkeypatch)
    old = _records(house)
    _watch_scans(house, monkeypatch, lambda: setattr(house.addon, "state", sextant.ConfigEntryState.UNLOAD_IN_PROGRESS))
    with pytest.raises(sextant.HomeAssistantError, match=BUSY):
        house.call(integration=ADDON)
    assert house.entries.calls == [] and sys.modules[PACKAGE] is house.module
    assert _records(house) == old and house.hass.invalidated == []


@pytest.mark.parametrize("state, says", [("LOADED", "The running code is unchanged$"),
                                         ("SETUP_ERROR", f"It was not running. Fix it and .* with integration: {ADDON}$")])
def test_an_add_on_missing_from_the_rescan_changes_nothing(tmp_path, monkeypatch, state, says):
    house = _addon_fixture(tmp_path, monkeypatch)
    house.addon.state = sextant.ConfigEntryState[state]
    old = _records(house)
    del house.hass.found[ADDON]
    with pytest.raises(sextant.HomeAssistantError, match=f"^{ADDON} was not reloaded: Home Assistant does not accept the files on disk.*{says}"):
        house.call(integration=ADDON)
    assert house.entries.calls == [] and sys.modules[PACKAGE] is house.module
    assert _records(house) == old and house.hass.invalidated == []
