## Review follow-ups

Pushed `e7ab61c`. Four of the five findings were real and are fixed; the fifth is answered below rather than changed. Each behaviour now has a test that fails against the previous commit (checked by running the new tests with the source change stashed), and the full suite is green (`1224 passed`).

| # | Finding | Status |
| :- | :-- | :-- |
| 1 | Keep trail timestamps at or after the latest recorded fix (`__init__.py:5352`) | Fixed |
| 2 | Refresh `trail_d` when its coordinate frame changes (`:5335-5336`) | Fixed |
| 3 | Select the trail by vacuum identity, not coordinates (`:5293-5295`) | Fixed |
| 4 | Avoid rebuilding the accumulated prefix on every growing-path read (`:5375-5383`) | Answered, not changed |
| 5 | Start a new history segment when the path restarts (`:5332-5333`) | Fixed |

**1 — the clock.** The read watermark now follows every read, including the ones that bring no new points, so a batch is always stamped after the previous read rather than after the last read that happened to bring points. The batch is additionally anchored no earlier than the newest kept fix (`history.last_ts()`), which covers the fixes published outside this poll — the placement of this read, a docked publication, a restore. `record_path`'s timestamp-order guard is untouched: with both in place it should never see a backwards step from the trail again.

**2 — the frame.** `trail_d` is now rebuilt when the frame it was built in (scale, theta, reflect, tx, ty, floor, scale) changes, not only when the path grows. The frame is snapshotted as numbers rather than referenced: the layout dict is mutated in place when a fit is re-run, so a stored reference would follow the change and look unchanged — which is exactly how the stale string survived in the first place (the new test caught that in the first iteration).

**3 — the identity.** `_robot_trail_duid()` resolves the vacuum entity's device through the entity/device registries and reads the DUID the integration registers it with, then `_robot_map_path()` scores candidates `(own, distance)`: this vacuum's own map always wins, and the distance is demoted to a tiebreak for robots nothing could resolve, plus the existing stale-map guard. Two robots reporting the same coordinates now get their own trails (test: two coordinators, one of them nearer and wrong, with and without a registry entry).

**5 — the new task.** A restarted path marks a history gap before its first point, so the scrubber no longer joins the previous task's last point to the new one's first while `trail_d` (built from the whole path) correctly starts a new subpath.

**4 — the prefix rebuild.** Left as is, deliberately. Measured on this machine with a task-scale path: 5000 points rebuild in **3.8 ms** and produce **62 KiB** of path data; 20000 points are 15.5 ms. That runs once per poll that brings new points, and the sampling already caps what the ring keeps at ~400 points per read. A cached prefix would have to be invalidated on a task restart, a realignment and a stride change — which are precisely the three conditions that produced findings 1, 2 and 5 — so the cache trades a few milliseconds per poll for the state that just caused the bugs. If a task-scale rebuild ever shows up in a profile, the cheap version is appending to `trail_d` while `(frame, path_n)` only grows, and the frame snapshot added here is what makes that safe to detect.
