"""sextant.reload_code: dropping the loaded modules makes the next import read the disk."""
import importlib
import sys
import types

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

    def async_get_entry(self, entry_id):
        return next((e for e in self.entries if e.entry_id == entry_id), None)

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
    # Platforms the entries have set up, as Home Assistant's entity_platform lists them
    class _Platform:
        def __init__(self, domain, config_entry):
            self.domain, self.config_entry = domain, config_entry

        @property
        def entities(self):  # live, as Home Assistant's: gone once the entry is unloaded
            return [] if self.config_entry.state is sextant.ConfigEntryState.NOT_LOADED else [1]

    hass.platforms = lambda: [_Platform(p, e) for e in hass.config_entries.entries for p in sextant._PLATFORMS]
    asyncio.run(hass.config_entries.async_setup("x"))
    assert entry.running == 1
    old = sys.modules["reloadme"]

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
    import asyncio

    with pytest.raises(Exception, match="last rollback left"):
        asyncio.run(sextant.reload_code(hass))  # latched: the stuck entry may be partly torn down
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


def test_entries_with_the_same_title_are_told_apart(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, new_init = _two_entries(tmp_path, monkeypatch)
    second.title = entry.title

    async def forward(e, platform):
        return not (e is second and sys.modules["reloadme"] is not old)

    hass.config_entries.async_forward_entry_unload = forward
    write("__init__.py", new_init.replace("entry.title == 'Second'", "entry.entry_id == 'y'"))
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="new code is still running") as raised:
        reload()
    assert "did not set up again" not in str(raised.value)
    assert entry.state is sextant.ConfigEntryState.LOADED  # same title as the stuck one, set up again


def test_a_platform_that_never_loaded_is_not_a_failed_cleanup(tmp_path, monkeypatch):
    import pytest

    hass, entry, old, reload, write = _reload_fixture(tmp_path, monkeypatch)

    async def forward(e, platform):
        return False  # older Home Assistant, for a platform that never loaded

    hass.config_entries.async_forward_entry_unload = forward
    hass.platforms = lambda: [types.SimpleNamespace(domain=p, config_entry=entry, entities=[]) for p in sextant._PLATFORMS]
    write("__init__.py", "from .sub import VALUE\n\n\ndef setup():\n    if VALUE != 1:\n        raise RuntimeError\n    return VALUE\n")
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="previous code is running again"):
        reload()
    assert sys.modules["reloadme"] is old


def test_entities_left_by_the_first_unload_stop_the_reload(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    hass.platforms = lambda: [types.SimpleNamespace(domain="sensor", config_entry=second, entities=[1])]
    with pytest.raises(Exception, match="left entities behind"):
        reload()
    assert sys.modules["reloadme"] is old
    assert entry.state is sextant.ConfigEntryState.LOADED
    import asyncio

    with pytest.raises(Exception, match="last rollback left"):
        asyncio.run(sextant.reload_code(hass))  # latched: a retry leaves the modules in place too
    assert sys.modules["reloadme"] is old


def test_a_loaded_entry_whose_entities_survive_its_unload_blocks_the_swap(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, new_init = _two_entries(tmp_path, monkeypatch)
    hass.platforms = lambda: (
        [types.SimpleNamespace(domain="sensor", config_entry=entry, entities=[1])]
        if sys.modules["reloadme"] is not old else [])
    write("__init__.py", new_init)
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="new code is still running"):
        reload()
    assert sys.modules["reloadme"] is not old


def test_a_setup_that_raises_after_the_swap_rolls_back(tmp_path, monkeypatch):
    import pytest

    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    real = hass.config_entries.async_setup

    async def setup(entry_id):
        if entry_id == "y" and sys.modules["reloadme"] is not old:
            raise RuntimeError("entry was removed")
        return await real(entry_id)

    hass.config_entries.async_setup = setup
    write("sub.py", "VALUE = 2\n")
    with pytest.raises(Exception, match="previous code is running again"):
        reload()
    assert sys.modules["reloadme"] is old
    assert entry.state is sextant.ConfigEntryState.LOADED and second.state is sextant.ConfigEntryState.LOADED


def test_a_removed_entry_is_skipped_after_the_swap(tmp_path, monkeypatch):
    hass, entry, second, old, reload, write, _ = _two_entries(tmp_path, monkeypatch)
    hass.config_entries.async_get_entry = lambda eid: next((e for e in hass.config_entries.entries if e.entry_id == eid and e is not second), None)
    write("sub.py", "VALUE = 2\n")
    reload()
    assert sys.modules["reloadme"] is not old
    assert entry.state is sextant.ConfigEntryState.LOADED
