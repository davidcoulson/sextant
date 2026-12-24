"""The one door for what the engine reads from outside itself, so a recorder can
write it down and an offline runner can answer it from the recording.

Off, a tapped call is the call itself. Record, its answer also goes to the sink.
Replay, the function is not called: the source answers.
"""
from __future__ import annotations

import contextvars
import functools
import inspect
import itertools
import logging
import time
from datetime import datetime, timezone

_LOGGER = logging.getLogger(__name__)

CONTRACT = 1
mode = "off"  # "off", "record" or "replay"
# The number of the tick or push in progress. In replay the runner sets it from the recording.
current: contextvars.ContextVar[int | None] = contextvars.ContextVar("sextant_world_current", default=None)

READERS: dict = {}
TICKS: dict = {}
PUSHES: dict = {}

_sink = None
_source = None
_numbers = itertools.count(1)


def record(sink) -> None:
    global mode, _sink, _source
    _sink, _source, mode = sink, None, "record"


def replay(source) -> None:
    global mode, _sink, _source
    _sink, _source, mode = None, source, "replay"


def off() -> None:
    global mode, _sink, _source
    _sink, _source, mode = None, None, "off"


def _tell(send) -> None:
    """Hand something to the sink. An error here stops the recording, never the engine."""
    if mode != "record":
        return
    try:
        send(_sink)
    except Exception:  # noqa: BLE001
        off()
        _LOGGER.exception("The recording failed and has stopped")


def _register(table: dict, name: str, f) -> None:
    # By where it is defined, not identity: a re-imported module makes new function objects.
    old = table.get(name)
    if old is not None and (old.__module__, old.__qualname__) != (f.__module__, f.__qualname__):
        raise ValueError(f"{name!r} is already registered by {old.__module__}.{old.__qualname__}")
    table[name] = f


def _args(args: tuple, kwargs: dict) -> tuple:
    return args + (tuple(sorted(kwargs.items())),) if kwargs else args


def reads(name: str, *, default=None, plain=lambda value: value, back=lambda args, value: value):
    """Tap f(hass, *args). `plain` makes its value recordable; `back` undoes that in replay."""
    def deco(f):
        _register(READERS, name, f)

        def answer(args):
            return back(args, _source.answer(current.get(), name, args, default))

        def note(args, value):
            _tell(lambda sink: sink.read(current.get(), name, args, plain(value)))

        if inspect.iscoroutinefunction(f):
            @functools.wraps(f)
            async def reader(hass, *args, **kwargs):
                if mode == "replay":
                    return answer(_args(args, kwargs))
                value = await f(hass, *args, **kwargs)
                if mode == "record":
                    note(_args(args, kwargs), value)
                return value
        else:
            @functools.wraps(f)
            def reader(hass, *args, **kwargs):
                if mode == "replay":
                    return answer(_args(args, kwargs))
                value = f(hass, *args, **kwargs)
                if mode == "record":
                    note(_args(args, kwargs), value)
                return value
        return reader
    return deco


def _numbered(f, announce):
    """While recording, run f under a new number that every read inside it (and in tasks it starts) carries."""
    def start(args, kwargs):
        i = next(_numbers)
        token = current.set(i)
        _tell(lambda sink: announce(sink, i, _args(args, kwargs), time.time(), time.monotonic()))
        return token

    if inspect.iscoroutinefunction(f):
        @functools.wraps(f)
        async def numbered(hass, *args, **kwargs):
            if mode != "record":
                return await f(hass, *args, **kwargs)
            token = start(args, kwargs)
            try:
                return await f(hass, *args, **kwargs)
            finally:
                current.reset(token)
    else:
        @functools.wraps(f)
        def numbered(hass, *args, **kwargs):
            if mode != "record":
                return f(hass, *args, **kwargs)
            token = start(args, kwargs)
            try:
                return f(hass, *args, **kwargs)
            finally:
                current.reset(token)
    return numbered


def tick(name: str):
    def deco(f):
        _register(TICKS, name, f)
        return _numbered(f, lambda sink, i, args, t, m: sink.tick(i, name, t, m))
    return deco


def pushes(name: str):
    def deco(f):
        _register(PUSHES, name, f)
        return _numbered(f, lambda sink, i, args, t, m: sink.push(i, name, args, t, m))
    return deco


class RecordedState:
    """A state from a recording, with the parts of Home Assistant's State the engine reads."""

    def __init__(self, entity_id: str, recorded: dict):
        self.entity_id = entity_id
        self.state = recorded["s"]
        self.attributes = recorded["a"]
        self.last_changed = datetime.fromtimestamp(recorded["lc"], timezone.utc)
        self.last_updated = datetime.fromtimestamp(recorded["lu"], timezone.utc)

    @property
    def name(self) -> str:
        return self.attributes.get("friendly_name") or self.entity_id.partition(".")[2]


def _plain_state(st) -> dict | None:
    if st is None:
        return None
    return {"s": st.state, "a": dict(st.attributes), "lc": st.last_changed.timestamp(), "lu": st.last_updated.timestamp()}


def _recorded_state(args: tuple, recorded: dict | None) -> RecordedState | None:
    return None if recorded is None else RecordedState(args[0], recorded)


@reads("state", plain=_plain_state, back=_recorded_state)
def state(hass, entity_id: str):
    return hass.states.get(entity_id)


@reads("states", default=(),
       plain=lambda found: [{"e": st.entity_id, **_plain_state(st)} for st in found],
       back=lambda args, recorded: [RecordedState(r["e"], r) for r in recorded])
def _states(hass, domain):
    return list(hass.states.async_all() if domain is None else hass.states.async_all(domain))


def states(hass, domain: str | None = None) -> list:
    return _states(hass, domain)  # domain always passed on, so it is always part of the reader's args


# The entity stands where hass does: it is what gets asked, and only its id is recorded.
@reads("last_state", plain=_plain_state, back=_recorded_state)
async def _last_state(entity, entity_id: str):
    return await entity.async_get_last_state()


async def last_state(entity):
    return await _last_state(entity, entity.entity_id)
