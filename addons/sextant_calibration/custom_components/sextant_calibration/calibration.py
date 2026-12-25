"""Proxy auto-calibration from probe-to-probe BLE measurements.

Each ESPHome probe advertises an iBeacon from the same Bluetooth MAC its
scanner uses, so every sibling probe ranges it and Bermuda accumulates the
measurements on the scanner's own device — for all devices, tracked or not.
Sextant reads them there, a round at a time (proxy_ranges in its api.py).

Combined with the receivers' known positions on the floor plan (and the
floor's pixels-per-meter scale) this yields a measured-vs-true matrix over
receiver pairs. A robust least-squares fit decomposes the log-space error
into a receive-side bias per receiver (rx) and a transmit-side bias per
beacon (tx):

    log10(measured_ij / true_ij) ~= rx_j + tx_i

The per-receiver correction factor 10^(-rx_j) multiplies every distance that
receiver reports. Because Bermuda's distance model is exponential in RSSI, a
multiplicative distance factor is exactly equivalent to an additive per-
scanner RSSI offset, so nothing is lost by correcting in distance space.
Corrections are normalized to a geometric mean of 1: they encode only how
receivers differ from each other. A bias shared by the whole fleet is
dominated by the beacons' TX power, which says nothing about the phones and
watches actually being tracked — applying it would uniformly rescale every
thing distance and shift all positions (learned the hard way: zones all went
"unknown" the moment the first corrections landed).
"""
import asyncio
import logging
import math
import time
from array import array
from datetime import datetime, timezone

import numpy as np
from homeassistant.helpers.storage import Store

from . import core
from .const import DOMAIN, STORE_KEY
from .solver_numpy import least_squares_bounded

_LOGGER = logging.getLogger(__name__)

SAMPLE_INTERVAL = 10  # seconds between sample rounds (manual run)
DEFAULT_DURATION = 600  # seconds of sampling (manual run)
MIN_DURATION = 60
MAX_DURATION = 3600
MAX_CONSECUTIVE_FAILURES = 6
AUTO_SAMPLE_INTERVAL = 30  # seconds between sample rounds in continuous mode
# On stock Bermuda the samples come from its dump_devices service, which
# serialises every configured device on the event loop (several MB, a good
# part of a second) - work Sextant cannot move off the loop. Those rounds are
# spaced this many times further apart; the solve needs the spread over the
# window, not the count.
DUMP_INTERVAL_FACTOR = 4
AUTO_SOLVE_INTERVAL = 900  # seconds between re-solves in continuous mode
AUTO_MIN_WINDOW = 300  # seconds of data before the first auto solve
APPLY_EPSILON = 0.01  # relative correction change worth persisting
SAMPLES_MAXLEN = 720  # rolling window per pair (6 h at the auto interval)
STATE_SAMPLES_PER_PAIR = 100  # samples persisted per pair (a solve needs 5; 100 is 50 min)
STATE_MAX_AGE = SAMPLES_MAXLEN * AUTO_SAMPLE_INTERVAL  # drop older windows
MIN_SAMPLES_PER_PAIR = 5
MIN_TRUE_DISTANCE_M = 0.3  # closer pairs carry no path-loss information
MIN_PAIRS = 4
CORRECTION_MIN = 0.2
CORRECTION_MAX = 5.0
GAUGE_WEIGHT = 10.0
DIFF_WEIGHT = 2.0  # direction-difference equations are wall-free; trust them
# Asymmetric loss on absolute equations: walls only lengthen measurements, so
# a measurement above prediction is cheap to leave unexplained (positive
# side), while below prediction is physically impossible and expensive.
POS_SCALE = 0.12  # log10 units before wall-side residuals stop growing much
NEG_SLOPE = 3.0
NEG_SCALE = 0.4


class SampleWindow:
    """A bounded window of raw distances as a packed array of doubles.

    A deque of Python floats costs about 32 bytes a sample (the float object
    plus the deque's pointer to it); a packed double costs 8. A house-sized
    install holds a few thousand pairs, so at the 720-sample cap that is a
    16 MB window instead of 64 MB. It behaves like the deque it replaced for
    everything the module does with one: append, len, iterate, slice,
    list(). Trimming moves at most a few KB per append.
    """

    __slots__ = ("_buf", "maxlen")

    def __init__(self, values=(), maxlen=SAMPLES_MAXLEN):
        self.maxlen = int(maxlen)
        self._buf = array("d", values)
        self._trim()

    def _trim(self):
        excess = len(self._buf) - self.maxlen
        if excess > 0:
            del self._buf[:excess]

    def append(self, value):
        self._buf.append(float(value))
        self._trim()

    def __len__(self):
        return len(self._buf)

    def __iter__(self):
        return iter(self._buf)

    def __getitem__(self, index):
        return self._buf[index]

    def __repr__(self):
        return f"SampleWindow({list(self._buf)!r}, maxlen={self.maxlen})"


def _normalize(value):
    return str(value or "").strip().lower()


def get_state(hass) -> dict:
    return hass.data.setdefault(
        DOMAIN,
        {
            "state": "idle",  # idle | sampling | done | error
            "mode": "off",  # off | manual | auto
            "floor": None,  # manual runs are floor-scoped
            "started_at": None,
            "ends_at": None,
            "duration": None,
            "samples": {},  # "tx|rx" -> SampleWindow of raw distances (meters)
            "receivers": {},  # slug -> {"x", "y", "scale", "floor", "height"}
            "results": {},  # floor name -> latest solve result
            "applied": {},  # floor name -> corrections last written to disk
            "last_solved_at": None,
            "auto_decisions": {},  # floor name -> what the last auto solve did and why
            "error": None,
            "task": None,
        },
    )


def _api(hass):
    """Sextant's interface for an action, which cannot do without it."""
    api = core(hass)
    if api is None:
        raise ValueError("Sextant is not running. Try again in a moment.")
    return api


def _store(hass) -> Store:
    # One for good, as its lock keeps overlapping saves in order. Not in the state, which goes at an unload.
    key = f"{DOMAIN}_store"
    if key not in hass.data:
        hass.data[key] = Store(hass, 1, STORE_KEY)
    return hass.data[key]


def admit(hass, cal: dict) -> None:
    """Refuse an action before it does anything: the state is closed until setup has finished, and for good once an
    unload or a stop has begun. Nor is a state acted on that is no longer the one in use."""
    if hass.data.get(DOMAIN) is not cal or cal.get("closed"):
        raise ValueError("Calibration is starting or stopping. Nothing was done.")


def _lock(cal: dict) -> asyncio.Lock:
    """One action at a time: it decides the mode, stores the auto flag and changes the run alone, and a shutdown
    waits for the one that was let in before it."""
    return cal.setdefault("lock", asyncio.Lock())


def _next_run(cal: dict) -> int:
    """A new run or solve has begun: a solve still at work from before it publishes nothing."""
    cal["epoch"] = cal.get("epoch", 0) + 1
    return cal["epoch"]


def _solved(cal: dict, result: dict, version: int | None) -> None:
    """Show a solve's result. It can be applied once, to the layout version it was solved for; None: only shown."""
    floor = result["floor"]
    cal["results"][floor] = result
    cal["last_solved_at"] = result["solved_at"]
    cal.setdefault("appliable", {}).pop(floor, None)
    if version:
        cal["appliable"][floor] = version


def window(hass) -> dict[str, list[float]]:
    """The samples as copies, for the core's range_window_source."""
    return {pair: list(values) for pair, values in get_state(hass)["samples"].items()}


async def save(hass, held: dict | None = None) -> None:
    """Persist the latest solves and the sample window across restarts.

    The applied corrections live in the layout and always survive; this file
    only keeps the panel's matrix and the rolling window warm so a reboot does
    not blank the display and restart the window from zero.

    ``held`` is the state the caller took before it waited: nothing is written when another has come since.
    """
    cal = hass.data.get(DOMAIN)
    # Never a new, empty one over the saved window.
    if cal is None or (held is not None and cal is not held):
        return
    # Copies, taken together here on the event loop: the state goes on changing while this waits. Only the tails are
    # copied here (milliseconds); rounding every reading took 0.4 s for 118 proxies, so that is done off the loop.
    frozen = {
        "saved_at": time.time(),
        "results": {floor: dict(result) for floor, result in cal["results"].items()},
        "applied": {floor: dict(factors) for floor, factors in cal["applied"].items()},
        "samples": {key: values[-STATE_SAMPLES_PER_PAIR:] for key, values in cal["samples"].items()},
    }
    store = _store(hass)
    mine = store.asked = getattr(store, "asked", 0) + 1
    try:
        payload = await hass.async_add_executor_job(_payload, frozen)
        if store.asked == mine:   # else a later save holds a newer state, and this thread was only the slower one
            await store.async_save(payload)
    except Exception as e:
        _LOGGER.warning("Could not persist calibration state: %s", e)


def _payload(frozen: dict) -> dict:
    """What save() writes, from its copies; run in an executor."""
    # To the millimetre: the readings are RSSI-derived and good to decimetres
    # at best, and 17-digit floats made this file 5 MB for a 58-proxy house.
    return {**frozen, "samples": {key: [round(v, 3) for v in values] for key, values in frozen["samples"].items()}}


async def restore(hass) -> None:
    """Reload the persisted solves and sample window at startup, the core's own if it saved last."""
    cal = get_state(hass)
    if cal["mode"] != "off":
        return
    try:
        payload = await _store(hass).async_load()
    except Exception as e:
        _LOGGER.warning("Could not load calibration state; starting cold: %s", e)
        return
    if not isinstance(payload, dict):
        return  # first run, or nothing persisted: start cold

    if isinstance(payload.get("results"), dict):
        cal["results"] = payload["results"]
    if isinstance(payload.get("applied"), dict):
        cal["applied"] = payload["applied"]

    saved_at = payload.get("saved_at")
    fresh = isinstance(saved_at, (int, float)) and time.time() - saved_at <= STATE_MAX_AGE
    if fresh and isinstance(payload.get("samples"), dict):
        for key, values in payload["samples"].items():
            if isinstance(values, list):
                cal["samples"][key] = SampleWindow(
                    float(v) for v in values if isinstance(v, (int, float))
                )
    _LOGGER.info(
        "Restored calibration state (%d floor results, %d sample pairs%s)",
        len(cal["results"]),
        len(cal["samples"]),
        "" if fresh else ", window too old — dropped",
    )


def receiver_map(proxies: dict, floor: str | None = None) -> dict[str, dict]:
    """Slug -> position/scale/floor/height from the core's proxies(), for one floor or all floors.

    One with "calibrate" false stays out of the pair fit entirely: a radio whose distances are the wrong SHAPE
    cannot be described by one multiplier, and letting the solver try drags every other proxy's correction with it.
    """
    return {
        slug: {"x": proxy["x"], "y": proxy["y"], "scale": info["scale"], "floor": name, "height": proxy["height"]}
        for name, info in proxies["floors"].items()
        if info["scale"] and (floor is None or _normalize(name) == _normalize(floor))
        for slug, proxy in info["proxies"].items()
        if proxy["calibrate"] and proxy["x"] is not None and proxy["y"] is not None
    }


async def round_once(hass, cal: dict) -> str | None:
    """One round of proxy-to-proxy distances into the window; the source used, or None while the core is away."""
    api = core(hass)
    if api is None:
        return None
    try:
        ranges = await api.proxy_ranges()
    except Exception:
        # Only the dump can fail: retried at the dump's slower pace too.
        cal["sample_attempt"] = "dump"
        raise
    receivers = cal["receivers"]
    for pair, distances in ranges["pairs"].items():
        tx, rx = pair.split("|", 1)
        if tx in receivers and rx in receivers:
            samples = cal["samples"].setdefault(pair, SampleWindow())
            for distance in distances:
                samples.append(distance)
    now = time.time()
    cal.setdefault("matched_placed", {}).update({slug: now for slug in ranges["matched"] if slug in receivers})
    cal["sample_attempt"] = cal["sample_source"] = ranges["source"]
    return ranges["source"]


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


def solve_snapshot(cal: dict) -> dict:
    """A private copy of everything solve() reads, taken ON the event loop.

    solve() is handed to an executor (it is the single longest blocking call in
    the integration - tens of milliseconds on a desktop, hundreds on a Pi-class
    box, per floor). But cal["samples"] is a dict of windows the ingest path
    appends to on the loop, so iterating it off-thread races that ingest: a new
    pair key raises "dictionary changed size during iteration", and a window
    growing under np.median silently returns a median of a moving set. Copying
    the two structures it reads is cheap next to the solve and removes the race
    entirely - the same discipline run_selftest already uses.
    """
    return {
        "samples": {k: list(v) for k, v in (cal.get("samples") or {}).items()},
        "receivers": dict(cal.get("receivers") or {}),
    }


async def async_solve(hass, cal: dict, floor_name: str, snap=None):
    """solve() off the event loop, against a snapshot taken on it (or ``snap``)."""
    snap = snap or solve_snapshot(cal)
    return await hass.async_add_executor_job(solve, snap, floor_name)


HOLDOUT_SHARE = 3  # the newest 1/HOLDOUT_SHARE of each pair's window judges the fit
# Readings dropped between the two sides: an advert that stops refreshing is
# re-read for up to 30 s (the core's STALE_ADVERT_SECS), three rounds of a timed run.
HOLDOUT_GAP = 3


def split_holdout(samples: dict) -> tuple[dict, dict]:
    """(fit, judge) from a snapshot's {"tx|rx": [distances]}, oldest first.

    A fit judged on the readings it was fitted to always looks better than it
    is, so the newest third of each pair's window is kept out of the fit and
    the verdict is taken on it alone. A pair too short to split (fewer than
    two solves' worth and the gap) goes to both, as before.
    """
    fit, judge = {}, {}
    for key, values in samples.items():
        held = max(MIN_SAMPLES_PER_PAIR, len(values) // HOLDOUT_SHARE)
        if len(values) - held - HOLDOUT_GAP < MIN_SAMPLES_PER_PAIR:
            fit[key] = judge[key] = values
        else:
            fit[key], judge[key] = values[:-(held + HOLDOUT_GAP)], values[-held:]
    return fit, judge


async def _solve_judged(hass, cal: dict, floor_name: str):
    """(result, judge samples): a solve fitted on the older readings, and the
    newer ones it never saw for the self-test (see split_holdout)."""
    snap = solve_snapshot(cal)
    fit, held = split_holdout(snap["samples"])
    result = await async_solve(hass, cal, floor_name, {**snap, "samples": fit})
    return result, held


def solve(cal: dict, floor_name: str):
    """Fit per-receiver corrections for one floor from the collected samples.

    Returns a result dict, or raises ValueError when there is not enough data.
    """
    pairs = []  # (tx_slug, rx_slug, true_m, measured_m, n_samples)
    for key, values in cal["samples"].items():
        if len(values) < MIN_SAMPLES_PER_PAIR:
            continue
        tx_slug, rx_slug = key.split("|", 1)
        tx_info = cal["receivers"].get(tx_slug)
        if not tx_info or _normalize(tx_info["floor"]) != _normalize(floor_name):
            continue
        true_m = _true_distance_m(cal, tx_slug, rx_slug)
        if true_m is None or true_m < MIN_TRUE_DISTANCE_M:
            continue
        measured = float(np.median(values))
        if measured <= 0:
            continue
        pairs.append((tx_slug, rx_slug, true_m, measured, len(values)))

    # Placed receivers absent from the matrix, split by cause so the report
    # can say WHY (issue #63): never matched to any Bermuda scanner (identity
    # drift — a rename left the device name out of sync with the frozen
    # entity-id slug) vs matched but no usable adverts (not beaconing, or too
    # few/too-close samples). Computed BEFORE the too-few-pairs gate so the
    # strongest mismatch case (so few matches the solve can't even run) still
    # names its culprits. "Matched" counts only recent matches, so a match
    # that broke mid-window ages out instead of masking the drift.
    participating = {p[0] for p in pairs} | {p[1] for p in pairs}
    matched = cal.get("matched_placed")
    if not isinstance(matched, dict):
        matched = {}
    cutoff = time.time() - STATE_MAX_AGE
    matched_fresh = {
        s for s, ts in matched.items() if isinstance(ts, (int, float)) and ts >= cutoff
    }
    placed_on_floor = sorted(
        s for s, r in cal["receivers"].items()
        if _normalize(r["floor"]) == _normalize(floor_name)
    )
    missing_unmatched = [s for s in placed_on_floor if s not in participating and s not in matched_fresh]
    missing_no_data = [s for s in placed_on_floor if s not in participating and s in matched_fresh]

    if len(pairs) < MIN_PAIRS:
        hint = ""
        if missing_unmatched:
            hint = (
                " Placed proxies with no matching Bermuda scanner (renamed device?): "
                + ", ".join(missing_unmatched) + "."
            )
        raise ValueError(
            f"Only {len(pairs)} usable proxy pairs (need at least {MIN_PAIRS}). "
            "Sample longer, or check that the probes are advertising their iBeacon."
            + hint
        )

    participants = sorted({p[0] for p in pairs} | {p[1] for p in pairs})
    index = {slug: i for i, slug in enumerate(participants)}
    n = len(participants)

    y = np.array([math.log10(p[3] / p[2]) for p in pairs])
    # Distant pairs cross more walls; the exponential model amplifies their
    # error, so weight them down.
    weights = np.array([1.0 / (1.0 + p[2]) for p in pairs])
    tx_idx = np.array([index[p[0]] for p in pairs])
    rx_idx = np.array([index[p[1]] for p in pairs])

    # Wall attenuation is a property of the PATH, so it cancels exactly in
    # the difference between the two directions of a pair:
    #   y_ab - y_ba = (rx_b + tx_a) - (rx_a + tx_b)
    # These wall-free equations pin the receivers' relative biases.
    by_key = {(p[0], p[1]): k for k, p in enumerate(pairs)}
    diff_rows = []
    for (a, b), k_ab in by_key.items():
        k_ba = by_key.get((b, a))
        if k_ba is not None and a < b:
            diff_rows.append((k_ab, k_ba))
    diff_ab = np.array([d[0] for d in diff_rows], dtype=int)
    diff_ba = np.array([d[1] for d in diff_rows], dtype=int)

    def residuals(x):
        rx = x[:n]
        tx = x[n:]
        # Absolute equations, asymmetric: e > 0 means the pair measures long,
        # which a wall explains — compress it so walls stay cheap. e < 0 is
        # physically impossible (walls cannot shorten a path), so it stays
        # expensive; the node biases end up tracking each node's cleanest
        # (line-of-sight) paths instead of averaging its walls in.
        e = y - (rx[rx_idx] + tx[tx_idx])
        e_pos = np.clip(e, 0.0, None)
        e_neg = np.clip(-e, 0.0, None)
        res = (
            POS_SCALE * np.log1p(e_pos / POS_SCALE)
            - NEG_SLOPE * NEG_SCALE * np.log1p(e_neg / NEG_SCALE)
        ) * weights
        if len(diff_rows):
            pred_diff = (rx[rx_idx[diff_ab]] + tx[tx_idx[diff_ab]]) - (rx[rx_idx[diff_ba]] + tx[tx_idx[diff_ba]])
            meas_diff = y[diff_ab] - y[diff_ba]
            res = np.append(res, DIFF_WEIGHT * (pred_diff - meas_diff))
        return np.append(res, GAUGE_WEIGHT * np.mean(tx))

    # Pure numpy (solver_numpy): the same bounded Levenberg-Marquardt descent
    # the trilateration uses, with a linear loss and a forward-difference
    # Jacobian - exactly what the scipy call here used to do, without the
    # dependency.
    fit = least_squares_bounded(
        residuals,
        np.zeros(2 * n),
        bounds=(-1.0, 1.0),  # each side capped at a 10x factor
    )
    rx = fit.x[:n]
    tx = fit.x[n:]

    # Corrections must encode RELATIVE receiver differences only. Any bias
    # shared by the whole fleet — typically the beacons' TX power differing
    # from the ref_power Bermuda's thing calibration assumes — would rescale
    # every thing distance at once and shift all trilaterated positions
    # (points drift out of their zones). Normalize to a geometric mean of 1
    # so the absolute scale stays with Bermuda's own calibration.
    # (Cast to plain floats: numpy scalars are not JSON serializable.)
    raw_factors = {slug: float(10 ** (-rx[i])) for slug, i in index.items()}
    log_mean = float(np.mean([math.log10(f) for f in raw_factors.values()]))
    corrections = {
        slug: round(min(CORRECTION_MAX, max(CORRECTION_MIN, f / (10 ** log_mean))), 4)
        for slug, f in raw_factors.items()
    }

    # A node with no line-of-sight path absorbs its walls into the fitted
    # bias, and that is locally invisible — the residuals look clean. The
    # honest observable warning sign is an aggressive correction (genuine
    # hardware gain differences are small) or hardly any pairs to fit from.
    pair_count = {}
    for p in pairs:
        pair_count[p[0]] = pair_count.get(p[0], 0) + 1
        pair_count[p[1]] = pair_count.get(p[1], 0) + 1
    low_confidence = sorted(
        slug
        for slug in corrections
        if not (0.5 <= corrections[slug] <= 2.0) or pair_count.get(slug, 0) < 3
    )

    # Median, not RMS: the asymmetric loss deliberately leaves through-wall
    # pairs unexplained, and their large residuals would dominate an RMS and
    # can even make "after" read worse than "before" while the fit is fine.
    def typical(values):
        return float(np.median(np.abs(values))) if len(values) else 0.0

    before = typical(y)
    after = typical(y - (rx[rx_idx] + tx[tx_idx]))

    matrix = [
        {
            "tx": p[0],
            "rx": p[1],
            "true_m": round(p[2], 2),
            "measured_m": round(p[3], 2),
            "corrected_m": round(p[3] * corrections[p[1]], 2),
            "error_pct": round((p[3] / p[2] - 1.0) * 100.0, 1),
            "samples": p[4],
        }
        for p in pairs
    ]

    return {
        "floor": floor_name,
        "solved_at": datetime.now(timezone.utc).isoformat(timespec="seconds"),
        "pairs_used": len(pairs),
        "bidirectional_pairs": len(diff_rows),
        "low_confidence": low_confidence,
        "receivers": corrections,
        "rx_bias_db_equident": {
            # The equivalent Bermuda "Calibration 2" rssi_offset (attenuation 3).
            slug: round(-30.0 * math.log10(corrections[slug]), 1)
            for slug in corrections
        },
        # Typical multiplicative error before/after, e.g. 1.35 = 35% off.
        "error_factor_before": round(10 ** before, 3),
        "error_factor_after": round(10 ** after, 3),
        "matrix": matrix,
        "missing_unmatched": missing_unmatched,
        "missing_no_data": missing_no_data,
    }


def _round_gap(interval: float, source: str) -> float:
    """Seconds to the next sample round: longer when the last one came from
    the dump_devices service (DUMP_INTERVAL_FACTOR)."""
    return interval * (DUMP_INTERVAL_FACTOR if source == "dump" else 1)


async def _sample_loop(hass, cal: dict) -> None:
    """One-shot, floor-scoped sampling window (manual run)."""
    failures = 0
    try:
        while time.time() < cal["ends_at"]:
            try:
                if await round_once(hass, cal) is not None:
                    failures = 0
            except Exception as e:  # service missing, timeout, bad payload
                failures += 1
                _LOGGER.warning("Calibration sampling failed (%d): %s", failures, e)
                if failures >= MAX_CONSECUTIVE_FAILURES:
                    cal["state"] = "error"
                    cal["mode"] = "off"
                    cal["error"] = (
                        "Bermuda sampling kept failing — is the Bermuda "
                        f"integration installed and current? Last error: {e}"
                    )
                    return
            await asyncio.sleep(_round_gap(SAMPLE_INTERVAL, cal.get("sample_attempt")))

        # One final round before solving so placements edited late in the
        # window (re-link + save inside the last sample gap) are matched and
        # classified against reality — mirrors the auto loop's pre-solve
        # ingest. A failed round just falls back to what the window gathered.
        try:
            await round_once(hass, cal)
        except Exception as e:
            _LOGGER.debug("Final calibration sample round failed: %s", e)

        api = core(hass)   # away: the result is shown, and applied only after another solve
        version = api.proxies()["version"] if api is not None else None
        _solved(cal, await async_solve(hass, cal, cal["floor"]), version)
        cal["state"] = "done"
        cal["mode"] = "off"
        await save(hass, cal)
    except ValueError as e:
        cal["state"] = "error"
        cal["mode"] = "off"
        cal["error"] = str(e)
    except asyncio.CancelledError:
        cal["state"] = "idle"
        cal["mode"] = "off"
        raise
    except Exception as e:
        _LOGGER.exception("Calibration failed")
        cal["state"] = "error"
        cal["mode"] = "off"
        cal["error"] = str(e)


async def _auto_loop(hass, cal: dict) -> None:
    """Continuous mode: sample forever, re-solve and re-apply periodically."""
    started = time.time()
    last_solve = 0.0
    try:
        while True:
            away = False   # the core is, for a reload: a solve that is due waits for it
            try:
                away = await round_once(hass, cal) is None
                if not away and cal["error"] and cal["error"].startswith("Bermuda sampling"):
                    cal["error"] = None
            except Exception as e:
                _LOGGER.warning("Auto-calibration sampling failed: %s", e)
                cal["error"] = f"Bermuda sampling failing: {e}"

            now = time.time()
            if not away and now - started >= AUTO_MIN_WINDOW and now - last_solve >= AUTO_SOLVE_INTERVAL:
                last_solve = now
                try:
                    await auto_solve_and_apply(hass, cal)
                except Exception as e:
                    _LOGGER.exception("Auto-calibration solve failed")
                    cal["error"] = str(e)
            await asyncio.sleep(_round_gap(AUTO_SAMPLE_INTERVAL, cal.get("sample_attempt")))
    except asyncio.CancelledError:
        raise


def _find_floor(proxies: dict, floor: str | None) -> str | None:
    """The floor's name as the layout has it, which the core's selftest and truth_errors want."""
    return next((name for name in proxies["floors"] if _normalize(name) == _normalize(floor)), None)


async def auto_solve_and_apply(hass, cal: dict) -> None:
    """Re-solve every floor and persist corrections that changed enough."""
    api = core(hass)
    if api is None:
        return
    # The receiver map first, then a round: every round so far this cycle ran
    # against the OLD map, so a receiver placed or re-linked since would be
    # misreported as "no matching scanner" (a rename hint) for a whole solve
    # interval despite matching perfectly.
    proxies = api.proxies()
    cal["receivers"] = receiver_map(proxies)
    try:
        await round_once(hass, cal)
    except Exception as e:
        _LOGGER.debug("Pre-solve sample round failed; missing-receiver buckets may lag one cycle: %s", e)
    try:
        for floor in proxies["floors"]:
            try:
                await _auto_floor(hass, cal, floor)
            except ValueError as err:
                _LOGGER.warning("Auto-calibration could not apply for %s: %s", floor, err)
                cal["auto_decisions"][floor] = {"action": "hold", "reason": str(err),
                                                "at": datetime.now(timezone.utc).isoformat(timespec="seconds")}
    except Exception:
        # A failure on a later floor must not lose the windows an earlier one started over.
        await save(hass, cal)
        raise
    await save(hass, cal)   # once a cycle: it writes every window


async def _auto_floor(hass, cal: dict, floor: str) -> None:
    """One floor of auto_solve_and_apply. Nothing is locked: what it writes is refused if the layout moved on."""
    api = core(hass)
    if api is None:
        return
    # Read for each floor: the one before may have written, which makes an older version stale.
    proxies = api.proxies()
    cal["receivers"] = receiver_map(proxies)
    if floor not in proxies["floors"] or len(receiver_map(proxies, floor)) < 3:
        return
    to_bermuda = proxies["target"] == "bermuda"
    try:
        # Bermuda offsets are never judged, so they fit on the whole window.
        result, held = (await async_solve(hass, cal, floor), None) if to_bermuda else await _solve_judged(hass, cal, floor)
    except ValueError:
        return  # not enough pairs on this floor yet
    _solved(cal, result, proxies["version"])

    previous = cal["applied"].get(floor, {})
    decisions = cal.setdefault("auto_decisions", {})
    now_iso = datetime.now(timezone.utc).isoformat(timespec="seconds")
    if to_bermuda:
        # Offsets already written are inside the samples, so each solve
        # fits the RESIDUAL: nothing to do while it stays near 1.0. (The
        # self-test cannot judge offsets that live inside Bermuda.)
        deltas = [abs(c - 1.0) for c in result["receivers"].values()]
        if previous and deltas and max(deltas) < APPLY_EPSILON:
            decisions[floor] = {"action": "hold", "reason": "residual within 1 %", "at": now_iso}
            return
        action, reason = "apply", "residual moved"
    else:
        # "Applied" is what this loop last wrote; if the layout no longer
        # carries those corrections (an older copy was saved over it),
        # judge afresh rather than deciding nothing has changed.
        stored = proxies["floors"][floor]["proxies"]
        if any((stored.get(slug) or {}).get("correction") is None for slug in previous):
            previous = {}
        deltas = [abs(result["receivers"][slug] / previous.get(slug, 1.0) - 1.0) for slug in result["receivers"]]
        if previous and deltas and max(deltas) < APPLY_EPSILON:
            decisions[floor] = {"action": "hold", "reason": "no factor moved more than 1 %", "at": now_iso}
            return
        verdict = await judge(hass, proxies, floor, result, held)
        result["selftest"] = verdict
        action, reason = auto_decision(verdict, result)
        reason += _truth_note(verdict)

    if action == "apply":
        cal["appliable"].pop(floor, None)   # whatever comes of it: never a second time, by hand either
        if (await _write(hass, cal, floor, result, auto=True, if_version=proxies["version"]))["stale"]:
            action, reason = "hold", "the layout changed during the solve"
    elif action == "revert" and not any(p["calibrate"] and p["correction"] is not None for p in stored.values()):
        action, reason = "hold", "only proxies left out of calibration have corrections"   # the user's own
    elif action == "revert":
        removed = await _api(hass).revert_corrections(floor, reason=reason, selftest=result.get("selftest"),
                                                      if_version=proxies["version"])
        if removed:
            cal["applied"].pop(floor, None)
        else:
            moved_on = _api(hass).proxies()["version"] != proxies["version"]
            action, reason = "hold", ("the layout changed during the solve" if moved_on
                                      else "the corrections in place are not automatic ones")
    # Only now, as the write can be refused, which is a ValueError.
    decisions[floor] = {"action": action, "reason": reason, "at": now_iso, **({"selftest": result.get("selftest")} if result.get("selftest") else {})}
    if action == "apply":
        _LOGGER.info("Auto-calibration applied on %s: %s", floor, reason)
    elif action == "hold":   # a removal is in the core's log
        _LOGGER.info("Auto-calibration held back on %s: %s", floor, reason)


async def _write(hass, cal: dict, floor: str, result: dict, *, auto: bool, if_version: int | None = None) -> dict:
    """A solve's corrections through the core: its answer. The state follows, unless they were stale."""
    answer = await _api(hass).apply_corrections(
        floor, result["receivers"], auto=auto, if_version=if_version,
        stats={key: result[key] for key in ("pairs_used", "error_factor_before", "error_factor_after")})
    if not answer["stale"]:
        cal["applied"][floor] = dict(result["receivers"])
        # The windows these receivers heard into predate the new offsets, and
        # hold hours of samples: left in, the next solve fitted the SAME
        # residual again and added it a second time, every cycle, until the
        # window turned over. Start them over so it fits only what is left.
        for key in [k for k in cal["samples"] if k.rpartition("|")[2] in answer["restart"]]:
            del cal["samples"][key]
    return answer


# How long a shutdown waits for an action that is still at work in the core. Its writes are one layout save or one
# push to Bermuda, a few seconds at worst, and Home Assistant gives an unload and its own stop about a minute.
SHUTDOWN_WAIT = 30
JUDGE_MARGIN = 0.02  # a candidate must beat the incumbent's median by this much (relative)


async def judge(hass, proxies: dict, floor: str, result: dict, samples: dict) -> dict | None:
    """Median self-test error on this floor with no corrections, with the ones
    in place, and with this solve's, on ``samples`` (the held-out readings the
    solve was not fitted to). None when too few proxies are solvable.

    The fit's own before/after error factor is a median over pairs that the
    asymmetric loss deliberately leaves unexplained (walls), so it can read
    worse while the fit is fine. The leave-one-out self-test is the metric
    that matters - how far each proxy lands from where it is placed - and
    it takes a candidate correction set without writing it anywhere.
    """
    info = proxies["floors"][floor]
    slugs = list(info["proxies"])
    current = {slug: proxy["correction"] for slug, proxy in info["proxies"].items() if proxy["correction"] is not None}
    candidates = {
        "none": {slug: 1.0 for slug in slugs},
        "current": {slug: current.get(slug, 1.0) for slug in slugs},
        "new": {slug: result["receivers"].get(slug, current.get(slug, 1.0)) for slug in slugs},
    }
    medians, solved = {}, {}
    for name, corrections in candidates.items():
        res = await _api(hass).selftest(samples, corrections, [floor])
        errs = sorted(r["error_m"] for r in res.get("receivers", []) if isinstance(r.get("error_m"), (int, float)))
        solved[name] = len(errs)
        medians[name] = float(np.median(errs)) if errs else None
    if min(solved.values()) < 3:
        return None
    verdict = {
        "none_m": round(medians["none"], 3),
        "current_m": round(medians["current"], 3) if current else None,
        "new_m": round(medians["new"], 3),
        "solved": solved["new"],
        "current_auto": bool(current) and info["auto"],
    }
    # Report only: the same three sets scored on the truth marks. Nothing
    # decides on it yet; it shows whether the proxies' verdict holds for things.
    try:
        truth = await _api(hass).truth_errors(floor, candidates)
        if truth:
            if not current:
                truth.pop("current_m", None)
            verdict["truth"] = truth
    except Exception as e:  # noqa: BLE001 - a report, never a reason to lose the verdict
        _LOGGER.debug("Truth-mark score unavailable on %s: %s", floor, e)
    return verdict


def _truth_note(judge) -> str:
    """The truth-mark figures for a decision's reason, or ""."""
    t = (judge or {}).get("truth")
    if not t:
        return ""
    in_place = f", in place {t['current_m']:.2f} m" if t.get("current_m") is not None else ""
    return f"; truth marks ({t['marks']}): none {t['none_m']:.2f} m{in_place}, this solve {t['new_m']:.2f} m"


def auto_decision(judge, result) -> tuple[str, str]:
    """("apply" | "hold" | "revert", reason) for an auto solve.

    With a self-test verdict: apply a solve that beats both no corrections and
    the ones in place by JUDGE_MARGIN; take out corrections auto itself wrote
    when none beats them by that margin; otherwise leave the floor alone.
    Without one (too few solvable proxies), fall back to the fit's own
    error factor: apply only if it did not get worse.
    """
    if not judge:
        worse = result["error_factor_after"] > result["error_factor_before"]
        return ("hold", "fit reads worse than no correction; too few proxies for the self-test") if worse else ("apply", "fit improves; too few proxies for the self-test")
    none_m, current_m, new_m = judge["none_m"], judge["current_m"], judge["new_m"]
    incumbent = current_m if current_m is not None else none_m
    if new_m <= incumbent * (1 - JUDGE_MARGIN) and new_m <= none_m:
        return "apply", f"self-test median {incumbent:.2f} m -> {new_m:.2f} m"
    if current_m is not None and judge.get("current_auto") and none_m <= current_m * (1 - JUDGE_MARGIN):
        return "revert", f"no corrections beat the ones auto applied: {current_m:.2f} m -> {none_m:.2f} m"
    return "hold", f"this solve would be {new_m:.2f} m against {incumbent:.2f} m in place"


async def start(hass, floor: str, duration: int | None) -> dict:
    """A manual run on one floor, for so many seconds."""
    cal = get_state(hass)
    async with _lock(cal):
        admit(hass, cal)
        if cal["mode"] == "auto":
            raise ValueError("Auto calibration is running; turn it off for a manual run.")
        if cal["state"] == "sampling":
            raise ValueError("A calibration is already running.")
        # A finished task object may still be mid-teardown; make sure it is gone
        # before its state fields are reused.
        await _stop_task(cal)

        proxies = _api(hass).proxies()
        if not proxies["floors"]:
            raise ValueError("No Sextant data saved yet.")
        name = _find_floor(proxies, floor)
        if name is None:
            raise ValueError(f'No floor named "{floor}".')
        if not proxies["floors"][name]["scale"]:
            raise ValueError("The floor has no scale; set it before calibrating.")

        receivers = receiver_map(proxies, name)
        if len(receivers) < 3:
            raise ValueError("At least three placed proxies are needed to calibrate.")

        duration = max(MIN_DURATION, min(MAX_DURATION, int(duration or DEFAULT_DURATION)))
        now = time.time()
        _next_run(cal)
        cal.update(
            {
                "state": "sampling",
                "mode": "manual",
                "floor": name,
                "started_at": now,
                "ends_at": now + duration,
                "duration": duration,
                "samples": {},
                "receivers": receivers,
                "matched_placed": {},  # fresh window: re-learn which placements match
                "error": None,
            }
        )
        _run(hass, cal, _sample_loop(hass, cal))
        return cal


def _run(hass, cal: dict, loop) -> None:
    # In the background: one that never ends must not hold Home Assistant's start.
    cal["task"] = hass.async_create_background_task(loop, f"{DOMAIN} run")


async def _stop_task(cal: dict) -> None:
    """End the run. None is left after it, also when another call started one while this waited."""
    while task := cal["task"]:
        if not task.done():
            task.cancel()
            await asyncio.wait([task])   # it raises nothing of the run's
        # It stays in the state until it has ended, so an overlapping call waits for it too.
        if cal["task"] is task:
            cal["task"] = None


async def cancel(hass) -> None:
    """Stop a run, whichever mode it is in: for auto that turns it off, which is stored."""
    cal = get_state(hass)
    async with _lock(cal):
        admit(hass, cal)
        if cal["mode"] == "auto":
            await _set_auto(hass, cal, False)
            return
        await _stop_task(cal)
        cal["state"] = "idle"
        cal["mode"] = "off"
        cal["error"] = None


async def set_auto(hass, enabled: bool) -> None:
    """Enable/disable continuous calibration and persist the flag."""
    cal = get_state(hass)
    async with _lock(cal):
        admit(hass, cal)
        await _set_auto(hass, cal, enabled)


async def _set_auto(hass, cal: dict, enabled: bool) -> None:
    """set_auto, for a caller that holds the lock. The stored flag and the run agree when it ends, also when it fails."""
    api = _api(hass)
    # Before the flag is stored and the old run is stopped: a core that cannot answer leaves both as they are.
    receivers = receiver_map(api.proxies()) if enabled else {}
    await api.set_auto_flag(bool(enabled))
    await _stop_task(cal)
    if enabled:
        _next_run(cal)
        # Deliberately keeps cal["samples"]: a restored or still-warm window
        # means the first solve after enabling has history to work with.
        cal.update(
            {
                "state": "sampling",
                "mode": "auto",
                "floor": None,
                "started_at": time.time(),
                "ends_at": None,
                "duration": None,
                "receivers": receivers,
                "matched_placed": {},  # fresh window: re-learn which placements match
                "error": None,
            }
        )
        _run(hass, cal, _auto_loop(hass, cal))
    else:
        cal["state"] = "idle"
        cal["mode"] = "off"


def refresh(hass) -> None:
    """Keep an ACTIVE calibration window tracking placements edited mid-run.

    Called when the layout was saved: a re-linked, added, or removed receiver
    takes effect on the next round instead of waiting for the next manual
    window or auto solve cycle (up to 15 minutes of sampling, and reporting
    missing, against stale slugs).
    """
    cal, api = hass.data.get(DOMAIN), core(hass)
    if not cal or cal["state"] != "sampling" or api is None:
        return
    try:
        floor = cal["floor"] if cal["mode"] == "manual" else None
        receivers = receiver_map(api.proxies(), floor)
        if floor is not None and not receivers:
            # The floor this manual window is calibrating vanished from the
            # save (deleted or de-scaled mid-run). Keep the start-of-run
            # snapshot rather than blinding the window — an empty map would
            # end the run with a misleading "0 usable pairs / check iBeacon"
            # error instead of a coherent (if now moot) report.
            return
        cal["receivers"] = receivers
    except Exception as e:
        # A save must never fail because of calibration bookkeeping.
        _LOGGER.debug("Could not refresh calibration receivers from save: %s", e)


async def shutdown(hass) -> None:
    """Stop any running calibration task (integration unload/shutdown)."""
    cal = hass.data.get(DOMAIN)
    if cal:
        cal["closed"] = True   # for good: a call that comes from here on is refused before it does anything
        _next_run(cal)
        # An action that was let in before ends first, so what it wrote and the windows it started over are in this save.
        lock = _lock(cal)
        try:
            await asyncio.wait_for(lock.acquire(), SHUTDOWN_WAIT)
        except TimeoutError:
            lock = None
            _LOGGER.warning("An action was still at work in Sextant after %s s; calibration stops without waiting for it",
                            SHUTDOWN_WAIT)
        try:
            await _stop_task(cal)
            cal["state"] = "idle"
            cal["mode"] = "off"
            if cal["samples"] or cal["results"]:
                await save(hass, cal)
        finally:
            if lock:
                lock.release()


async def apply(hass, floor: str | None) -> int:
    """Write the solved corrections of this floor, or the last run's, and save. Returns receivers updated.

    A result is written once, and only to the layout it was solved for: after an apply (auto's too), a refusal, a
    layout that moved on or a restart it is only shown. Bermuda adds an offset to the one it has, every time."""
    cal = get_state(hass)
    async with _lock(cal):
        admit(hass, cal)
        floor = floor or cal["floor"]
        found = [name for name in cal["results"] if _normalize(name) == _normalize(floor)]
        if not found:
            raise ValueError("No calibration result to apply for this floor.")
        api, appliable = _api(hass), cal.setdefault("appliable", {})
        key = next((name for name in found if name in appliable), None)
        if key is None:
            raise ValueError("This result was applied already, or is from before a restart or a change of the layout: "
                             "solve again.")
        result, version = cal["results"][key], appliable.pop(key)   # first: whatever comes of it, never a second time
        name = _find_floor(api.proxies(), result["floor"])
        # Not found: the core says so.
        answer = await _write(hass, cal, result["floor"] if name is None else name, result, auto=False, if_version=version)
        if answer["stale"]:
            raise ValueError("The layout changed since this solve. Nothing was applied: solve again.")
        await save(hass, cal)
        return answer["updated"]


async def reset(hass, floor: str | None) -> int:
    """Remove the corrections of this floor, or the last run's, and save: how many."""
    cal = get_state(hass)
    async with _lock(cal):
        admit(hass, cal)
        floor = floor or cal["floor"]
        api = _api(hass)
        name = _find_floor(api.proxies(), floor)
        removed = await api.reset_corrections(floor)
        cal["applied"].pop(name, None)
        await save(hass, cal)
        return removed


def status(cal: dict) -> dict:
    pair_counts = {key: len(values) for key, values in cal["samples"].items()}
    payload = {
        "state": cal["state"],
        "mode": cal["mode"],
        "floor": cal["floor"],
        "error": cal["error"],
        "results": cal["results"],
        # The floors whose result can still be applied (see apply).
        "appliable": sorted(cal.get("appliable") or ()),
        "last_solved_at": cal["last_solved_at"],
        # When the current window started (auto: since it was switched on or
        # resumed at start-up), so the panel can say how long it has sampled
        # and when the first automatic solve is due (AUTO_MIN_WINDOW after).
        "started_at": cal["started_at"],
        "first_solve_after": AUTO_MIN_WINDOW,
        "auto_decisions": cal.get("auto_decisions") or {},
        # "ranging" (the fork's scanner-ranging table) or "dump" (stock
        # Bermuda's dump_devices service); None before the first round.
        "sample_source": cal.get("sample_source"),
        "pair_counts": pair_counts,
        "receiver_count": len(cal["receivers"]),
    }
    if cal["mode"] == "manual" and cal["state"] == "sampling" and cal["ends_at"]:
        payload["seconds_left"] = max(0, int(cal["ends_at"] - time.time()))
        payload["duration"] = cal["duration"]
    return payload


async def action(hass, msg: dict) -> dict:
    """Run one calibration action ("start", "auto", "cancel", "solve", "apply",
    "reset") and return the status payload. Raises ValueError with a message
    for the user on a bad request or a failed solve."""
    cal = get_state(hass)
    wanted = msg.get("action")
    if wanted == "start":
        await start(hass, msg.get("floor"), msg.get("duration"))
    elif wanted == "auto":
        await set_auto(hass, bool(msg.get("enabled")))
    elif wanted == "cancel":
        await cancel(hass)
    elif wanted == "solve":
        floor = msg.get("floor") or cal["floor"]
        proxies = _api(hass).proxies()
        mine = _next_run(cal)
        if cal["state"] != "sampling":
            # Outside a run the map is whatever the last one left: empty after
            # a restart, or another floor's after a manual run there.
            cal["receivers"] = receiver_map(proxies)
        name = _find_floor(proxies, floor)
        judged = name is not None and proxies["target"] != "bermuda"
        result, held = await _solve_judged(hass, cal, floor) if judged else (await async_solve(hass, cal, floor), None)
        if judged:
            try:
                result["selftest"] = await judge(hass, proxies, name, result, held)
            except Exception as e:  # noqa: BLE001 - a verdict is advice, never a reason to lose the solve
                _LOGGER.debug("Self-test verdict unavailable: %s", e)
        if cal.get("epoch") != mine:   # the result and the error shown are the newer one's
            raise ValueError("Another run or solve began while this solve was at work. Its result was dropped.")
        _solved(cal, result, proxies["version"])
        cal["error"] = None
    elif wanted == "apply":
        updated = await apply(hass, msg.get("floor"))
        return {"applied": updated, **status(cal)}
    elif wanted == "reset":
        removed = await reset(hass, msg.get("floor"))
        return {"reset": removed, **status(cal)}
    else:
        raise ValueError(f"Unknown action {wanted!r}")
    return status(cal)
