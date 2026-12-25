"""sextant.record_cycles: a recording (cycle_log.py) of what the engine reads (world.py), for a set time.

Two rules run through all of it. An error in here ends the recording and never
reaches the engine. And nothing is written before the ids it may hold are known:
see `Recorder._learn`.
"""
from __future__ import annotations

import asyncio
import contextlib
import functools
import logging
import os
import platform
import time
from datetime import datetime, timezone
from itertools import count

import homeassistant.const as ha_const
import numpy as np
import shapely
from homeassistant.components import persistent_notification
from homeassistant.const import EVENT_HOMEASSISTANT_STOP
from homeassistant.core import callback
from homeassistant.exceptions import HomeAssistantError
from homeassistant.helpers import entity_registry as er
from homeassistant.helpers.storage import Store

from . import bermuda_source, cycle_log, storage, world
from .const import DOMAIN
from .storage import get_layout, get_layout_version

_LOGGER = logging.getLogger(__name__)

STORE_KEY = "sextant_cycle_log"   # {"until", "max_mb"} while a recording is wanted, else empty
FOLDER = "sextant_cycle_log"      # under the config folder
DATA = "sextant_cycle_recorder"   # hass.data: the open Recorder
STOPS = "sextant_cycle_stops"     # hass.data: how often a stop was asked for, so an opening recording can notice one
LOCK = "sextant_cycle_lock"       # hass.data: held by a start, a stop and an opening, one at a time
STARTING = "sextant_cycle_starting"   # hass.data: from an accepted start until its reload is over
FULL_MB = 8192
FLUSH_SECS = 30   # with no cycle ending, a write is due this often
# A write is also due each time the queue passes another quarter of the length that ends the recording as "overload",
# without waiting for a cycle's end: a cycle held up by what it reads is what lets the queue grow. A quarter is far more
# than a cycle queues (the largest answer known, a pin store of 37 million characters, is a seventh of the limit), and
# leaves three quarters for what is queued while the write runs.
WRITE_AT = 4
LAST_SECS = 10    # how long a stop, an unload and Home Assistant's own stop wait for the last lines
TEACHES = "bermuda.async_get_tracked_devices"
# What the engine fires. Not hot_reload: that is reload_code's, and other integrations fire it too.
EVENTS = ("sextant_layout_changed", "sextant_person_arrived", "sextant_person_left", "sextant_first_arrived",
          "sextant_everyone_left", "sextant_person_room_changed", "sextant_room_occupancy_changed")
_WHY = {"time": "the set time is over", "size": "it reached its size limit",
        "overload": "the disk could not keep up, or Bermuda did not answer", "error": "it failed (see the log)"}


def _window(hass) -> Store:
    """The saved window. Never read through world: a recording must not hold it, nor a replay answer it."""
    return Store(hass, 1, STORE_KEY)


def _lock(hass) -> asyncio.Lock:
    return hass.data.setdefault(LOCK, asyncio.Lock())


def _folder_name(started: float) -> str:
    return datetime.fromtimestamp(started, timezone.utc).strftime("%Y%m%dT%H%M%SZ")


def _refuse_full(root: str) -> None:
    """Blocking."""
    size = cycle_log.folder_mb(root)
    if size > FULL_MB:
        raise HomeAssistantError(
            f"sextant.record_cycles: {root} already holds {size:.0f} MB; delete old recordings first",
            translation_domain=DOMAIN, translation_key="recordings_full", translation_placeholders={"folder": root, "size": f"{size:.0f}"})


def _notify(hass, message: str) -> None:
    persistent_notification.async_create(hass, message, title="Sextant's cycle recording", notification_id=STORE_KEY)


def _guarded(method):
    """On the engine's path: ignored once the recording is closed, and an error closes it and goes no further.
    Whatever it queued, a write is asked for when that took the queue past another quarter (see WRITE_AT)."""
    @functools.wraps(method)
    def guarded(self, *args):
        if self.recording.closed:
            return
        try:
            before = self._quarters()
            method(self, *args)
            if self._quarters() > before and not self.recording.closed:
                self._flush()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("The cycle recorder failed and has stopped")
            self.recording.close("error")
    return guarded


def _readers() -> list:
    """The name of every reader there is, for the header: a replay by later code then knows which of its questions this
    recording could not have been asked."""
    from . import sensor, watch_adverts, ws  # noqa: F401, PLC0415 - a reader is known once its module is imported, and these are imported later
    return sorted(world.READERS)


class Recorder:
    """The sink of world.py: the Recording, plus the layout lines, what Sextant publishes, and when to write."""

    def __init__(self, hass, window: dict):
        self.hass = hass
        self.until = window["until"]
        self._max_mb = window["max_mb"]
        self._scrubber = cycle_log.Scrubber()
        self._unsubs: list = []
        self._ours: set = set()      # the entity ids of Sextant's own entities
        self._layout_version = 0     # of the last one written; 0 = none is loaded yet
        self._flushed = time.monotonic()
        self._flushing = False
        self._cycles: set = set()    # the numbers of the cycles that have not ended
        self._safe = 0               # what `queued` stood at when Bermuda last answered: no line after that is written
        self._sent = 0               # up to where the last job writes
        self.folder = ""
        self.recording: cycle_log.Recording | None = None

    async def async_start(self, version: str, stops: int) -> None:
        """`stops` is what STOPS stood at before the window was read."""
        hass = self.hass
        # A restart and reload_code both start with no layout cached: its ids then come from the disk, as the
        # start reads other stores before the layout.
        layout = get_layout(hass) or await storage._layout_store(hass).async_load()
        self._scrubber.add(cycle_log._layout_ids(layout))
        readers = await hass.async_add_executor_job(_readers)   # it imports modules, which reads files
        started = time.time()
        header = {
            "contract": world.CONTRACT, "sextant": version, "python": platform.python_version(),
            "numpy": np.__version__, "shapely": shapely.__version__, "homeassistant": getattr(ha_const, "__version__", None),
            "tz": hass.config.time_zone, "lat": hass.config.latitude, "lon": hass.config.longitude,
            "started": started, "until": self.until, "max_mb": self._max_mb, "readers": readers,
        }
        self.recording = await hass.async_add_executor_job(self._create, hass.config.path(FOLDER), header)
        # No await from here on: nothing can be registered or read between the seeds and the listeners.
        if hass.data.get(STOPS, 0) != stops:
            return   # stopped while it was opening: only a header was written
        try:
            for entry in er.async_get(hass).entities.values():
                self._meet(entry)
            for event, heard in (
                    ("entity_registry_updated", self._registry_updated), ("state_changed", self._state_changed),
                    (EVENT_HOMEASSISTANT_STOP, self._stopping), *((event, self._event_fired) for event in EVENTS)):
                self._unsubs.append(hass.bus.async_listen(event, heard))   # one by one: a later one may fail
            # An engine that has stalled gives no tick to notice the end by.
            self._unsubs.append(hass.loop.call_later(max(0, self.until - time.time()), self.recording.close, "time").cancel)
            hass.data[DATA] = self
            world.record(self)
        except Exception:
            self.recording.close()
            self._detach()
            hass.data.pop(DATA, None)
            raise
        _LOGGER.info("A cycle recording has started. It ends by itself after %.1f hours or %d MB",
                     (self.until - started) / 3600, self._max_mb)

    def _create(self, root: str, header: dict) -> cycle_log.Recording:
        _refuse_full(root)   # a house that restarts often opens many recordings in one window
        self.folder = first = os.path.join(root, _folder_name(header["started"]))
        for n in count(2):   # another recording may have begun in this second
            if not os.path.exists(self.folder):
                break
            self.folder = f"{first}-{n}"
        return cycle_log.Recording(self.folder, header, self._scrubber, until=self.until, max_mb=self._max_mb, on_close=self._on_close)

    # --- the sink --- #

    def skip(self, i, name, args) -> bool:
        return bool(self.recording.closed) or self.recording.skip(i, name, args)

    @property
    def learned(self) -> int:
        return self._scrubber.learned

    def failed(self) -> None:
        """world.py has met an error and turned the recording off."""
        self.recording.close("error")

    @_guarded
    def tick(self, i, name, t, m) -> None:
        self._fall_back(m)
        if name == "cycle":
            self._cycles.add(i)
        self.recording.tick(i, name, t, m)
        self._layout(i)

    @_guarded
    def push(self, i, name, args, t, m) -> None:
        self._fall_back(m)
        self.recording.push(i, name, args, t, m)
        self._layout(i)

    @_guarded
    def read(self, i, name, args, value, late=None) -> None:
        self.recording.read(i, name, args, value, late)
        if name == TEACHES and value is not None:   # None: Bermuda is not ready, or too old to say
            self._learn_layout()
            self._safe = self.recording.queued

    @_guarded
    def done(self, i) -> None:
        """A cycle's end is when to write: the writer's thread would slow a cycle down. After most cycles the loop
        sleeps now; after a quiet one, which has slept already, the next begins at once."""
        if i in self._cycles:
            self._cycles.remove(i)
            self._flush()

    def _layout(self, i) -> None:
        version = get_layout_version(self.hass)
        if version != self._layout_version:
            self.recording.layout(i, get_layout(self.hass))
            self._layout_version = version

    # --- writing --- #

    def _quarters(self) -> int:
        return self.recording.waiting * WRITE_AT // max(cycle_log._MAX_QUEUED, 1)

    def _flush(self) -> None:
        """Ask Bermuda for its devices, and write what it has answered for in an executor thread."""
        self._flushed = time.monotonic()
        self._learn()
        if self._safe == self._sent:
            return
        if self._flushing:   # a slow disk must not collect Home Assistant's threads; the next flush takes these lines
            _LOGGER.debug("A write of the cycle recording was skipped: the last one is still running")
            return
        self._flushing, self._sent = True, self._safe
        self.hass.async_add_executor_job(self._write, self._safe)

    def _write(self, upto: int) -> None:
        began, taken = time.monotonic(), self.recording._taken
        try:
            self.recording.flush(upto)
        finally:
            self._flushing = False
        _LOGGER.debug("The cycle recording wrote %d lines in %.0f ms",
                      self.recording._taken - taken, (time.monotonic() - began) * 1000)

    def _write_last(self, upto: int) -> None:
        """Blocking, and only once the recording is closed. It waits for a write under way, and ends the file."""
        self._write(upto)
        if left := len(self.recording._queue):
            _LOGGER.warning("%d lines at the end of the cycle recording were not written: Bermuda did not answer, "
                            "so they may hold ids that are not known", left)
            self.recording.close("error")   # drops them; what it was closed for stays
            self.recording.flush()

    def _fall_back(self, m: float) -> None:
        if m - self._flushed >= FLUSH_SECS:
            self._flush()

    def _learn_layout(self) -> None:
        """Every write needs this first: a layout saved since the last tick may have brought a new id."""
        self._scrubber.add(cycle_log._layout_ids(get_layout(self.hass)))

    def _learn(self) -> None:
        """Learn the ids of a layout no tick has met yet, and ask Bermuda for its devices' ids. If it answers, the
        lines queued before that may be written: an answer from before may not have held the id of a new device.
        Asked directly: the reader would record the answer, and it remembers slugs for the engine."""
        upto = self.recording.queued   # first: a line queued while it answers may hold an id the answer does not
        self._learn_layout()
        try:
            api = bermuda_source._bermuda_api()
            if api is None or "tracked_devices" not in bermuda_source._features(api):
                return
            if (devices := api.async_get_tracked_devices(self.hass)) is None:
                return
            ids = cycle_log._tracked_ids(devices)
        except Exception:  # noqa: BLE001 - no answer either; the engine's own read of it says what is wrong
            return
        self._scrubber.add(ids)   # not in the try: a scrubber that fails may miss an id from then on, so nothing more is written
        self._safe = upto

    def _learn_last(self) -> None:
        """Before the last write. If it fails no line is written: that then only ends the file."""
        try:
            self._learn()
        except Exception:  # noqa: BLE001
            _LOGGER.exception("The last lines of the cycle recording were not written")
            self.recording.close("error")

    # --- the listeners --- #

    def _meet(self, entry) -> None:
        if entry.platform == DOMAIN:
            self._ours.add(entry.entity_id)
        elif entry.platform == "private_ble_device":
            # What follows the id names the kind of sensor. An id may hold a _ of its own, so the tracker's goes in whole too.
            unique_id = str(entry.unique_id)
            self._scrubber.add([unique_id.removesuffix("_device_tracker"), unique_id.partition("_")[0]])
        elif entry.platform == "bermuda" and entry.entity_id.startswith("device_tracker."):
            self._scrubber.add([entry.unique_id])   # the device's own id; its other entities add a suffix to it

    @callback
    @_guarded
    def _registry_updated(self, event) -> None:
        entity_id = event.data["entity_id"]
        self._ours -= {entity_id, event.data.get("old_entity_id")}
        if (entry := er.async_get(self.hass).async_get(entity_id)) is not None:
            self._meet(entry)

    @callback
    @_guarded
    def _state_changed(self, event) -> None:
        if (entity_id := event.data["entity_id"]) in self._ours:
            new = event.data.get("new_state")
            self.recording.published({"t": time.time(), "e": entity_id, "s": new and new.state, "a": world.recordable_attributes(new.attributes) if new else {}})

    @callback
    @_guarded
    def _event_fired(self, event) -> None:
        self.recording.published({"t": time.time(), "ev": event.event_type, "d": dict(event.data)})

    async def _stopping(self, _event) -> None:
        await self.async_close()

    # --- the end --- #

    def _detach(self) -> None:
        world.off()
        self._cycles.clear()
        while self._unsubs:
            try:
                self._unsubs.pop()()
            except Exception:  # noqa: BLE001 - the others still have to go
                _LOGGER.exception("A listener of the cycle recorder could not be removed")

    async def async_close(self) -> None:
        """Close it and write what is queued. The saved window stays, so a setup inside it records on."""
        try:
            self._detach()
            self.recording.close()
            self._learn_last()
            writing = asyncio.ensure_future(self.hass.async_add_executor_job(self._write_last, self._safe))
            if not (await asyncio.wait({writing}, timeout=LAST_SECS))[0]:   # it goes on in its thread
                _LOGGER.warning("The disk is slow: the last file of the cycle recording may still be being finished")
            else:
                writing.result()
        except Exception:  # noqa: BLE001 - an unload and a stop go on
            _LOGGER.exception("The last lines of the cycle recording were not written")
        finally:
            self._forget()

    def _forget(self) -> None:
        if self.hass.data.get(DATA) is self:
            self.hass.data.pop(DATA)

    def _on_close(self, reason: str) -> None:
        """The recording closed itself, in whichever thread noticed."""
        self.hass.loop.call_soon_threadsafe(self._closed_itself, reason)

    def _closed_itself(self, reason: str) -> None:
        if reason != "time":   # nobody asked for this end, and most houses log from WARNING up. Said even if an unload was first.
            chars, readers = self.recording.dropped
            _LOGGER.warning("The cycle recording ended by itself (%s): %s. %s characters were waiting to be written, "
                            "most of them answers of: %s", reason, self.folder, f"{chars:,}", ", ".join(readers) or "no reader")
        if self.hass.data.get(DATA) is self:   # else an unload or a stop was first
            self._detach()
            self.hass.async_create_task(self._finish(reason))

    async def _finish(self, reason: str) -> None:
        hass = self.hass
        try:
            try:
                await _window(hass).async_save({})
            finally:
                if reason == "time":   # the lines from before the end; after the other reasons no more are written
                    self._learn_last()
                await hass.async_add_executor_job(self._write_last, self._safe)
            size = await hass.async_add_executor_job(cycle_log.folder_mb, self.folder)
            _LOGGER.info("The cycle recording has ended, %s: %s (%.1f MB)", _WHY[reason], self.folder, size)
            _notify(hass, f"The recording has ended: {_WHY[reason]}. It is in {self.folder} ({size:.1f} MB). "
                          "It holds where people were, so do not share it. The folder is inside Home Assistant's config "
                          "folder, so backups include it, at that size, until you delete it.")
        except Exception:  # noqa: BLE001
            _LOGGER.exception("The cycle recording has ended, but not cleanly")
        finally:
            self._forget()


async def async_open(hass, version: str) -> None:
    """Start a recording if the saved window says so and none is open. Called before each start step of the engine."""
    if hass.data.get(DATA) is not None or world.mode == "replay":
        return
    async with _lock(hass):
        if hass.data.get(DATA) is None:   # else another opening was first
            await _open(hass, version)


async def _open(hass, version: str) -> None:
    stops = hass.data.get(STOPS, 0)
    try:
        window = await _window(hass).async_load()
        if not window:
            return
        if window["until"] <= time.time():   # it ended while Sextant was down
            await _window(hass).async_save({})
            return
        await Recorder(hass, window).async_start(version, stops)
    except Exception as err:  # noqa: BLE001 - the engine starts all the same
        _LOGGER.exception("The cycle recording did not start")
        with contextlib.suppress(Exception):
            await _window(hass).async_save({})
        with contextlib.suppress(Exception):
            _notify(hass, f"The recording did not start: {err}")


async def async_close(hass) -> None:
    if (recorder := hass.data.get(DATA)) is not None:
        await recorder.async_close()


async def async_request(hass, data: dict, reload) -> None:
    """The sextant.record_cycles action. `reload` runs what sextant.reload_code runs: a recording has to
    begin with the engine's start, or a replay of it would not know the state the engine began with."""
    if data.get("stop"):
        hass.data[STOPS] = hass.data.get(STOPS, 0) + 1   # before the lock: a recording that is opening holds it, and looks at this
        async with _lock(hass):
            await _window(hass).async_save({})
            if hass.data.get(DATA) is not None:
                await async_close(hass)
                _LOGGER.info("The cycle recording was stopped by hand")
        return
    async with _lock(hass):
        await _start(hass, data, reload)


async def _start(hass, data: dict, reload) -> None:
    if (recorder := hass.data.get(DATA)) is not None:
        from homeassistant.util import dt as dt_util  # noqa: PLC0415
        until = datetime.fromtimestamp(recorder.until, dt_util.get_default_time_zone()).strftime("%Y-%m-%d %H:%M")
        raise HomeAssistantError(f"sextant.record_cycles: already recording, until {until}",
                                 translation_domain=DOMAIN, translation_key="already_recording", translation_placeholders={"until": until})
    if hass.data.get(STARTING) or hass.data.get("sextant_reloading") or hass.data.get("sextant_reload_blocked"):
        raise HomeAssistantError("sextant.record_cycles: Sextant cannot reload now; try again in a minute, or restart Home Assistant",
                                 translation_domain=DOMAIN, translation_key="recording_needs_reload")
    await hass.async_add_executor_job(_refuse_full, hass.config.path(FOLDER))
    await _window(hass).async_save({"until": time.time() + data.get("hours", 24) * 3600, "max_mb": data.get("max_mb", 4096)})
    hass.data[STARTING] = True
    hass.async_create_task(_reload(hass, reload))


async def _reload(hass, reload) -> None:
    try:
        await reload()
    except Exception as err:  # noqa: BLE001 - reload_code has raised its own notification
        _LOGGER.warning("Sextant's reload for a cycle recording failed: %s", err)
        # Not left for a later restart to act on, unless the code put back is recording or another reload is under way.
        if hass.data.get(DATA) is None and not hass.data.get("sextant_reloading"):
            await _window(hass).async_save({})
    finally:
        hass.data.pop(STARTING, None)
