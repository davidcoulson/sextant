// The "Placed from" row in Live's details of a robot vacuum (sextant-addons.js, liveDetails).
import { builtin } from "./sextant-addons.js";

builtin("liveDetails", {
  id: "robot",
  applies: (thing) => !!thing.robot,
  rows: ({ lit: { html }, ui, thing, hass }) => [{ label: "Placed from",
    value: html`its own map <span class="muted small">(${hass?.states?.[thing.robot]?.state || thing.robot_state || "unknown"}; the map fits this floor to ${ui.fmtLen(thing.rms_m, hass)})</span>` }],
});
