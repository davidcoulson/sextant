"""A stand-in Home Assistant, for playing a cycle recording through the whole engine (cycle_run.py).

It is `make_hass` of tests/conftest.py, plus the edge the engine publishes through: every entity write,
event, action, save, repair and signal becomes one line, handed to `out` as a dictionary. What the engine
asks Home Assistant around world.py's door is answered with nothing and named in an `untapped` line, once
for each thing asked; `hass.untapped` counts the asks.

`build` changes only the hass it returns. `install` changes the process, so it is for one that does nothing
else: the runner's, and the scripted house's (tests/cycle_house.py).
"""
from __future__ import annotations

import asyncio
import contextvars
import hashlib
import inspect
import json
import logging
import re
import sys
import time
import traceback
import types
import warnings
import zoneinfo
from collections import Counter, deque
from datetime import datetime, timezone
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1] / "tests"))
from conftest import make_hass  # noqa: E402 - importing it also puts the stubbed homeassistant modules in place

# What an entity says of itself, as written in a `state` line.
_SAID = ("native_value", "is_on", "state", "extra_state_attributes", "available", "latitude", "longitude",
         "location_accuracy", "location_name", "in_zones", "source_type", "icon", "entity_picture", "name")
# What Home Assistant keeps or shows of it beside its state, that a class may give as a property. Whatever else it has
# an `_attr_` for is written too (_kept). `_unrecorded_attributes` is what the house's history leaves out.
_KEPT = ("unique_id", "device_info", "device_class", "state_class", "unit_of_measurement", "native_unit_of_measurement",
         "suggested_unit_of_measurement", "suggested_display_precision", "options", "capability_attributes", "supported_features",
         "entity_category", "entity_registry_enabled_default", "entity_registry_visible_default", "has_entity_name", "translation_key",
         "translation_placeholders", "suggested_object_id", "attribution", "assumed_state", "force_update", "entity_description",
         "_unrecorded_attributes")
_UNSAID = object()
_ADDRESS = re.compile(r" at 0x[0-9a-f]+")   # in an object's own text: another number in every process


# --- the lines --------------------------------------------------------------- #


def _plain(value):
    """For what JSON cannot hold: the same text for the same value, in any process."""
    if isinstance(value, (set, frozenset)):
        return sorted(value, key=repr)
    if hasattr(value, "tolist"):   # numpy's numbers and arrays
        return value.tolist()
    if hasattr(value, "isoformat"):
        return value.isoformat()
    return _ADDRESS.sub("", str(value))


def _text_keys(value):
    if isinstance(value, dict):
        return {str(key): _text_keys(inner) for key, inner in value.items()}
    if isinstance(value, (list, tuple)):
        return [_text_keys(inner) for inner in value]
    if isinstance(value, (set, frozenset)):
        return [_text_keys(inner) for inner in sorted(value, key=repr)]
    return value


def text(line) -> str:
    """One line of output: keys sorted, floats by repr, so equal values are equal bytes."""
    try:
        return json.dumps(line, sort_keys=True, separators=(",", ":"), default=_plain)
    except TypeError:   # a dictionary whose keys JSON cannot sort or hold
        return json.dumps(_text_keys(line), sort_keys=True, separators=(",", ":"), default=_plain)


def sha(value) -> str:
    return hashlib.sha256(text(value).encode()).hexdigest()


def _said(entity, keys) -> dict:
    """What it says of each key: its own property, else the `_attr_` Home Assistant would read for it."""
    said = {}
    for key in keys:
        for name in (key, f"_attr_{key}"):
            if (value := getattr(entity, name, _UNSAID)) is not _UNSAID:
                said[key] = value
                break
    return said


def _kept(entity) -> dict:
    """What is no part of its state. None is as good as not said."""
    keys = {*_KEPT, *(name.removeprefix("_attr_") for name in dir(entity) if name.startswith("_attr_"))} - {*_SAID}
    return {key: value for key, value in _said(entity, keys).items() if value is not None}


def _error(where, err: BaseException) -> dict:
    return {"k": "error", "where": where, "what": _ADDRESS.sub("", f"{type(err).__name__}: {err}")}


# --- the clock --------------------------------------------------------------- #


class Clock:
    """Stands where the `time` module does in every engine module, and stands still until `t` and `m` are set."""

    def __init__(self):
        self.t = self.m = 0.0
        self._modules = 0   # how many modules the process had when the engine's were last looked through

    def time(self) -> float:
        return self.t

    def monotonic(self) -> float:
        return self.m

    perf_counter = monotonic

    def __getattr__(self, name):   # gmtime, strftime and the rest are the real ones
        return getattr(time, name)

    def reach(self) -> None:
        """Take the place of `time` in the engine's modules. Again after any import: the engine imports some of its
        modules on first use."""
        if len(sys.modules) != self._modules:
            self._modules = len(sys.modules)
            for name, module in list(sys.modules.items()):
                if name.partition(".")[0] == "sextant" and getattr(module, "time", None) is time:
                    module.time = self


# --- Home Assistant's parts -------------------------------------------------- #


class _Outside:
    """A part of Home Assistant the engine reaches around the door: it answers nothing, and the ask is named.
    `holds` are its tables, asked by being read; `answers` make the empty answer of a method that has one."""

    def __init__(self, name: str, ask, holds=(), **answers):
        self._name, self._ask, self._holds, self._answers = name, ask, holds, answers

    def __getattr__(self, attr):
        if attr.startswith("__"):   # copy and its like look for these: they are not asks
            raise AttributeError(attr)
        what = f"{self._name}.{attr}"
        if attr in self._holds:
            self._ask(what)
            return {}

        def answer(*args, **_kwargs):
            self._ask(what, *args)
            return self._answers.get(attr, type(None))()
        return answer


class _Services(_Outside):
    def __init__(self, out, ask):
        super().__init__("services", ask, has_service=bool)
        self._out = out

    async def async_call(self, domain, service, data=None, blocking=False, context=None, target=None, return_response=False):
        if return_response:   # a question, and nobody is there to answer it
            self._ask("services.async_call", domain, service)
            return None
        self._out({"k": "call", "domain": domain, "service": service, "d": data, "target": target})


class _Components:
    """hass.config.components: nothing else is installed."""

    def __init__(self, ask):
        self._ask = ask

    def __contains__(self, name) -> bool:
        self._ask("config.components", name)
        return False

    def __iter__(self):
        self._ask("config.components")
        return iter(())


class _States:
    """The state machine: it holds what the engine's own entities wrote, and nothing else. `own` is entity id -> its
    state as this run last wrote it, or None once the run has removed it. `zones` is zone id -> name, as the engine was
    last told them."""

    def __init__(self, hass, ask):
        self._hass, self._ask, self.own = hass, ask, {}
        self.zones = {}
        self._registered = {}   # entity id -> the text of what its last `entity` line said of _kept

    def register(self, entity, op: str) -> None:
        """An `entity` line. The name and the icon are in it because one made disabled has no `state` line."""
        kept = _kept(entity)
        self._registered[entity.entity_id] = text(kept)
        self._hass.out({"k": "entity", "op": op, "e": entity.entity_id, "d": {**kept, **_said(entity, ("name", "icon"))}})

    def get(self, entity_id):
        if entity_id in self.own:
            return self.own[entity_id]
        self._ask("states.get", entity_id)
        return None

    def async_all(self, domain=None):
        self._ask("states.async_all", domain)
        return [st for st in self.own.values() if st is not None and (domain is None or st.entity_id.startswith(f"{domain}."))]

    def async_remove(self, entity_id) -> None:
        self.own[entity_id] = None   # one this run never wrote too: the recording still has it
        self._hass.out({"k": "entity", "op": "remove", "e": entity_id})

    def write(self, entity) -> None:
        # The engine gives an entity another unique id when its room gets a namesake, and Home Assistant looks at the rest
        # at every write too.
        if self._registered.get(entity.entity_id) != text(_kept(entity)):
            self.register(entity, "change")
        said = _said(entity, _SAID)
        if said.get("in_zones") is not None and said.get("location_name") is None:
            # Home Assistant's own (2026.10.1, device_tracker.TrackerEntity): a name goes first, then the zones it is in, then
            # its coordinates. Of several zones the smallest that is not passive counts.
            # shortcut: neither is recorded, so here it is the first there is; the engine names zones of one name only.
            names = {**self.zones, "zone.home": "home"}
            said["state"] = next((names[zone] for zone in said["in_zones"] if zone in names), "not_home")
        self._hass.out({"k": "state", "e": entity.entity_id, **said})
        # shortcut: its attributes are the entity's own; those Home Assistant adds (friendly_name, icon, a tracker's
        # source_type and coordinates) are left out. Add them when the engine comes to read one back.
        value = next((said[key] for key in ("state", "native_value", "is_on", "location_name") if said.get(key) is not None), None)
        if value is None and said.get("latitude") is not None and said.get("longitude") is not None:
            # shortcut: Home Assistant names the zone a tracker's coordinates are in, home too. A recording holds no zone's
            # place, so here they are in none. Work it out once the engine reads its own tracker back and zones are recorded.
            value = "not_home"
        state = "unknown" if value is None else ("on" if value else "off") if isinstance(value, bool) else str(value)
        attributes = dict(said.get("extra_state_attributes") or {})
        # Stamped as Home Assistant stamps a state: changed is when its value last changed.
        old, now = self.own.get(entity.entity_id), datetime.fromtimestamp(self._hass.clock.t, timezone.utc)
        self.own[entity.entity_id] = types.SimpleNamespace(
            entity_id=entity.entity_id, state=state, attributes=attributes,
            last_changed=now if old is None or old.state != state else old.last_changed,
            last_updated=now if old is None or (old.state, old.attributes) != (state, attributes) else old.last_updated)


class _Bus:
    """Listeners hear what the engine itself fires: nothing else happens in a stand-in."""

    def __init__(self, hass):
        self._hass, self._heard = hass, {}

    def async_listen(self, event, heard, **_kwargs):
        self._heard.setdefault(event, []).append(heard)
        return lambda: heard in self._heard[event] and self._heard[event].remove(heard)

    async_listen_once = async_listen   # shortcut: not taken off after its first event; the engine fires none it listens for once

    def async_fire(self, event, data=None, context=None) -> None:
        self._hass.out({"k": "event", "ev": event, "d": data})
        for heard in list(self._heard.get(event, ())):
            if inspect.isawaitable(told := heard(types.SimpleNamespace(event_type=event, data=data or {}, context=context))):
                self._hass.async_create_task(told)


class _Issues(dict):
    """conftest's repairs registry, (domain, id) -> the create call's keywords: a change to it is a line."""

    def __init__(self, out):
        super().__init__()
        self._out = out

    def __setitem__(self, key, issue) -> None:
        if self.get(key) != issue:
            self._out({"k": "issue", "op": "create", "domain": key[0], "id": key[1], "d": issue})
        super().__setitem__(key, issue)

    def pop(self, key, *default):
        if key in self:
            self._out({"k": "issue", "op": "delete", "domain": key[0], "id": key[1]})
        return super().pop(key, *default)


class _Signals(dict):
    """conftest's dispatcher table, signal -> targets. A send asks it for the signal's targets: the first one it is
    given here writes the send down."""

    def __init__(self, out):
        super().__init__()
        self._out = out

    def get(self, signal, default=None):
        return [lambda *args: self._out({"k": "signal", "n": signal, "sha": sha(args)}), *super().get(signal, ())]


class _Stores(dict):
    """conftest's Store files, key -> data. One the run has not saved is empty, and reading it around the door is named."""

    def __init__(self, ask):
        super().__init__()
        self._ask = ask

    def get(self, key, default=None):
        if key not in self:
            self._ask("store", key)
        return super().get(key, default)


class _Saves:
    """Where conftest's Store notes each save: here it is a line, and nothing is kept."""

    def __init__(self, out):
        self._out = out

    def append(self, saved) -> None:
        self._out({"k": "save", "key": saved[0], "sha": sha(saved[1])})


class _Loop:
    """hass.loop: whichever loop is running when it is asked."""

    def __getattr__(self, name):
        return getattr(asyncio.get_running_loop(), name)


class Entity:
    """What Home Assistant gives an entity, as far as the engine uses it. `hass` is set when it is added."""

    hass = None

    async def async_added_to_hass(self) -> None:
        pass

    def async_on_remove(self, remove) -> None:
        pass

    def async_write_ha_state(self) -> None:
        self.hass.states.write(self)

    async def async_remove(self) -> None:
        self.hass.states.async_remove(self.entity_id)
        self.hass = None


async def _add(hass, entities) -> None:
    for entity in entities:
        try:
            if _kept(entity).get("entity_registry_enabled_default") is False:
                hass.states.register(entity, "add")
                continue   # Home Assistant registers it, and adds it only once someone enables it
            entity.hass = hass
            hass.states.register(entity, "add")
            await entity.async_added_to_hass()
            entity.async_write_ha_state()
        except Exception as err:  # noqa: BLE001 - as Home Assistant does: the others are still added
            hass.out(_error(hass.where, err))


def build(config_dir: str, out):
    """A hass whose every published thing is handed to `out`, with `entry` and `add` for the platforms' start,
    `clock`, and `drain()` for the tasks the engine started."""
    hass = make_hass(config_dir)
    hass.out, hass.untapped, hass.warned, hass.where, hass.clock = out, Counter(), Counter(), None, Clock()

    def ask(what, *args) -> None:
        what = " ".join([what, *[a for a in args if isinstance(a, str)]])
        hass.untapped[what] += 1
        if hass.untapped[what] == 1:
            out({"k": "untapped", "what": what})

    hass.is_running = True
    hass.config.time_zone, hass.config.latitude, hass.config.longitude = "UTC", 0.0, 0.0
    hass.config.components = _Components(ask)
    hass.states, hass.bus, hass.services, hass.loop = _States(hass, ask), _Bus(hass), _Services(out, ask), _Loop()
    hass.config_entries = _Outside("config_entries", ask, async_entries=list, async_loaded_entries=list)
    hass.http, hass.auth = _Outside("http", ask), _Outside("auth", ask)
    # Where conftest's stubs keep what Home Assistant would.
    hass.data.update({"_test_entity_registry": _Outside("entity_registry", ask, holds=("entities",)),
                      "_test_device_registry": _Outside("device_registry", ask, holds=("devices",)),
                      "issues": _Issues(out), "_test_dispatcher": _Signals(out)})
    hass._store_backing, hass._store_saves = _Stores(ask), _Saves(out)

    tasks: deque = deque()

    def create_task(coro, name=None, eager_start=False):
        """Queued until the tick is over, under the tick's number: what it reads is that tick's."""
        done = asyncio.get_running_loop().create_future()
        tasks.append((coro, contextvars.copy_context(), done))
        return done

    async def drain() -> None:
        # shortcut: a task that never ends holds the run; the engine starts none inside a tick. Give it a limit if one appears.
        while tasks:
            coro, context, done = tasks.popleft()
            if done.cancelled():   # the engine took it back
                coro.close()
                continue
            result = None
            try:
                result = await asyncio.get_running_loop().create_task(coro, context=context)
            except Exception as err:  # noqa: BLE001 - Home Assistant logs it, and goes on
                out(_error(hass.where, err))
            if not done.done():   # else it was taken back while it ran
                done.set_result(result)
        for done, what in failed:
            if done._log_traceback:   # asyncio's own mark: nobody has asked for its error
                done.exception()   # said here, so asyncio need not
                out({"k": "error", "where": hass.where, "what": f"{what}, in a job nobody waited for"})
        failed.clear()

    failed = []   # the executor jobs of this tick that raised, and what to say of each if nobody waits for it

    def executor(function, *args):
        """Inline, and at once: the engine does not always wait for it."""
        done = asyncio.get_running_loop().create_future()
        try:
            done.set_result(function(*args))
        except Exception as err:  # noqa: BLE001 - for whoever waits for it
            done.set_exception(err)
            at = traceback.extract_tb(err.__traceback__)[-1]   # no line number: another version of the code has another
            failed.append((done, f"{type(err).__name__} in {Path(at.filename).name} {at.name}"))
        return done

    hass.async_create_task = hass.async_create_background_task = create_task
    hass.async_add_executor_job, hass.drain = executor, drain
    hass.add = lambda entities, update_before_add=False: create_task(_add(hass, list(entities)))
    hass.entry = types.SimpleNamespace(
        entry_id="stand-in", domain="sextant", options={}, data={}, async_on_unload=lambda remove: None,
        add_update_listener=lambda listener: (lambda: None),
        async_create_background_task=lambda hass, coro, name=None, eager_start=False: create_task(coro))
    return hass


# --- the process ------------------------------------------------------------- #


class _Errors(logging.Handler):
    """An error the engine logs is a line. A warning is often an error it caught: it is counted in `hass.warned`, by the
    text in the code, without what that was filled in with. One with nothing to fill in may have been made of its
    values, and is counted by its place."""

    def __init__(self, hass):
        super().__init__(logging.WARNING)
        self._hass = hass

    def emit(self, record) -> None:
        if record.levelno < logging.ERROR:
            self._hass.warned[str(record.msg) if record.args else f"{record.filename} {record.funcName}"] += 1
            return
        what = record.getMessage()
        if record.exc_info and record.exc_info[0] is not None:
            what = f"{record.exc_info[0].__name__}: {what}"
        self._hass.out({"k": "error", "where": self._hass.where, "what": _ADDRESS.sub("", what)})


async def _at_once(_delay, result=None):
    return result


def install(hass, time_zone: str = "UTC") -> None:
    """Make this process the stand-in's, before the engine's device tracker platform is imported: entities can be
    added and write, an error the engine logs is an `error` line of `hass`, and nothing it logs reaches the screen
    (it names people and rooms)."""
    for module, name in (("sensor", "SensorEntity"), ("binary_sensor", "BinarySensorEntity"),
                         ("switch", "SwitchEntity"), ("button", "ButtonEntity")):
        for key, value in vars(Entity).items():
            if not key.startswith("__"):
                setattr(getattr(sys.modules[f"homeassistant.components.{module}"], name), key, value)
    # Not in conftest. With `_attr_in_zones`, as Home Assistant has since 2026.9, a tracker says there where it is, and
    # without it in `location_name`.
    sys.modules["homeassistant.components.device_tracker"] = types.SimpleNamespace(
        SourceType=types.SimpleNamespace(GPS="gps", ROUTER="router", BLUETOOTH_LE="bluetooth_le"),
        TrackerEntity=type("TrackerEntity", (Entity,), {"_attr_in_zones": None}))
    sys.modules["homeassistant.helpers.device_registry"].DeviceInfo = dict
    # The house's zone, not this machine's: the engine reads the hour of the day in it.
    sys.modules["homeassistant.util.dt"].get_default_time_zone = lambda: zoneinfo.ZoneInfo(time_zone)
    hass.config.time_zone = time_zone
    asyncio.sleep = _at_once   # a quiet pass sleeps ten seconds inside its tick
    log = logging.getLogger("sextant")
    log.addHandler(_Errors(hass))
    log.propagate = False
    # And nothing else Python would print by itself: a warning's or a lost error's text can quote a value.
    logging.getLogger().addHandler(logging.NullHandler())
    logging.lastResort, logging.raiseExceptions = None, False
    warnings.simplefilter("ignore")
    sys.unraisablehook = lambda _unraisable: None


async def step(hass, where: str, function, *args) -> None:
    """One tick or push, then the tasks it started, in the order it started them. An error is a line, and the run goes on."""
    hass.where = where
    hass.clock.reach()
    try:
        if inspect.isawaitable(told := function(*args)):
            await told
    except Exception as err:  # noqa: BLE001
        hass.out(_error(where, err))
    await hass.drain()
