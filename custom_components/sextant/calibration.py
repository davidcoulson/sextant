"""What the core keeps of proxy calibration: matching Bermuda's scanners to the placed proxies, one round of the
ranges between them, and writing correction factors to the layout or into Bermuda.

The runs, the solve, its judging and auto mode live in the add-on Sextant Calibration, which gets the ranges
and hands back the factors through api.py. Each proxy advertises an iBeacon from the Bluetooth address its
scanner uses, so the other proxies range it; a proxy's factor multiplies every distance it reports
(update_receiver_radii), which in Bermuda's path-loss model is the same as an RSSI offset on that scanner.
"""

import asyncio
import logging
import math
import re
import time
from datetime import datetime, timezone

from homeassistant.util import slugify

from . import bermuda_source
from .const import INVALID_RANGE_M
from .storage import LAYOUT_LOCK, get_layout, get_layout_for_edit, get_layout_version, save_layout

_LOGGER = logging.getLogger(__name__)

DUMP_DEVICES_TIMEOUT_S = 10  # cap on a single bermuda.dump_devices call
STALE_ADVERT_SECS = 30  # ignore readings older than this within a sample round
# The range a solve is kept to, and so the factors an add-on may store (api.apply_corrections).
CORRECTION_MIN = 0.2
CORRECTION_MAX = 5.0


def _normalize(value):
    return str(value or "").strip().lower()


_SCANNER_TOKEN_RE = re.compile(r"^[0-9a-f]{5,12}$")


def _scanner_token(slug):
    """The trailing hardware id Bermuda embeds in a scanner slug: the hex group
    derived from the device's MAC, e.g. 'master_bedroom_esp32c5_f17464' ->
    'f17464'. This survives renames of the human-readable prefix, so it is a
    stable identity for a physical scanner. None when the slug has no hex tail.
    (__init__ imports it from here.)
    """
    if not slug:
        return None
    last = str(slug).rsplit("_", 1)[-1].lower()
    return last if _SCANNER_TOKEN_RE.match(last) else None


def _address_tail(address):
    """Last 3 bytes of a MAC as 6 hex chars, e.g. 'aa:bb:cc:4e:88:d8' -> '4e88d8'."""
    hexonly = re.sub(r"[^0-9a-f]", "", str(address or "").lower())
    return hexonly[-6:] if len(hexonly) >= 6 else None


def _token_matches_address(token, address):
    """Whether a slug's hardware token plausibly names this Bluetooth MAC.

    ESPHome derives device-name suffixes from the base/WiFi MAC while the
    scanner advertises from its Bluetooth MAC; ESP-IDF derives both from the
    base MAC as +0..+3 in the last octet, wrapping uint8 (0xfe -> 0x00, no
    carry). That offset is strictly one-way — a derived MAC is never BELOW
    the base the token came from — so use a directional modular window.
    Espressif allocates base MACs in blocks of 4, so a symmetric window would
    admit the previous same-batch chip (its BT MAC sits 2 BELOW a neighbor's
    base): different hardware, and the reason this must stay directional.
    """
    tail = _address_tail(address)
    if not token or not tail:
        return False
    tok = str(token).lower()[-6:]
    if len(tok) != 6:
        return False
    try:
        return tok[:4] == tail[:4] and (int(tail[4:6], 16) - int(tok[4:6], 16)) % 256 <= 3
    except ValueError:
        return False


async def _read_coords(hass):
    """The current layout as a fresh dict to mutate, or None if there is none.

    A deep copy from the store cache (never the live object) so the
    read-modify-write below can't leak a half-mutated layout to the tracking
    loop before the save lands.
    """
    return get_layout_for_edit(hass)


def _find_floor(coords, floor_name):
    for floor in coords.get("floor", []):
        if _normalize(floor.get("name")) == _normalize(floor_name):
            return floor
    return None


def _build_receiver_map(coords, floor_name=None) -> dict:
    """Map receiver slug -> position/scale/floor, for one floor or all floors."""
    receivers = {}
    for floor in coords.get("floor", []):
        if floor_name is not None and _normalize(floor.get("name")) != _normalize(floor_name):
            continue
        scale = floor.get("scale")
        if not scale:
            continue
        for receiver in floor.get("receivers", []):
            cords = receiver.get("cords") or {}
            # "calibrate": false keeps a proxy out of the pair fit entirely.
            # A radio whose distances are the wrong SHAPE - the laundry
            # tablet reads long up close and far too short across the room -
            # cannot be described by one multiplier, and letting the solver
            # try drags every other proxy's correction with it.
            if receiver.get("calibrate") is False:
                continue
            if receiver.get("entity_id") and cords.get("x") is not None and cords.get("y") is not None:
                uid = receiver.get("scanner_uid")
                height = receiver.get("height")
                address = receiver.get("address")
                receivers[str(receiver["entity_id"])] = {
                    # Scanner address: the placement's identity (see
                    # __init__._resolve_receiver_addresses); an exact match
                    # in _match_scanners, ahead of any name heuristics.
                    "address": address.lower() if isinstance(address, str) and address else None,
                    "x": float(cords["x"]),
                    "y": float(cords["y"]),
                    "scale": float(scale),
                    "floor": floor.get("name"),
                    # Hardware identity stored by a panel re-link (issue #64);
                    # lets calibration match the scanner after a rename.
                    "uid": uid if isinstance(uid, str) and uid else None,
                    # Mount height (m) set in the panel; makes the pair's
                    # ground-truth distance 3D (see _true_distance_m). The
                    # range guard also drops NaN/Infinity from a hand-edited
                    # file (NaN fails both comparisons), which would poison
                    # true_m and error out every solve on the floor.
                    "height": float(height)
                    if isinstance(height, (int, float)) and 0 <= height <= 10 else None,
                }
    return receivers


def _match_scanners(cal: dict, devices: dict) -> dict:
    """Map scanner MAC -> placed receiver slug (issue #63).

    Tier 1: slugify(current device name) == placed slug — names still in sync.
    Tier 2: hardware identity for placements no name matched: the stored
    scanner_uid (panel re-link, issue #64) or the MAC-derived hex tail in the
    placed slug, matched against a remaining device's name tail or Bluetooth
    MAC. Entity ids freeze at creation while device names follow renames, so
    tier 1 alone silently dropped renamed/moved probes from calibration —
    always the same ones, with tracking still fine. Only a UNIQUE candidate
    wins, so a rename can never quietly pair two different scanners.

    Placed slugs that matched anything are timestamped in cal["matched_placed"]
    so the report can tell "no matching scanner" apart from "matched but no
    adverts sampled".
    """
    scanners = []
    for dev in devices.values():
        if not isinstance(dev, dict) or dev.get("_is_scanner") is not True:
            continue
        address = str(dev.get("address") or "").lower()
        scanners.append((address, slugify(str(dev.get("name") or ""))))

    scanner_slug_by_mac = {}
    # Tier 0: the placement carries the scanner's address. Exact, and immune
    # to renames; a placement matched here is never re-guessed by name.
    by_address = {
        info["address"]: slug for slug, info in cal["receivers"].items()
        if info.get("address")
    }
    for address, _name_slug in scanners:
        if address in by_address:
            scanner_slug_by_mac[address] = by_address[address]
    for address, name_slug in scanners:
        if address in scanner_slug_by_mac:
            continue
        if name_slug in cal["receivers"] and name_slug not in scanner_slug_by_mac.values():
            scanner_slug_by_mac[address] = name_slug

    matched_slugs = set(scanner_slug_by_mac.values())
    # Tier-2 candidates: devices tier 1 didn't claim, excluding any whose
    # current name belongs to a placement on ANY floor — a manual run maps
    # only its own floor, so without the all-floors guard a name-synced
    # scanner placed elsewhere would look free here and could be captured
    # while a placement's true scanner happens to be offline.
    all_placed = cal.get("all_placed_slugs") or set(cal["receivers"])
    free_devs = [
        (a, n) for a, n in scanners
        if a not in scanner_slug_by_mac and n not in all_placed
    ]
    # Iterate to a fixpoint: consuming a device can turn a previously
    # ambiguous placement unique, and bpsdata receiver order must not decide
    # who gets matched.
    pending = [s for s in cal["receivers"] if s not in matched_slugs]
    progress = True
    while progress and pending:
        progress = False
        for slug in list(pending):
            token = cal["receivers"][slug].get("uid") or _scanner_token(slug)
            if not token:
                pending.remove(slug)
                continue
            candidates = {
                a for a, n in free_devs
                if _scanner_token(n) == token or _token_matches_address(token, a)
            }
            if len(candidates) == 1:
                address = candidates.pop()
                scanner_slug_by_mac[address] = slug
                matched_slugs.add(slug)
                free_devs = [(a, n) for a, n in free_devs if a != address]
                pending.remove(slug)
                progress = True

    # slug -> when it last matched. Timestamps (not a grow-only set) so an
    # unbounded auto window doesn't keep reporting "matched" for a placement
    # whose match broke long ago.
    matched = cal.get("matched_placed")
    if not isinstance(matched, dict):
        matched = {}
        cal["matched_placed"] = matched
    now = time.time()
    for slug in matched_slugs:
        matched[slug] = now
    return scanner_slug_by_mac


def _all_placed_slugs(coords) -> set:
    """Every placed receiver slug across ALL floors — tier-2 matching must not
    treat another floor's (or any placed) scanner as a free candidate."""
    slugs = set()
    for floor in coords.get("floor", []):
        for receiver in floor.get("receivers", []):
            eid = receiver.get("entity_id")
            if isinstance(eid, str) and eid:
                slugs.add(eid)
    return slugs


def _ingest_dump(cal: dict, devices: dict) -> None:
    """Extract fresh probe-to-probe raw distances from a dump_devices payload."""
    if not isinstance(devices, dict):
        return

    # Scanner MAC -> receiver slug, restricted to receivers on this floor.
    scanner_slug_by_mac = _match_scanners(cal, devices)

    # Monotonic "now": the freshest advert stamp in the payload.
    newest = 0.0
    for dev in devices.values():
        adverts = dev.get("adverts") if isinstance(dev, dict) else None
        if not isinstance(adverts, dict):
            continue
        for advert in adverts.values():
            stamp = advert.get("stamp") if isinstance(advert, dict) else None
            if isinstance(stamp, (int, float)) and stamp > newest:
                newest = stamp

    # The beacon advertises from the scanner's own MAC, so the transmitter's
    # measurements live on the scanner devices themselves.
    for dev in devices.values():
        if not isinstance(dev, dict) or dev.get("_is_scanner") is not True:
            continue
        tx_slug = scanner_slug_by_mac.get(str(dev.get("address") or "").lower())
        if tx_slug is None:
            continue
        adverts = dev.get("adverts")
        if not isinstance(adverts, dict):
            continue
        for advert in adverts.values():
            if not isinstance(advert, dict):
                continue
            rx_slug = scanner_slug_by_mac.get(str(advert.get("scanner_address") or "").lower())
            if rx_slug is None or rx_slug == tx_slug:
                continue
            stamp = advert.get("stamp")
            if not isinstance(stamp, (int, float)) or newest - stamp > STALE_ADVERT_SECS:
                continue
            distance = advert.get("rssi_distance_raw")
            if not isinstance(distance, (int, float)) or not math.isfinite(distance) or distance < INVALID_RANGE_M:
                continue
            cal["samples"].setdefault(f"{tx_slug}|{rx_slug}", []).append(float(distance))


def _scanner_devices_from_directory(directory) -> dict:
    """The scanner half of a dump_devices payload, built from Bermuda's scanner
    directory, so _match_scanners serves both sample sources unchanged."""
    devices = {}
    for address, info in (directory or {}).items():
        if not address or not isinstance(info, dict):
            continue
        address = str(address).lower()
        devices[address] = {
            "_is_scanner": True,
            "address": address,
            "name": info.get("name") or info.get("slug") or "",
        }
    return devices


def _ingest_ranging(cal: dict, ranging, directory) -> None:
    """Extract probe-to-probe raw distances from the fork's scanner-ranging table.

    The same samples _ingest_dump takes from a dump_devices payload, without
    Bermuda serialising every device it knows first: the table holds only
    how each scanner hears the other scanners, which is all calibration ever
    read from a dump. Ages are relative to now (the dump path measures them
    against the newest stamp in the payload); with fresh data the two agree.
    """
    if not isinstance(ranging, dict) or not isinstance(ranging.get("scanners"), dict):
        return
    scanner_slug_by_mac = _match_scanners(cal, _scanner_devices_from_directory(directory))
    for tx_address, heard_by in ranging["scanners"].items():
        tx_slug = scanner_slug_by_mac.get(str(tx_address or "").lower())
        if tx_slug is None or not isinstance(heard_by, dict):
            continue
        for rx_address, reading in heard_by.items():
            rx_slug = scanner_slug_by_mac.get(str(rx_address or "").lower())
            if rx_slug is None or rx_slug == tx_slug or not isinstance(reading, dict):
                continue
            age = reading.get("age")
            if isinstance(age, (int, float)) and age > STALE_ADVERT_SECS:
                continue
            distance = reading.get("distance_raw")
            if not isinstance(distance, (int, float)) or not math.isfinite(distance) or distance < INVALID_RANGE_M:
                continue
            cal["samples"].setdefault(f"{tx_slug}|{rx_slug}", []).append(float(distance))


def _true_distance_m(cal: dict, slug_a: str, slug_b: str):
    a = cal["receivers"].get(slug_a)
    b = cal["receivers"].get(slug_b)
    if not a or not b or _normalize(a["floor"]) != _normalize(b["floor"]) or not a["scale"]:
        return None
    horizontal = math.hypot(a["x"] - b["x"], a["y"] - b["y"]) / a["scale"]
    # Known mount heights make the truth 3D: the probes' adverts travel the
    # slant path, so judging them against the flat map distance reads pure
    # geometry as RSSI bias — a 0.3 m vs 2.2 m pair 3 m apart on the map is
    # really 3.55 m apart, an 18% phantom error the fit would otherwise bake
    # into that receiver's correction. Applied only when BOTH heights are set;
    # a lone height says nothing about the pair's geometry.
    if a.get("height") is not None and b.get("height") is not None:
        return math.hypot(horizontal, a["height"] - b["height"])
    return horizontal


async def _dump_devices(hass) -> dict:
    # Bounded so a hung/slow Bermuda service can't stall the sampling loop
    # indefinitely; the caller counts a timeout as a normal sampling failure.
    response = await asyncio.wait_for(
        hass.services.async_call(
            "bermuda",
            "dump_devices",
            {"configured_devices": True},
            blocking=True,
            return_response=True,
        ),
        timeout=DUMP_DEVICES_TIMEOUT_S,
    )
    return response or {}


async def _collect_samples(hass, cal: dict) -> str:
    """One round of proxy-to-proxy distances into the window; the source used.

    The Bermuda fork's scanner-ranging table comes first: it is read from the
    scanner objects in place, a few hundred KB for a house-sized install.
    Stock Bermuda falls back to the dump_devices service, which serialises
    every configured device with all of its adverts on the event loop
    (several MB, a good part of a second, every round).
    """
    ranging = bermuda_source.async_get_scanner_ranging(hass, max_age=STALE_ADVERT_SECS)
    if ranging is not None:
        directory = bermuda_source.async_get_scanner_directory(hass)
        if directory is not None:
            _ingest_ranging(cal, ranging, directory)
            return "ranging"
    _ingest_dump(cal, await _dump_devices(hass))
    return "dump"


async def collect_round(hass) -> dict:
    """One round over every floor, into a window of its own: {"source": "ranging" | "dump",
    "pairs": {"tx|rx": [metres, ...]}, "matched": [slug, ...]}. Raises what the dump raises."""
    layout = get_layout(hass)
    if not isinstance(layout, dict):   # a fresh install's is an empty list
        layout = {}
    cal = {"receivers": _build_receiver_map(layout), "all_placed_slugs": _all_placed_slugs(layout),
           "samples": {}, "matched_placed": {}}
    source = await _collect_samples(hass, cal)
    return {"source": source, "pairs": cal["samples"], "matched": sorted(cal["matched_placed"])}


def _take_out_corrections(floor: dict, reason: str, selftest: dict | None, at: str) -> dict[str, float]:
    """Remove a floor's corrections and stamp it with what they were. The caller holds the lock and saves."""
    # Kept with the layout (and its snapshots): why they went, and what
    # they were, so a removal can be explained and undone afterwards.
    # Not a proxy taken out of calibration: its correction is the user's.
    removed = {str(r.get("entity_id")): r.pop("correction") for r in floor.get("receivers", [])
               if "correction" in r and r.get("calibrate") is not False}
    floor["calibration"] = {**(floor.get("calibration") or {}), "applied_at": at, "auto": True, "reverted": True,
                            "reason": reason, "selftest": selftest, "removed": removed}
    return removed


PATH_LOSS_EXPONENT_DEFAULT = 3.0  # Bermuda's default attenuation, if it does not report one
APPLY_MIN_DB = 0.5  # smallest offset change worth writing into Bermuda


def _calibration_target(coords) -> str:
    """"sextant" (multiplier in the layout) or "bermuda" (rssi offset in Bermuda)."""
    tuning = coords.get("tuning") if isinstance(coords, dict) else None
    target = tuning.get("calibration_target") if isinstance(tuning, dict) else None
    if target == "bps":  # layouts saved before the rename
        target = "sextant"
    return target if target in ("sextant", "bermuda") else "sextant"


def _push_corrections_to_bermuda(hass, coords, floor, result) -> tuple[dict, set]:
    """Write one floor's solved corrections into Bermuda as rssi offsets.

    A per-receiver distance multiplier ``c`` is exactly an rssi offset of
    ``-10 * attenuation * log10(c)`` dB on the receiving scanner in Bermuda's
    path-loss model, so the correction moves into Bermuda without changing
    what the solver fitted. Offsets ACCUMULATE: the samples the next solve
    sees already carry the offsets written now, so that solve fits the
    residual, and the residual is added to what is there. Bermuda's own value
    before Sextant first touched a scanner is remembered per address
    (``bermuda_offset_base`` in the layout) so reset can restore it.

    Returns the number of scanners written. Raises ValueError when the
    Bermuda build cannot do this, so the caller can say why nothing changed.
    """
    info = bermuda_source.async_get_rssi_offsets(hass)
    slug_to_addr = bermuda_source.async_get_scanner_addresses_by_slug(hass)
    if info is None or slug_to_addr is None:
        raise ValueError(
            "This Bermuda build has no rssi_offsets API; set calibration_target to sextant "
            "(sextant.set_tuning) or update Bermuda."
        )
    attenuation = info.get("attenuation")
    if not isinstance(attenuation, (int, float)) or attenuation <= 0:
        attenuation = PATH_LOSS_EXPONENT_DEFAULT
    current = {str(k).lower(): float(v) for k, v in (info.get("offsets") or {}).items()}
    base = coords.setdefault("bermuda_offset_base", {})
    updates = {}
    pushed = set()
    for receiver in floor.get("receivers", []):
        if receiver.get("calibrate") is False:
            continue
        slug = str(receiver.get("entity_id") or "")
        correction = result["receivers"].get(slug)
        address = slug_to_addr.get(slug)
        if not address or not isinstance(correction, (int, float)) or correction <= 0:
            continue
        address = str(address).lower()
        delta_db = -10.0 * float(attenuation) * math.log10(float(correction))
        if abs(delta_db) < APPLY_MIN_DB:
            continue
        old = current.get(address, 0.0)
        base.setdefault(address, old)
        updates[address] = round(old + delta_db, 1)
        pushed.add(slug)
    return updates, pushed


def _commit_bermuda_offsets(hass, updates: dict) -> None:
    """Write planned offsets to Bermuda. Called AFTER the layout carrying
    their baseline is saved, so reset can always find the values to restore.

    The ranges these proxies heard before predate the new offsets: whoever holds a window of them starts those
    over (the names go back to the caller of _write_floor_corrections), or the next solve adds the same again."""
    if updates and bermuda_source.async_set_rssi_offsets(hass, updates) is None:
        # The API went between the plan and here. What Bermuda had is in the layout, and is what it still has.
        raise ValueError("Bermuda did not take the offsets: its rssi_offsets API is gone. The layout is saved, with this "
                         "floor's factors taken out and what Bermuda had before kept, but no offset reached Bermuda. "
                         "When the API is back, solve again and apply that result.")


async def _write_floor_corrections(hass, coords, floor, result, *, auto: bool) -> tuple[int, list[str]]:
    """Apply a solve result to one floor, per calibration_target, and save the
    layout. Returns the number of receivers (or Bermuda scanners) updated, and
    the slugs whose offsets in Bermuda changed."""
    target = _calibration_target(coords)
    pushed = set()
    if target == "bermuda":
        updates, pushed = _push_corrections_to_bermuda(hass, coords, floor, result)
        updated = len(updates)
        # The correction now lives in Bermuda's distances; a multiplier here
        # would apply it twice. Except on a proxy taken out of calibration:
        # nothing was pushed for it, and its multiplier is the user's own.
        for receiver in floor.get("receivers", []):
            if receiver.get("calibrate") is not False:
                receiver.pop("correction", None)
    else:
        updated = 0
        for receiver in floor.get("receivers", []):
            if receiver.get("calibrate") is False:
                continue           # its correction is the user's, not ours
            correction = result["receivers"].get(str(receiver.get("entity_id")))
            if correction is not None:
                receiver["correction"] = correction
                updated += 1
    floor["calibration"] = {
        "applied_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "auto": auto,
        "target": target,
        "pairs_used": result["pairs_used"],
        "error_factor_before": result["error_factor_before"],
        "error_factor_after": result["error_factor_after"],
    }
    # Saved before Bermuda is touched: a push whose baseline never reached
    # disk (auto turned off mid-loop, a later step raising) left offsets in
    # Bermuda that reset could no longer undo.
    await save_layout(hass, coords)
    if target == "bermuda":
        _commit_bermuda_offsets(hass, updates)
    return updated, sorted(pushed)


async def reset_corrections(hass, floor_name: str) -> int:
    """Remove a floor's corrections, the offsets Sextant wrote into Bermuda too: how many."""
    async with LAYOUT_LOCK:
        coords = await _read_coords(hass)
        if not coords:
            raise ValueError("No Sextant data saved.")
        floor = _find_floor(coords, floor_name)
        if floor is None:
            raise ValueError(f'No floor named "{floor_name}".')

        removed = 0
        for receiver in floor.get("receivers", []):
            if receiver.pop("correction", None) is not None:
                removed += 1
        # Offsets Sextant wrote into Bermuda for this floor's scanners go back to
        # what Bermuda had before Sextant first touched them (whatever the target
        # is set to now).
        base = coords.get("bermuda_offset_base")
        slug_to_addr = bermuda_source.async_get_scanner_addresses_by_slug(hass) or {}
        in_bermuda = False
        if isinstance(base, dict) and base:
            addresses = (str(slug_to_addr.get(str(r.get("entity_id") or "")) or "").lower() for r in floor.get("receivers", []))
            restore = {address: base[address] for address in addresses if address in base}
            if restore and bermuda_source.async_set_rssi_offsets(hass, restore) is None:
                # Not forgotten: the offsets Sextant wrote are still in Bermuda, and only these say what to go back to.
                in_bermuda = True
                _LOGGER.warning("This Bermuda could not take back the offsets Sextant wrote for %d proxies on %s. What they "
                                "were before is kept: reset again with a Bermuda that has the rssi_offsets API",
                                len(restore), floor.get("name"))
            else:
                for address in restore:
                    del base[address]
                removed += len(restore)
            if not base:
                coords.pop("bermuda_offset_base", None)
        if not in_bermuda:
            floor.pop("calibration", None)

        await save_layout(hass, coords)
        return removed


async def revert_floor_corrections(hass, floor_name: str, reason: str, selftest: dict | None,
                                   if_version: int | None = None) -> dict[str, float]:
    """Take out the corrections auto wrote on one floor and save. Returns what was removed: nothing, and nothing is
    written, when the layout is no longer ``if_version`` or the floor's corrections are not auto's to take out.
    ``selftest`` is kept as it is: the caller's own copy."""
    async with LAYOUT_LOCK:
        if if_version is not None and if_version != get_layout_version(hass):
            return {}
        coords = await _read_coords(hass)
        if not coords:
            raise ValueError("No Sextant data saved.")
        floor = _find_floor(coords, floor_name)
        if floor is None:
            raise ValueError(f'No floor named "{floor_name}".')

        stamp = floor.get("calibration") or {}
        if stamp.get("auto") is not True or stamp.get("reverted"):
            return {}   # set by hand since, or taken out already
        removed = _take_out_corrections(floor, reason, selftest, datetime.now(timezone.utc).isoformat(timespec="seconds"))
        await save_layout(hass, coords)
        _LOGGER.warning("Auto-calibration removed its %d corrections on %s: %s", len(removed), floor.get("name"), reason)
        return dict(removed)   # the stamp keeps the other one
