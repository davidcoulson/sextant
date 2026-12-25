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


def window(hass) -> dict[str, list[float]]:
    """The samples as copies, for the core's range_window_source."""
    return {pair: list(values) for pair, values in get_state(hass)["samples"].items()}


async def save(hass) -> None:
    """Persist the latest solves and the sample window across restarts.

    The applied corrections live in the layout and always survive; this file
    only keeps the panel's matrix and the rolling window warm so a reboot does
    not blank the display and restart the window from zero.
    """
    cal = hass.data.get(DOMAIN)
    if cal is None:   # never a new, empty one over the saved window
        return
    payload = {
        "saved_at": time.time(),
        "results": cal["results"],
        "applied": cal["applied"],
        # To the millimetre: the readings are RSSI-derived and good to decimetres
        # at best, and 17-digit floats made this file 5 MB for a 58-proxy house.
        "samples": {
            key: [round(v, 3) for v in list(values)[-STATE_SAMPLES_PER_PAIR:]]
            for key, values in cal["samples"].items()
        },
    }
    try:
        await Store(hass, 1, STORE_KEY).async_save(payload)
    except Exception as e:
        _LOGGER.warning("Could not persist calibration state: %s", e)


async def restore(hass) -> None:
    """Reload the persisted solves and sample window at startup, the core's own if it saved last."""
    cal = get_state(hass)
    if cal["mode"] != "off":
        return
    try:
        payload = await Store(hass, 1, STORE_KEY).async_load()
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
