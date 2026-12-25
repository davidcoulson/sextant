"""The recording files: what the engine read through world.py, written down and read back.

A recording is a folder with a header.json and one packed file of JSON lines an
hour: a zstd stream (format 2), or gzip where Python has no zstd (format 1).
Some of what the engine reads is an identity key: a phone's or a watch's
Bermuda device id follows that person anywhere. So no line is written before the
scrubber has put a stand-in name in the place of every id it knows, and the ids
are learned from the very answers that carry them.

This module imports nothing from the rest of the package, nor Home Assistant.
"""
from __future__ import annotations

import functools
import gzip
import hashlib
import hmac
import itertools
import json
import logging
import os
import re
import secrets as random_keys
import threading
import zlib
from collections import Counter, deque

try:
    from compression import zstd   # Python 3.14
except ImportError:
    zstd = None

_LOGGER = logging.getLogger(__name__)

_MB = 1024 * 1024
_MAX_QUEUED = 256 * _MB   # characters waiting for the disk, before the recording gives up rather than eat the memory
# shortcut: a guess at the characters of one entry of a Ready answer, so that queueing it need not look (Bermuda's, with
# 96 samples each, have about 1,800); measure an entry if readers with much larger ones appear
_READY_ENTRY = 2000
_SAME = '{"same":true}'
# From this many characters on, the text of an answer is remembered, so that the same text again is queued as a pointer to
# it. A smaller one costs less to queue again than to remember.
_LARGE = 64 * 1024
# A dictionary that looks like one of the format's own marks is written as pairs, or it would be read back as the mark.
_MARKS = {"__t", "__s", "__d", "same"}


# --- the encoding ------------------------------------------------------------ #


class NotPlain(TypeError):
    """Its message names a type, never a value."""


class Ready:
    """An answer that needs no encoding: a dictionary with text for keys, whose values JSON can hold as they are (a tuple
    becomes a list). It is held by reference until the flush, in another thread, has written it: nothing may write into
    the dictionary or anything in it after it is handed over. `source` is the object it was made from, if another: two
    made from the same one are the same answer."""

    __slots__ = ("mapping", "source")

    def __init__(self, mapping: dict, source=None):
        self.mapping = mapping
        self.source = mapping if source is None else source


def encode(value, as_text=False):
    """`value` as plain JSON, with tuples, sets and keys that are not text marked so decode gives them back.
    Anything else is an error, or with `as_text` written as its text."""
    if value is None or isinstance(value, (str, int, float)):
        return value
    if isinstance(value, dict):
        if all(isinstance(k, str) for k in value) and not (len(value) == 1 and _MARKS & value.keys()):
            return {k: encode(v, as_text) for k, v in value.items()}
        return {"__d": [[encode(k, as_text), encode(v, as_text)] for k, v in value.items()]}
    if isinstance(value, list):
        return [encode(v, as_text) for v in value]
    if isinstance(value, tuple):
        return {"__t": [encode(v, as_text) for v in value]}
    if isinstance(value, (set, frozenset)):
        return {"__s": [encode(v, as_text) for v in sorted(value, key=repr)]}
    if as_text:
        # Bytes as hex: their own text (b'\xa0...') would hide an id from the scrubber.
        return value.hex() if isinstance(value, (bytes, bytearray)) else str(value)
    raise NotPlain(f"A recording cannot hold a {type(value).__name__}")


def decode(value):
    if isinstance(value, list):
        return [decode(v) for v in value]
    if not isinstance(value, dict):
        return value
    if len(value) == 1:
        (mark, inner), = value.items()
        if mark == "__t":
            return tuple(decode(v) for v in inner)
        if mark == "__s":
            return {decode(v) for v in inner}
        if mark == "__d":
            return {decode(k): decode(v) for k, v in inner}
    return {k: decode(v) for k, v in value.items()}


def _encode_state(st):
    """A recorded state: other integrations put dates and objects in the attributes, and those must not stop a recording."""
    return {k: encode(v, as_text=k == "a") for k, v in st.items()} if isinstance(st, dict) else encode(st)


def _encode_answer(name: str, value):
    if name in ("state", "last_state"):
        return _encode_state(value)
    if name == "states":
        return [_encode_state(st) for st in value]
    return encode(value, as_text=name == "device_trackers")   # another integration's attributes too


def _dumps(value) -> str:
    return json.dumps(value, separators=(",", ":"))


def _entries(name: str, ready: Ready) -> list:
    """Each entry as a line of JSON of its own: one call for a whole answer would hold up the loop's thread for its length."""
    try:
        return [_dumps({key: value}) for key, value in ready.mapping.items()]
    except Exception as err:  # noqa: BLE001 - its text and its notes may quote the answer
        raise TypeError(f"The answer of {name} cannot be recorded: {type(err).__name__}") from None


# --- the scrubber ------------------------------------------------------------ #

_MIN_ID = 8   # shorter than this is a word, not an id
# What may stand between two characters of an id, as JSON writes it; never what ends a string, nor an escape of another kind.
_BETWEEN = r'(?:[^0-9a-zA-Z"\\]|\\u[0-9a-fA-F]{4}){0,3}'
# An escaped backslash first: the u after one is a letter like any other. What all begin with stands before the choice:
# Python then looks for that alone, some 30 times faster.
_ESCAPED = re.compile(r"\\(?:(\\)|u[0-9a-f]{4})")
_NO_SEPARATORS = {n: None for n in range(0x20, 0x7F) if not chr(n).isalnum() and chr(n) not in '"\\'}
# Bermuda's own prefix on an address. The id is what follows: an accessory without a name is called by it alone.
_PREFIX = re.compile(r"^(?:findmy|tile)_")
# The slug Bermuda gives a device without a name, which is its id.
_PLACEHOLDER = re.compile(r"bermuda_((?:_?[0-9a-f]){12,})")
# An iBeacon's UUID or a Private BLE key inside a name, with or without separators, and after a UUID its major and minor.
_NAMED_AFTER = re.compile(r"(?<![0-9a-f])((?:[0-9a-f][-_: ]?){31}[0-9a-f])(?![0-9a-f])(?:[-_: ]\d{1,5}[-_: ]\d{1,5}(?!\d))?", re.IGNORECASE)
# The major and minor of a complete iBeacon id, and the UUID that ends where they start. Looked for from the few separators
# with hex digits before them, and one separator at a time, which Python finds twice as fast.
_MAJOR_MINOR = [re.compile(rf"{sep}(?<=[0-9a-fA-F]{{12}}.)\d{{1,5}}[-_: ]\d{{1,5}}(?!\d)") for sep in "-_: "]
_UUID_BEFORE = re.compile(r"(?:[0-9a-f]{32}|[0-9a-f]{8}([-_])(?:[0-9a-f]{4}\1){3}[0-9a-f]{12})\Z", re.IGNORECASE)
# Every line goes through here, and nearly none has a separator after twelve hex digits: a plain search tells.
_HEX_OR_SEPARATOR = bytes(ord("h") if chr(n) in "0123456789abcdefABCDEF" else ord("-") if chr(n) in "-_: " else 0 for n in range(256))
_END_OF_UUID = b"h" * 12 + b"-"
# const.PROBE_BEACON_UUID: every calibration probe sends it, it follows nobody, and the engine knows a probe by it.
_PROBE_BEACON = "fde3b1502f6443baaee9867f75ee4a6f"


def _bare(text: str) -> str:
    return re.sub(r"[^0-9a-z]", "", text)


def _canonical(secret) -> str:
    """The id in lower case, without Bermuda's prefix and without what stands around it."""
    low = str(secret).lower()
    if len(_bare(_PREFIX.sub("", low))) >= _MIN_ID:
        low = _PREFIX.sub("", low)
    return re.sub(r"^[^0-9a-z]+|[^0-9a-z]+$", "", low)


def _pattern(low: str) -> re.Pattern:
    """`low` in any letter case, with up to three other characters between any two of its own. Characters of its
    own that are no letter or digit (a base64 id's + or /) match as they are, as JSON escapes them, or as those."""
    out, last = [], ""
    for part in re.findall(r"[0-9a-z]|[^0-9a-z]+", low):
        if _bare(part):
            out.append(_BETWEEN + part if _bare(last) else part)
        elif re.fullmatch(_BETWEEN, part) and part.isascii():
            out.append(_BETWEEN)
        else:
            out.append(f"(?:{re.escape(part)}|{re.escape(json.dumps(part)[1:-1])}|{_BETWEEN})")
        last = part
    return re.compile("".join(out), re.IGNORECASE)


def _probe(low: str) -> str:
    """The longest piece of the id that reads the same in a line of JSON once the separators are squeezed out of both."""
    return max((_bare(piece) for piece in re.split(r'["\\]|[^\x20-\x7e]', low)), key=len)


def _placeholder_ids(text: str) -> set:
    """The ids in Bermuda's placeholder names. Where the hex digits end is a guess (the name may go on with a suffix
    of its own), so each place they may end is taken."""
    low, out = text.lower(), set()
    for found in _PLACEHOLDER.finditer(low):
        groups = found[1].strip("_").split("_")
        if low[found.end():found.end() + 1].isalnum():
            groups.pop()   # the start of a word: the "be" of _bermuda_tracker
        out |= {"_".join(groups[:n]) for n in range(1, len(groups) + 1) if len("".join(groups[:n])) >= 12}
    return out


def _beacon_ids(text: str) -> set:
    """The complete beacon ids in a line, and their UUIDs: a thing's old id may stand in an attribute long after every
    answer that would teach it is gone. As many hex digits without major and minor may be Home Assistant's own id."""
    out = set()
    if _END_OF_UUID not in text.encode("ascii", "replace").translate(_HEX_OR_SEPARATOR):
        return out
    for found in itertools.chain.from_iterable(after.finditer(text) for after in _MAJOR_MINOR):
        uuid = _UUID_BEFORE.search(text, max(0, found.start() - 36), found.start())
        if uuid and _bare(uuid[0].lower()) != _PROBE_BEACON:
            out |= {uuid[0], uuid[0] + found[0]}
    return out


def _texts(value):
    """Every text in an answer long enough to hold such an id, the keys too."""
    if isinstance(value, str):
        if len(value) >= 32:
            yield value
    elif isinstance(value, dict):
        for k, v in value.items():
            yield from _texts(k)
            if k != "device_id":   # Home Assistant's own id of a radar: as many hex digits, and it follows nobody
                yield from _texts(v)
    elif isinstance(value, (list, tuple)):
        for v in value:
            yield from _texts(v)


def _ids_in_names(answer) -> set:
    """The ids things are named after. A thing keeps the slug and the name made from an old id when Bermuda gives it another."""
    return {found[n] for text in _texts(answer) for found in _NAMED_AFTER.finditer(text) for n in (0, 1)}


class Scrubber:
    """Puts one stand-in name in the place of each secret id, however the id is written.

    The names are keyed with random bytes that are never written down, so a recording
    cannot be searched for a known id, and two recordings cannot be matched by them.
    It knows only the ids it is given, those of a UUID's shape in the names of things (_ids_in_names) and complete
    beacon ids anywhere (_beacon_ids): a FindMy accessory someone named after its serial number keeps that name.
    """

    def __init__(self, secrets=()):
        self._key = random_keys.token_bytes(32)
        self._lock = threading.Lock()
        self._known: dict[str, tuple] = {}   # id -> (text to look for first, pattern, stand-in)
        self._longest_first: list[tuple] = []
        self.learned = 0   # goes up whenever a name may be written differently from now on
        self.add(secrets)

    def add(self, secrets) -> None:
        with self._lock:
            before = len(self._known)
            for secret in secrets:
                low = "" if secret is None else _canonical(secret)
                if low in self._known or len(_bare(low)) < _MIN_ID:
                    continue
                self._known[low] = (_probe(low), _pattern(low), self.stand_in(secret))
            if len(self._known) != before:
                self.learned += 1
                # Longest first: an id that holds a shorter one must go whole.
                self._longest_first = [self._known[k] for k in sorted(self._known, key=lambda k: -len(_bare(k)))]

    def stand_in(self, secret) -> str:
        """The name of one id, whatever its length."""
        text = _bare(_canonical(secret)) or str(secret)
        return "h_" + hmac.new(self._key, text.encode(), hashlib.sha256).hexdigest()[:16]

    def scrub(self, line: str) -> str:
        """The line of JSON with every known id replaced, in keys and values alike."""
        # A plain search per id, some 100 times faster than its pattern; most lines hold no id.
        low = line.lower()
        if "\\" in low:   # one character is found at once, "\\u" is not
            low = _ESCAPED.sub(lambda found: "\\\\" if found[1] else "", low)
        squeezed = low.translate(_NO_SEPARATORS)
        found = [(pattern, name) for probe, pattern, name in self._longest_first if probe in squeezed]

        def sub(text: str) -> str:
            for pattern, name in found:
                text = pattern.sub(name, text)
            return text

        out = sub(line)
        if out == line:
            return line
        try:
            json.loads(out)
            return out
        except ValueError:
            pass
        # An id of digits alone can sit in a bare number, or one can start inside an escape such as \n:
        # replacing there breaks the line, so do it value by value.
        try:
            value = json.loads(line)
        except ValueError:
            return out   # was no JSON to begin with

        def walk(v):
            if isinstance(v, str):
                return sub(v)
            if isinstance(v, dict):
                return {sub(k): walk(w) for k, w in v.items()}
            if isinstance(v, list):
                return [walk(w) for w in v]
            text = json.dumps(v)
            return v if sub(text) == text else sub(text)

        return _dumps(walk(value))


# --- the recording ----------------------------------------------------------- #

_MAC = re.compile(r"[0-9a-f]{2}(?::[0-9a-f]{2}){5}", re.IGNORECASE)


def _not_macs(addresses) -> list:
    """Bermuda's address of a plain device is its MAC; that of a phone or a FindMy tag is its id."""
    return [a for a in addresses if a and not _MAC.fullmatch(str(a))]


def _layout_ids(layout) -> list:
    return [*(layout.get("thing_ids") or {}).values(), *_ids_in_names(layout)] if isinstance(layout, dict) else []


def _tracked_ids(devices) -> list:
    return [*_not_macs(devices or ()), *(dev.get("unique_id") for dev in (devices or {}).values()), *_ids_in_names(devices)]


def _findmy_ids(accessories) -> list:
    return [*_not_macs(acc.get(field) for acc in accessories or () for field in ("address", "current_source")), *_ids_in_names(accessories)]


# The answers that carry device ids, and where in them.
_IDS_IN = {
    "store.layout": _layout_ids,
    "bermuda.async_get_tracked_devices": _tracked_ids,
    "bermuda.async_get_findmy_accessories": _findmy_ids,
    "registry.device_name": _ids_in_names,
}


class _Again:
    """A large answer whose text is the one last queued for the same question. It holds that text, not a copy, and
    flush writes it as it would the copy: whether a line says "same" is decided there, as for any answer."""

    __slots__ = ("text",)

    def __init__(self, text: str):
        self.text = text


def _chars(line) -> int:
    return sum(len(part) if isinstance(part, str) else len(_SAME) if isinstance(part, _Again) else len(part.mapping) * _READY_ENTRY
               for part in line if isinstance(part, (str, Ready, _Again)))


class Answered:
    """Which questions each of the latest ticks and pushes has had an answer to. A replay takes the first answer a tick's
    number stands on for all it had, and a first answer often needs no line: a later one under that number would take its
    place. So a tick this has forgotten may put its number on nothing more: its reads are written as `late`."""

    def __init__(self):
        self._ticks: dict[int, set] = {}
        self._forgotten = 0   # up to and with this one: they count up

    def has(self, i, key) -> bool:
        return key in self._ticks.get(i, ())

    def number(self, i):
        """The number to record a read of tick `i` under: None, as for one outside every tick, once it is forgotten."""
        return i if i is not None and i > self._forgotten else None

    def add(self, i, key) -> None:
        if self.number(i) is None:
            return
        self._ticks.setdefault(i, set()).add(key)
        if len(self._ticks) > 64:   # far more than are ever under way at once
            self._forgotten = min(self._ticks)
            del self._ticks[self._forgotten]


def _open_private(path: str, flags: int):
    return os.fdopen(os.open(path, os.O_WRONLY | os.O_CREAT | flags, 0o600), "ab")


def _guarded(method):
    """An error stops the recording and never reaches the engine."""
    @functools.wraps(method)
    def guarded(self, *args):
        try:
            method(self, *args)
        except Exception:  # noqa: BLE001
            _LOGGER.exception("The recording failed and has stopped")
            self._end("error")
    return guarded


def _while_open(method):
    """Guarded, and ignored once the recording is closed."""
    method = _guarded(method)

    @functools.wraps(method)
    def while_open(self, *args):
        if not self.closed:
            method(self, *args)
    return while_open


class Recording:
    """The sink of world.py. The loop queues lines; `flush`, in an executor thread, scrubs and writes them.

    Making one writes its header, so that too belongs in an executor thread. `on_close(reason)` is
    called when it stops by itself, from whichever thread noticed: the loop's for "time", flush's for "size".
    One more `flush` is due after every close, and the files are finished once it returns: it ends the last one. After
    "time" or `close()` it first writes what was queued; after "size", "overload" (the disk does not keep up) or
    "error" no line is written.
    """

    def __init__(self, folder: str, header: dict, scrubber: Scrubber, *, until: float, max_mb: int, on_close=None):
        self.closed: str | None = None
        self._discard = False   # nothing more may be written, whatever it was closed for
        self.dropped = (0, [])   # at an end that writes no more: the characters then waiting, and the readers with the most of them
        self._folder = folder
        self._scrubber = scrubber
        self._started = self._t = header["started"]
        self._until = until
        self._max_bytes = max_mb * _MB
        self._on_close = on_close
        # (time of the tick, line), or (time, tick number, late, newest tick number, name, arguments, answer) for a read. Not scrubbed yet, so never to be logged.
        self._queue: deque = deque()
        self.queued = 0   # lines ever queued, and of those the ones taken by a flush
        self._taken = 0
        self._chars_queued = 0    # ever: counted on the loop, and the next by flush
        self._chars_written = 0
        self._held = Answered()   # the reads already queued, as (name, arguments)
        self._ready: dict[tuple, tuple] = {}   # name and arguments -> the source of the last Ready answer queued, and _scrubber.learned then
        # Name and arguments -> the text of the last answer queued, if it was a large one, and _scrubber.learned then.
        self._large: dict[tuple, tuple] = {}
        # Reader -> the characters of its answers ever queued (the loop's), and of those the ones written (flush's).
        self._queued_by: Counter = Counter()
        self._written_by: Counter = Counter()
        self._newest = 0   # the number of the latest tick or push: they count up
        # Name and arguments -> the last answer, all as written, and the newest tick at the time: flush's own.
        self._last: dict[tuple, tuple] = {}
        self._segment = 0
        self._frame = None   # the compressor of the segment being written, in format 2
        self._writing = threading.Lock()
        self._ending = threading.Lock()
        os.makedirs(os.path.dirname(folder), mode=0o700, exist_ok=True)
        os.makedirs(folder, mode=0o700, exist_ok=True)
        os.chmod(folder, 0o700)
        line = scrubber.scrub(_dumps(encode({**header, "format": 2 if zstd else 1}))).encode()
        with _open_private(os.path.join(folder, "header.json"), os.O_EXCL) as f:   # never into an older recording
            f.write(line)
        self._bytes = len(line)

    @_while_open
    def tick(self, i, name, t, m) -> None:
        self._start({"k": "tick", "i": i, "n": name, "t": t, "m": m})

    @_while_open
    def push(self, i, name, args, t, m) -> None:
        self._start({"k": "push", "i": i, "n": name, "a": encode(args), "t": t, "m": m})

    def _start(self, line: dict) -> None:
        if line["t"] >= self._until:
            self._end("time")
            return
        self._t, self._newest = line["t"], line["i"]
        self._put(_dumps(line))

    @_while_open
    def read(self, i, name, args, value, late=None) -> None:
        """`late` is the number of the tick that asked, when it is forgotten and `i` is None for that."""
        if name in _IDS_IN:
            self._scrubber.add(_IDS_IN[name](value))   # before the line is queued: a flush may be running
        key = (name, repr(args))
        if self._held.has(i, key):   # see skip()
            return
        if self._held.number(i) != i:
            i, late = None, i
        self._held.add(i, key)
        if isinstance(value, Ready):
            source, learned = self._ready.get(key, (None, None))
            if i is None and late is None and source is value.source and learned == self._scrubber.learned:
                return   # outside every tick nothing else limits how often it is asked for
            self._ready[key] = (value.source, self._scrubber.learned)
        try:
            if name == "store.layout":
                value = self._without_ids(value)
            line = (_dumps(name), _dumps(encode(args)), value if isinstance(value, Ready) else _dumps(_encode_answer(name, value)))
        except Exception as err:  # noqa: BLE001 - its text may quote the answer
            why = str(err) if isinstance(err, NotPlain) else type(err).__name__
            raise TypeError(f"The answer of {name} cannot be recorded: {why}") from None
        if isinstance(text := line[2], str) and len(text) >= _LARGE:
            # A store read again from tick after tick: one copy in the queue, however often it is asked for. Only
            # where flush will write it as "same" or not at all: after another answer or a new id it is written
            # whole, and so it counts whole.
            if self._large.get(key) == (text, self._scrubber.learned):
                line = (*line[:2], _Again(self._large[key][0]))
            else:
                self._large[key] = (text, self._scrubber.learned)
        else:
            self._large.pop(key, None)
        self._queued_by[name] += _chars(line)
        self._put(i, late, self._newest, *line)

    def skip(self, i, name, args) -> bool:
        """Whether this tick already has the answer to this: the reader gives the first one it finds, so a second is
        never needed. Not of the answers that carry ids: `read` learns from each before it drops it."""
        return name not in _IDS_IN and self._held.has(i, (name, repr(args)))

    @property
    def learned(self) -> int:
        return self._scrubber.learned

    def _without_ids(self, layout):
        """The layout with a stand-in for each of its device ids, those too short for the scrubber included."""
        if not isinstance(layout, dict) or not isinstance(ids := layout.get("thing_ids"), dict):
            return layout
        return {**layout, "thing_ids": {slug: i and self._scrubber.stand_in(i) for slug, i in ids.items()}}

    @_while_open
    def layout(self, i, layout) -> None:
        self._scrubber.add(_layout_ids(layout))
        self._put(_dumps({"k": "layout", "i": i, "v": encode(self._without_ids(layout))}))

    @_while_open
    def published(self, line: dict) -> None:
        # As text what is not plain: only the report reads these, and an attribute must not stop a recording.
        self._put(_dumps({"k": "pub", **{k: encode(v, as_text=True) for k, v in line.items()}}))

    @property
    def waiting(self) -> int:
        """The characters queued and not yet written: what "overload" is measured by."""
        return self._chars_queued - self._chars_written

    def _put(self, *line) -> None:
        self._queue.append((self._t, *line))
        self.queued += 1
        self._chars_queued += _chars(line)
        if self.waiting > _MAX_QUEUED:
            self._end("overload")

    def _written(self, last: dict, i, late, newest, n, a, v) -> str | None:
        """The line of a read, scrubbed, or None when it needs none. Whether it is the same as the last is decided
        here, on what goes to disk: an id learned since the last one was written has changed the name its answer
        would be found under. `last` takes what is new: it counts only once this batch is on the disk."""
        scrub = self._scrubber.scrub
        n, a = scrub(n), scrub(a)
        # Entry by entry, as they were made: no id reaches over the quotes between two of them.
        v = scrub(v) if isinstance(v, str) else "{" + ",".join([scrub(entry)[1:-1] for entry in v]) + "}"
        old, since = last.get((n, a)) or self._last.get((n, a)) or (None, 0)
        if old != v:
            last[n, a] = v, newest
        elif zstd and late is None and (i is None or since < i):
            return None
        else:   # in format 2: a late one, or it changed after tick `i` began and the reader would give that tick the answer from before
            v = _SAME
        tick = _dumps(i) if late is None else f'null,"late":{_dumps(late)}'
        return f'{{"k":"read","i":{tick},"n":{n},"a":{a},"v":{v}}}'

    @_guarded
    def flush(self, upto: int | None = None) -> None:
        """Scrub and write what is queued, or only the lines up to a value `queued` had: a line queued
        since may hold an id not yet known. Blocking; safe to call from any thread, any number at a time."""
        with self._writing:
            taken = []
            while self._queue and not self._discard and (upto is None or self._taken < upto):
                try:
                    taken.append(self._queue.popleft())   # one at a time: the loop may be adding
                except IndexError:   # closed, and so emptied, since the check
                    break
                self._taken += 1
            full = False
            try:
                if taken and not self._discard:
                    self._write(taken)
                    # shortcut: checked after the write, so a recording ends up to one batch over its limit; check before it if that ever matters
                    if full := self._bytes >= self._max_bytes:
                        self._discard = True
            except Exception:
                self._discard = True   # part of it may be on the disk: a later batch would not fit after it
                raise
            finally:
                if self._discard or (self.closed and not self._queue):
                    self._end_frame()
        if full:
            self._end("size")

    def _write(self, taken: list) -> None:
        batch = []
        for _t, *line in taken:   # a Bermuda that tells no ids, or a device gone before it was asked, still names itself
            if isinstance(line[-1], _Again):
                line[-1] = line[-1].text
            if isinstance(line[-1], Ready):
                line[-1] = _entries(json.loads(line[-3]), line[-1])
            for text in (*line[:-1], *line[-1]) if isinstance(line[-1], list) else line:
                if isinstance(text, str) and (ids := _placeholder_ids(text) | _beacon_ids(text)):
                    self._scrubber.add(ids)
            batch.append(line)
        last: dict = {}
        written = [self._scrubber.scrub(*line) if len(line) == 1 else self._written(last, *line) for line in batch]
        # Never back to an earlier file when the clock is set back: the files are read in order.
        segment = max(self._segment, int((taken[-1][0] - self._started) // 3600))
        if segment != self._segment:
            self._end_frame()
            self._segment = segment
        if text := "".join([line + "\n" for line in written if line is not None]):
            frame = None
            try:
                self._append(self._pack(text.encode()))
                frame = self._frame
            finally:
                self._frame = frame   # none after a failure: what part of the block is in the file is not known
        self._last.update(last)
        self._chars_written += sum(_chars(line) for _t, *line in taken)
        for _t, *line in taken:
            if len(line) > 1:
                self._written_by[json.loads(line[-3])] += _chars(line)

    def _pack(self, data: bytes) -> bytes:
        """`data` compressed, whole: what a flush has written can be read whatever becomes of the next."""
        if not zstd:
            return gzip.compress(data, 6)
        if self._frame is None:
            # One stream a segment, with a window of 16 MB: an answer is mostly the one before it, and those are megabytes apart.
            options = zstd.CompressionParameter
            self._frame = zstd.ZstdCompressor(options={
                options.compression_level: 3, options.enable_long_distance_matching: 1, options.window_log: 24})
        return self._frame.compress(data, zstd.ZstdCompressor.FLUSH_BLOCK)

    def _end_frame(self) -> None:
        if self._frame is not None:
            frame, self._frame = self._frame, None
            self._append(frame.flush())

    def _append(self, data: bytes) -> None:
        with _open_private(os.path.join(self._folder, f"{self._segment:04d}.jsonl.{'zst' if zstd else 'gz'}"), os.O_APPEND) as f:
            f.write(data)
        self._bytes += len(data)

    def _most_queued(self) -> list:
        """The names of the three readers with the most characters not yet written, those a write has taken and not
        finished included. Names only."""
        try:
            left = Counter(dict(self._queued_by))   # copies: the other thread may be counting
            left.subtract(dict(self._written_by))
            return [name for name, n in left.most_common(3) if n > 0]
        except Exception:  # noqa: BLE001 - the end goes on without them
            return []

    def close(self, reason: str = "stopped") -> None:
        """Stop it from outside. The next flush still writes what is queued, unless the reason is "size", "overload" or "error"."""
        self._end(reason)

    def _end(self, reason: str) -> None:
        with self._ending:
            if reason in ("size", "overload", "error"):
                self._discard = True
                if not self.closed:
                    self.dropped = (self.waiting, self._most_queued())
                self._queue.clear()
            if self.closed:
                return
            self.closed = reason
        if reason != "stopped" and self._on_close is not None:
            try:
                self._on_close(reason)
            except Exception:  # noqa: BLE001
                _LOGGER.exception("The recording has stopped, but could not say so")


# --- the reader -------------------------------------------------------------- #

def _lost_nothing(path: str) -> bool:
    """Whether a zstd file that was never ended, as after a crash, holds whole flushes: an empty last block then ends it."""
    frame, last, ended = zstd.ZstdDecompressor(), b"", False
    try:
        with open(path, "rb") as f:
            while not frame.eof and not (ended and frame.needs_input):
                data = b""
                if frame.needs_input and not (data := f.read(1 << 20)):
                    data, ended = b"\x01\0\0", True
                last = frame.decompress(data, 1 << 20)[-1:] or last
    except zstd.ZstdError:
        return False
    return frame.eof and last == b"\n"


_CUT_SHORT = (EOFError, zlib.error, gzip.BadGzipFile, ValueError) + ((zstd.ZstdError,) if zstd else ())
# The start of a read's line as _written makes it, up to its arguments.
_READ = re.compile(r'\{"k":"read","i":(?:(\d+)|null(?:,"late":(\d+))?),"n":("(?:[^"\\]|\\.)*"),"a":')
_scan = json.JSONDecoder().raw_decode


def _line(text: str) -> dict:
    """One line of a file. The answer of a read stays the text of its JSON, parsed only when it is asked for:
    an hour of them is gigabytes."""
    head = _READ.match(text)
    args, at = _scan(text, head.end()) if head else (None, 0)
    if head and text.startswith(',"v":', at) and text.endswith("}\n"):
        line = {"k": "read", "i": head[1] and int(head[1]), "n": json.loads(head[3]), "a": args, "v": text[at + 5:-2]}
        if head[2]:
            line["late"] = int(head[2])
    else:   # written by hand, or cut
        line = json.loads(text)
        if line["k"] == "read":
            line["v"] = _dumps(line["v"])
    if line["k"] == "read":
        line["key"] = _dumps([line["n"], line["a"]])
    return line


# The readers of release 2026.12.24.7, for the recordings made before their header held the list. Never add to it.
_READERS_BEFORE = frozenset("""
    adverts.in_use_now adverts.worn_now bermuda.async_api_available bermuda.async_get_findmy_accessories
    bermuda.async_get_readings bermuda.async_get_readings_by_address bermuda.async_get_scanner_ages
    bermuda.async_get_scanner_directory bermuda.async_get_scanner_ranging bermuda.async_get_snapshot_distance_pairs
    bermuda.async_get_tracked_device_prefixes bermuda.async_get_tracked_devices bermuda.dump bermuda.hold
    config.has_recorder device_trackers entity_ids entries.addon entries.mobile_app entries.options entries.roborock
    entries.unifi history.last_charge last_state registry.access_points registry.entities registry.phones
    registry.radars registry.robot_map registry.wifi service.ecovacs.raw_get_positions
    service.roborock.get_vacuum_current_position state states store.fp_gains store.fp_refs store.habits store.layout
    store.runtime store.truth store.wifi_heat tags.beacons_now tags.levels_now zones""".split())


class Reader:
    """The source of world.py in a replay: walk `ticks()`, and ask for the answers of the line it last gave.
    It holds a few lines at a time, whatever the length of the recording. `misses` counts the reads it could not
    answer, `borrowed` those it answered with what another tick read (see answer), and `unknown`, by name, the reads
    through a reader that is newer than the recording: no answer of it can be there, so that is no miss."""

    def __init__(self, folder: str):
        self._folder = folder
        with open(os.path.join(folder, "header.json"), encoding="utf-8") as f:
            self.header = decode(json.load(f))
        self._readers = frozenset(self.header.get("readers", _READERS_BEFORE))
        self.unknown: Counter = Counter()
        self.misses: Counter = Counter()
        self.borrowed: Counter = Counter()   # the answers taken from a tick that was still at work: see answer()
        # An answer is held as the text of its JSON.
        self._inside: dict = {}   # tick -> name and arguments -> the first answer under its number, of the lines read so far
        self._before: dict = {}   # name and arguments -> the latest answer on a line before the current tick's
        # From the first pass:
        self._reach: dict = {}    # tick -> the count of the last line that holds an answer under its number
        self._late: dict = {}     # (tick, name and arguments) -> the hashes of the answers it had after the recorder had forgotten what it had read
        self._layouts: list | None = None
        # What is known to be lost, once the lines have been walked: file -> the lines read of it before the damage. A
        # file that was never ended, as after a crash, is whole.
        self.damaged: dict[str, int] = {}
        self.missing: list = []        # what is not there at all, in words: see _gone
        self._hour = -1                # the number of the file being walked
        self.unreadable: set = set()   # the readers with an answer whose text is damaged
        self._ahead: deque = deque()   # the lines read for the answers of a tick, and not yet come to

    def _segments(self) -> list:
        return sorted(n for n in os.listdir(self._folder) if n.endswith((".jsonl.gz", ".jsonl.zst")))

    def _gone(self, jumps: list, started: bool) -> list:
        """What is not there, from the places where the numbers of the ticks and pushes jump: (the number before, the one
        after, the files they are in). They are written in order, each one, so a jump is a loss. An hour without a file
        is none by itself: nothing is written while Bermuda does not answer, and what waited goes in a later file.
        A last file that is gone cannot be seen: nothing in a recording says how many there were."""
        files, cut = ({int(name.partition(".")[0]) for name in names} for names in (self._segments(), self.damaged))
        out = []
        for before, after, first, last in jumps:
            if not before and started:   # the numbers go on from an earlier recording, and nothing comes before a start
                continue
            if lost := [f"no file {n:04d}" for n in range(first + 1, last) if n not in files]:
                out += lost
            elif before and not cut.intersection(range(first, last)):
                out.append(f"no tick {before + 1} to {after - 1}")
        return out

    def damage(self) -> list:
        """What is known to be lost, from one pass over the recording: `what`, the `lines` read of a file that was cut
        short, and whether it is the `last` file, which is what a crash leaves: all before that is as it was. Damage
        further up may have changed any answer after it, for one that did not change was not written again."""
        self._first_pass()
        return [*({"what": what, "lines": None, "last": False} for what in self.missing),
                *({"what": name, "lines": count, "last": name == self._segments()[-1]} for name, count in sorted(self.damaged.items()))]

    def _file(self, name: str):
        """The lines of one file, as far as it goes."""
        packed = gzip
        if name.endswith(".zst"):
            if not zstd:
                raise RuntimeError("This recording is in format 2: reading it needs Python 3.14 or later")
            # Its limit on the window of a file is 128 MB as it comes, and ours is 16.
            # shortcut: damage inside a file (not a cut) also loses up to 128 KB before it; feed smaller pieces if that ever happens
            packed = zstd
        path = os.path.join(self._folder, name)
        count = 0
        try:
            with packed.open(path, "rt", encoding="utf-8") as f:
                for text in f:
                    line = _line(text)
                    count += 1
                    yield line
            if not count:   # emptied: the recorder never leaves a file like that behind
                raise EOFError
        except _CUT_SHORT as err:
            if name not in self.damaged and (packed is gzip or not isinstance(err, EOFError) or name != self._segments()[-1] or not _lost_nothing(path)):
                # Only the last file may be one that was never ended: the recorder ends each before it begins the next.
                self.damaged[name] = count   # every pass comes by here
                _LOGGER.warning("%s was cut short: read up to the cut (%d lines)", name, count)

    def _lines(self):
        """Every line of the recording in the order written, one at a time. A read that says "same" comes with the
        answer it points at."""
        written: dict = {}
        for name in self._segments():
            self._hour = int(name.partition(".")[0])
            for line in self._file(name):
                if line["k"] == "read":
                    if line["v"] != _SAME:
                        written[line["key"]] = line["v"]
                    elif line["key"] in written:
                        line["v"] = written[line["key"]]
                    else:
                        line["k"] = "lost"   # its answer is not in the recording: a miss, and the rest is still good
                yield line

    def _first_pass(self) -> None:
        """What the lines up to a tick's own cannot tell: how far on its answers stand, what it read late, the
        layouts, and what is lost. One pass over the whole recording, which parses no answer."""
        if self._layouts is not None:
            return
        layouts, self._reach, self._late = [], {}, {}
        number, hour, jumps, started = 0, -1, [], False
        for at, line in enumerate(self._lines()):
            if line["k"] in ("tick", "push"):
                started = started or line["n"].startswith("start")
                if line["i"] > number + 1:
                    jumps.append((number, line["i"], hour, self._hour))
                number, hour = line["i"], self._hour
            elif line["k"] == "layout":
                # shortcut: every layout of the recording in memory, look them up per file if it is edited all day long
                layouts.append((line["i"], line["v"]))
            elif line["k"] == "read" and "late" in line:
                # Its hash, not the text: a late line of a big answer would keep it all.
                self._late.setdefault((line["late"], line["key"]), set()).add(hash(line["v"]))
            elif line["k"] in ("read", "lost") and line["i"] is not None:   # a lost one too: its miss is the tick's
                self._reach[line["i"]] = at
        self._layouts, self.missing = layouts, self._gone(jumps, started)

    def ticks(self):
        """The tick and push lines, in the order they were written."""
        self._first_pass()
        self._before, self._inside = {}, {}
        lines = self._lines()
        ahead = self._ahead = deque()
        at = -1

        def read_on() -> bool:
            nonlocal at
            line = next(lines, None)
            if line is None:
                return False
            at += 1
            ahead.append(line)
            if line["k"] == "lost":
                self._miss(line["n"], decode(line["a"]))
            elif line["k"] == "read" and line["i"] is not None:   # not a late one, nor one outside every tick
                self._inside.setdefault(line["i"], {}).setdefault(line["key"], line["v"])
            return True

        while ahead or read_on():
            line = ahead.popleft()
            if line["k"] == "read":
                self._before[line["key"]] = line["v"]
            elif line["k"] in ("tick", "push"):
                while at < self._reach.get(line["i"], 0) and read_on():   # its answers, in a later write or the next file
                    pass
                yield line if line["k"] == "tick" else {**line, "a": decode(line["a"])}
                self._inside.pop(line["i"], None)

    def _miss(self, name, args, counted=None) -> None:
        counted = self.misses if counted is None else counted
        try:
            counted[name, args] += 1
        except TypeError:   # a list among the arguments cannot be a key
            counted[name, repr(args)] += 1

    def answer(self, i, name, args, default):
        if name not in self._readers:
            self.unknown[name] += 1
            return default
        key = _dumps([name, encode(args)])
        text = self._inside.get(i, {}).get(key)
        if text is None and key not in self._before:
            # Nothing under its own number and nothing before it: in the house this tick did not ask, or its read raised,
            # or it asked after the recorder had forgotten it (a late line). A replay runs the ticks one after another, so
            # it may ask what the house asked only later, in a tick that began earlier and was still at work when this one
            # began: its lines stand after this tick's. Its answer is the nearest the recording has. Counted apart from
            # the misses: it is not what this tick read. A late line that says this tick read something else makes it a miss.
            text = next((line["v"] for line in self._ahead
                         if line["k"] == "read" and line["key"] == key and None not in (i, line["i"]) and line["i"] < i), None)
            if text is None or self._late.get((i, key), {hash(text)}) != {hash(text)}:
                self._miss(name, args)
                return default
            self._miss(name, args, self.borrowed)
        elif text is None:
            text = self._before[key]
            late = self._late.get((i, key))
            if late and late != {hash(text)}:
                self._miss(name, args)   # it had this answer or the late one, and the recording cannot tell
        # Parsed each time: the engine may change what it is given.
        # shortcut: damage inside an answer (not a cut) is an error here, where it is first parsed; parse on the way in if that ever happens
        try:
            return decode(json.loads(text))
        except ValueError:
            self.unreadable.add(name)   # the engine may catch the error, and go on without a word
            raise

    def layout_at(self, i) -> dict | None:
        """The layout as it stood at the start of tick `i`."""
        self._first_pass()
        return next((decode(v) for at, v in reversed(self._layouts) if at <= i), None)

    def published(self):
        return ({k: decode(v) for k, v in line.items()} for line in self._lines() if line["k"] == "pub")


def folder_mb(root: str) -> float:
    """How much the files under `root` hold, 0 when there is no such folder."""
    return sum(os.path.getsize(os.path.join(at, name)) for at, _dirs, names in os.walk(root) for name in names) / _MB
