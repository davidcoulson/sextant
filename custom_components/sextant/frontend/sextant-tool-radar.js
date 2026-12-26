// The Edit page's mmWave tool (sextant-addons.js "tools").
import { builtin } from "./sextant-addons.js";
import { radarCalibration } from "./sextant-map.js";

function create({ lit: { html, nothing }, ui, editor }) {
  const { uiButton, uiIconButton, uiSelect, uiSwitch, uiField, fmtLen, lenUnit, toDisplayLen, fromDisplayLen, isImperial } = ui;
  const finds = new WeakMap();   // sensor -> what was typed in its device picker's Find box

  return {
    devices: [],     // devices reporting mmWave target coordinates
    live: null,      // the selected sensor's targets right now
    room: null,
    calib: null,     // lining the selected sensor up: {stage: "freeze" | "place" | "done", ...}
    timer: null,
    asked: 0,        // a poll answered after stop() is dropped

    placing() { return !!this.calib; },

    renderPicker() { return html`<div class="hint">Click where the mmWave sensor is mounted, then pick the device and the way it faces in the side panel.</div>`; },

    // A room-limited sensor follows its room's new name.
    renamedRoom(from, to, floor) {
      for (const r of floor.radars || []) if (r.room && r.room === from) r.room = to;
    },

    /** uiSelect's Find box for this sensor's device picker; each keeps its own text. */
    find(item) {
      return { search: finds.get(item) || "", onSearch: (q) => { finds.set(item, q); editor.refresh(); } };
    },

    /** An mmWave sensor where the click was, facing up the plan until told
     * otherwise; the device is picked in the inspector. */
    place(p) {
      const f = editor.floor();
      if (!f) return;
      editor.change(() => {
        f.radars = f.radars || [];
        f.radars.push({ radar_id: `radar_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`, device_id: null, heading: 0, flip: false, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
      });
      editor.select("radar", f.radars.length - 1);
    },

    async start() {
      const r = editor.hass ? await editor.hass.callWS({ type: "sextant/radar/devices" }).catch((e) => { editor.message(e?.message || String(e), 6000); return null; }) : null;
      this.devices = r?.devices || [];
      editor.map.setLayerData("radars", Object.fromEntries(this.devices.map((d) => [d.device_id, { name: d.name, range_m: d.range_m, fov_deg: d.fov_deg }])));
      editor.refresh();
    },

    /** While an mmWave sensor is selected, show its targets as they are now,
     * placed as the draft has it: walk in front of it and watch yourself move. */
    watch() {
      if (this.timer || editor.selection()?.kind !== "radar") return;
      this.timer = setInterval(() => this.poll(), 2000);
      this.poll();
    },

    stop(next) {
      clearInterval(this.timer);
      this.timer = null;
      this.asked++;
      this.calibCancel();
      // Picking a sensor again (or another) keeps the dots until the next poll.
      if (next?.kind !== "radar") this.noLive();
    },

    noLive() {
      const had = this.live;
      this.live = null;
      editor.map.setLayerData("radar_live", null);
      if (had) editor.refresh();
    },

    async poll() {
      const f = editor.floor(), sel = editor.selection(), asked = this.asked;
      const item = sel?.kind === "radar" ? f?.radars?.[sel.index] : null;
      if (!item?.device_id || !item.cords) { this.noLive(); return; }
      const r = await editor.hass.callWS({ type: "sextant/radar/targets", device_id: item.device_id, floor: f.name,
        x: item.cords.x, y: item.cords.y, heading: item.heading || 0, flip: !!item.flip,
        height_m: item.height_m ?? null, room: item.room ?? null, mount: item.mount ?? null, z_ref: item.z_ref ?? null }).catch(() => null);
      if (editor.selection() !== sel || this.asked !== asked) return;
      this.live = (r?.targets || []).map((t) => ({ ...t,
        heightLabel: t.height_m != null ? `${t.posture ? `${t.posture} · ` : ""}${fmtLen(t.height_m, editor.hass)} up` : null }));
      this.room = r?.room ?? null;
      editor.map.setLayerData("radar_live", { radar_id: item.radar_id, targets: this.live });
      editor.refresh();
    },

    // --- lining a radar up ---------------------------------------------------------
    //
    // Stand still where the sensor sees you, freeze the dot it puts you at, and
    // tap where you really are: the turn between the two is how far its facing
    // is off (radarCalibration), and for a sensor on the wall the distance says
    // whether the mounting height is right. Nothing changes until Apply, and
    // nothing is kept until the plan is saved.

    calibStart() { editor.useSelect(); this.calibCancel(); this.calib = { stage: "freeze" }; editor.refresh(); },

    calibFreeze(t) {
      const f = editor.floor(), item = f?.radars?.[editor.selection()?.index];
      if (!item?.cords) return;
      this.calib = { stage: "place", index: t.index, frozen: [...t.cords], x_m: t.x_m, y_m: t.y_m,
        from: [item.cords.x, item.cords.y], heading: item.heading || 0 };
      editor.map.setLayerData("radar_calib", { from: this.calib.from, frozen: this.calib.frozen, at: null });
      editor.awaitTap((pt) => this.calibAt(pt));
      editor.refresh();
    },

    calibAt(pt) {
      const c = this.calib, f = editor.floor(), item = f?.radars?.[editor.selection()?.index];
      if (c?.stage !== "place" || !item) return;
      const dev = this.devices.find((d) => d.device_id === item.device_id);
      const at = [Math.round(pt.x * 10) / 10, Math.round(pt.y * 10) / 10];
      const result = radarCalibration({ from: c.from, frozen: c.frozen, at, heading: c.heading, scale: f.scale,
        x_m: c.x_m, y_m: c.y_m, mount: item.mount, has_z: !!dev?.has_z });
      this.calib = { ...c, stage: "done", at, result };
      editor.awaitTap(null);
      editor.map.setLayerData("radar_calib", { from: c.from, frozen: c.frozen, at });
      editor.refresh();
    },

    calibApply(useHeight) {
      const r = this.calib?.result;
      if (!r || r.tooClose) return;
      editor.edit("heading", r.heading);
      if (useHeight && r.height != null) editor.edit("height_m", r.height);
      this.calibCancel();
      this.poll();
    },

    calibCancel() {
      if (!this.calib) return;
      this.calib = null;
      editor.map.setLayerData("radar_calib", null);
      editor.awaitTap(null);
      editor.refresh();
    },

    renderCalib(item, live, dev) {
      const c = this.calib;
      if (!item.device_id || !item.cords) return nothing;
      if (!c) {
        return html`<div class="row">${uiButton({ label: "Line it up", icon: "mdi:crosshairs-gps", onClick: () => this.calibStart() })}
          <span class="muted small">Stand where it sees you, freeze your dot, tap where you are: it works out the facing${(item.mount || "wall") === "wall" && !dev?.has_z ? " and the height" : ""}.</span></div>`;
      }
      const cancel = uiButton({ label: "Cancel", onClick: () => this.calibCancel() });
      if (c.stage === "freeze") {
        return html`<div class="calib"><div class="small"><b>1.</b> Stand still a couple of metres out, off to one side of its centre line, and freeze the dot that's you - hollow or not: while it faces the wrong way, you may be shown outside the room.</div>
          <div class="row">${live.length ? live.map((t) => uiButton({ label: `Freeze ${t.index}${t.outside ? " (outside the room)" : ""}`, icon: "mdi:snowflake", onClick: () => this.calibFreeze(t) })) : html`<span class="muted small">No target yet - step into its view.</span>`}
          <span class="grow"></span>${cancel}</div></div>`;
      }
      if (c.stage === "place") {
        // Choosing another tool drops a waiting tap, and this card still asks for one.
        editor.awaitTap((pt) => this.calibAt(pt));
        return html`<div class="calib"><div class="small"><b>2.</b> Now tap the plan where you were standing (the orange dot is where it put you).</div>
          <div class="row"><span class="grow"></span>${cancel}</div></div>`;
      }
      const r = c.result || {};
      if (r.tooClose) {
        return html`<div class="calib"><div class="small">That's too close to the sensor to judge the direction. Stand at least a metre and a half out and try again.</div>
          <div class="row">${uiButton({ label: "Again", onClick: () => this.calibStart() })}<span class="grow"></span>${cancel}</div></div>`;
      }
      const pct = Math.round((r.reportedM / r.actualM - 1) * 100);
      // Two places in the user's unit: fmtLen rounds feet past five to whole ones, and a few inches is the point here.
      const len = (m) => `${Number(toDisplayLen(m, editor.hass)).toFixed(2)} ${lenUnit(editor.hass)}`;
      return html`<div class="calib">
        <div class="small">${r.turn === 0 ? html`It's facing the right way.` : html`Turn it <b>${Math.abs(r.turn)}° ${r.turn > 0 ? "clockwise" : "anticlockwise"}</b>, to ${r.heading}°.`}
          ${Math.abs(pct) >= 5 ? html` It read the distance ${Math.abs(pct)} % ${pct > 0 ? "long" : "short"} (${len(r.reportedM)} against ${len(r.actualM)}).` : nothing}
          ${r.height != null ? html` A mount height of <b>${len(r.height)}</b> (now ${item.height_m != null ? len(item.height_m) : "unset"}) would account for that.` : Math.abs(pct) >= 10 ? html` Check the floor's scale${(item.mount || "wall") === "wall" && !dev?.has_z ? " and the mount height" : ""}.` : nothing}</div>
        <div class="row">${uiButton({ label: r.turn === 0 ? "OK" : "Apply the turn", kind: "primary", onClick: () => this.calibApply(false) })}
          ${r.height != null ? uiButton({ label: "Apply turn and height", onClick: () => this.calibApply(true) }) : nothing}
          ${uiButton({ label: "Again", onClick: () => this.calibStart() })}<span class="grow"></span>${cancel}</div>
        <div class="muted small">Applied changes go into the plan; Save keeps them. One spot is a rough answer - do it again from somewhere else to check.</div></div>`;
    },

    renderSelection(item) {
      this.watch();
      const devices = this.devices;
      const dev = devices.find((d) => d.device_id === item.device_id);
      const placed = new Set(editor.floors().flatMap((fl) => (fl.radars || []).filter((r) => r !== item).map((r) => r.device_id)));
      const turn = (deg) => editor.edit("heading", ((((item.heading || 0) + deg) % 360) + 360) % 360);
      const live = this.live || [];
      const counted = live.filter((t) => !t.outside);
      const rooms = (editor.floor()?.zones || []).filter((z) => !z.no_go && z.entity_id).map((z) => z.entity_id);
      const auto = item.room == null || item.room === "";
      const ceiling = item.mount === "ceiling";
      const zRef = item.z_ref || (ceiling ? "down" : "up");
      return html`<div class="card">
        <h4>mmWave sensor</h4>
        <div class="row">${uiSelect({ label: "Device", value: item.device_id || "", options: [{ value: "", label: devices.length ? "pick one" : "no mmWave sensors found" }, ...devices.map((d) => ({ value: d.device_id, find: d.macs, label: `${d.name}${d.model ? ` · ${d.model}` : ""}${placed.has(d.device_id) ? " (placed elsewhere)" : ""}` }))], onChange: (v) => { editor.edit("device_id", v || null); this.poll(); }, style: "flex: 1", ...this.find(item) })}</div>
        <div class="row">
          ${uiSelect({ label: "Mounted", value: ceiling ? "ceiling" : "wall", style: "width: 180px",
            options: [{ value: "wall", label: "On the wall" }, { value: "ceiling", label: "On the ceiling" }],
            onChange: (v) => { editor.edit("mount", v === "ceiling" ? "ceiling" : undefined); this.poll(); } })}
          ${uiField({ label: ceiling ? "Its y axis points (degrees clockwise from up)" : "Facing (degrees clockwise from up)", type: "number", step: 1, min: 0, max: 359, value: item.heading ?? 0, onChange: (v) => { editor.edit("heading", (((Number(v) || 0) % 360) + 360) % 360); this.poll(); }, style: "flex: 1; min-width: 200px" })}
        </div>
        ${ceiling && dev && !dev.has_z ? html`<div class="warn small">This sensor reports only x and y (an LD2450-type radar). Those are made to look out from a wall: looking down, one floor direction is lost, so its positions will be off. A 3D radar such as the LD6004 is made for the ceiling.</div>` : nothing}
        <div class="iconrow">
          ${[["mdi:arrow-up", 0, "up"], ["mdi:arrow-right", 90, "right"], ["mdi:arrow-down", 180, "down"], ["mdi:arrow-left", 270, "left"]].map(([icon, a, way]) =>
            uiIconButton({ icon, box: true, active: (item.heading ?? 0) === a, title: `Face ${way} the plan (${a}°)`, onClick: () => { editor.edit("heading", a); this.poll(); } }))}
          <span class="gap"></span>
          ${uiIconButton({ icon: "mdi:rotate-left", box: true, title: "Turn 15° anticlockwise", onClick: () => { turn(-15); this.poll(); } })}
          ${uiIconButton({ icon: "mdi:rotate-right", box: true, title: "Turn 15° clockwise", onClick: () => { turn(15); this.poll(); } })}
        </div>
        ${uiSwitch({ label: "Flip left/right", checked: !!item.flip, onChange: (v) => { editor.edit("flip", !!v); this.poll(); } })}
        <div class="row">
          ${uiField({ label: `Mount height (${lenUnit(editor.hass)})`, type: "number", step: 0.05, min: 0, max: isImperial(editor.hass) ? 16 : 5,
            value: toDisplayLen(item.height_m, editor.hass), onChange: (v) => { editor.edit("height_m", v === "" ? undefined : fromDisplayLen(v, editor.hass)); this.poll(); }, style: "width: 170px" })}
          ${uiSelect({ label: "Counts people in", value: auto ? "auto" : item.room, style: "flex: 1",
            // "auto", not "": HA's select shows an option with an empty value as blank.
            options: [{ value: "auto", label: `The room it's in${auto && this.room ? ` (${this.room})` : ""}` }, ...rooms.map((n) => ({ value: n, label: n })), { value: "*", label: "Everywhere it sees" }],
            onChange: (v) => { editor.edit("room", v && v !== "auto" ? v : undefined); this.poll(); } })}
        </div>
        ${dev?.has_z ? html`<div class="row">${uiSelect({ label: "Its z is", value: zRef, style: "flex: 1",
            options: [{ value: "down", label: "Down from the sensor" }, { value: "up", label: "Up from the sensor" }, { value: "floor", label: "Height above the floor" }],
            onChange: (v) => { editor.edit("z_ref", v === (ceiling ? "down" : "up") ? undefined : v); this.poll(); } })}</div>
          <div class="muted small">It's a 3D sensor: it reports how high each target is. Stand under it and check the height on your dot reads about chest height (around ${fmtLen(1.2, editor.hass)}); if not, pick the other reading of z.${zRef !== "floor" ? " Measured from the sensor, the mount height must be set." : ""}</div>` : nothing}
        <div class="muted small">${ceiling ? html`On the ceiling it sees a circle below it; set the mount height to size it. ` : dev?.has_z ? html`It reports positions across the floor already, so the height only sizes the wedge. ` : html`The height turns what it measures - a straight line down to your chest - into distance across the floor; from 2 m up, someone a metre out otherwise reads 40 % too far. `}It sees through drywall, so targets outside the room are ignored (hollow dots here, and the ${ceiling ? "circle" : "wedge"} is filled only inside the room).</div>
        <div class="muted small">${dev ? html`Sees ${fmtLen(dev.range_m, editor.hass)} out, ±${Math.round((dev.fov_deg || 120) / 2)}° either side (the range set on the device).${dev.installation_angle ? html` Its installation angle is set to ${dev.installation_angle}° on the device, which already turns the coordinates it reports: face this marker the way that turned frame points.` : nothing}` : "Pick the device, then turn the marker the way the sensor faces."}</div>
        ${item.device_id ? html`<div class="small"><b>${counted.length}</b> target${counted.length === 1 ? "" : "s"} right now${live.length > counted.length ? html` (and ${live.length - counted.length} outside the room)` : nothing}${live.length ? html` - the pink dots. ${ceiling ? "Walk across below it: the dot should follow you; if it goes the wrong way, turn the marker, and if it mirrors you, flip." : "Walk straight away from it: the dot should move along the wedge's centre line; if it goes off at an angle, turn the marker; if it moves the wrong way sideways, flip."}` : html` - walk in front of it to see yourself as a pink dot.`}</div>` : nothing}
        ${this.renderCalib(item, live, dev)}
        <div class="muted small">Save the plan to put it to work: a thing whose Bluetooth fix is near a target is placed on the target, one still target and one still thing make a location pin, and a target nobody's device accounts for counts in sensor.sextant_untracked_people.</div>
        <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => editor.remove() })}</div>
      </div>`;
    },
  };
}

builtin("tools", {
  id: "radar", order: 85, label: "mmWave", icon: "mdi:radar", kind: "radar", noun: "mmWave sensor",
  tip: "Place an mmWave presence sensor (Everything Presence, Apollo R PRO-1) and set the way it faces. Its targets land on the plan: a thing near one is placed on it, one still target and one still thing make a location pin, and a target no thing accounts for is someone Sextant has no device for",
  create,
});
