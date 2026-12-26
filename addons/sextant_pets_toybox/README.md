# Sextant Pets Toybox

Extras for the pets that [Sextant](https://github.com/davidcoulson/sextant)
follows around the house, in Home Assistant:

- a **cat board** card: which cat moved most, on a podium or as level meters;
- **holiday and away pictures** on the cat board and on Sextant's where card:
  another photo of each pet at Christmas, at New Year and while it is away;
- the two sensors behind them, `sensor.sextant_cat_activity` and
  `sensor.sextant_holiday`. If Sextant made them before, Toybox takes them
  over with their history.

## What it needs

- Sextant @MIN_SEXTANT@ or later, installed and set up. If it is missing or too
  old, Toybox waits and Repairs says what to do.
- Home Assistant 2026.10.0 or later.

## Install

1. In the Home Assistant Marketplace, add
   `https://github.com/davidcoulson/sextant-pets-toybox` as a custom
   repository of the type Integration, and download it.
2. Restart Home Assistant.
3. Under Settings > Devices & services, add **Sextant Pets Toybox**. There is
   nothing to fill in.
4. Refresh the browser.

## Load an update without a restart

An update comes out after a Sextant release that changed Toybox, and has that
release's version number.

After downloading an update, run this action (admins only), then refresh the
browser:

```yaml
action: sextant.reload_code
data:
  integration: sextant_pets_toybox
```

A restart works too, and is needed when an update changes the config flow or
the requirements.

## The cat board

A leaderboard from `sensor.sextant_cat_activity`: points over the last day
and week, where a minute of running about counts four.

The card draws it with each cat's photo (its `person.<slug>` picture):
`style: podium` puts the top three on steps with a crown on the winner and the
rest under them; `style: meter` gives each cat a level meter that runs green,
amber, then red, scaled to the leader. A cat with no points sleeps. A tap opens
the sensor.

Toybox loads the card by itself, so there is no dashboard resource to add.
Edit a dashboard, choose Add card and pick **Sextant Cat Board**, or paste:

```yaml
type: custom:sextant-cat-board
entity: sensor.sextant_cat_activity
style: podium   # or meter
span: day       # or week
christmas_pictures:   # optional: by the cat's person slug (person.leela is leela)
  leela: /local/leela-christmas.jpg
  fry: /local/fry-christmas.jpg
new_year_pictures:    # optional: the same way
  leela: /local/leela-newyear.jpg
away_pictures:        # optional: the same way
  leela: /local/leela-away.jpg
```

Put the photos in Home Assistant's `www/` folder, which dashboards read as
`/local/`.

- A `christmas_pictures` photo shows on 24, 25 and 26 December, or whenever
  that cat is in a spot whose name has "christmas" in it, any case, such as a
  "Morning Room Christmas Tree" spot. A held last-known spot counts; an
  unavailable sensor does not.
- An `away_pictures` photo shows while that cat is away, which for a cat mostly
  means its collar is not heard (a flat battery). It beats the Christmas one.
- A `new_year_pictures` photo shows on 31 December and 1 January, and beats
  both.

Or as a markdown table:

```yaml
type: markdown
title: Most active cats
content: |
  {% set medals = ['🥇', '🥈', '🥉'] %}
  {% for span, label in [('day', 'Last 24 hours'), ('week', 'Last 7 days')] %}
  **{{ label }}**

  | | Cat | Points |
  |-|-|-:|
  {% for r in state_attr('sensor.sextant_cat_activity', span) or [] -%}
  | {{ medals[loop.index0] if loop.index0 < 3 and r.points > 0 else '' }} | {{ r.name }} | {{ r.points | round(0) | int }} |
  {% endfor %}
  {% endfor %}
```

## Pictures on the where card

Sextant's [where card](https://github.com/davidcoulson/sextant/blob/main/docs/recipes.md#where-everyone-is)
takes the same three pictures, for each person or pet:

```yaml
type: custom:sextant-where-card
entities:
  - entity: sensor.socks_sextant_pet_location
    person: person.socks
    christmas_picture: /local/socks-christmas.jpg   # 24-26 December, or in a spot whose name has "christmas" in it
    away_picture: /local/socks-away.jpg             # while away (a collar that is not heard counts); beats the Christmas one
    new_year_picture: /local/socks-newyear.jpg      # 31 December and 1 January; beats all the others
```

All three beat the card's own `moving_picture` and `resting_picture`.
If you serve dashboards through Strimmer, which sends a page only the entities
its cards ask for, a card with holiday pictures asks it for
`sensor.sextant_holiday` too.

## The sensors

`sensor.sextant_cat_activity` names the cat that moved most over the last
day (`none` before any has), with `day` and `week` ranking every cat (each
by its person's name) by points: a minute of moving is one point, a minute
of running about (the collar's fast slot) `fast_weight` (4). Only collars
that send the motion slots earn points; a cat on an older collar shows 0.
The points are kept by the hour for a week and survive a restart. Each
row's `person` is the cat's person entity.

`sensor.sextant_holiday` is `new_year` on 31 December and 1 January,
`christmas` on 24, 25 and 26 December and `none` otherwise, by the house's
day. The cat board and where card show their holiday pictures by it.

- **Keep their entity ids.** A sensor you renamed stays renamed when Toybox
  takes it over, but the cards read `sensor.sextant_holiday` and
  `sensor.sextant_cat_activity`. Rename it back, or the holiday pictures and
  the cat board stop.
- **Disabling Toybox stops both sensors** until you enable it again. Disabling
  it does not hand them to Sextant.

## Removing

1. Under Settings > Devices & services, delete the **Sextant Pets Toybox**
   entry.
2. Then remove the download in the Marketplace, and restart Home Assistant.

What happens to the two sensors depends on your Sextant:

- **A Sextant that no longer makes them itself** (the release that moved the
  cat board, the holiday sensor and these pictures out of Sextant, and every
  later one). Nothing makes the sensors once Toybox is gone. They stay in Home
  Assistant with their names and history but read unavailable, and the cat
  board and the holiday and away pictures stop. Delete the two sensors by hand
  if you do not want them; install Toybox again and it takes them back, with
  their history. One whose entity id you had changed gets its standard id back
  when Sextant next starts, if that id is free, and keeps it when Toybox takes
  it over: check automations and templates that use your own id.
- **An older Sextant, from 2026.12.25.1.** Deleting the entry gives the two
  sensors back to Sextant, which runs them again, with their history.

Disabling the entry is not removing it: the sensors stay with Toybox, and are
unavailable. The same goes for a Toybox that fails to start, or whose files
were deleted while its entry is still there. Sextant then says "Sextant Pets
Toybox is not running" in Repairs. Enable it, do what its own notice says, or
delete its entry; the repair clears itself when Toybox runs again.

If the files are gone already, download Toybox again and restart Home Assistant
before you delete the entry. Deleted without the files, the two sensors are
deleted with it: their history stays in the recorder, but the name and area
you gave them are lost.

## Problems and source

Report problems at [Sextant's issues](https://github.com/davidcoulson/sextant/issues).
This repository is built from `addons/sextant_pets_toybox` in
[Sextant's](https://github.com/davidcoulson/sextant), so send changes there.
