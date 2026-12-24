"""Diagnostic: every Apple advertisement heard from a watch or phone, in hourly files under
config/sextant_watch_log (kept 48 h), to find out whether a watch says it is
locked (off a wrist). A watch is a ``device_tracker.private_ble_*watch*`` entity;
Private BLE Device puts the address the watch uses now in ``current_address``.
A line is written when a watch's Apple data changes (Home Assistant passes on
only adverts whose data changed, so the 30 s heartbeat rarely fires). A new
address's first advert reaches us before Private BLE Device names it, so when a
watch's ``current_address`` changes its latest advert is fetched and logged.
Apple's manufacturer data is a run of type, length, payload messages; Nearby
Info (type 0x10) starts with a status nibble and an action nibble, then a flags
byte, which ``ni`` lists as [status, action, flags]. The unlocked flag is
believed to be in one of these. Phones (``*phone*``) are logged too, since
2026-11-26, to test whether an iPhone's action nibble follows its use (screen
on 0x07, recent use 0x0B, call 0x0E, idle 0x03, driving 0x0D, per furiousMAC's
continuity notes); on watches it does not. iPads and MacBooks (``*ipad*``,
``*macbook*``) since 2026-11-30, to see whether their Nearby Info shows lock and use too.
The flags byte's 0x80 bit is set while the watch is on a wrist and unlocked,
and clear when it is locked: off a wrist, on a table or its charger (tested on
two watches 2026-11-25). ``worn_now`` reads it for persons.pick, and ``in_use_now`` an
iPhone's in-use bit (status 0x4).
shortcut: the log (setup) has no switch, watches are found by entity name and old
files are pruned only when a line is written; remove the log once the bit has
held for a few days, keeping the parsers and worn_now."""
import logging
import time

from . import person_log as person_log_mod, world

_LOGGER = logging.getLogger(__name__)
LOG_DIRNAME = "sextant_watch_log"
APPLE = 0x004C
HOURS = 48.0
HEARTBEAT = 30.0


def messages(data: bytes) -> list:
    """[(type, payload bytes)] from Apple manufacturer data; stops at a cut-short message."""
    out, i = [], 0
    while i + 2 <= len(data):
        kind, n = data[i], data[i + 1]
        if i + 2 + n > len(data):
            break
        out.append((kind, data[i + 2:i + 2 + n]))
        i += 2 + n
    return out


def nearby_info(data: bytes):
    """[status, action, flags] from the first Nearby Info message, or None."""
    for kind, p in messages(data):
        if kind == 0x10 and len(p) >= 2:
            return [p[0] >> 4, p[0] & 0x0F, p[1]]
    return None


WORN = 0x80


def worn(data: bytes):
    """True when the advert says on a wrist and unlocked, False when locked, None without Nearby Info."""
    ni = nearby_info(data)
    return None if ni is None else bool(ni[2] & WORN)


IN_USE = 0x4   # status nibble (the first byte's 0x40): 7 while an iPhone is in use, 3 locked; a MacBook 4 and 0


def in_use(data: bytes):
    """True when an iPhone's advert says it is in use (unlocked, screen on), False when not,
    None without Nearby Info. Proven by locking and unlocking David's phone 2026-11-29: the
    unlock shows at once, the lock up to a minute late (it comes with an address change)."""
    ni = nearby_info(data)
    return None if ni is None else bool(ni[0] & IN_USE)


def _tracker(hass, ent: str, irk=None):
    """Private BLE Device's tracker for ``ent``: ``device_tracker.<ent>``, or when only the sensors
    were renamed (Michelle's sensor.private_ble_michelle_phone_* beside
    device_tracker.private_ble_device_michelle_new_iphone) the tracker on the same device, or
    for a thing known by its Bermuda name (david_macbook) the tracker of the Private BLE Device
    entry with the thing's id as its ``irk``."""
    st = hass.states.get(f"device_tracker.{ent}")
    if st is not None and st.attributes.get("current_address"):
        return st   # one with no address (a Bermuda tracker by that name) says nothing: try the device
    try:
        from homeassistant.helpers import entity_registry as er
        reg = er.async_get(hass)
        dist = reg.async_get(f"sensor.{ent}_estimated_distance")
        if dist is None or dist.platform != "private_ble_device" or not dist.device_id:
            for entry in hass.config_entries.async_entries("private_ble_device") if irk else ():
                if entry.data.get("irk") == irk:
                    for e in er.async_entries_for_config_entry(reg, entry.entry_id):
                        if e.entity_id.startswith("device_tracker."):
                            return hass.states.get(e.entity_id)
            return None
        for e in er.async_entries_for_device(reg, dist.device_id):
            if e.entity_id.startswith("device_tracker.") and e.platform == "private_ble_device":
                return hass.states.get(e.entity_id)
    except Exception:  # noqa: BLE001 - no registry: the bit is unknown, the old rules decide
        return None
    return None


# Address (upper case) -> (Apple data, time.monotonic()) of the latest advert with Nearby Info, from every
# scanner that heard it (setup's per-address callbacks). Home Assistant's own latest advert is the loudest
# proxy's: it drops the same, or even new, data from weaker proxies without updating its time, so an iPhone
# in use read as unknown for a minute or two every few minutes (David's, 2026-12-02).
_heard: dict = {}
# How long an in-use bit is shown with no newer advert. Not stale_after_secs (45 s live): a still
# iPhone goes up to a minute between adverts (David's, 2026-12-02). Decisions keep stale_after_secs.
BIT_AGE = 120.0


def _latest(hass, ent: str, max_age: float, irk=None):
    """Apple manufacturer data from the latest advert at the address Private BLE Device says
    ``ent``'s tracker (_tracker) uses now, or None (no such tracker, nothing in max_age seconds)."""
    st = _tracker(hass, ent, irk)
    addr = st.attributes.get("current_address") if st else None
    if not addr:
        return None
    addr = str(addr).upper()
    got = _heard.get(addr)
    try:
        from homeassistant.components import bluetooth
    except Exception:  # noqa: BLE001 - no bluetooth: the bit is unknown, the old rules decide
        bluetooth = None
    if bluetooth is not None and (kept := _from_scanners(bluetooth, hass, addr)) and (not got or kept[1] > got[1]):
        # Kept: the scanner's next packet may carry no Nearby Info and would hide this one.
        got = _heard[addr] = kept
    if got and time.monotonic() - got[1] <= max_age:
        return got[0]
    try:
        info = bluetooth.async_last_service_info(hass, addr, False)
    except Exception:  # noqa: BLE001
        return None
    # info.time is Home Assistant's monotonic clock, as time.monotonic.
    if info is None or not isinstance(getattr(info, "time", None), (int, float)) or time.monotonic() - info.time > max_age:
        return None
    data = (info.manufacturer_data or {}).get(APPLE)
    return None if data is None else bytes(data)


def _from_scanners(bluetooth, hass, addr: str):
    """(Apple data, time) of the newest advert with Nearby Info that any scanner itself holds, or None.

    Home Assistant drops an Apple advert whose first message is not Nearby Info before any callback
    (habluetooth's noise pre-filter), and an iPhone in use puts other messages first: its in-use bit
    read as unknown for minutes while the proxies heard it every second (David's, 2026-12-02). The
    scanners keep their own latest advert whatever its type, as Bermuda reads them."""
    best = None
    try:
        devices = bluetooth.async_scanner_devices_by_address(hass, addr, False)
    except Exception:  # noqa: BLE001 - older Home Assistant: the callbacks are all there is
        return None
    for dev in devices:
        # shortcut: habluetooth's own per-address record (a public attribute of the compiled class, not
        # a documented API); read another way if a release hides it.
        info = (getattr(getattr(dev, "scanner", None), "_previous_service_info", None) or {}).get(addr)
        data = (getattr(info, "manufacturer_data", None) or {}).get(APPLE)
        stamp = getattr(info, "time", None)
        raw = getattr(info, "raw", None)
        # manufacturer_data is merged across packets: only a latest packet seen to carry it counts.
        if (data is not None and isinstance(stamp, (int, float)) and nearby_info(bytes(data)) is not None
                and raw and bytes(data) in raw and (best is None or stamp > best[1])):
            best = (bytes(data), stamp)
    return best


@world.reads("adverts.worn_now")
def worn_now(hass, ent: str, max_age: float):
    """Whether the watch ``device_tracker.<ent>`` is worn and unlocked; None when unknown."""
    data = _latest(hass, ent, max_age)
    return None if data is None else worn(data)


def in_use_now(hass, ent: str, max_age: float, irk=None):
    """Whether the iPhone, iPad or Mac ``device_tracker.<ent>`` is in use; None when unknown.
    ``irk`` (the thing's id) finds the tracker of a thing not named after it."""
    return _in_use_now((hass, irk), ent, max_age)


# The id stands beside hass, not in the key: a recording never holds one.
@world.reads("adverts.in_use_now")
def _in_use_now(asked, ent: str, max_age: float):
    hass, irk = asked
    data = _latest(hass, ent, max_age, irk)
    return None if data is None else in_use(data)


def since(track: dict, worn_by_ent: dict, now: float, before=None, key="watches") -> dict:
    """{ent: [since, partial]}: when each watch in ``worn_by_ent`` last turned worn or locked.
    ``track`` (ent -> [worn, since, partial, restored]) carries it from cycle to cycle; an
    unknown reading (absent from ``worn_by_ent``) changes nothing. A watch first
    seen since a restart takes the time its owner's sensor last published
    (``before``: that sensor's attributes, ``key`` and ``key``_since) when that said the
    same, and otherwise now, marked partial: it was already so before then. Phones' in
    use or locked go through it too, with key "phones"."""
    before = before or {}
    # Seed from the sensor even for watches not heard this cycle, so a first cycle
    # with no advert yet does not lose what it said before the restart.
    for ent, worn in (before.get(key) or {}).items():
        old = (before.get(f"{key}_since") or {}).get(ent)
        if ent not in track and isinstance(worn, bool) and isinstance(old, (list, tuple)) and len(old) == 2:
            track[ent] = [worn, old[0], bool(old[1]), True]
    for ent, worn in worn_by_ent.items():
        cur = track.get(ent)
        if cur is not None and cur[0] == worn:
            cur[3] = False   # heard live: a flip from here on is seen when it happens
        else:
            # Not heard live before (none, or only what the sensor said): it may have flipped earlier.
            track[ent] = [worn, now, cur is None or cur[3], False]
    return {ent: track[ent][1:3] for ent in worn_by_ent}


def _logged(eid: str) -> bool:
    return eid.startswith("device_tracker.private_ble_") and any(k in eid for k in ("watch", "phone", "ipad", "macbook"))


def setup(hass):
    """Start logging; returns the callable that stops it, or None without bluetooth."""
    try:
        from homeassistant.components import bluetooth
        from homeassistant.core import callback
    except ImportError:
        return None
    watches = {}          # address (upper case) -> entity_id
    refreshed = [0.0]
    last = {}             # entity_id -> (hex, time written)
    pending = []

    def refresh(now):
        watches.clear()
        for s in hass.states.async_all("device_tracker"):
            if _logged(s.entity_id):
                addr = s.attributes.get("current_address")
                if addr:
                    watches[str(addr).upper()] = s.entity_id[len("device_tracker."):]
        refreshed[0] = now

    timer = [None]
    subs = {}             # address -> unsubscribe, for every tracked address (_heard)
    # Every scanner's adverts, as tag_battery hears collars; older Home Assistant: its latest advert only.
    register = getattr(bluetooth, "async_register_advertisement_callback", None)

    def heard(info):
        data = (info.manufacturer_data or {}).get(APPLE)
        raw = getattr(info, "raw", None)
        # manufacturer_data is merged across a scanner's packets: only a packet that carries it renews it.
        if data is not None and nearby_info(bytes(data)) is not None and (not raw or bytes(data) in raw):
            _heard[str(info.address).upper()] = (bytes(data), time.monotonic())

    def follow():
        """Subscribe to every advert from the addresses in use now, and drop the old ones."""
        if register is None:
            return
        for addr in set(subs) - set(watches):
            subs.pop(addr)()
            _heard.pop(addr, None)
        for addr in set(watches) - set(subs):
            try:
                subs[addr] = register(hass, heard, addr)
            except Exception as e:  # noqa: BLE001
                _LOGGER.debug("No advertisement callback for %s: %s", addr, e)

    def flush(*_):
        if timer[0]:
            timer[0].cancel()
            timer[0] = None
        if pending:
            rows, pending[:] = list(pending), []
            hass.async_add_executor_job(person_log_mod.append, hass.config.path(LOG_DIRNAME), rows, HOURS)

    def seen(info, _change):
        now = time.time()
        ent = watches.get(str(info.address).upper())
        # A miss may be a watch's new address: look again, at most once a second.
        if ent is None and now - refreshed[0] > 1:
            refresh(now)
            follow()
            ent = watches.get(str(info.address).upper())
        data = (info.manufacturer_data or {}).get(APPLE)
        if not ent or data is None:
            return
        hexed = bytes(data).hex() + "@" + str(info.address).upper()   # a new address is news even with the same data
        prev = last.get(ent)
        if prev and prev[0] == hexed and now - prev[1] < HEARTBEAT:
            return
        last[ent] = (hexed, now)
        pending.append({"t": round(now, 1), "e": ent, "addr": info.address, "src": info.source, "rssi": info.rssi,
                        "apple": bytes(data).hex(), "types": [k for k, _ in messages(bytes(data))], "ni": nearby_info(bytes(data)),
                        "chg": not prev or prev[0] != hexed})
        if len(pending) >= 20:
            flush()
        elif timer[0] is None:
            timer[0] = hass.loop.call_later(15, flush)

    def address_of(state):
        return state.attributes.get("current_address") if state else None

    @callback   # runs for every state change, so cheap checks only
    def is_move(data):
        eid = data.get("entity_id", "")
        return (_logged(eid)
                and bool(address_of(data.get("new_state")))
                and address_of(data.get("new_state")) != address_of(data.get("old_state")))

    @callback   # on the event loop: a plain listener would run in a worker thread
    def moved(event):
        addr = address_of(event.data["new_state"])
        refresh(time.time())
        follow()
        if (info := bluetooth.async_last_service_info(hass, addr, False)) is not None:
            seen(info, None)

    def stop(*unsubs):
        def _stop():
            for u in unsubs:
                u()
            for addr in list(subs):
                subs.pop(addr)()
                _heard.pop(addr, None)
            flush()
        return _stop

    refresh(time.time())
    follow()
    try:
        # connectable=False: every scanner, as Private BLE Device listens.
        return stop(bluetooth.async_register_callback(
            hass, seen, bluetooth.BluetoothCallbackMatcher(manufacturer_id=APPLE, connectable=False),
            bluetooth.BluetoothScanningMode.PASSIVE), hass.bus.async_listen("state_changed", moved, event_filter=is_move))
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("Watch advertisement log not started: %s", e)
        for addr in list(subs):
            subs.pop(addr)()
        return None
