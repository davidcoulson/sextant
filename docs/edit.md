[Sextant](../README.md) › Edit

# Edit

![The Edit page: rooms, spots, proxies, alignment anchors and an mmWave sensor's field of view on the plan, with padlocks per layer and undo](../img/screenshots/sextant-edit.png)

A room can be linked to a **Home Assistant area** (and a floor to a Home
Assistant floor): pick it on the selected room, or press **Link rooms to
areas** to link every unlinked room on the floor to the area of the same
name. A room is a shape on a plan and an area a grouping of devices, so
they stay separate things, but linked, the room's label and the Live list
show the area's icon (and **Use area name** on the room renames it after
the area, when the two differ), and the sensors of a thing in that room carry
`area_id` (and `floor_id`), so an automation can act on the area itself:

```yaml
action: light.turn_on
target:
  area_id: "{{ state_attr('sensor.alex_sextant_person_location', 'area_id') }}"
```

**The toolbar** shows the four tools used every day: Select, Room, Proxy
and Spot. Round spot, No-go, Scale, Anchor, mmWave, Wi-Fi and Note are under **More
tools** (the **⋯** button); the one in use shows in the toolbar until you
go back to Select. A selected item's card shows its main fields, and the
rest are under **More options**. A new room offers this floor's Home
Assistant areas first, and takes the name of the one you pick.

What you select opens at the top of the side panel. The set-once parts -
floor alignment, floor bias, adding a floor and the save history - are folded
under **Floor setup**, which opens by itself while the Anchor tool is in
use. The padlock in the toolbar is the **Layers** menu: lock rooms, spots,
proxies or anchors to reach what is underneath them.

To rename a floor, use **Map** and choose **Rename floor** in the floor card's
**More actions** menu, alongside **Delete floor**. Enter the new name in
the dialog and press **Rename**. Save or discard other edits first. The rename is
saved immediately, keeping the map, rooms, spots, calibration pins, robot
alignment and learned routines. It does not rename the linked Home Assistant
floor. Previously recorded history and saved plans keep their original names;
live positions refresh on the next positioning cycle.

**One room at a time:** the focus button next to it lists the floor's rooms.
Pick one and the map zooms to that room and fades the rest of the floor, so
you can place its proxies, spots and sensors without the whole plan in the
way. The room's name then shows in the toolbar; click it, or pick **Whole
floor**, to go back.

**Keys:** **Esc** cancels whatever is in progress. In the middle of a drag
it puts the item, and anything it carried, back where it was; while drawing
it drops the shape; otherwise it returns the tool to Select, then clears the
selection. **Ctrl/Cmd+Z** undoes and **Ctrl/Cmd+Shift+Z** (or **Ctrl+Y**)
redoes, as do the Undo and Redo buttons. **Delete** or **Backspace** removes
what is selected. While drawing, Ctrl/Cmd+Z, Delete and Backspace take back
the last corner instead. None of these fire while you are typing in a field.

**Moving a room** by dragging its body takes its spots along. Hold
**Shift** to take everything inside it as well: proxies, mmWave sensors,
access points and notes. Anchors never move, because they are how the floors
line up. A dashed outline marks where the room started, and dropping it close
to that outline snaps it exactly home.

Changes live in the page until **Save**. Switching floor, leaving the Edit
page, or reloading asks first, so a draft is not lost by accident;
**Discard** throws it away on purpose.

The same map as an editor. Place proxies from a searchable list of the
scanners Bermuda knows (a proxy belongs to one floor), drag them, give them
a mount height. A dragged proxy snaps onto a wall within about 25 cm, a few
centimetres inside the room you are dragging it from, and stays on that
side until you pull it well past the wall: a proxy in an outlet or a switch
is part of the wall, and which side it lands on decides which room it
counts for. Hold Alt to place one freely. A proxy's panel also has **Use in
positioning**: off keeps it out of the solve, the floor election, anchoring
and spot evidence while it stays placed (drawn hollow), calibrated and
self-tested - for a proxy that hears fine but reads wrong where it sits
(metal under the counter, a range hood) and keeps dragging the fix its way. Draw rooms, spots and no-go areas as polygons: vertices
drag, edge midpoints add a vertex, right-click removes one. An edge within
7° of horizontal, vertical or 45° snaps exact as you draw or drag a
corner - the preview turns orange when it does - so right angles and cut
corners come out clean without aiming; a corner between two such edges
lands where they cross. Hold Alt to place a corner freely; a wall at any
other angle is never close enough to snap. The **Snap** button in the
toolbar cycles what snaps at all: everything, corners only, walls only
(proxies onto walls) or nothing, for a plan whose walls really do run at
odd angles; the choice is remembered. **Square up** on a selected
room or spot does the same to a shape drawn before. A selected spot also
takes its real size: measure the furniture, type the width (across the
plan) and depth (up the plan) in inches or centimetres, pick the corner to
keep where it is, and **Set size** makes the spot that exact rectangle.
**Make round** makes it a circle of that size instead (an oval if width
and depth differ), around the spot's centre: type the same width and depth
for a tree or a round table. The **Round spot** tool (under More tools)
draws one directly: click the centre, then the edge; the radius shows as
you move. A round spot is stored as an ordinary 16-sided spot, so its
corners drag like any other.
A spot's **On** switch turns it off without deleting it - a Christmas
tree in January: an off spot is drawn faded and dashed here and nowhere
else, positioning ignores it and its spot sensors go away. Switched back on
next December, it is matched again and its sensors come back with the same
entity ids. An automation can do the same with `sextant.update_layout`
(kind `subzones`, changes `off: true`, or `off: null` to switch it back on).
**Proxies on this spot** names the proxies sitting on or against the
furniture (a nightstand, an outlet at each end of a couch): when one hears a
thing close by and clearly closer than every proxy not on the spot, that
counts as the thing being on the spot, however wide the position estimate
is. Its weight fades as the reading grows (full within
1.2 m, none from 2 m) and as another proxy reads nearly as close, so being
the nearest proxy from across the room says nothing; the edges are on the
Tuning page under Spots. **Entry share** overrides the Tuning page's
`subzone_enter_prob` for this spot alone; blank uses it.
Pinch to zoom on a phone or tablet. Set the scale
by measuring a known distance. Give a floor a *level* (0 ground, -1
basement, 1 above) for ordering and an election *bias* (1.15 gives the
ground floor a standing head start; where one number for the whole floor
is too blunt, see [bias fields](positioning.md)). **Show floor bias**
under the floor's settings colours the plan by where its election prior
leans against a neighbouring floor's, at the same place in the house: grey
where the two are even, green where a thing leans to the other floor, red
where it leans to this one. The Basement and the Second Floor are compared
with the floor nearest in level; a floor between two picks either. It
shows the saved layout. Padlocks lock rooms, spots and
proxies against selection so you cannot drag a wall while placing a proxy;
rooms start locked. A locked room can still be clicked to see and change
its settings; only its shape is held. A spot belongs to one room: the room under its first
corner (or under its middle, if that corner is outside every room; a round
spot goes by its centre). Save
trims any part that pokes through that room's walls, and a spot dragged
wholly into another room moves to that room. A selected spot can be limited to the thing classes it
takes — pick phone, watch and keys on a bedside table, cat on a cat bed —
and nothing else will be placed there; pick none and it takes anything.
Person also takes a man, a woman or a child, and anything that stands for
a person (their phone or watch, set on the Things page); Pet also takes the dog or the
cat, and Bag also takes a backpack, a purse or luggage — shown outlined in
the picker so the spot's reach is visible.
Undo holds fifty steps. **Adjust rooms** squares
near-rectangles, snaps neighbours to shared walls and removes overlaps
with a live preview. Nothing is written until Save, unless **Auto** next
to Discard is on: then the plan is written a couple of seconds after each
change, once nothing is mid-drag or mid-draw. Every write, by hand or
automatic, keeps a copy of the plan it replaces under History, and a
change that would break a shape (a spot squashed to a line, say) is never
written quietly: auto-save says so and waits for Save, which asks.
A save sends every floor whole, so before each one the editor checks the
stored plan is still the one it loaded. If another tab, another person or
the Health page's **Move it there** changed it meanwhile, auto-save holds
off and Save asks first; **Discard** loads the other copy.

## Colours and scale

A room is coloured from its name unless you pick a colour for it; a spot has a
colour of its own. Both offer Home Assistant's own colour list, so they match
the rest of Home Assistant and follow the theme, or **Custom…** for any colour.

The scale bar sits over the zoom buttons. On a floor with no scale it reads
**No scale**: click it to start the Scale tool.

## A busier plan than the map needs

A plan drawn for a builder carries a tile hatch over every floor, room
names, room dimensions and a title block. Sextant draws its own rooms,
proxies and things on top of it, and all that ink competes with them —
badly, on a phone. `tools/clean_floorplan.py` strips a plan down to its
walls and door swings, which is all the map needs behind the rooms you
draw:

```bash
python3 tools/clean_floorplan.py "Ground Floor.jpg" -o "Ground Floor.png"
```

It keeps the image's pixel dimensions, so the floor's scale and everything
already placed on it still line up; upload the result as that floor's plan.
What separates a wall from the rest is mostly weight, so `--thick` is the
knob that matters: raise it if hatch survives, lower it if walls break up.
Two other passes handle what weight cannot: `--diagonal` drops the
45-degree rules that fill an "open to below" area, which are drawn as
heavily as a wall, and `--dashes` drops dashed lines, which mark what is
not built on this storey. Keep the original — every plan is drawn
differently, and this is a one-way trip.

## mmWave sensors

An mmWave presence sensor that tracks people as coordinates - an Everything
Presence Pro or Lite, an Apollo R PRO-1, anything reporting
`target_1_x` / `target_1_y`, or an Inovelli Blue mmWave switch (VZM32-SN)
whose targets come as one `mmwave_targets` list - can be put on the plan
with the **mmWave** tool. Click where it is mounted, pick the device (Sextant finds every
device with enabled target-coordinate entities), and turn the marker the way the
sensor faces: 0° is straight up the plan, clockwise from there, with quick
buttons for the four walls and 15° nudges. The wedge drawn from it is what
it sees: the range set on the device, ±60° either side.

The Inovelli switch fills its `mmwave_targets` list only on Zigbee2MQTT with
`mmWaveTargetInfoReport` turned on. On ZHA it has no such entity and is not
offered; with reporting off it may still be offered but shows no targets.

A sensor that only says someone is there, with no coordinates, does not go
on the plan with this tool: add its occupancy `binary_sensor` to the room's
inputs in the room setup's **Who is here** step instead.

While it is selected, its targets show as pink dots, placed as the draft
has it, refreshed every two seconds. Walk straight away from the sensor:
your dot should follow the wedge's centre line. Off at an angle, turn the
marker; moving the wrong way sideways, turn on **Flip left/right** (makers
disagree on which side positive x is). An installation angle set on the
device already turns the coordinates it reports, so face the marker the way
that turned frame points.

**Line it up** does the turning for you. Stand still a couple of metres out,
off to one side of the centre line, press **Freeze** on the dot that's you,
then tap the plan where you were really standing. The card says how far to
turn the marker (and to what), and for a sensor on the wall whether the
distance read long or short - a mount height that accounts for it is
offered alongside. **Apply** puts the change in the draft; Save keeps it.
One spot gives a rough answer, so do it again from somewhere else to check.

**Mounted** is on the wall (the default) or on the ceiling. On the ceiling
the sensor sees a circle below it, sized by the mount height, and its x/y
are taken as offsets across the floor from the point below it; the facing
is the way its y axis points. An LD2450-type sensor (x and y only) is made
to look out from a wall, and the card says so if you put one on the
ceiling: looking down, it loses one floor direction.

A **3D sensor** - one that also reports `target_N_z`, such as the Hi-Link
LD6004 - reports positions across the floor already, so the height doesn't
change them, and it says how high each target is. Its dot shows that height
and a rough posture (lying, sitting or standing). Firmwares disagree on
what z means, so **Its z is** picks how to read it: down from the sensor
(the default on the ceiling), up from it (the default on the wall), or
height above the floor. Stand under it and check your dot reads about chest
height. Sensors with more than three targets are read in full.

**Mount height** is how high the sensor is. It measures a straight line from
there to your chest (about a metre up), so from 2 m up someone a metre out
reads 40 % too far and someone 3 m out 5 % too far; with the height set,
Sextant turns that into distance across the floor, and the wedge shows how
far across the floor the range reaches. **Counts people in** keeps its
targets to one room: by default the room the sensor is in (or on the wall
of), any room you pick, or "Everywhere it sees". These sensors see through
drywall, so without it someone on the other side of the wall is a target
too. Targets outside the room are hollow dots while you check it, and the
wedge is filled only inside the room. To stop it seeing past a doorway at
all, lower the max distance on the device itself.

Two sensors that can see the same spot both report whoever is there. Their
targets within `mmwave_merge_m` (0.8 m) of each other are one person - one
sensor's targets are always different people, however close, and so are two
sensors' targets kept to different rooms (two people either side of a
wall) - placed at the mean of the two, claimed once and counted once.

Saved, a placed sensor is read every half second (`mmwave_tick_s`), on
its own clock between the 15 s cycles, and each target is followed from
reading to reading as a track: smoothed, so a still person's dot does not
jitter; counted only once it has been seen for `mmwave_verify_s` (2 s), so
a reflection off a door that flickers for one reading is never a person;
and kept where the sensor lost it for `mmwave_hold_s` (10 s), so someone
who sits still, or crosses a doorway between readings, is not lost and
found again as somebody new. A room's **Stays occupied for** overrides the
hold for tracks in that room: give a bedroom minutes, since someone lying
still drops out of a radar's view. A target in a no-go area is never a
target: draw one over the stairwell, or the garden a window looks onto.

With its tracks, a placed sensor does four things:

- **Places things.** A thing whose Bluetooth fix is within
  `mmwave_pair_m` (1.5 m) of a target is put on the target, to a few tens of
  centimetres. Its Live card says "placed by" the sensor. Only things that
  go with a body can claim a target - a phone, a watch, a person, a pet, or
  a thing with no class - because the radar sees people and animals, not
  objects: headphones on the desk or a Tile on the shelf never take the
  person sitting beside them.
- **Takes location pins.** When every sensor that sees someone sees only
  them (one target each), one thing has claimed them, and both have been still for a minute, that is a location
  pin nobody had to tap - at most one per thing per half hour, never within
  a metre of that thing's last, and the newest 30 per thing kept. They join
  the pins you place yourself, as fingerprint references and in the
  accuracy score, marked as coming from the sensor.
- **Counts people without a device.** A target no thing claims - a guest, or
  someone whose phone is in another room - shows on Live as a dashed
  marker with a question mark, and in `sensor.sextant_untracked_people`
  (the count, with the rooms as an attribute). One the sensor has lost
  stays, fainter and marked held, until its hold runs out. A robot vacuum
  claims its target like any thing, so it is not counted, but it is not
  moved by it.
- **Fills the room sensors.** A room with a track in it is occupied
  (`binary_sensor.<room>_sextant_occupancy`) whether or not the person
  carries anything, and stays so through the hold: see
  [Rooms](automation.md#rooms) and [How occupancy works](occupancy.md).

A room's **Presence sensor** adds a plain occupancy sensor to the last of
those: one that says someone is there without saying where, such as the
LD2412 half of an Apollo R PRO-1. The room is occupied while it is on and
through the room's hold after it goes off. It sees a still audience that a
tracking sensor drops, counts as one person (`radar: 1`) whoever is there,
and works with or without an mmWave sensor placed on the plan.

`mmwave_fusion`, `mmwave_auto_pins` and `mmwave_rooms` on the Tuning page
turn the first, the second and the fourth off without removing the sensor.

## Wi-Fi access points

With Home Assistant's UniFi Network integration set up, the **Wi-Fi** tool
places the house's access points on the plan. Pick one from the list (every
access point the controller knows, with the HA area its device is in), then
click where it is mounted. The list then empties again, so pick the next
one before the next click. An access point that is already placed shows as
placed, with its floor if that is another one; drag a placed one to move it.

Selected, its card says whether the controller has it online, how many
clients are on it now, which of the people's phones and watches are among
them, and where people have been while their phone was on it. When that is
mostly another floor, the card asks whether it is on the right one.

Nothing positions by an access point: a phone's Wi-Fi association says
which access point it is on, not how far away it is. A placed access point
does two things:

- **It says where it is.** Until Sextant has learned an access point's
  footprint (see [Wi-Fi](things.md#wi-fi)), the floor and room it stands
  for are the ones it is placed in, ahead of its device's HA area.
- **It is on the map.** The Live page draws placed access points (the
  **Wi-Fi** switch over the map) as round blue markers with the Wi-Fi fan
  in them, so they are not mistaken for proxies. Point at one, or tap it on
  a phone, for its name and client count. An offline access point is red,
  and one the controller no longer lists (replaced or removed) is orange.
  The [Wi-Fi signal](live.md#wi-fi-signal) map is drawn on the same plan.

## Lining the floors up

Each floor is its own drawing, at its own resolution, cropped its own way,
so out of the box Sextant has no idea how they stack: it cannot tell
whether a spot on the Second Floor plan is above the foyer or above the
garage. **Anchors** fix that.

Pick points that run straight up through the house and that you can find on
every plan: outside corners, a stair post, a stair opening, a chimney
breast. Avoid interior room corners: interior walls move between storeys,
so the corner of a room upstairs is often not above the corner of the room
below, even when the plans make it look that way. With the **Anchor**
tool, click each one. An anchor lands exactly on a room corner when one is near
(hold Alt to place it freely), which is both easier than aiming and more
accurate. Then switch floor and click the same points in the same order: the
names carry over, so linking a floor is a row of clicks. An anchor is green once
its name exists on another floor, amber while it is on its own, and red if
it disagrees with the rest.

Under the Anchor tool, **Next anchor** says which name the next click takes: a
name another floor is waiting on (the first by default), or **New anchor** for
a point no other floor has yet - the choice holds while you place several.
**not here** beside a name says that point does not exist on this floor (a
post only in the basement), so it is no longer offered; **Not on this
floor** lists those, and a click puts one back. An anchor placed under the wrong
name can be renamed in its panel, or split off with **New anchor**. An anchor only
needs to be on the floors it links: each pair of neighbouring floors wants
three or more shared anchors, and a floor lines up with the one it shares anchors
with.

Two shared anchors line a floor up. Use four to eight, spread across the plan:
the extra ones turn into a check. The **Alignment** card says how closely
the anchors agree ("typically within 8 cm; worst is NE corner at 21 cm"), which
anchor to look at first when they do not, and what scale the anchors themselves
imply. With well-spread anchors that figure is usually better than the single
tape measurement behind the floor's scale, and one button adopts it. The fit
deliberately does not absorb a scale error on its own: floors that lined up
while every distance on one of them stayed 3 % wrong would be worse than
floors that visibly disagree.

An anchor on the wrong corner is the usual mistake, and an easy one: the room
upstairs runs a few metres longer than the room under it, or its wall is set
in from the wall below, and the "same" corner is not the same point. The fit
looks for the smallest set of anchors whose removal leaves the rest agreeing,
sets those aside and names them, rather than letting two bad anchors drag every
good one a metre off. On the plan, a grey ring marks where the *other*
floors put each anchor; an anchor that disagrees is joined to its ring by a red
line, so a wrong corner shows as a long red line rather than a number. Move
the anchor to its ring's corner, or to whatever point really is straight above
- or delete it, which is usually the better answer: an anchor does not have to
exist on every floor, it only links the floors that carry it.
Anchors sit on corners, where proxies and walls also are, so they have their
own lock under the padlock menu in the toolbar: lock them to reach a proxy underneath one.
With fewer than five shared anchors nothing can be set aside with any
confidence, which is one more reason to place more than two.

The anchors' scale is only offered when at least four anchors agree with each
other, and only when it differs from the floor's by 1 % or more; below that
the difference is smaller than the anchors' own placement error. A scale read
out of anchors that disagree is noise with two decimals. After adopting it,
re-run [calibration](calibration.md) on that floor.

Anchors cannot give the vertical leg. **Elevation** is how far this floor's
finished floor sits above the ground floor's: the ceiling height below it
plus the floor structure, usually about 30 cm (a foot). Left blank, a storey
is taken as 3 m.

Nothing uses the alignment to move a thing yet. What it does today is put
every contending floor's fix into one frame in the per-cycle telemetry
(`floor_cands[*].house`, metres), so it can be seen whether two floors that
both hear a thing agree on where it is. That is the evidence the next step -
letting a proxy on one floor testify about a position on another - will be
built on.

