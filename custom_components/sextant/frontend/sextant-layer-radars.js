// mmWave sensors and their targets on the map, as layers (sextant-addons.js). No imports of the map: it imports this.
import { builtin } from "./sextant-addons.js";

const RADAR_SIZE = 11;           // an mmWave sensor's marker
export const PX_PER_M_FALLBACK = 40; // an unscaled floor: 2000 px frame at ~50 m

/** How far across the floor an mmWave sensor covers, in metres
 * (radars.floor_reach_m): on the wall its range less the slant from its
 * height down to a chest (1 m up); on the ceiling the circle its ±fov/2
 * cone makes at chest height, no further than the range reaches. */
export function radarFloorReach(r, rangeM = 6, fovDeg = 120) {
  const dh = (Number(r?.height_m) || 0) - 1.0;
  if (r?.mount === "ceiling") {
    if (!(dh > 0)) return rangeM;
    return Math.min(dh * Math.tan((fovDeg / 2) * Math.PI / 180), Math.sqrt(Math.max(rangeM * rangeM - dh * dh, 0)));
  }
  return dh > 0 ? Math.sqrt(Math.max(rangeM * rangeM - dh * dh, 0)) : rangeM;
}

/** The room an mmWave sensor's targets are kept to, as the backend picks it
 * (_radar_room): its `room` by name, "*" for none, else the room it is in or
 * within half a metre of - it is usually on the wall. */
export function radarRoomZone(floor, r) {
  if (r.room === "*") return null;
  const zones = (floor?.zones || []).filter((z) => !z.no_go && (z.cords || []).length >= 3);
  if (r.room && r.room !== "auto") { const named = zones.find((z) => z.entity_id === r.room); if (named) return named; }
  const scale = floor?.scale || PX_PER_M_FALLBACK;
  const p = r.cords;
  const inside = (pts) => {
    let hit = false;
    for (let i = 0, j = pts.length - 1; i < pts.length; j = i++) {
      const a = pts[i], b = pts[j];
      if ((a.y > p.y) !== (b.y > p.y) && p.x < ((b.x - a.x) * (p.y - a.y)) / (b.y - a.y) + a.x) hit = !hit;
    }
    return hit;
  };
  const edgeDist = (pts) => Math.min(...pts.map((a, i) => {
    const b = pts[(i + 1) % pts.length];
    const dx = b.x - a.x, dy = b.y - a.y, len2 = dx * dx + dy * dy || 1;
    const t = Math.max(0, Math.min(1, ((p.x - a.x) * dx + (p.y - a.y) * dy) / len2));
    return Math.hypot(p.x - (a.x + t * dx), p.y - (a.y + t * dy));
  }));
  let best = null, bestD = Infinity;
  for (const z of zones) {
    const d = inside(z.cords) ? 0 : edgeDist(z.cords);
    if (d < bestD) { best = z; bestD = d; }
  }
  return bestD <= 0.5 * scale ? best : null;
}

/** Placed mmWave sensors (Edit): a marker, the way it faces, and the wedge
 * it sees - its range as set on the device, ±60 degrees. */
function drawRadars(ctx, m) {
  const { k, scale } = m;
  m.items.forEach((r, index) => {
    if (!r.cords) return;
    const info = m.data?.[r.device_id] || {};
    // On the wall the range is a slant from the mounting height to a chest
    // (1 m up): across the floor it reaches that much less. On the ceiling
    // it covers a circle below it (radars.floor_reach_m).
    const reach = radarFloorReach(r, info.range_m || 6, info.fov_deg || 120) * scale;
    const room = radarRoomZone(m.floor, r);
    const half = ((info.fov_deg || 120) / 2) * Math.PI / 180;
    const a0 = ((r.heading || 0) * Math.PI) / 180 - Math.PI / 2;   // 0 = up the plan, clockwise
    const ceiling = r.mount === "ceiling";
    const selected = m.selected(index);
    const hovered = m.hovered(index);
    const colour = r.device_id ? "#1f9e89" : "#e0a54a";
    ctx.save();
    const wedge = new Path2D();
    if (ceiling) wedge.arc(r.cords.x, r.cords.y, reach, 0, Math.PI * 2);
    else { wedge.moveTo(r.cords.x, r.cords.y); wedge.arc(r.cords.x, r.cords.y, reach, a0 - half, a0 + half); wedge.closePath(); }
    ctx.fillStyle = colour;
    if (room) {
      // Kept to a room: the part it counts is filled, the rest of what it
      // sees (through the walls) is only outlined.
      ctx.save();
      const clip = new Path2D();
      room.cords.forEach((c, i) => (i ? clip.lineTo(c.x, c.y) : clip.moveTo(c.x, c.y))); clip.closePath();
      ctx.clip(clip);
      ctx.globalAlpha = selected ? 0.22 : 0.1;
      ctx.fill(wedge);
      ctx.restore();
    } else {
      ctx.globalAlpha = selected ? 0.22 : 0.1;
      ctx.fill(wedge);
    }
    ctx.globalAlpha = selected ? 0.9 : 0.45;
    ctx.strokeStyle = colour; ctx.lineWidth = 1.5 / k; ctx.setLineDash([6 / k, 4 / k]); ctx.stroke(wedge); ctx.setLineDash([]);
    ctx.globalAlpha = 1;
    const s = ((selected || hovered) ? RADAR_SIZE * 1.3 : RADAR_SIZE) / k;
    ctx.fillStyle = colour; ctx.strokeStyle = selected ? "#ffd166" : "#ffffff"; ctx.lineWidth = (selected ? 3 : 1.5) / k;
    ctx.beginPath(); ctx.arc(r.cords.x, r.cords.y, s, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
    // Which way it faces: a stroke from the centre out past the rim.
    ctx.strokeStyle = "#ffffff"; ctx.lineWidth = 2.5 / k;
    ctx.beginPath(); ctx.moveTo(r.cords.x, r.cords.y); ctx.lineTo(r.cords.x + Math.cos(a0) * s * 1.9, r.cords.y + Math.sin(a0) * s * 1.9); ctx.stroke();
    ctx.restore();
    m.label(info.name || (r.device_id ? "mmWave" : "mmWave: pick the device"), r.cords.x, r.cords.y + (RADAR_SIZE + 10) / k,
            { px: 10, alpha: 0.85, prio: selected || hovered ? "focus" : "proxy" });
  });
}

/** Live: a target no tracked thing accounts for, as a hollow marker - someone Sextant has no device for. */
function drawTargets(ctx, m) {
  const k = m.k;
  for (const t of m.data || []) {
    if (t.thing) continue;          // a tracked thing is drawn as itself
    const [x, y] = t.cords;
    // A track the sensor has just found is faint until it has been seen
    // long enough to count; one the sensor has lost stays, fainter, where
    // it was until its hold runs out.
    const fresh = t.state === "new", held = t.state === "held";
    const r = (fresh ? m.thingRadius * 0.7 : m.thingRadius) / k;
    ctx.save();
    if (fresh || held) ctx.globalAlpha = 0.45;
    ctx.fillStyle = m.dark ? "rgba(40,46,56,0.85)" : "rgba(255,255,255,0.85)";
    ctx.strokeStyle = m.dark ? "#9fb3c8" : "#5b6b7c"; ctx.lineWidth = 2 / k; ctx.setLineDash([4 / k, 3 / k]);
    ctx.beginPath(); ctx.arc(x, y, r, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = ctx.strokeStyle; ctx.font = `700 ${13 / k}px system-ui, sans-serif`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText("?", x, y + 0.5 / k);
    ctx.restore();
    if (!fresh) m.label(held ? "untracked · held" : "untracked", x, y + r + 9 / k, { px: 10, alpha: held ? 0.5 : 0.8, prio: "thing" });
  }
}

/** Edit, with a radar selected: its targets right now, numbered, to check the direction against. */
function drawLive(ctx, m) {
  const k = m.k;
  for (const t of m.data?.targets || []) {
    const [x, y] = t.cords;
    ctx.save();
    // A target outside the sensor's room is hollow: seen, not counted.
    ctx.fillStyle = t.outside ? "rgba(214,51,132,0.15)" : "#d63384"; ctx.strokeStyle = t.outside ? "#d63384" : "#ffffff"; ctx.lineWidth = 2 / k;
    if (t.outside) ctx.setLineDash([3 / k, 2 / k]);
    ctx.beginPath(); ctx.arc(x, y, 7 / k, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); ctx.setLineDash([]);
    ctx.fillStyle = t.outside ? "#d63384" : "#ffffff"; ctx.font = `700 ${9 / k}px system-ui, sans-serif`; ctx.textAlign = "center"; ctx.textBaseline = "middle";
    ctx.fillText(String(t.index), x, y);
    ctx.restore();
    // A 3D radar knows how high the target is (the host words it, in its units).
    if (t.heightLabel) m.label(t.heightLabel, x, y + 15 / k, { px: 9, alpha: 0.8, prio: "thing" });
  }
}

/** Lining a radar up (Edit): the target frozen where the sensor put it, and,
 * once clicked, where you were really standing - the turn between the two
 * lines from the sensor is how far its facing is off. */
function drawCalib(ctx, m) {
  const c = m.data;
  if (!c?.frozen || !c.from) return;
  const k = m.k, [sx, sy] = c.from;
  ctx.save();
  ctx.lineWidth = 2 / k; ctx.setLineDash([5 / k, 4 / k]);
  ctx.strokeStyle = "#f08c00";
  ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(c.frozen[0], c.frozen[1]); ctx.stroke();
  if (c.at) { ctx.strokeStyle = "#2b8a3e"; ctx.beginPath(); ctx.moveTo(sx, sy); ctx.lineTo(c.at[0], c.at[1]); ctx.stroke(); }
  ctx.setLineDash([]);
  ctx.fillStyle = "#f08c00"; ctx.strokeStyle = "#ffffff";
  ctx.beginPath(); ctx.arc(c.frozen[0], c.frozen[1], 8 / k, 0, Math.PI * 2); ctx.fill(); ctx.stroke();
  if (c.at) { ctx.fillStyle = "#2b8a3e"; ctx.beginPath(); ctx.arc(c.at[0], c.at[1], 8 / k, 0, Math.PI * 2); ctx.fill(); ctx.stroke(); }
  ctx.restore();
  m.label("where it saw you", c.frozen[0], c.frozen[1] - 16 / k, { px: 10, alpha: 0.9, prio: "focus" });
  if (c.at) m.label("where you were", c.at[0], c.at[1] + 16 / k, { px: 10, alpha: 0.9, prio: "focus" });
}

builtin("layers", {
  id: "radars", order: 10, place: "plan", modes: ["edit"], draw: drawRadars,
  list: "radars", kind: "radar", radius: () => RADAR_SIZE * 1.3, itemId: (r) => r.radar_id,
});
builtin("layers", { id: "radar_targets", order: 30, place: "live", modes: ["live"], draw: drawTargets });
builtin("layers", { id: "radar_live", order: 31, place: "live", modes: ["edit"], draw: drawLive });
builtin("layers", { id: "radar_calib", order: 32, place: "live", modes: ["edit"], draw: drawCalib });
