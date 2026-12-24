"""A tag's battery level, read from the service data in its latest advert.

Home Assistant keeps the last advert (scan response merged in) of every address
a proxy hears, so a tag that says its battery level needs no proxy firmware to
read it. Holy-IoT tags (the cats' collars) send it in a scan response as 0x180A
(Device Information) service data: 0x01, the tag's own MAC, a byte, then the
level; at least one proxy has to scan actively to get it. A standard tag sends
it as byte 0 of 0x180F (Battery Service).
"""

import logging
import time

from . import world

_LOGGER = logging.getLogger(__name__)
HOLY_IOT = "0000180a-0000-1000-8000-00805f9b34fb"
BATTERY_SERVICE = "0000180f-0000-1000-8000-00805f9b34fb"


def is_holy_iot(service_data, address: str) -> bool:
    """Whether a service-data dict holds Holy-IoT's 0x180A layout. 0x180A is any device's Device
    Information: only Holy-IoT's repeats the MAC (and then gives the battery level)."""
    data = (service_data or {}).get(HOLY_IOT)
    return data is not None and len(data) > 8 and bytes(data[1:7]).hex() == str(address).replace(":", "").lower()


def level(service_data, address: str) -> int | None:
    """The battery percentage in a service-data dict, or None when it carries none."""
    service_data = service_data or {}
    if is_holy_iot(service_data, address):
        return min(int(service_data[HOLY_IOT][8]), 100)   # Holy-IoT tags read over 100 on a fresh cell
    data = service_data.get(BATTERY_SERVICE)
    if data is not None and len(data) >= 1:
        return min(int(data[0]), 100)
    return None


def ibeacon_frames(manufacturer_data) -> dict:
    """{company id (text): (major, minor)} for each iBeacon-layout frame in an advert's manufacturer
    data: 0x02 0x15, a 16-byte UUID, major, minor, measured power. A Holy-IoT collar sends one per
    slot, all under 0xFFFF; a slot set to Shake or Fall sends its own frame while it fires."""
    out = {}
    for company, data in (manufacturer_data or {}).items():
        data = bytes(data)
        if len(data) == 23 and data[:2] == b"\x02\x15":
            out[str(company)] = (int.from_bytes(data[18:20], "big"), int.from_bytes(data[20:22], "big"))
    return out


def ibeacon_minors(manufacturer_data) -> dict:
    """{company id (text): minor} for each iBeacon-layout frame (ibeacon_frames)."""
    return {company: minor for company, (_major, minor) in ibeacon_frames(manufacturer_data).items()}


# What a Holy-IoT collar's motion slots mean, by the (major, minor) each sends. The major says
# whose numbering it is, so a collar that uses minors 1-3 for something else takes another major.
# Only for frames under 0xFFFF from a tag whose scan response has the Holy-IoT layout (is_holy_iot).
SLOTS = {(10770, 1): "still", (10770, 2): "shake", (10770, 3): "fall"}
APPLE = 0x004C      # a standard iBeacon frame's company
BYTE_UUID = bytes.fromhex("ca77a600")   # how the proximity UUID of a tag in byte layout starts


def byte_frame(manufacturer_data):
    """(major, minor) of a tag's standard iBeacon frame in byte layout, else None: SLOTS' major, a
    UUID that starts BYTE_UUID, and a minor of two bytes, the battery level on top and the motion
    slot below (a tag built here, 2026-12-22). Any other iBeacon's minor is its own business."""
    data = bytes((manufacturer_data or {}).get(APPLE) or b"")
    if len(data) != 23 or data[:2] != b"\x02\x15" or data[2:2 + len(BYTE_UUID)] != BYTE_UUID:
        return None
    major, minor = int.from_bytes(data[18:20], "big"), int.from_bytes(data[20:22], "big")
    return (major, minor) if major == 10770 else None


def byte_level(frame) -> int | None:
    """The battery percentage a byte_frame gives; None without a frame or with a top byte of 0."""
    return min(frame[1] >> 8, 100) if frame and frame[1] >> 8 else None


def byte_slot(frame):
    """A byte_frame's slot as SLOTS has it, (major, slot); None for a slot it does not know
    (0: no motion to tell)."""
    slot = (frame[0], frame[1] & 0xFF) if frame else None
    return slot if slot in SLOTS else None


def byte_peak(manufacturer_data) -> int | None:
    """The motion peak, in mg, a byte_frame tag sends in its frame's last byte: the highest of its
    last seconds, 32 mg a step from layout version 2 (the UUID's last byte) and 8 mg a step before
    it. That byte is the iBeacon's measured power, which nothing here reads; a tag flashed before
    2026-12-23 still sends its power there. None for any other frame."""
    if byte_frame(manufacturer_data) is None:
        return None
    data = bytes(manufacturer_data[APPLE])
    return data[22] * (32 if data[17] >= 2 else 8)


def _packet_data(info) -> dict:
    """{company: bytes} of the manufacturer data this very packet carries. Home Assistant merges a
    receiver's manufacturer data across packets, so a scan response would repeat an old frame; the
    raw bytes (AD structures, where the receiver gives them) hold only this packet's."""
    raw = getattr(info, "raw", None)
    if not isinstance(raw, (bytes, bytearray)):
        return dict(info.manufacturer_data or {})
    out, i = {}, 0
    while i < len(raw) and (n := raw[i]):
        ad = raw[i + 1:i + 1 + n]
        if len(ad) >= 3 and ad[0] == 0xFF:
            out.setdefault(int.from_bytes(ad[1:3], "little"), ad[3:])
        i += 1 + n
    return out


def packet_frame(info):
    """The motion frame this very packet carries (_packet_data): a 0xFFFF iBeacon's (major, minor),
    else a byte_frame's slot."""
    data = _packet_data(info)
    return ibeacon_frames({_COMPANY: data.get(_COMPANY) or b""}).get(str(_COMPANY)) or byte_slot(byte_frame(data))


def _last_infos(hass, devices):
    """(slug, address, last advert) for each tracked device ({address: {"slug"}}) with one.

    An address that is not a MAC (an IRK, a FindMy key) simply has no advert."""
    try:
        from homeassistant.components import bluetooth
    except ImportError:
        return
    for address, dev in (devices or {}).items():
        slug = (dev or {}).get("slug")
        if not slug:
            continue
        try:
            info = bluetooth.async_last_service_info(hass, str(address).upper(), False)
        except Exception:  # noqa: BLE001 - bluetooth not set up: nothing to read
            return
        if info is not None:
            yield slug, address, info


def levels_now(hass, devices) -> dict:
    """{slug: level} for each tracked device whose latest advert says one."""
    return _levels_now((hass, devices))


# The devices stand beside hass, not in the key: they are the tracked-devices answer, already recorded.
@world.reads("tags.levels_now")
def _levels_now(asked) -> dict:
    hass, devices = asked
    out = {}
    for slug, address, info in _last_infos(hass, devices):
        pct = level(info.service_data, address)
        if pct is None:
            pct = byte_level(byte_frame(getattr(info, "manufacturer_data", None)))
        if pct is not None:
            out[slug] = pct
    return out


def beacons_now(hass, devices, now_mono=None) -> dict:
    """{slug: {"minors": {company: minor}, "age": s}} for each tracked device whose latest advert
    holds an iBeacon frame; with "seen" (the motion frames' minors heard) and "slots" (those frames'
    [major, minor]) when there are any, and "holy": True once it has shown the Holy-IoT layout or a
    byte_frame, so its slots are SLOTS'. Home Assistant replaces a company's frame with each new advert, so the
    minor is the collar's latest; age is that of its latest packet of any kind (a scan response,
    which carries no frame, renews it too). Read once a cycle, so a Shake or Fall burst shorter
    than a cycle can be missed: give the slot 20 s or more."""
    return _beacons_now((hass, devices, now_mono))


@world.reads("tags.beacons_now")
def _beacons_now(asked) -> dict:
    hass, devices, now_mono = asked
    now_mono = time.monotonic() if now_mono is None else now_mono
    out = {}
    for slug, address, info in _last_infos(hass, devices):
        seen = SEEN.pop(str(address).upper(), set())
        frames = ibeacon_frames(getattr(info, "manufacturer_data", None))
        ours = byte_frame(getattr(info, "manufacturer_data", None))
        at = getattr(info, "time", None)
        if ours is not None or is_holy_iot(getattr(info, "service_data", None), address):
            HOLY.add(str(address).upper())   # kept: the scan response that shows it is not in every advert
        if ours is not None or str(_COMPANY) in frames:
            _hear_every_receiver(hass, address)
        # Home Assistant keeps a strong receiver's advert for up to 15 min after it stops hearing
        # the collar (Leela asleep, 2026-11-28); a weaker receiver's newer frame is the latest.
        # Heard from every receiver, FRESH has the kept one's frames too, and only real frames.
        if (newer := FRESH.get(str(address).upper())) and (
                _SUBS.get(str(address).upper()) or not isinstance(at, (int, float)) or newer[1] > at):
            now, at = newer[0], newer[1]
            if ours is None:
                frames = {**frames, str(_COMPANY): now}
        else:
            now = frames.get(str(_COMPANY)) or byte_slot(ours)
        fresh = not isinstance(at, (int, float)) or now_mono - at <= SEEN_FRESH_S
        if now is not None and fresh:
            seen = seen | {now}
        if frames or seen:
            out[slug] = {"minors": {c: f[1] for c, f in frames.items()},
                         "age": round(now_mono - at, 1) if isinstance(at, (int, float)) else None}
            if seen:
                # The 0xFFFF frames the frame log heard change to since the last cycle, and the cached
                # one, so a burst between cycles shows (the cached one may be older than the cycle).
                out[slug]["seen"] = sorted({minor for _major, minor in seen})
                out[slug]["slots"] = [list(f) for f in sorted(seen)]
            if str(address).upper() in HOLY:
                out[slug]["holy"] = True
            if (peak := PEAK.get(str(address).upper())) and now_mono - peak[1] <= SEEN_FRESH_S:
                out[slug]["mg"] = peak[0]   # logged only
    return out


# Diagnostic: a line in config/sextant_collar_log (hourly files, kept 48 h) each time a collar's
# iBeacon minor changes, from a Bluetooth callback, so a Shake or Fall burst shorter than a cycle
# is still seen. The cycle fills COLLARS with Bermuda's devices.
# shortcut: no switch; remove it once the motion slots are understood.
COLLARS: dict = {}   # address (upper case) -> slug
SEEN: dict = {}      # address (upper case) -> (major, minor) frames heard since beacons_now last read it
LOG_DIRNAME = "sextant_collar_log"
LOG_HOURS = 48.0
_COMPANY = 0xFFFF   # Holy-IoT sends its iBeacon frames under 0xFFFF
SEEN_FRESH_S = 30.0  # the cached frame counts as heard this cycle only while its advert is this recent
FRESH: dict = {}     # address (upper case) -> ((major, minor), monotonic time) of its newest frame from any receiver
                     # (None for a byte_frame that tells no slot)
PEAK: dict = {}      # address (upper case) -> (mg, monotonic time): byte_peak of its newest packet from any receiver
HOLY: set = set()    # addresses (upper case) whose scan response has shown the Holy-IoT layout; never cleared,
                     # a fact about the MAC: a cycle without it read Leela's Shake as plain moving (2026-11-28)
_SUBS: dict = {}     # address (upper case) -> cancel, for the per-address callbacks below
_ON_ADVERT = [None]  # the frame log's callback for every receiver's adverts, while it runs


def _hear_every_receiver(hass, address) -> None:
    """Have the frame log hear a collar from every receiver, not only the one Home Assistant
    keeps (its change callbacks skip the others' adverts)."""
    address = str(address).upper()
    if _ON_ADVERT[0] is None or address in _SUBS:
        return
    from homeassistant.components import bluetooth
    if not hasattr(bluetooth, "async_register_advertisement_callback"):
        _SUBS[address] = None   # older Home Assistant: the kept advert is all there is
        return
    try:
        _SUBS[address] = bluetooth.async_register_advertisement_callback(hass, _ON_ADVERT[0], address)
    except Exception as e:  # noqa: BLE001 - tried again next cycle
        _LOGGER.debug("Collar %s heard through one receiver only for now: %s", address, e)


def watch(devices) -> None:
    """Point the frame log at Bermuda's tracked devices ({address: {"slug"}})."""
    COLLARS.clear()
    COLLARS.update({str(a).upper(): d["slug"] for a, d in (devices or {}).items() if (d or {}).get("slug")})
    for gone in SEEN.keys() - COLLARS.keys():
        del SEEN[gone]
    for gone in FRESH.keys() - COLLARS.keys():
        del FRESH[gone]
    for gone in PEAK.keys() - COLLARS.keys():
        del PEAK[gone]
    for gone in _SUBS.keys() - COLLARS.keys():
        if cancel := _SUBS.pop(gone):
            cancel()


def frame_row(info, last: dict, now: float):
    """The log row for an advert whose iBeacon frame differs from ``last`` (address -> (major, minor)),
    updating it; None for anything else. Every receiver's adverts come here, so a receiver a
    packet behind another can log a minor back and forth (see ``src``)."""
    address = str(info.address).upper()
    slug = COLLARS.get(address)
    frame = packet_frame(info)
    if slug is not None and is_holy_iot(getattr(info, "service_data", None), address):
        HOLY.add(address)   # often a scan response, which carries no frame (a byte_frame tag: beacons_now)
    if slug is None:
        return None
    if ((mg := byte_peak(_packet_data(info))) is not None and isinstance(heard := getattr(info, "time", None), (int, float))
            and heard >= PEAK.get(address, (None, heard))[1]):
        PEAK[address] = (mg, heard)
    if frame is None:
        # A byte_frame with no slot to tell is still the tag's newest word: its last slot is over.
        if (byte_frame(_packet_data(info)) is not None and isinstance(at := getattr(info, "time", None), (int, float))
                and at >= FRESH.get(address, (None, at))[1]):
            FRESH[address] = (None, at)
        return None
    SEEN.setdefault(address, set()).add(frame)
    if isinstance(at := getattr(info, "time", None), (int, float)) and at >= FRESH.get(address, (None, at))[1]:
        FRESH[address] = (frame, at)
    if last.get(address) == frame:
        return None
    was = last.get(address)
    row = {"t": round(now, 2), "e": slug, "major": frame[0], "minor": frame[1], "was": was and was[1], "was_major": was and was[0],
           "src": info.source, "rssi": info.rssi}
    last[address] = frame
    return row


def setup_frame_log(hass):
    """Start the collar frame log; returns the callable that stops it, or None without bluetooth.
    The change callback finds collars; once beacons_now has seen one, every receiver's adverts of it
    come through heard() instead, since the change callback skips the receivers HA doesn't keep."""
    try:
        from homeassistant.components import bluetooth
    except ImportError:
        return None
    from . import person_log as person_log_mod  # noqa: PLC0415
    last: dict = {}
    pending: list = []
    timer = [None]

    def flush(*_):
        # One write at a time: rows stay in order and two writers never prune the same file.
        timer[0] = None
        if pending:
            rows, pending[:] = list(pending), []
            hass.async_add_executor_job(person_log_mod.append, hass.config.path(LOG_DIRNAME), rows, LOG_HOURS)

    def heard(info):
        if (row := frame_row(info, last, time.time())) is not None:
            pending.append(row)
            if timer[0] is None:
                timer[0] = hass.loop.call_later(10, flush)

    def seen(info, _change):
        if not _SUBS.get(str(info.address).upper()):   # heard() already has every advert of those
            heard(info)

    try:
        unsub = bluetooth.async_register_callback(
            hass, seen, bluetooth.BluetoothCallbackMatcher(manufacturer_id=_COMPANY, connectable=False),
            bluetooth.BluetoothScanningMode.PASSIVE)
    except Exception as e:  # noqa: BLE001
        _LOGGER.warning("Collar frame log not started: %s", e)
        return None
    _ON_ADVERT[0] = heard

    def stop():
        unsub()
        _ON_ADVERT[0] = None
        for cancel in _SUBS.values():
            if cancel:
                cancel()
        _SUBS.clear()
        FRESH.clear()
        PEAK.clear()
        SEEN.clear()
        if timer[0]:
            timer[0].cancel()
        flush()
    return stop
