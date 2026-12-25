# Sextant Calibration

Works out how far each Bluetooth proxy reads long or short, and corrects it, for
[Sextant](https://github.com/davidcoulson/sextant), which shows where people,
pets and things are in the house, in Home Assistant.

The proxies calibrate each other: each one hears the others' beacons at a
distance known from the floor plan. Calibration collects those readings and
works out one correction per proxy.

## What it needs

- Sextant @MIN_SEXTANT@ or later, installed and set up. If it is missing or too
  old, Sextant Calibration waits and Repairs says what to do.
- Home Assistant 2026.10.0 or later.
- At least three proxies on a floor, placed on Sextant's plan where they
  really are, that send a beacon and hear each other.

## Install

1. In the Home Assistant Marketplace, add
   `https://github.com/davidcoulson/sextant-calibration` as a custom
   repository of the type Integration, and download it.
2. Restart Home Assistant.
3. Under Settings > Devices & services, add **Sextant Calibration**. There is
   nothing to fill in.
4. Refresh the browser.

It takes `binary_sensor.sextant_calibrating` over from Sextant, with its
history, and its page takes the place of Sextant's own Calibration page.

## Calibrate

Open **Calibration** in Sextant.

- **Auto calibration** samples every 30 seconds on every floor, keeps the last
  six hours, and works the corrections out again every 15 minutes. It uses a
  new set only when the self-test (how far each proxy lands from where it is
  placed) gets at least 2 % better. It takes its own earlier corrections out if
  having none is better, and otherwise leaves the floor alone. What it decided
  shows beside each floor's result.
- **Start run** samples the floor picked in the header for the time you set,
  then works its corrections out. Nothing changes until you choose **Apply
  corrections**. A result that would not help is marked *do not apply*.
- **Reset** removes the floor's corrections.

After a Home Assistant restart, auto calibration goes on by itself a few seconds
after Sextant has loaded its layout.

Calibrate again after you change a floor's scale. To keep calibration away from
one proxy, turn on *Leave this proxy's correction alone* in its panel on
Sextant's Edit page.

With Sextant's `calibration_target` set to `bermuda`, the corrections are written
into Bermuda instead. The self-test cannot judge those, so auto calibration
applies them without it.

[Sextant's calibration page](https://github.com/davidcoulson/sextant/blob/main/docs/calibration.md)
says more.

## Leave auto calibration on for fused or fingerprint positioning

If Sextant's `position_estimator` is `fused` or `fingerprint`, leave **Auto
calibration** on. Those two compare a thing with what the proxies hear of each
other. Proxies set to follow `binary_sensor.sextant_calibrating` forward each
other's beacons only while it is on, and it is on only while calibration samples.

## The sensor and the actions

`binary_sensor.sextant_calibrating` is on while calibration samples, in a timed
run or in auto.

The actions keep the names they had in Sextant, so your automations go on
working:

| Action | Fields | What it does |
|---|---|---|
| `sextant.start_calibration` | `floor`, `duration` (seconds, 600 if left out) | sample one floor, then work its corrections out |
| `sextant.cancel_calibration` | | stop a run, or turn auto calibration off |
| `sextant.apply_corrections` | `floor` (the last run's if left out) | use the corrections last worked out |
| `sextant.reset_corrections` | `floor` (the last run's if left out) | remove a floor's corrections |
| `sextant.set_auto_calibration` | `enabled` | turn auto calibration on or off |

## Load an update without a restart

An update comes out after a Sextant release that changed Sextant Calibration,
and has that release's version number.

After downloading an update, run this action (admins only), then refresh the
browser:

```yaml
action: sextant.reload_code
data:
  integration: sextant_calibration
```

A restart works too, and is needed when an update changes the config flow or
the requirements.

## Disabling and removing

**Disabling it stops all calibration**, and the sensor is unavailable, until you
enable it again or remove it. Sextant does not calibrate in its place while it is
only disabled.

To remove it:

1. Under Settings > Devices & services, delete the **Sextant Calibration**
   entry. That gives the sensor back to Sextant, with its history.
2. Only then remove the download in the Marketplace, and restart Home Assistant.

If the files are gone already, download it again and restart Home Assistant
before you delete the entry. Deleted without the files, the sensor loses the name
and area you gave it.

If it fails to start, or its files were deleted while its entry is still there,
Sextant says "Sextant Calibration is not running" in Repairs. The repair clears
itself when it runs again.

## Problems and source

Report problems at [Sextant's issues](https://github.com/davidcoulson/sextant/issues).
This repository is built from `addons/sextant_calibration` in
[Sextant's](https://github.com/davidcoulson/sextant), so send changes there.
