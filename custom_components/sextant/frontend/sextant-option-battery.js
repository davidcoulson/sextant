// A thing's battery sensor, as a thing option (sextant-addons.js).
import { builtin } from "./sextant-addons.js";

/** Percentage battery sensors to offer for "Battery sensor"; the current choice always included.
 * Ranked by name so a thing's own sensor comes first: a pet's Holy-IoT tag is
 * sensor.great_room_holy_iot_sensors_<pet>_battery. */
function levelSensors(hass, current, slug) {
  const states = hass?.states || {};
  const ids = Object.keys(states).filter((e) => e.startsWith("sensor.")
    && (states[e]?.attributes?.device_class === "battery" || /_battery(_level)?$/.test(e))
    && states[e]?.attributes?.unit_of_measurement === "%");
  if (current && !ids.includes(current)) ids.push(current);
  const mine = (e) => (slug && e.includes(slug) ? 0 : 1);
  return ids.sort((a, b) => mine(a) - mine(b) || a.localeCompare(b));
}

builtin("thingOptions", {
  id: "battery",
  read: (settings) => settings.battery_entity || "",
  write: (value) => ({ battery_entity: value || null }),
  render: ({ lit: { html }, ui, value, set, thing, hass }) => html`<div class="row">
          ${ui.uiSelect({ label: "Battery sensor", value: value || "", options: [
            { value: "", label: "None" },
            ...levelSensors(hass, value, thing.slug).map((e) => ({ value: e, label: `${hass?.states?.[e]?.attributes?.friendly_name || e} (${hass?.states?.[e]?.state ?? "?"}%)` })),
          ], onChange: set, style: "width: 320px" })}
          <span class="small muted">Shown on Live, with a badge at 20%. Tells a flat battery apart from a thing that has left.</span>
        </div>`,
});
