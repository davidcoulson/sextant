[Sextant](../README.md) › Tuning

# Tuning

![The Tuning page: the stability KPI with saved baselines above every tuning knob grouped by what it affects](../img/screenshots/sextant-tuning.png)

The Tuning page is part of **Expert mode**: tick **Expert mode** at the right of the Setup bar to show it. The setting is kept per browser. Expert mode also shows the diagnostics under Proxies, the signal-link, range-circle and fingerprint layers and the Confidence and In the solve read-outs on Live, a floor's election bias, a proxy's Correction ×, a spot's Entry share, and a thing's routine pull, ref trim and positioning. With it off those stay at whatever they were set to and keep working; only the controls are hidden.

The knobs are folded by group, each heading saying how many you have changed; the filter opens whatever it matches. Accuracy, **Try a room setting** and position history are under **Experiments and history** at the bottom.

The **stability KPI** reads the recorder for any window and reports, per
thing, room changes per hour, the share that were A → B → A flips, the
median dwell, and *far moves* per day: changes to a room on the same floor
whose outline is more than 2.5 m from the previous room's. A walked move
between such rooms passes through a room in between, so a far move the plan
never saw in between is a position that jumped. In the house this was
built on, each pet makes about ten a day (3 to 15), and they last about as
long as ordinary room changes: over three days, 43 % of far moves and 35 %
of all other same-floor moves were followed by another change within two
minutes. So the level is not alarming in itself; a rise after a change is.
Since 2026.10.06 the room election holds a far move to `far_move_margin`
and `far_move_secs` (0.3 and 45 s against 0.15 and 20 s for a move next
door), so a jump has to persist before it is published; this KPI is how to
see what that bought, and the two knobs are below it. Save a window as a named
baseline and compare later windows against it; the deltas turn green where
the window is better. Every
[tuning key](tuning.md#tuning-reference) is below it with a plain label, its meaning
and default written under the field and the key underneath, grouped by estimator, solver, rooms,
spots, near-field anchor and floors, and applies on the next cycle without
a restart. A key set away from its default is marked *changed* with a
*reset* link that puts it back (press **Apply** to store that); a filter
box at the top narrows the list by key, label or meaning. Metre keys show
the default in feet as well when Home Assistant is set to US units, but
the value itself is always metres. Apply stores only the values that
differ from their defaults. Position history retention (off, one hour to seven
days) and **Clear history** live here too.

**Try a room setting** answers "what would this have done" before you apply
it. Pick one of the room election's settings, a value and a window, and
Sextant replays the election log twice, once with the settings as they are
and once with yours, and shows the room switches and bounces (a switch
undone within two minutes) for each, with the things that change most. It
changes nothing. It needs `election_log_hours` above 0 and some hours
recorded. The replay is an estimate (the log does not hold the filter's
uncertainty or a floor challenge in progress), so the card says how much of
what was actually published the replay reproduces at today's settings;
trust the difference between the two rows more than the totals.

## Tuning reference

Set from the Tuning page or `sextant.set_tuning`. Stored with the layout;
distances in metres.

| Key | Default | Effect |
|---|---|---|
| `position_estimator` | `geometric` | `geometric`, `fingerprint` or `fused` |
| `fingerprint_weight` | 0.5 | fingerprint share of a fused fix |
| `fingerprint_floor_weight` | 0.5 | fingerprint share of a floor's confidence |
| `fingerprint_k` | 3 | references averaged per fix |
| `fingerprint_missing_m` | 12 | how far "not heard" counts as |
| `fingerprint_ref_gain` | 1.0 | probe beacons hotter (<1) or cooler (>1) than things |
| `fingerprint_auto_gain` | true | learn the rest of that gain from the things |
| `range_auto_scale` | false | multiply each thing's ranges by the scale learned from its own fits |
| `fingerprint_marks` | true | location pins double as fingerprint references |
| `distance_estimator` | `bermuda` | `bermuda` or `median` |
| `median_window_secs` | 15 | samples newer than this feed the median |
| `median_window_class_secs` | none | a window for one class, as a map: `{"phone": 10, "watch": 10, "paw": 30}`. `paw` covers dogs and cats, `person` covers man, woman and child. Classes not named use `median_window_secs`. Set it with the `sextant.set_tuning` action; the panel does not edit it |
| `median_min_samples` | 3 | fewer falls back to Bermuda's distance |
| `stale_interval_factor` | 5 | a reading is stale after this many times the gap its proxy usually hears the thing at (10 s floor, `reading_max_age` cap; 0 = the cap alone). It gives way for a cycle when it would leave a thing fewer than 3 proxies on every floor |
| `solver_max_receivers` | 8 | nearest proxies per solve (0 = all) |
| `solver_max_range` | 12 | drop readings beyond this once three remain (0 = never) |
| `solver_near_always` | 3 | proxies within this always count |
| `zone_hysteresis` | true | off publishes the instantaneous room |
| `zone_prob_smoothing` | 0.6 | weight kept on the previous room shares per 15 s (a faster refresh compounds it, so the smoothing is the same in seconds) |
| `zone_switch_margin` | 0.15 | lead a challenger room needs |
| `zone_switch_secs` | 20 | held that long before switching |
| `motion_hold` | true | a thing whose collar has motion slots keeps its room while the collar says it is still, unless another room leads for `motion_hold_secs` (see `activity` in [automation](automation.md)) |
| `motion_settle_secs` | 60 | how long the collar must have said still before that hold starts, so a walk into the next room is followed first |
| `motion_hold_secs` | 180 | how long another room must lead while the collar says still before the thing moves anyway: a collar whose motion slot fires only on a hard shake says still through a gentle walk |
| `motion_hold_release_m` | 4 | the still hold also ends when the fix sits this far (m) from where the collar last said moving, for `motion_hold_release_secs`: a cat's soft walk can stay under the collar's shake threshold. 0 = off |
| `motion_hold_release_secs` | 20 | how long the fix must stay that far before the hold ends |
| `far_move_margin` | 0.3 | the lead a room that is not next door needs (the larger of this and `zone_switch_margin`) |
| `habit_margin_gain` | 0.1 | how far a thing's usual room at this hour (weekday or weekend, learned over weeks) eases the lead a challenger room needs: at most this much, and only for a close call. 0 turns it off |
| `sensor_gone_secs` | 21600 | raise a repair for a room's input or door sensor that has been unavailable this long |
| `sensor_stuck_secs` | 86400 | raise a repair for a room's binary-sensor input that has read on this long, since it holds the room occupied |
| `far_move_secs` | 45 | held that long before a far move; 0 = no longer than any move |
| `stationary_speed` | 0.3 | m/s; slower is "still" |
| `stationary_secs` | 20 | still this long locks the room |
| `outside_margin_m` | 1.0 | metres beyond every room before a fix reads **Outside** (never for a cat, and only on the ground floor); 0 turns it off |
| `outside_secs` | 45 | seconds it must hold, either way |
| `outside_faint_prox` | 6 | a dog heard by no more than this many proxies, with the nearest `outside_faint_m` or more away, for `outside_secs`, reads **Outside** even when its fix lands in a room (there is no proxy in the garden to pull it out); 0 turns it off |
| `outside_faint_m` | 3.0 | the nearest proxy this far or farther, with few hearing the dog, means the garden |
| `outside_near_m` | 1.5 | a proxy within this means the dog is back in the house |
| `zone_unlock_margin` | 1.0 | metres outside the locked room |
| `zone_unlock_secs` | 30 | for this long to unlock |
| `zone_clear_secs` | 10 | a fix wholly inside another room (90% of its uncertainty) and `zone_clear_inset_m` in from that room's walls for this long moves the room at once: no smoothing, dwell or lock to wait out. Lower is quicker and bounces more. 0 turns it off |
| `zone_clear_inset_m` | 0.75 | how far inside the other room that fix has to be; a thing resting by a wall never gets there |
| `zone_cross_secs` | 0 | (4 is the tested value) a phone or watch takes the room its four nearest proxies name, once the distances show it walked there, for this long. While a proxy in its own room hears it, nothing else moves it but a proxy anchor, for up to `zone_cross_stay_secs`. 0 turns it off; the elector's answer is still logged as `cross` |
| `zone_cross_stay_secs` | 120 | how long that hold lasts once the fix leads another room by the switch margin; then the fix decides again (with the usual dwell). A proxy just through a wall hears a phone on the couch behind it: Office proxies 0.3 and 0.65 m in from the Great Room couch held a phone in the Office 13 minutes. 0 holds for good |
| `zone_cross_still_secs` | 20 | a phone or watch locked in its room, or still (under `stationary_speed`), is moved by the proxies into a room its dot is not in only after they have named that room this long (never less than `zone_cross_secs`; a lead of twice the score held 30 s still wins, and a move between floors is not held). Michelle's phone on the Kitchen counter was claimed for the Great Room 45 times in three hours, 34 of them undone within a minute. Replayed over two evenings: undone claims 186 to 22, short bounces 229 to 43, 2 of 40 walks a few seconds later (4 and 12 s). 0 turns it off |
| `zone_circle_exit_m` | 1 | how far (m) a phone or watch's dot must be clear of its room's walls for `zone_circle_exit_secs` before it takes the dot's room |
| `zone_circle_exit_secs` | 0 | (45 is the tested value) how long the dot must stay that far out before the room follows it, past the proxies' hold. Replayed over a day at 1 m: 11.5% of fixes in another room than the dot against 12.8%, 210 bounces against 137. 0 turns it off |
| `zone_cross_floor` | on | that room may be on another floor and takes the floor with it (proxies with the floor vote off never do). Off: only the elected floor's proxies count. Replayed, on was quicker on stairs and on the wrong floor about 14% more of the time |
| `zone_agree_secs` | 4 | a phone or watch whose fix is in another room, with the nearest proxy it hears in that same room, for this long, moves at once: no smoothing, dwell or lock to wait out. Lower is quicker and bounces more. 0 turns it off |
| `park_move_m` | 3 | a thing that cannot move by itself (bag, wallet, keys, tag, headphones, laptop, tablet), once its room locks, is parked where its point was: it leaves that room only when its point stays this far from there for `park_move_secs`. The usual unlock rules and the clear-move shortcut are off for it; a proxy anchor still moves it, and a room left with almost no evidence for 5 minutes lets it go (a wrong first lock, or a move under the distance). Stops a fit that creeps over a room line with no speed from flipping the room. 0 turns it off |
| `park_move_secs` | 60 | how long a parked thing's point must stay `park_move_m` away before it changes room. A tag with motion slots doesn't wait for this: moving ends the parking at once, and while it says still a point up to `motion_hold_release_m` off doesn't end it |
| `unattended_move_secs` | 120 | a carried thing (bag, wallet, keys, tag, headphones, laptop, tablet) with no person's phone or watch placed on its floor changes room only after another room leads for this long without a break; the anchor and clear-move shortcuts are off for it. Stops a put-down thing drifting between rooms overnight. 0 turns it off |
| `zone_lock_warmup_secs` | 120 | no stationary lock until a thing has been tracked this long since a start or floor change |
| `subzone_switch_secs` | 20 | dwell before a spot change |
| `subzone_enter_prob` | 0.5 | smoothed share needed to enter a spot |
| `subzone_unlock_margin` | 1.0 | metres outside a spot before leaving it |
| `spot_proxy_near_m` | 1.2 | a spot's own proxy counts fully within this |
| `spot_proxy_far_m` | 2.0 | ...and not at all from this far |
| `spot_proxy_ratio` | 2.0 | every other proxy this many times farther for full weight (none within 1.25×) |
| `floor_switch_secs` | 60 | a challenger floor must lead this long |
| `floor_switch_margin` | 0.05 | the lead a challenger floor needs before that dwell starts (a smaller lead that never lapses for 4 × `floor_switch_secs`, at least 2 minutes, still wins); raise to 0.10 when a still thing drifts between two near-tied floors |
| `floor_tenure_bonus` | 0.05 | extra margin at full tenure |
| `floor_switch_class_secs`, `floor_switch_class_margin` | none | `floor_switch_secs` and `floor_switch_margin` for one class, as maps like `median_window_class_secs`, for example `{"phone": 10, "watch": 10}` for the dwell and `{"phone": 0.05, "watch": 0.05}` for the margin (at most 0.5). A family name (`paw`, `person`) covers its members; a class with no entry of its own or its family's uses the settings above. The lasting-lead rule (4 × the dwell, at least 120 s) uses the class's dwell. Set them with the `sextant.set_tuning` action; the panel does not edit them |
| `floor_smoothing_class` | none | how much of the old floor odds a class keeps per 15 s (0.7 for everything else; lower follows a move sooner), e.g. `{"phone": 0.5}` |
| `floor_companion_secs` | 0 (off) | a phone or watch still this long keeps its floor against a lead under the margin while its owner's other phone or watch is on that floor with no floor leading it. A lead over the margin still wins after the dwell. Needs `zone_hysteresis` on (the stillness clock lives there) |
| `floor_collar_still_secs` | 120 | a thing whose motion collar has said still, without a break, this long keeps its floor against a lead under the margin, as a shut door does; a lead over the margin still wins after the dwell. A cat seldom changes floor without its collar moving: Meg on the Catwalk bed, 2026-12-19, was put in the Foyer twice in an hour by a Ground Floor lead of 0.03, his collar still throughout. One shake starts the wait again; a collar not heard for a minute does not hold. The cost: a pet put on the wrong floor while it moved is held there against a small lead too, until its collar moves again or the right floor leads by the margin. 0 = off |
| `floor_tenure_full_secs` | 600 | tenure counted up to this |
| `floor_proximity_weight` | 0.5 | how much proximity scales a floor's score (0 = fit only) |
| `habit_floor_weight` | 0 | how much the floor a thing is usually on at this hour counts in its floor election: each floor's score times its share of the hour (at least 0.05) to this power. Per class on the Things page; skipped while charging and for a watch off a wrist; `sextant.pause_habits` pauses it. 0 = off |
| `habit_floor_min_share` | 0.7 | `habit_floor_weight` applies only at an hour when one floor has at least this share of the thing's time; 0 = always |
| `wifi_floor_weight` | 0.25 | how much the access point a person's phone is on sways their floor (a watch's is ignored: watches stay on an access point long after leaving it): a floor it never means scores this much less; 0 = off |
| `floor_proximity_blend` | `gated` | how that weight combines a floor's fit with its proximity: `gated` (fit × ((1 − w) + w × proximity): a poor fit caps the floor) or `geometric` (fit^(1 − w) × proximity^w: the nearest proxies can carry a floor whose fit is poor). Try `geometric` at weight 0.7 with `floor_switch_margin` 0.10 when a still thing next to an open foyer or landing keeps reading the floor below |
| `floor_proximity_k` | 3 | nearest proxies averaged for proximity |
| `floor_proximity_near_m` | 1.0 | a floor whose nearest proxy reads under this and at most half the nearest reading on any other floor, is scored on that proxy alone, not the average: a thing 0.4 m from one proxy is on that proxy's floor, however far the room's others are; 0 turns it off |
| `anchor_max_m` | 0.8 | anchor when one proxy reads closer than this (0 = off) |
| `anchor_ratio` | 2 | every other proxy at least this many times farther |
| `anchor_secs` | 20 | for this long |
| `anchor_release_m` | 1.5 | release once the reading opens past this |
| `zone_anchor_inset_m` | 0.5 | an anchored thing's room is its proxy's room at once (no smoothing, dwell or lock to wait out) when that proxy sits at least this far inside the room; a proxy on a shared wall anchors things on both sides of it. 0 turns it off |
| `calibration_target` | `sextant` | where Apply writes: `sextant` or `bermuda` |
| `correction_close_fade` | on | fade a proxy's calibration stretch out at close range (see [calibration](calibration.md#close-range)) |
| `correction_fade_near_m` | 1.0 | a reading this close gets none of the stretch |
| `correction_fade_far_m` | 2.5 | from this far the stretch applies in full |
| `subzone_lock_release_m` | 2.5 | how far a still thing's fix must leave its spot before the room lock stops holding it there |
| `restore_state_secs` | 300 | how long a restart may take and still resume the elections rather than start cold. Five minutes covers a Home Assistant restart; a whole-host reboot (an operating system update) often takes longer, so raise it before one if you would rather keep the durations. Past the window Sextant logs a warning saying by how much, and still keeps each thing's last sighting, so "away since" stays right |
| `away_after_secs` | 900 | when the Live list stops waiting for a thing and calls it away |
| `exit_quiet_secs` | 120 | a person or dog last heard in a room marked **Has an outside door** (Edit page) reads **Outside** once quiet this long, instead of being held in that room (a cat stays held); 0 turns it off |
| `exit_door_secs` | 300 | where the room's outside door has a contact sensor (Edit page, **Outside door contact**), they read **Outside** only if some outside door was open within this long of when they were last heard; 0 = doors are not asked |
| `watch_still_secs` | 14400 | for a watch whose lock state is unknown ([things](things.md)): a watch that had been still this long (4 hours) when its owner's phone went to another room was left behind, so the phone places the person; a watch still for less keeps speaking for them once both are at rest (when the phone is on another floor, 10 minutes is enough); 0 turns it off |
| `together_m` | 5 | a phone within this many metres of its owner's worn watch, on the same floor, places the person instead of the watch ([things](things.md)): more proxies hear a phone, so its room holds steadier; 0 turns it off and a worn watch always places them. A phone shut in a room that moves, outside it, this close to the worn watch outside it for 30 s is let out of that room ([occupancy](occupancy.md), `door_leave_secs`) |
| `together_wait_secs` | 15 | a phone further than `together_m` from the worn watch for this long was left behind, and the watch places the person |
| `together_hold` | on | while the phone and the worn watch name neighbouring rooms (outlines within 2.5 m) and the watch's room is the one the person was in, the watch places them; they move once the two agree. Stops a phone fix just over the wall flipping someone sitting near it between rooms. Off: the phone always places them while the two are together |
| `gps_leave_m` | 200 | a person gone quiet is held in their last room until `away_after_secs` runs out, unless a GPS fix made since the last sighting (the first source's, or another source's newer one: [People](automation.md#people)) puts them outside the home zone and at least this far from home (past its own accuracy), when they are away now. The same fix, made more than 10 s after the access point last heard their phone (UniFi's `last_seen` less its `idletime` once it has been idle 90 s, as it keeps listing a client for minutes after it stopped hearing it; `last_seen` before that), overrules a Wi-Fi tracker that still reads home; 0 turns both off |
| `wifi_confirm_secs` | 300 | a Wi-Fi tracker reading home must stand this long before it starts a visit for someone BLE has lost (a router holds a client for minutes after it left); a visit already under way is carried on at once; 0 turns it off |
| `person_log_hours` | 48 | keep a per-person line every cycle (result and inputs, among them the GPS fix's distance from home `gps_m`, its accuracy and age, and the phones' Wi-Fi networks) in `config/sextant_person_log` for this many hours, to find out why a location or arrival was wrong, and for the room use on the [Advice](advice.md) page; 0 = off |
| `sleep_start_hour` | 22 | the night the "Slept In" sensor counts starts at this local hour |
| `sleep_end_hour` | 6 | and ends at this one (it may wrap past midnight) |
| `fingerprint_marks_scope` | `class` | whose location pins place a thing: `own`, `class` (also things of its class) or `all` |
| `history_hours` | 6 | hours of position history kept (scrubber, timeline, Activity), 1 to 168 |
| `stale_after_secs` | 120 | unheard this long, a thing is drawn as a ghost on Live (display only) |
| `nearest_proxy_secs` | 120 | another proxy takes over a thing's nearest-proxy sensor only after it has read 20% closer for this long without a break; changes that sensor only, not rooms or positions. 0 turns the hold off |
| `mmwave_fusion` | on | a thing whose Bluetooth fix is near an mmWave target is placed on the target |
| `mmwave_auto_pins` | on | one still target and one still thing make a location pin |
| `mmwave_pair_m` | 1.5 | how near a thing's Bluetooth fix must be to claim a target |
| `mmwave_merge_m` | 0.8 | two sensors' targets this close are one person seen by both |
| `robot_poll_secs` | 30 | how often an active robot is asked where it is; docked robots are not polled. Roborock fetches and parses its map; Ecovacs uses Home Assistant's `ecovacs.raw_get_positions` action while the geometry sensor continues to provide alignment data. |
| `election_log_hours` | 0 | keep every floor election (each cycle's per-floor candidates, odds and winner, per thing) for this many hours in `config/sextant_election_log`, for `tools/replay_floors.py`; a thing whose latest advert holds an iBeacon frame also gets `beacon` (its minor per company id, the age in seconds of its newest frame from any proxy, and `seen`: each 0xFFFF minor any proxy heard since the last cycle, plus its latest), so a collar's Shake or Fall slot shows when it fired, and for a Holy-IoT collar `share` (`n` framed cycles in the last 2 minutes and the share of them that heard `shake` and `fall`) (a cycle can miss a short burst: `config/sextant_collar_log` has a line, kept 48 h, each time a collar's minor changes) (the field's help line shows how much disk it holds now); about 150 MB a day for twenty things before each finished hour is gzipped to about a sixth, so 0 (off) unless you are chasing a wrong floor. Setting it back to 0 stops the writing and deletes the files already written (once, on the next cycle); `sextant/election_log/clear` deletes them without switching it off |

Two more live at the top level of the layout: `position_timeout` (seconds
before an unheard thing leaves the map, 300) and `thing_height` (the
default carry height in metres, 1.0; per-thing heights come from the
Things page).

## Recording cycles

`sextant.record_cycles` writes down everything the positioning reads, for a set
time, so that a change to Sextant can be tried on real days later. It is for
development, and only an administrator can call it.

- It reloads Sextant's code from disk to start, so an installed update is loaded
  too. It stops by itself after `hours` (1 to 72, 24
  unless you say otherwise) or once the recording holds `max_mb` megabytes (16
  to 8192, 4096 unless you say otherwise). A notification says when it has ended.
- Each recording is a folder in `config/sextant_cycle_log`. A restart before the
  time is over starts a new one. Sextant never deletes them, and does not start
  another while the folder holds more than 8192 MB.
- To stop early, call it with `stop: true`. It also stops, with a notification, if
  the disk cannot keep up, Bermuda does not answer or something fails. The log
  then has a warning that says why and what was waiting to be written.
- It needs the Bermuda fork's API to be answering: lines are written only once
  Bermuda has said which ids to replace, so without it the recording stops early,
  with the same notification as for a slow disk.
- That folder is inside Home Assistant's config folder, so every backup includes
  the recordings, at their full size, until you delete them.

A recording holds where people were, minute by minute, and where the house is.
The ids of phones and watches are replaced, but names are not: do not share it.
