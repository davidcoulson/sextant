[Sextant](../README.md) › How positioning works

# How positioning works

Each cycle (15 s by default) runs this pipeline per thing.

**Distances.** Bermuda's smoothed distance per proxy, or with
`distance_estimator: median` the median of the recent raw RSSI samples
converted with Bermuda's own path-loss parameters, which is symmetric where
Bermuda's running minimum reads far proxies short. Calibration factors and
the proxy and thing heights are applied here: a slant range becomes a
horizontal one before it reaches the solver. A proxy 1 m or more above a pet
or robot (thing height 0.5 m or less) drops any reading under 90% of that height: a ceiling light cannot
hear a cat closer than the drop to the floor. Readings under 0.5 m are
weighted as "right here" rather than by 1/r².

**Which proxies.** Every proxy within `solver_near_always` metres plus the
nearest `solver_max_receivers`, dropping readings beyond `solver_max_range`
once three remain. Beyond eight metres a BLE range is mostly noise.

**The fit.** A bounded, robustly weighted least-squares trilateration in
pure numpy (`solver_numpy.py`, benchmarked against SciPy on a 48-proxy
layout), run in the executor. Spiky readings are down-weighted rather
than dropped. A fix that lands outside every room is snapped to the
nearest room, unless it stays more than `outside_margin_m` beyond every room for
`outside_secs`, when the thing reads **Outside** instead (`kind: outside`, and
`outside_m` in its fix). Only the ground floor (level 0, or a plan's only floor
when none has a level) has a way out: on any other floor the fix is always snapped into a room. A dog has a second way out, since a garden fix lands
in a room all the same (no proxy out there pulls it out): heard by no more
than `outside_faint_prox` proxies with the nearest `outside_faint_m` or more
away, for `outside_secs`, it reads **Outside** too, and comes back in once a
proxy is within `outside_near_m`. And once no proxy hears her at all, a dog whose GPS tracker (her collar, set on the People card) says home reads **Outside** rather than home. Never for a cat. A fix in a no-go area is snapped out of it, to the room the
thing is already in while that room's wall is within 1.5 m of the nearest one
(a fix inside a void is no evidence for either side of it).

**Fixes on the walls.** A fix that lands outside every room is snapped to the
nearest room (unless it reads Outside, above), which puts it on that room's wall. A history full of dots along
the walls means fixes are landing outside the rooms: proxies reading long
(not calibrated yet), proxy positions that are off, or a floor plan that is
not lined up with the one above or below. Check the proxies sit where the plan
says, run [calibration](calibration.md), and add location pins where a thing
sits often.

**Fingerprints.** Every proxy that advertises is heard by every other
proxy, so Bermuda continuously measures a labelled vector of ranges at a
known position: one reference fingerprint per proxy, for free. With
`position_estimator: fused` (the recommended setting once the reference
database has a minute of samples) a thing's vector of ranges is matched
against those references and the fix is blended,
`(1 - fingerprint_weight) × fit + fingerprint_weight × fingerprint`. A
wall that makes a proxy read the thing long makes it read the references
behind that wall long too, and the comparison cancels it. The gain
between probe beacons and things is learned from the things themselves
(`fingerprint_auto_gain`): a shared gain, plus a faster multiplier per
thing, because a watch reads weak and a Tile reads hot. It is published
per fix as `fp.gain`. A match whose scale still disagrees with the thing
counts for less (`fp.trust`, zero at a factor of three). A floor with only
one or two proxies can compete on its fingerprint. Any thing can opt out
from its dialog on the Things page: **Positioning** is the estimator for
that thing alone, so a tag the fingerprint makes worse can be geometric
only. The references are sampled from the proxies' own beacons, and a proxy
set up to forward those only during a calibration run (it follows
`binary_sensor.sextant_calibrating`) sends none otherwise: a home on the
fused or fingerprint estimator wants the add-on
[Sextant Calibration](calibration.md) installed, with auto-calibration on.

**Smoothing.** A constant-velocity Kalman filter on the position, in
metres so it behaves the same on any plan resolution; it resets on a floor
change or an absence.

**Floors.** Every floor with three or more proxies hearing the thing is
solved and scored by how well its fit explains all of its proxies. A
through-ceiling reading fits one proxy and contradicts the rest. Scores
are scaled by proximity (the mean of the `floor_proximity_k` nearest
distances on this floor, or the nearest alone when it reads under
`floor_proximity_near_m`, against the best competing floor; `gated`, or the
weighted `geometric` mean of fit and proximity, see
[`floor_proximity_blend`](tuning.md)) and by the floor's `bias`, then
smoothed; a challenger must lead for `floor_switch_secs`, by a margin that
grows with the incumbent's tenure, or by any amount without a break for four times as long. All the smoothing here (floors, rooms,
spots) and the hold timers are per second of wall clock, tuned at the 15 s
cycle, so a faster refresh gives more fixes rather than jumpier ones.

A pet whose motion collar has said still for `floor_collar_still_secs` (two
minutes) keeps its floor against a lead under the margin, however long that
lead lasts: a cat seldom changes floor without its collar moving. Meg on the
Catwalk bed was put in the Foyer below twice in an hour by a lead of 0.03,
his collar still throughout. A lead over the margin still wins after the
dwell, and one shake lets the election run as before until the collar has
been still that long again. The cost: a pet put on the wrong floor while it
moved is held there against a small lead too, until the collar moves again.

A proxy mounted between storeys - a basement ceiling light a foot and a half
under the floor above - hears the room overhead about as well as its own. Turn
off *Use for floor choice* in its panel on the Edit page and it still helps
place things on its own floor, but it no longer counts toward which floor wins:
it is left out of the proximity term, of the nearest-proxy test that decides
which floors are solved at all, and of the fit score's corroboration. The voting
proxies it pushes out of the eight nearest are still counted in that fit score
(not in the position), so a room full of such lights does not cost its floor
the count. A
floor whose proxies are all position-only is scored on them anyway.

A wall tablet or phone panel used as a proxy often reads things across the
room as under a metre away. Set *Counts only within* in its panel on the Edit
page (for example 0.4 m) and it only counts when Bermuda reads a thing closer
than that - someone standing at it. Farther readings are dropped before the
solve, the floor election and the near-proxy anchor, as if the panel had not
heard the thing. The cut-off is on Bermuda's own distance, before the proxy's
correction and any per-thing trim.

**Bias fields.** A floor's `bias` is one prior for the whole plan, and a
house is not uniform. Over a slab the floor below is attenuated and the
election has an easy time. Beside a void — a catwalk over a foyer, a gallery
over a great room — both floors hear the thing line-of-sight, fit it equally
well, and nothing in the evidence separates them. So a floor can carry a
*bias field*: a coarse grid of multipliers over its plan, sampled where
**that floor's own solve** put the thing, and multiplied onto the scalar.
Paint the catwalk up ("a fix that lands here is to be believed") and the
void itself down ("there is no floor here to stand on"). Because a field is
only ever read at its own floor's fix, it needs nothing to line one floor's
plan up against another's. It is sampled bilinearly, so a fix jittering
across a cell edge moves the bias smoothly instead of flickering it.

**Registration.** Pins placed on the [Edit page](edit.md#lining-the-floors-up)
- the same named point on two or more floors - give each floor a rigid
motion into one *house frame* in metres, and an `elevation` gives it a
height. The fit holds each floor's measured scale and reports the scale the
pins imply rather than absorbing the difference, so a drawing error shows up
as a number instead of hiding inside the alignment. Registered floors
publish each candidate fix in house coordinates as well.

A flat field is all ones and changes nothing, to the last digit — lay it
first, confirm nothing moved, then shape it. Set it with
[`sextant.set_floor_bias_field`](automation.md#services). Every cycle
publishes each contending floor's own fix and score as `floor_cands`, and
`tools/floor_field_replay.py` re-scores a log of those under a proposed
field, so a stroke can be graded against what really happened before it
ships.
`election_log_hours` on the Tuning page keeps those cycles on disk, and
`tools/replay_floors.py` replays the whole election - margin, dwell,
proximity weight - over them (see [Tuning](tuning.md)). While it records,
each floor's entry also carries `cross`: the fix that floor would have
had with the other floors' proxies helping (their plan positions carried
through the pins, the slant shortened by the storey between them, half
weight, 6 m at most). It is logged only; nothing is placed by it yet.
`tools/replay_cross_floor.py` reads the log and says which fix was
steadier, more often in the published room, and closer to the proxy a
thing was sitting on.
`tools/receiver_report.py` reads the same log and lists, per proxy,
how often it was in the elected floor's fix and how far its ranges sat
from that fix (a steady bias means a misplaced or miscalibrated
proxy), with the placed proxies that never took part. The Health
page shows the same report for the last six hours under **Proxies
against real fixes**. Finished hours of the log are gzipped; the tools
read both.

**Rooms.** Membership, not a point test: samples on the filter's error
ellipse are attributed to rooms and the shares smoothed. The current room
holds until a challenger leads by `zone_switch_margin` for
`zone_switch_secs` - or, when the challenger is not next door (its
outline more than 2.5 m from the current room's, the same rule the
far-move KPI counts by), by `far_move_margin` for `far_move_secs`:
walking there passes through the rooms between, which a real move shows
and a fix that jumped does not. A thing slower than `stationary_speed` for
`stationary_secs` is on a table and its room locks - but only a room it
has earned, held for that long already and still the best-supported, so a
first guess after a restart is never frozen. It unlocks after
`zone_unlock_secs` more than `zone_unlock_margin` outside, when it clearly
moves, or when the locked room has kept under a tenth of the evidence for
twice `zone_unlock_secs`: the lock holds through jitter on a boundary, not
through the thing being somewhere else.

**A clear move.** A fix with nine tenths of its uncertainty in another room
and `zone_clear_inset_m` in from that room's walls, for `zone_clear_secs`,
changes the room at once: no smoothing, dwell or lock to wait out. A thing
resting by a wall splits its evidence and stays under the rules above.

**Put down.** A carried thing - a bag, a wallet, a laptop, AirPods in their
case - with no person's phone or watch placed on its floor is sitting where
someone left it. It changes room only after another room has led for
`unattended_move_secs` (two minutes) without a break, so a quiet night does
not walk it into the next room.

**Proxies first.** Off by default, and logged either way (`cross` in the
election log) so it can be compared with the published room first. With
`zone_cross_secs` set (4 s was tested), a phone or watch takes its room
from the proxies before the position. Each room scores the sum of
1/(metres + 0.3)² over the four nearest proxies heard, on any floor
(a proxy with "Use for floor choice" off is left out: a row of ceiling
lights next door otherwise outvotes the room's own proxies). A room
whose score is 1.3 times the current room's challenges, but only while the
distances show a walk: its nearest proxy reads under 0.6 of its own
30-second average, or the current room's reads over 1/0.6 of its own. Held
4 s, it wins, and takes the floor with it (`zone_cross_floor`). A lead of
2 times held 30 s wins without the walk. While a proxy in the current room
hears the thing, the fix does not move it out for two minutes
(`zone_cross_stay_secs`): a proxy just through a wall hears a phone on
the couch behind it. A thing that is still (its room locked, or the filter
under `stationary_speed`) is claimed for a room its dot is not in only after
20 s (`zone_cross_still_secs`): one fade of a proxy next door passed the
4 s hold 45 times in three hours on Michelle's phone on the Kitchen counter. Replayed over 14 hours
against Bermuda's area for two phones and two watches: median lag 8.5 s
(17 s with the agree rule alone), 22 short bounces (28). The floor pull
made stairs quicker and put the things on a different floor from Bermuda
6.2% of the time instead of 5.4%. The share of time in the same room as
Bermuda did not change (84%): it is quicker to follow a walk and no more
often right. Where no proxy of the room is among the nearest it names the
wrong room and the fix cannot correct it: a phone at the Kitchen peninsula
read Morning Room. A proxy placed in the wrong room misleads it directly.

**Agreed.** A phone or watch also moves at once when its fix is in another
room and the nearest proxy it hears is in that room too, for
`zone_agree_secs` (4 s). The fix wanders 2-3 m and the nearest proxy flips
between neighbours, but they fail differently, so the two together need no
lock or dwell. Replayed over 14 hours against Bermuda's area for two phones
and two watches (62 moves), the median lag behind Bermuda fell from 34 s to
17 s, for 28 short bounces where there were 18; following the nearest proxy
alone gave 13 s and 664 bounces. Pets are left out: their bounces more than
doubled. The time a thing spent outside a room that then unlocked also now
counts toward the next room's dwell, whenever that room gets its lead.

**Parked.** A thing that cannot move by itself (the same classes), once its
room has locked, is parked where its point was. Its fit can creep a metre or
more over a room line with no speed at all, so it leaves that room only when
its point has stayed `park_move_m` (3 m) from where it parked for
`park_move_secs` (a minute). On the night of 2026-12-01 a laptop at the
kitchen's edge flipped to the foyer for hours this way; no creep that night
held 3 m for 40 s. A proxy it sits on still moves it at once, and a room
left with almost no evidence for five minutes lets it go, so a wrong first
lock or a short move does not stay wrong for good. A tag with motion slots
says more: once it reports movement it is no longer parked, and the usual room
rules follow it (a knock on the table moves nothing, since another room still
has to win). While it reports still, a point up to `motion_hold_release_m`
(4 m) off does not let it go; further than that, the distance rule applies as
usual. Replayed over that night,
the laptop, backpack, purse and office AirPods kept their rooms while
Michelle's AirPods still followed her upstairs. A parked thing keeps its
floor too: a lead under the floor margin has to last 15 minutes, not 5. The
same laptop on the kitchen peninsula, about as close to the bedroom above as
to the kitchen, lost its floor three times in an hour to leads of 0.02 that
lasted 5 to 7 minutes. A lead over the margin (it was carried) still wins
after the usual dwell.

**Across a restart.** A cycle's state - each thing's filter, its room and
spot elections with their smoothed probabilities and timers, the proxy it
is anchored to, and when it arrived where it is - is written to `.storage/sextant_runtime` every two
minutes and again on a clean stop. A restart reads it back and carries on,
as a starting point the next readings can disagree with, so a thing keeps
its room and its spot instead of re-earning them and a person does not
follow whichever of their things settles first. Past `restore_state_secs`
(five minutes) the elections are stale and only each thing's last sighting
is kept, which is what the Live page shows as *away since*.

**Spots.** The same election scaled down: the share of the ellipse inside
each spot of the elected room, entered at `subzone_enter_prob`, left at
`subzone_unlock_margin` outside, every change waiting
`subzone_switch_secs`. Two things speak beside that share, each lifting it
to at least their own strength: a [proxy on the spot](edit.md) that hears
the thing close and clearly nearest, and the share of a fingerprint fix
that came from [pins](live.md#location-pins) inside the spot. The pins
matter where the proxies cannot help - a cat lying on a couch makes the
couch's own outlets read about twice too far - and only speak for a thing
on or beside the spot, since pins are shared by a class. A locked room
keeps its spot while the fix stays within `subzone_lock_release_m` of it:
a still thing's fix wanders, often further than a bedside table is wide,
but a pet that crossed the room has really left. A spot can be limited
to certain [classes](things.md) — a bedside table to a phone, a watch and
keys, a cat bed to the cat — and is then not a candidate for anything else
at all, so the cat bed never competes for the phone. A spot with no classes
set takes any thing, which is how every spot drawn before this behaves.
Three of the classes stand for a family: **Person** also takes a man, a woman
or a child, **Pet** also takes the dog or the cat, and **Bag** also takes a
backpack, a purse or a piece of luggage. The picker shows the
members of a family you have picked outlined, so a spot's real reach is on
the screen. It does not work the other way round — a spot asking for Man is
not satisfied by something classed merely Person.

**Near-field anchor.** A thing one proxy reads inside `anchor_max_m`
with every other proxy at least `anchor_ratio` times farther, for
`anchor_secs`, is placed on that proxy: a watch on the bedside table next
to its proxy, not 1.7 m away where the far proxies' errors pull the fit.
Released once the reading opens past `anchor_release_m`, or another proxy
reads the thing closer, for `anchor_secs`.

**Calibration.** Probe-to-probe ranges against the placed positions (3D
when both proxies have heights) solve a per-proxy multiplier, normalised so
they never rescale everything at once. A multiplier is exactly a
per-scanner RSSI offset in Bermuda's model, which is how
`calibration_target: bermuda` writes it. The runs and the solve are the
add-on [Sextant Calibration](calibration.md)'s; Sextant itself matches the
proxies, hands it their ranges and stores the factors it hands back.

## Routine: where a thing usually is

Sextant counts the time each thing spends in each room, by weekday or weekend and hour of the day, from the rooms it is confident about, and forgets with a half-life of three weeks. A thing on the line between two rooms then switches a little more easily into the room it is usually in at that hour and a little less easily out of it (`habit_margin_gain`, 0.1: at most that much on the lead a challenger needs). It never overrides clear evidence, needs about 20 minutes in an hour slot before it says anything, and is kept in `.storage/sextant_habits`. Set `habit_margin_gain` to 0 to turn it off; delete that file to start over.

The pull is set per class: in a thing's dialog on the Things page, "Routine pull for every <class>" (0 to 0.3). Blank uses `habit_margin_gain`, except pets, which default to none because a tag on a dog or cat has no routine to lean on. Every thing still learns its own history either way.

The same history can weigh the floor election too (`habit_floor_weight`, 0 = off by default). Each floor's score is multiplied by the share of this hour the thing is usually on that floor, raised to the weight, and a floor it is never on at that hour still counts as 5%. At 0.25 a dog asleep upstairs at 03:00 nine nights in ten has its upstairs score multiplied by about 0.97 and the ground floor's by about 0.56, which holds it upstairs through the readings that dip, while a plain walk downstairs still wins. It is set per class in a thing's dialog ("Floor routine for every <class>", 0 to 1; blank uses `habit_floor_weight`), so it can be tried on the dogs first. It is skipped while the thing's charging sensor says it is charging, and for a watch whose advert says it is off a wrist: either sits where it was put, not where its owner usually is. The election log shows each floor's factor as `habit`. It only applies at an hour when one floor has at least `habit_floor_min_share` (0.7) of the thing's time: a cat that roams the house in the afternoon has no floor to be held to then. Replayed over 40 hours of the election log at weight 0.2, a gate of 0.6 to 0.75 kept a dog's nights upstairs right and halved the extra cat moves the prior missed without it; 0.8 lost the nights.

Spots are counted the same way, inside rooms the room election is sure of. They pull nothing yet; with the rooms and floors they show as the `usual_*` attributes on a thing's sensors (see [automation](automation.md)).

A holiday or a day off is not the routine. `sextant.pause_habits` stops both pulls and the learning until a time (`until`) or for a number of `hours`, for some `things` or `classes` or, with neither, for everything; `sextant.resume_habits` ends every pause. Pauses are stored with the floor plan, so they survive a restart. `sensor.sextant_habit_pauses` counts the pauses running; its `pauses` attribute lists each one's end and the things or classes it covers, and `until` is when the last one ends. An automation can call it from a holiday calendar:

```yaml
triggers:
  - trigger: calendar
    event: start
    entity_id: calendar.holidays
actions:
  - action: sextant.pause_habits
    data:
      until: "{{ trigger.calendar_event.end }}"
```
