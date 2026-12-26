// The Wi-Fi access points on the map, as a layer (sextant-addons.js). No imports of the map: it imports this.
import { builtin } from "./sextant-addons.js";

const AP_SIZE = 10;              // a Wi-Fi access point's marker

/** Wi-Fi access points: a round marker with the Wi-Fi fan in it, so it is
 * never mistaken for a proxy (a diamond) - nothing positions by these. One
 * the controller says is offline is red; one it does not know (replaced,
 * or the integration is gone) is orange, like an unmatched proxy. */
function draw(ctx, m) {
  const k = m.k, edit = m.mode === "edit";
  m.items.forEach((ap, index) => {
    if (!ap.cords) return;
    const info = m.data?.[ap.mac];
    const selected = m.selected(index);
    const hovered = m.hovered(index);
    const missing = m.data && !info;
    const face = missing ? "#e0a54a" : info && info.online === false ? "#d9534f" : "#4f5bd5";
    const s = ((selected || hovered) ? AP_SIZE * 1.3 : AP_SIZE) / k;
    const { x, y } = ap.cords;
    ctx.save();
    ctx.globalAlpha = edit ? 1 : 0.9;
    ctx.fillStyle = face; ctx.strokeStyle = selected ? "#ffd166" : "#ffffff"; ctx.lineWidth = (selected ? 3 : 1.5) / k;
    ctx.beginPath(); ctx.arc(x, y, s, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    // The fan: a dot low in the circle and two arcs opening upwards from it.
    const cy = y + s * 0.42;
    ctx.fillStyle = "#ffffff";
    ctx.beginPath(); ctx.arc(x, cy, s * 0.14, 0, Math.PI * 2); ctx.fill();
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = Math.max(s * 0.16, 1 / k); ctx.lineCap = "round";
    for (const r of [0.42, 0.74]) { ctx.beginPath(); ctx.arc(x, cy, s * r, -Math.PI * 0.78, -Math.PI * 0.22); ctx.stroke(); }
    ctx.restore();
    if (m.options.labels && (edit || hovered || selected)) {
      const name = info?.name || ap.name || ap.mac || "access point";
      const text = !ap.mac ? "Wi-Fi: pick the access point" : !edit && info?.clients != null ? `${name} · ${info.clients} client${info.clients === 1 ? "" : "s"}` : name;
      m.label(text, x, y + (AP_SIZE + 10) / k, { px: 10, alpha: 0.85, prio: selected || hovered ? "focus" : "proxy" });
    }
  });
}

builtin("layers", {
  id: "access_points", order: 20, place: "plan", modes: ["live", "edit"], draw,
  list: "access_points", kind: "ap", radius: () => AP_SIZE * 1.3, itemId: (ap) => ap.mac, hit: "before",
  toggle: { option: "access_points", label: "Wi-Fi", icon: "mdi:wifi",
    tip: "Draw the Wi-Fi access points placed on the plan. Point at one (or tap it) for its name and how many clients it has" },
});
