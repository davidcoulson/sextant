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
import types
from datetime import datetime, timezone

from .cycle_log import Answered, Ready  # noqa: F401 - a reader's `plain` returns one for a big answer that is JSON as it stands
from .wifi import ROUTER

_LOGGER = logging.getLogger(__name__)

CONTRACT = 2
mode = "off"  # "off", "record" or "replay"
# The number of the tick or push in progress. In replay the runner sets it from the recording.
current: contextvars.ContextVar[int | None] = contextvars.ContextVar("sextant_world_current", default=None)

READERS: dict = {}
TICKS: dict = {}
PUSHES: dict = {}

_sink = None
_source = None
_numbers = itertools.count(1)
_warned = False   # of a read of every state, in this recording
_newest = 0       # the last number given to a tick or a push
# Of the readers marked `replaced`, while recording:
_recorded: dict = {}   # (reader, arguments) -> the object last recorded for it, and _newest then
_answered = Answered()   # the (reader, arguments) a replay already has an answer to
_learned = 0             # what the sink's `learned` stood at


def _forget() -> None:
    global _answered, _learned
    _recorded.clear()
    _answered, _learned = Answered(), 0


def record(sink) -> None:
    global mode, _sink, _source, _warned
    _forget()
    _sink, _source, mode, _warned = sink, None, "record", False


def replay(source) -> None:
    global mode, _sink, _source
    _sink, _source, mode = None, source, "replay"
    _forget()


def off() -> None:
    global mode, _sink, _source
    _sink, _source, mode = None, None, "off"
    _forget()


def _tell(send) -> None:
    """Hand something to the sink. An error here stops the recording, never the engine."""
    if mode != "record":
        return
    sink = _sink
    try:
        send(sink)
    except Exception:  # noqa: BLE001
        off()
        _LOGGER.exception("The recording failed and has stopped")
        try:
            getattr(sink, "failed", lambda: None)()   # it may hold listeners and an open file
        except Exception:  # noqa: BLE001
            _LOGGER.exception("The recorder could not be told that it has stopped")


def _register(table: dict, name: str, f) -> None:
    # By where it is defined, not identity: a re-imported module makes new function objects.
    old = table.get(name)
    if old is not None and (old.__module__, old.__qualname__) != (f.__module__, f.__qualname__):
        raise ValueError(f"{name!r} is already registered by {old.__module__}.{old.__qualname__}")
    table[name] = f


def _args(args: tuple, kwargs: dict) -> tuple:
    return args + (tuple(sorted(kwargs.items())),) if kwargs else args


def reads(name: str, *, default=None, plain=lambda value: value, back=lambda args, value: value, replaced=lambda value: False):
    """Tap f(hass, *args). `plain` makes its value recordable; `back` undoes that in replay.
    `replaced(value)` says whether a change always makes another object of it, so the same one again is not looked at.

    A sink with a `skip(i, name, args)` that answers true already holds the answer to that question in that tick. One with
    a `learned` changes it when it may write a name differently from then on. `read` is given the number of a forgotten
    tick as a fifth argument, and None for `i`."""
    def deco(f):
        _register(READERS, name, f)

        def answer(args):
            return back(args, _source.answer(current.get(), name, args, default))

        def known(i, key, value) -> bool:
            """Whether a replay of tick `i` needs nothing more: it has had an answer to this, or this very object was
            recorded before it began. (One recorded by a push that came in later is written after the tick's line,
            where the reader does not look.)"""
            if _answered.has(i, key):
                return True
            last = _recorded.get(key)
            if last is None or last[0] is not value or (i is not None and last[1] >= i):
                return False
            _answered.add(i, key)
            return True

        def note(args, value):
            def send(sink):
                global _learned
                now = current.get()
                i = _answered.number(now)
                late = () if i == now else (now,)
                if (learned := getattr(sink, "learned", 0)) != _learned:   # an entity named after an id has another name now
                    _recorded.clear()
                    _learned = learned
                key = (name, args)
                try:
                    hash(key)
                except TypeError:   # a list among the arguments: nothing is remembered of it
                    key = None
                if not late:   # nobody knows what a forgotten tick has read, so all it reads is written
                    if key and known(i, key, value):
                        return
                    if hasattr(sink, "skip") and sink.skip(i, name, args):
                        return
                try:
                    recordable = plain(value)
                except Exception as err:  # noqa: BLE001 - its text may quote the value, so only its type is passed on
                    raise TypeError(f"The answer of {name} cannot be recorded ({type(err).__name__})") from None
                sink.read(i, name, args, recordable, *late)
                if not key:
                    return
                if replaced(value):   # only now: an answer that was skipped is not in the recording
                    _recorded[key] = (value, _newest)
                    _answered.add(i, key)
                else:   # what it remembers is no longer the last answer in the recording
                    _recorded.pop(key, None)
            _tell(send)

        if inspect.iscoroutinefunction(f):
            @functools.wraps(f)
            async def reader(hass, *args, **kwargs):
                if mode == "off":
                    return await f(hass, *args, **kwargs)
                if mode == "replay":
                    return answer(_args(args, kwargs))
                value = await f(hass, *args, **kwargs)
                if mode == "record":
                    note(_args(args, kwargs), value)
                return value
        else:
            @functools.wraps(f)
            def reader(hass, *args, **kwargs):
                if mode == "off":
                    return f(hass, *args, **kwargs)
                if mode == "replay":
                    return answer(_args(args, kwargs))
                value = f(hass, *args, **kwargs)
                if mode == "record":
                    note(_args(args, kwargs), value)
                return value
        return reader
    return deco


def _numbered(f, announce):
    """While recording, run f under a new number that every read inside it (and in tasks it starts) carries.
    A sink with a `done(i)` is told when f has ended, however it ended."""
    def start(args, kwargs):
        global _newest
        i = _newest = next(_numbers)
        token = current.set(i)
        _tell(lambda sink: announce(sink, i, _args(args, kwargs), time.time(), time.monotonic()))
        return i, token

    def end(i, token):
        current.reset(token)
        _tell(lambda sink: getattr(sink, "done", lambda i: None)(i))

    if inspect.iscoroutinefunction(f):
        @functools.wraps(f)
        async def numbered(hass, *args, **kwargs):
            if mode != "record":
                return await f(hass, *args, **kwargs)
            started = start(args, kwargs)
            try:
                return await f(hass, *args, **kwargs)
            finally:
                end(*started)
    else:
        @functools.wraps(f)
        def numbered(hass, *args, **kwargs):
            if mode != "record":
                return f(hass, *args, **kwargs)
            started = start(args, kwargs)
            try:
                return f(hass, *args, **kwargs)
            finally:
                end(*started)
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


def recordable_attributes(attributes) -> dict:
    """An entity's attributes without the token that opens its picture to anyone who has it."""
    out = {k: v for k, v in attributes.items() if k != "access_token"}
    if isinstance(picture := out.get("entity_picture"), str):
        out["entity_picture"] = picture.partition("?")[0]
    return out


def _plain_state(st) -> dict | None:
    if st is None:
        return None
    return {"s": st.state, "a": recordable_attributes(st.attributes), "lc": st.last_changed.timestamp(), "lu": st.last_updated.timestamp()}


def _recorded_state(args: tuple, recorded: dict | None) -> RecordedState | None:
    return None if recorded is None else RecordedState(args[0], recorded)


def _state_is_replaced(st) -> bool:
    """Home Assistant makes a new State for a change of state or attributes, and moves only last_reported, which is not
    recorded, in the old one. But it does not see a list or a dictionary inside an attribute being changed where it stands."""
    return st is None or all(v is None or isinstance(v, (str, int, float)) for v in st.attributes.values())   # a bool is an int


@reads("state", plain=_plain_state, back=_recorded_state, replaced=_state_is_replaced)
def state(hass, entity_id: str):
    return hass.states.get(entity_id)


def _matching(hass, domain, contains=None) -> list:
    found = hass.states.async_all() if domain is None else hass.states.async_all(domain)
    return [st for st in found if contains is None or contains in st.entity_id]


@reads("states", default=(),
       plain=lambda found: [{"e": st.entity_id, **_plain_state(st)} for st in found],
       back=lambda args, recorded: [RecordedState(r["e"], r) for r in recorded])
def _states(hass, domain, contains=None):
    return _matching(hass, domain, contains)


def states(hass, domain: str | None = None, contains: str | None = None) -> list:
    """The states of a domain whose entity id holds `contains`. The recording holds just those, so ask for no more
    than is used: other integrations keep keys in their attributes."""
    global _warned
    if domain is None and contains is None and mode == "record":
        if not _warned:
            _warned = True
            _LOGGER.warning("Every state in Home Assistant was read at once: that is not recorded")
        return _matching(hass, None)
    # The domain is always passed on, so it is always part of the reader's args.
    return _states(hass, domain) if contains is None else _states(hass, domain, contains)


@reads("entity_ids", default=())
def entity_ids(hass, domain: str, contains: str | None = None) -> list:
    """The entity ids of a domain that hold `contains`, for where the states themselves are not needed."""
    return [st.entity_id for st in _matching(hass, domain, contains)]


@reads("zones", default=(),
       plain=lambda found: [(z.entity_id, z.name) for z in found],
       back=lambda args, recorded: [types.SimpleNamespace(entity_id=e, name=name) for e, name in recorded])
def zones(hass) -> list:
    """Home Assistant's zones. Recorded: their ids and names."""
    return _matching(hass, "zone")


_ROUTER_TRACKER = ("source_type", "mac", "ap_mac", "friendly_name", "essid")


@reads("device_trackers", default=(),
       plain=lambda found: [(entity_id, value, {k: attrs[k] for k in _ROUTER_TRACKER if k in attrs})
                            for entity_id, value, attrs in found if attrs.get("source_type") == ROUTER])
def device_trackers(hass) -> list:
    """[(entity id, state, attributes)] of every device tracker, for the Wi-Fi view. Recorded: only the routers'
    clients, with what that view reads of them. The others hold where people are."""
    return [(st.entity_id, st.state, st.attributes) for st in _matching(hass, "device_tracker")]


# The registry stands where hass does: both callers have it at hand.
@reads("registry.has", default=False)
def in_registry(ent_reg, entity_id: str) -> bool:
    return ent_reg.async_get(entity_id) is not None


# The entity stands where hass does: it is what gets asked, and only its id is recorded.
# The State kept from the last run is one object too, until the entity is removed.
@reads("last_state", plain=_plain_state, back=_recorded_state, replaced=_state_is_replaced)
async def _last_state(entity, entity_id: str):
    return await entity.async_get_last_state()


async def last_state(entity):
    return await _last_state(entity, entity.entity_id)
