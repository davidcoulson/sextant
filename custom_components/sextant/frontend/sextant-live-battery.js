// The battery badge on a thing's picture in Live (sextant-addons.js, liveBadges). No imports of the panel: it imports this.
import { builtin } from "./sextant-addons.js";
import { nothing } from "./lit.js";
import { petBattery, PET_CLASSES } from "./sextant-groups.js";

export const BATTERY_LOW = 20;       // percent: the list badge and the amber Battery row
export const BATTERY_CRITICAL = 10;  // percent: red - replace it now

/** The thing's battery level (0-100) from its Battery sensor, else from the one
 * Sextant reads from its adverts; null when neither has anything to say. */
export function batteryLevel(data, hass, ent) {
  for (const id of [data?.layout?.thing_battery_entity?.[ent], `sensor.${ent}_sextant_battery`]) {
    const v = id ? parseFloat(hass?.states?.[id]?.state) : NaN;
    if (Number.isFinite(v)) return Math.max(0, Math.min(100, v));
  }
  return null;
}

/** A pet always has a badge: its battery level as an icon, green, yellow,
 * orange or red (petBattery), grey with no reading. Anything else gets one only
 * once its battery is low: amber from BATTERY_LOW, red from BATTERY_CRITICAL. */
function render({ lit: { html }, thing, hass, data }) {
  const level = batteryLevel(data, hass, thing.ent);
  if (PET_CLASSES.includes(data?.layout?.thing_classes?.[thing.ent])) {
    const { icon, tone } = petBattery(level);
    return html`<ha-icon class="batterybadge pet ${tone}" icon=${icon}
        title=${level === null ? "No battery reading" : `Battery ${Math.round(level)}%`}></ha-icon>`;
  }
  if (level === null || level > BATTERY_LOW) return nothing;
  const crit = level <= BATTERY_CRITICAL;
  return html`<ha-icon class="batterybadge ${crit ? "crit" : ""}" icon=${crit ? "mdi:battery-alert-variant-outline" : "mdi:battery-low"}
      title=${`Battery ${Math.round(level)}%${crit ? " - replace it soon; a dead tag reads exactly like one that has left" : ""}`}></ha-icon>`;
}

builtin("liveBadges", { id: "battery", render });
