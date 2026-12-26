// The Things page's Robot vacuums section (sextant-addons.js, thingsSections).
import { builtin } from "./sextant-addons.js";

function create({ lit: { html, nothing }, ui, host }) {
  // The list, and what is picked in it but not yet lined up, by vacuum.
  let robots = null, busy_ = null, floorPick = {}, mapPick = {}, overrides = {};
  // The page holds its other buttons while a map is read, as for its own actions.
  const setBusy = (v) => { busy_ = v; host.busy(v); };

  const load = async () => {
    robots = await ui.callWS(host, host.hass, { type: "sextant/robot/list" });
    host.refresh();
  };

  async function alignRobot(vacuum, floor, mapEntity, roomOverrides, mapId) {
    setBusy(`robot:${vacuum}`);
    const r = await ui.callWS(host, host.hass, {
      type: "sextant/robot/align", vacuum, floor,
      ...(mapEntity ? { map_entity: mapEntity } : {}),
      ...(roomOverrides ? { room_overrides: roomOverrides, map_id: mapId } : {}),
    });
    setBusy(null);
    if (!r) return;
    if (roomOverrides) { const { [vacuum]: _done, ...rest } = overrides; overrides = rest; }
    const f = r.fit;
    ui.toast(host, f ? `${r.name}: ${f.pairs.length} point${f.pairs.length === 1 ? "" : "s"} agree to ${ui.fmtNum(f.rms_m, 2)} m` : `${r.name}: fewer than two rooms match by name`);
    load();
    host.layoutChanged();
  }

  async function removeRobot(vacuum, name) {
    if (!(await ui.confirmAsync(`Stop placing ${name} on the plan?`, { ok: "Stop placing", danger: true }))) return;
    const r = await ui.callWS(host, host.hass, { type: "sextant/robot/remove", vacuum });
    if (r) { load(); host.layoutChanged(); }
  }

  /** Robot vacuums: their own maps lined up with a floor (robots.py). */
  const render = () => {
    const list = robots?.robots || [];
    if (!list.length) return nothing;
    const floors = (host.data?.layout?.floor || []).map((f) => f.name);
    const geometrySensors = robots?.geometry_sensors || [];
    return html`<section class="card wide">
      <h3>Robot vacuums <span class="muted small">placed from their own maps</span></h3>
      ${!robots?.action_available && list.some((r) => r.provider === "roborock") ? html`<p class="small warn">The Roborock integration here has no <code>get_vacuum_map_rooms</code> action: install the roborock override 2026.9.3.2 or later.</p>` : nothing}
      <p class="small muted">Line up matches rooms with the same name (or linked area) on both maps and lays the robot's map over the floor. Then select the robot on Live and press <b>Mark dock</b> (<ha-icon icon="mdi:home-import-outline" style="--mdc-icon-size: 16px"></ha-icon>), which is needed if only two rooms match.</p>
      ${list.map((r) => {
        const f = r.fit, busy = busy_ === `robot:${r.vacuum}`;
        const floor = floorPick[r.vacuum] || r.floor || floors[0];
        const mapEntity = mapPick[r.vacuum] || r.map_entity || "";
        // A draft belongs to the map it was edited against: a list refresh onto another map drops it.
        const draft = overrides[r.vacuum]?.mapId === r.map_id ? overrides[r.vacuum].rooms : null;
        const roomOverrides = draft || r.room_overrides || {};
        const floorZones = (host.data?.layout?.floor || []).find((item) => item.name === floor)?.zones || [];
        const roomOptions = floorZones.filter((z) => z.entity_id && !z.no_go)
          .map((z) => ({ value: z.entity_id, label: z.entity_id }));
        return html`<div class="robot" style="padding: 8px 0; border-top: 1px solid var(--divider-color)">
          <div class="row"><b>${r.name}</b><span class="muted small">${r.state || "unknown"}${r.map_name ? ` · map "${r.map_name}"` : ""}</span><span class="grow"></span>
            ${ui.uiSelect({ label: "Floor", value: floor, options: floors.map((n) => ({ value: n, label: n })), onChange: (v) => { floorPick = { ...floorPick, [r.vacuum]: v }; host.refresh(); }, style: "width: 180px" })}
            ${ui.uiButton({ label: busy ? "Reading its map…" : f ? "Line up again" : "Line up", kind: "primary", icon: "mdi:vector-link", disabled: busy || (r.provider === "roborock" && !robots?.action_available) || (r.provider === "ecovacs" && !mapEntity), onClick: () => alignRobot(r.vacuum, floor, mapEntity, r.provider === "ecovacs" ? draft : null, r.map_id) })}
            ${r.floor ? html`<button class="iconbtn danger" title="Stop placing ${r.name}" aria-label="Stop placing ${r.name}" @click=${() => removeRobot(r.vacuum, r.name)}><ha-icon icon="mdi:trash-can-outline"></ha-icon></button>` : nothing}
          </div>
          ${r.other_map ? html`<div class="small warn">${r.name} has its map "${r.other_map}" selected, not the one lined up with ${r.floor}, so it is not placed.</div>` : nothing}
          ${r.provider === "ecovacs" ? html`<div class="row" style="padding-top: 6px">
            ${ui.uiSelect({ label: "Map geometry sensor", value: mapEntity, options: [{ value: "", label: "Select a sensor" }, ...geometrySensors.map((s) => ({ value: s.entity_id, label: s.name }))], onChange: (v) => { mapPick = { ...mapPick, [r.vacuum]: v }; host.refresh(); }, style: "width: 320px" })}
            ${!geometrySensors.length ? html`<span class="small warn">Install Ecovacs Map Data to provide a geometry sensor.</span>` : nothing}
          </div>
          ${(r.rooms || []).length ? html`<details class="small"><summary class="muted">Room-name overrides</summary>
            <p class="muted">Use these only when automatic name matching is wrong.</p>
            ${(r.rooms || []).map((room) => html`<div class="row">
              <span class="grow">${room.name} · ID ${room.id}</span>
              ${ui.uiSelect({ label: `Match ${room.name}`, value: roomOverrides[String(room.id)] || "", options: [{ value: "", label: "Automatic" }, ...roomOptions], onChange: (v) => {
                const next = { ...roomOverrides };
                if (v) next[String(room.id)] = v; else delete next[String(room.id)];
                overrides = { ...overrides, [r.vacuum]: { mapId: r.map_id, rooms: next } };
                host.refresh();
              }, style: "width: 220px" })}
            </div>`)}
          </details>` : nothing}` : nothing}
          ${r.floor && !f ? html`<div class="small warn">Fewer than two of its rooms match a room on ${r.floor}. Give them the same names, then line up again.</div>` : nothing}
          ${f ? html`<div class="small">
              <b>${f.pairs.length}</b> point${f.pairs.length === 1 ? "" : "s"} line up, off by <b>${ui.fmtNum(f.rms_m, 1)} m</b> on average
              ${r.dock_marked ? html` · <span class="pill ok">dock marked</span>` : html` · <span class="pill warn" title="On Live, select ${r.name} and use Mark dock">dock not marked</span>`}
              ${f.pairs.length <= 2 && !r.dock_marked ? html`<div class="warn">With two points the map could be mirrored: mark the dock to settle it.</div>` : nothing}
            </div>` : nothing}
          ${f || (r.floor && r.reads && (r.reads.ok || r.reads.failed)) || r.unmatched?.robot?.length || r.unmatched?.plan?.length ? html`<details class="small"><summary class="muted">Details</summary>
          ${f ? html`<div class="muted">${ui.fmtNum(f.rms_m, 2)} m RMS${f.transform.reflect ? ", mirrored" : ""}, rotated ${ui.fmtNum(f.transform.theta * 180 / Math.PI, 1)}°${f.scale_ratio ? ` · the rooms imply ${ui.fmtNum(f.scale_ratio, 2)}× the floor's scale` : ""}</div>
              <div class="muted">${f.pairs.map((p) => html`<span class="pill" title="${ui.fmtNum(p.residual_m, 2)} m apart after the fit">${p.pair} ${ui.fmtNum(p.residual_m, 1)} m</span> `)}</div>
              ${f.dropped?.length ? html`<div class="muted">Left out, the maps disagree: ${f.dropped.map((d) => `${d.pair} (${ui.fmtNum(d.residual_m, 1)} m)`).join(", ")}</div>` : nothing}
` : nothing}
          ${r.floor && r.reads && (r.reads.ok || r.reads.failed) ? html`<div class="small muted" title=${r.reads.last_error ? `Last failure: ${r.reads.last_error}` : ""}>Reads since restart: <b>${r.reads.ok}</b> ok, <b>${r.reads.failed}</b> failed${r.reads.ok + r.reads.failed ? ` (${Math.round(100 * r.reads.failed / (r.reads.ok + r.reads.failed))}%)` : ""}${r.reads.failed ? " · a failed read keeps the last position" : ""}</div>` : nothing}
          ${r.unmatched && (r.unmatched.robot?.length || r.unmatched.plan?.length) ? html`<div class="small muted">No match: ${r.unmatched.robot?.length ? html`robot's <i>${r.unmatched.robot.join(", ")}</i>` : nothing}${r.unmatched.robot?.length && r.unmatched.plan?.length ? "; " : ""}${r.unmatched.plan?.length ? html`plan's <i>${r.unmatched.plan.join(", ")}</i>` : nothing}</div>` : nothing}
          </details>` : nothing}
        </div>`;
      })}
    </section>`;
  };

  return { load, render, stop() {} };
}

builtin("thingsSections", { id: "robots", create });
