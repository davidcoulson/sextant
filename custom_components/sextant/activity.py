"""Activity points for Sextant Pets Toybox's cat leaderboard, which reads them through api.pet_activity.

A point is a minute a collar's Shake slot was heard; a minute of its Fall slot (fast) is FAST_WEIGHT
points. Kept in hourly buckets for KEEP_S, so a day and a week are sums of buckets.
"""

import math

FAST_WEIGHT = 4      # David, 2026-12-01: fast counts four times regular moving
BUCKET_S = 3600
KEEP_S = 7 * 86400
MAX_STEP_S = 30.0    # a gap between framed cycles counts this much at most: a collar out of earshot earns nothing


def add(store, entity, prev_t, now, shake, fall):
    """Credit the time since the last framed cycle (prev_t) at this cycle's weight."""
    weight = FAST_WEIGHT if fall else 1 if shake else 0
    if prev_t is None or not weight:
        return
    dt = min(max(0.0, now - prev_t), MAX_STEP_S)
    if dt <= 0:
        return
    buckets = store.setdefault(entity, {})
    key = str(int(now // BUCKET_S * BUCKET_S))
    buckets[key] = buckets.get(key, 0.0) + weight * dt / 60.0
    for old in [k for k in buckets if float(k) < now - KEEP_S - BUCKET_S]:
        del buckets[old]


def restore(data):
    """The saved buckets, dropping anything malformed."""
    out = {}
    for entity, buckets in (data or {}).items() if isinstance(data, dict) else ():
        kept = {}
        for k, v in buckets.items() if isinstance(buckets, dict) else ():
            try:
                k, v = str(int(float(k))), float(v)
            except (TypeError, ValueError, OverflowError):
                continue
            if math.isfinite(v) and v > 0:
                kept[k] = v
        if kept:
            out[str(entity)] = kept
    return out
