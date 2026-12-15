/**
 * Edit mode: the floor-plan editor on the shared map.
 *
 * Works on a draft copy of the layout; nothing reaches the store until Save.
 * Receivers are placed by picking a scanner Bermuda knows, zones, sub-zones
 * and no-go areas are drawn as polygons, and the map's scale is set from a
 * measured distance. A new floor is a map image upload (through the HTTP
 * view, the one thing the websocket does not carry).
 */
import { LitElement, html, css, nothing } from "./lit.js";
import { SextantMap, polygonCentroid, roundShape, snapToVertex, squareUp, thingHue, radarCalibration } from "./sextant-map.js";
import { optionMatcher } from "./sextant-find.js";
import { sharedStyles, widgetStyles, toast, callWS, confirmAsync, fmtNum, fmtLen, uiField, uiSelect, uiSwitch, uiButton, uiIconButton, uiMenu, uiSegmented, proxyName, lenUnit, toDisplayLen, fromDisplayLen, fmtScale, isImperial, THING_CLASSES, CLASS_FAMILIES, mapOverlayStyles, renderScaleBar, uiColour, mapUrlFor } from "./sextant-ui.js";
import { lostShapes, planKey, freeName, sameName, slugTwin } from "./sextant-shapes.js";
import { ROOM_STEPS, areaEntities, suggestions, picked, toggled } from "./sextant-room-setup.js";

// [id, label under the icon, icon, tooltip]
/** The Anchor tool's "New anchor" choice (not a name any anchor can have). */
const NEW_PIN = "\u0000new";

// Fields on the draft that are drawn or derived, never edited (see _serial).
const DERIVED_KEYS = new Set(["linked", "miss", "missLabel", "label", "unmatched"]);
const TOOLS = [
  ["select", "Select", "mdi:cursor-default-outline", "Select and drag proxies, rooms and vertices. A dragged proxy snaps onto a nearby wall on the side you are dragging from; hold Alt to place it freely. A room dragged whole takes its spots along (hold Shift to take everything inside it) and snaps back home near where it started. Esc cancels a drag, Ctrl/Cmd+Z undoes, Ctrl/Cmd+Shift+Z redoes, Delete removes the selection"],
  ["receiver", "Proxy", "mdi:access-point-plus", "Place a proxy: pick one Bermuda knows, then click the map"],
  ["zone", "Room", "mdi:vector-polygon", "Draw a room: click corners, close on the first one"],
  ["subzone", "Spot", "mdi:vector-rectangle", "Draw a spot (a couch, a desk, a bedside table) inside a room"],
  ["circle", "Round spot", "mdi:circle-outline", "Draw a round spot (a Christmas tree, a dog bed): click the centre, then the edge"],
  ["nogo", "No-go", "mdi:cancel", "Draw an area things can never be in (a void, a wall)"],
  ["measure", "Scale", "mdi:ruler", "Set the map scale from a known distance"],
  ["pin", "Anchor", "mdi:crosshairs-gps", "Anchor a point that lines up through the house - an outside corner, a stair post. The same name on another floor says how the floors stack. It lands on a room corner when one is near; hold Alt to place it freely"],
  ["radar", "mmWave", "mdi:radar", "Place an mmWave presence sensor (Everything Presence, Apollo R PRO-1) and set the way it faces. Its targets land on the plan: a thing near one is placed on it, one still target and one still thing make a location pin, and a target no thing accounts for is someone Sextant has no device for"],
  ["ap", "Wi-Fi", "mdi:wifi", "Place a Wi-Fi access point: pick one UniFi knows, then click the map. Nothing positions by it - it shows where the access points are, and tells the Wi-Fi floor hint exactly which floor and room each is on"],
  ["remark", "Note", "mdi:note-text-outline", "Leave a note on the plan - where a proxy is going, what to check, what a room is really called. Notes are for people; nothing about positioning reads them"],
];
// The tools always in the toolbar; the rest sit under More: Scale is set once, the others are for now and then.
const BASIC_TOOLS = ["select", "zone", "receiver", "subzone"];
// Layers that can be locked against selection and dragging, so a finished
// room layout is not nudged while proxies are being moved (and vice versa).
// A locked room can still be selected, for its settings; its shape stays put.
const LOCKS = [
  ["zone", "Rooms", "mdi:floor-plan"],
  ["subzone", "Spots", "mdi:vector-rectangle"],
  ["receiver", "Proxies", "mdi:access-point"],
  ["pin", "Anchors", "mdi:crosshairs-gps"],
];
const UNDO_DEPTH = 50;
// What snaps while you draw and drag: corners square up and land on each
// other, proxies land on walls. Alt always places freely, whatever the mode.
const SNAP_MODES = [
  ["all", "Snap: all", "mdi:magnet", "Corners snap square and onto each other, proxies snap onto walls. Alt places freely"],
  ["corners", "Snap: corners", "mdi:vector-square", "Corners snap square and onto each other; proxies go where you drop them"],
  ["walls", "Snap: walls", "mdi:wall", "Proxies snap onto walls; corners go where you put them"],
  ["off", "Snap: off", "mdi:magnet-off", "Nothing snaps: everything goes exactly where you put it"],
];
// Auto-save waits this long after the last change before it writes the plan.
const AUTOSAVE_DELAY_MS = 2500;

const CHANGED_ELSEWHERE = "The floor plan was changed somewhere else since this page loaded it: another tab or person, or a proxy moved from the Health page.\n\nSaving writes your copy of every floor over that change. The plan as it is now is kept under History.\n\nSave anyway?";

function uid(prefix) { return `${prefix}_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`; }

/** A layout as a string to compare, without the display-only fields the
 * editor hangs on proxies and pins (the ones _cleanDraft drops before a save). */
function layoutKey(layout) {
  const copy = JSON.parse(JSON.stringify(layout || {}));
  for (const f of copy.floor || []) {
    for (const r of f.receivers || []) { delete r.unmatched; delete r.label; }
    for (const q of f.pins || []) { delete q.linked; delete q.miss; delete q.missLabel; }
  }
  return JSON.stringify(copy);
}

class SextantEdit extends LitElement {
  static properties = {
    expert: { type: Boolean },
    _focus: { state: true },
    hass: { attribute: false },
    data: { attribute: false },
    floor: { type: String },
    narrow: { type: Boolean },
    spots: { attribute: false },   // advised proxy spots to show: [{floor, room, x, y}]
    _draft: { state: true },
    _dirty: { state: true },
    _tool: { state: true },
    _nextPin: { state: true },   // the Pin tool's next name: one waiting on another floor, or NEW_PIN
    _selection: { state: true },
    _placing: { state: true },
    _wizard: { state: true },
    _list: { state: true },      // phone view: the floor's rooms as a list, the map only a locator    // the room setup wizard: {zone, step}, or null for the plain form
    _proxyFilter: { state: true },
    _proxyShow: { state: true },
    _measure: { state: true },
    _proposal: { state: true },
    _biasView: { state: true },
    _busy: { state: true },
    _locks: { state: true },
    _undo: { state: true },
    _redo: { state: true },
    _history: { state: true },     // the kept copies of the plan, once asked for
    _alignment: { state: true },
    _radarDevices: { state: true },   // devices reporting mmWave target coordinates
    _radarLive: { state: true },      // the selected radar's targets right now
    _calib: { state: true },          // lining the selected radar up: {stage: "freeze" | "place" | "done", ...}
    _placingAp: { state: true },
    _apFilter: { state: true },       // the Wi-Fi tool's search box      // the Wi-Fi tool's access point, waiting for a click
    _snapMode: { state: true },       // SNAP_MODES key, kept in localStorage
    _autosave: { state: true },       // save a moment after each change, kept in localStorage
  };

  constructor() {
    super();
    this._draft = null;
    this._dirty = false;
    this._tool = "select";
    this._selection = null;
    this._placing = null; // scanner address chosen for the next receiver click
    this._finds = new WeakMap(); // item -> what was typed in its device picker's Find box
    this._proxyFilter = "";
    this._apFilter = "";
    this._proxyShow = "unplaced"; // proxy picker: unplaced = not placed and heard in the last 15 min; all
    this._placingAp = null; // access point MAC chosen for the next Wi-Fi click
    let snap = "all", autosave = false;
    try { snap = localStorage.getItem("sextant.edit.snap") || "all"; autosave = localStorage.getItem("sextant.edit.autosave") === "on"; } catch { /* ignore */ }
    this._snapMode = SNAP_MODES.some(([k]) => k === snap) ? snap : "all";
    this._autosave = autosave;
    this._editedAt = 0;     // when the draft last changed (performance.now), for auto-save's pause
    this._autosaveHeld = null;  // the draft auto-save declined (a shape would break), so it asks once
    this._measure = null; // {a, b} map points
    this._proposal = null;
    this._busy = false;
    this._tick = 0;
    // Rooms start locked: once a floor plan is drawn it rarely changes, and a
    // slip while moving a proxy must not move a wall.
    this._locks = { zone: true, subzone: false, receiver: false, pin: false };
    this._undo = [];
    this._redo = [];
    this._alignment = null; // how the floors stack, graded by the backend against this draft
  }

  // --- undo ---------------------------------------------------------------------

  /** The draft as an undo step and as a revision: without the marks the map
   * draws with, nor the fields _pushFloor derives from scanner data (a
   * proxy's label, whether Bermuda knows it) - a scanner update rewrites those
   * without anyone editing the plan, and must not make a proposal look stale. */
  _serial() {
    return JSON.stringify(this._draft, (k, v) => (DERIVED_KEYS.has(k) ? undefined : v));
  }

  _snapshot() {
    if (!this._draft) return;
    this._editedAt = performance.now();
    this._undo = [...this._undo.slice(-(UNDO_DEPTH - 1)), this._serial()];
    this._redo = [];   // a new change ends the redo history, as everywhere
  }

  /** The undo step taken when a drag started, now that it changed the draft. */
  _commitDragStep() {
    const step = this._dragStep;
    this._dragStep = null;
    if (step == null || step === this._serial()) return;
    this._undo = [...this._undo.slice(-(UNDO_DEPTH - 1)), step];
    this._redo = [];
  }

  /** Undo from the toolbar or the keyboard: while a shape is being drawn,
   * its last corner (a layout restore would drop the unfinished shape). */
  _undoAction() {
    if (this._map?.draft?.length) { this._map.undoDraftPoint(); this.requestUpdate(); } else this._undoLast();
  }

  _redoAction() {
    if (!this._map?.draft?.length) this._redoLast();
  }

  _restore(serial) {
    this._draft = JSON.parse(serial);
    this._dirty = layoutKey(this._draft) !== layoutKey(this.data?.layout || { floor: [] });
    this._proposal = null;
    this._pushFloor();
  }

  _undoLast() {
    if (!this._undo.length) return;
    const prev = this._undo[this._undo.length - 1];
    this._undo = this._undo.slice(0, -1);
    this._redo = [...this._redo.slice(-(UNDO_DEPTH - 1)), this._serial()];
    this._restore(prev);
  }

  _redoLast() {
    if (!this._redo.length) return;
    const next = this._redo[this._redo.length - 1];
    this._redo = this._redo.slice(0, -1);
    this._undo = [...this._undo.slice(-(UNDO_DEPTH - 1)), this._serial()];
    this._restore(next);
  }

  /** The editor's keys, while it is on screen and nothing is being typed in:
   * Esc cancels (a drag puts its item back; a shape being drawn is dropped;
   * a tool goes back to Select; else the selection clears), Ctrl/Cmd+Z
   * undoes (while drawing, the last corner), Ctrl/Cmd+Shift+Z or Ctrl+Y
   * redoes, Delete/Backspace deletes the selection (while drawing, the last
   * corner). */
  _onKey(e) {
    if (!this.isConnected || !this._map || e.defaultPrevented || this.offsetParent === null) return;
    const typing = e.composedPath().some((el) => el instanceof HTMLElement
      && (el.isContentEditable || /^(INPUT|TEXTAREA|SELECT)$/.test(el.tagName) || /^HA-(TEXTFIELD|TEXTAREA|SELECTOR|SELECT|COMBO-BOX)/.test(el.tagName)));
    if (typing) return;
    const key = e.key.length === 1 ? e.key.toLowerCase() : e.key, mod = e.ctrlKey || e.metaKey;
    const drawing = !!this._map.draft?.length;
    let handled = true;
    if (key === "Escape") {
      if (this._map.cancelDrag()) {
        this._dragStep = null;   // nothing changed after all
        this.requestUpdate();
      } else if (drawing) this._map.cancelDraft();
      else if (this._tool !== "select") this._setTool("select");
      else if (this._selection) { this._selection = null; this._map.setSelection(null); }
      else handled = false;
    } else if (mod && key === "z" && !e.shiftKey) {
      this._undoAction();
    } else if (mod && ((key === "z" && e.shiftKey) || key === "y")) {
      this._redoAction();
    } else if ((key === "Delete" || key === "Backspace") && !mod && !this._listing) {
      if (drawing) this._map.undoDraftPoint();
      else if (this._selection && !this._locks[this._selection.kind]) this._deleteSelection();
      else handled = false;
    } else handled = false;
    if (handled) e.preventDefault();
  }

  _setLock(kind, locked) {
    this._locks = { ...this._locks, [kind]: locked };
    this._map?.setLocks(this._locks);
    if (this._selection?.kind === kind && locked && kind !== "zone") this._selection = null;   // a locked room stays selected, for its settings
  }

  firstUpdated() { this._setup(true); }

  /** A phone opens on the room list: its settings can be edited by touch, its shapes cannot. */
  get _phone() { return typeof matchMedia === "function" && matchMedia("(max-width: 720px)").matches; }
  /** The list shows only on a phone-width screen (the Rooms/Map switch is hidden on a wide one), and is where a phone starts. */
  // A floor with no rooms has nothing to list: the map view holds Floor setup and the drawing tools.
  get _listing() { return this._phone && this._list !== false && (this._floorObj()?.zones || []).some((z) => !z.no_go); }

  _pick(sel) { this._selection = sel; this._map?.setSelection(sel); }
  _setFocus(zoneId) { this._focus = zoneId || null; this._map?.setFocusZone(this._focus); }
  _setList(on) {
    if (on && this._drawing()) { toast(this, "Finish or cancel the shape first"); return; }
    if (on && this._selection && this._selection.kind !== "zone") this._pick(null);
    this._list = on;
  }

  /** The phone view's side: the floor's rooms to tap, or the tapped room's settings. */
  _renderRoomList(f, sel) {
    if (sel) return html`<div class="row">${uiButton({ label: "Rooms", icon: "mdi:chevron-left", kind: "text", onClick: () => this._pick(null) })}</div>${this._renderSelection(sel, f)}`;
    const rooms = (f?.zones || []).map((z, index) => ({ z, index })).filter(({ z }) => !z.no_go).sort((a, b) => String(a.z.entity_id).localeCompare(String(b.z.entity_id)));
    const count = (v) => (Array.isArray(v) ? v : String(v ?? "").split(/[,\s]+/)).filter(Boolean).length;
    const about = (z) => [this.hass?.areas?.[z.area_id]?.name ? null : "no area", count(z.inputs) + count(z.keep) ? `${count(z.inputs) + count(z.keep)} sensor${count(z.inputs) + count(z.keep) === 1 ? "" : "s"}` : null,
      z.door ? "door" : null, z.sleep_entity ? "sleep" : null, z.mode_entity ? "mode" : null].filter(Boolean).join(" · ");
    return html`<div class="card">
      <h4>${f ? f.name : "No floor yet"} <span class="muted small">${rooms.length} room${rooms.length === 1 ? "" : "s"}</span></h4>
      ${rooms.map(({ z, index }) => html`<button class="roomrow" @click=${() => this._pick({ kind: "zone", index })}>
        <span class="grow">${z.entity_id}<span class="muted small">${about(z) ? html`<br>${about(z)}` : nothing}</span></span><ha-icon icon="mdi:chevron-right"></ha-icon></button>`)}
      <div class="muted small">Tap a room for its settings and the wizard. Drawing and moving shapes is under Map, and easier on a computer.</div>
    </div>`;
  }

  /** Home Assistant can detach a panel and attach the same element again
   * later: firstUpdated does not run twice, so the map and the listeners
   * taken down in disconnectedCallback are built again here. The draft is
   * kept - it is what the user was editing. */
  connectedCallback() {
    super.connectedCallback();
    if (this.hasUpdated && this._tornDown) { this._tornDown = false; this._setup(false); }
    this._mq = typeof matchMedia === "function" ? matchMedia("(max-width: 720px)") : null;
    this._onMq = () => this.requestUpdate();
    this._mq?.addEventListener("change", this._onMq);
  }

  _setup(first) {
    this._map = new SextantMap(this.renderRoot.querySelector("canvas"), {
      fetch: (url) => this.hass.fetchWithAuth(url),
      onSelect: (hit) => { this._selection = hit; },
      // Lining a radar up: the next tap on the plan is where you were standing.
      isPlacing: () => this._calib?.stage === "place",
      onMapClick: (pt) => this._calibAt(pt),
      // A press on an item may only select it: its undo step is kept only
      // once the drag has changed something (see _commitDragStep).
      onDragStart: () => { this._dragStep = this._serial(); },
      onChange: (kind) => { this._commitDragStep(); this._dirty = true; this._editedAt = performance.now(); this._tick++; if (kind === "pin") this._refreshAlignment(); this.requestUpdate(); },
      onDrawPoint: () => this.requestUpdate(),
      onDrawClose: () => this._closeDraft(),
      fmtLen: (m) => fmtLen(m, this.hass, 2),   // the round spot's radius while it is drawn
      // The scale bar follows the zoom (onView fires every frame).
      onView: (v) => { const key = `${v.k}|${this._floorObj()?.scale}|${this._map?.isFit()}`; if (key !== this._scaleKey) { this._scaleKey = key; this.requestUpdate(); } },
      onContextMenu: (hit) => this._context(hit),
    });
    this._map.setMode("edit");
    this._map.focusZone = this._focus || null;   // a rebuilt map keeps the room it was showing
    this._map.setOptions({ labels: true, subzones: true, receivers: true, trails: false });
    this._applySnap();
    this._map.setLocks(this._locks);
    this._autosaveTimer = setInterval(() => this._autosaveTick(), 1000);
    this._syncDraft(first);
    // A rebuilt map starts blank: give it what updated() would only push on a
    // change - the tool in hand, and the radars' devices.
    this._map.setTool(["measure", "receiver", "pin", "remark", "radar", "ap"].includes(this._tool) ? "select" : this._tool);
    this._map.setAreas(this.hass?.areas);
    this._map.setAccessPoints(Array.isArray(this.data?.access_points) ? this.data.access_points : null);
    this._loadRadarDevices();
    if (!first) this._loadBiasView();
    if (!first && this._keptDraft) { this._map.draft = this._keptDraft; this._map.invalidate(); }
    this._keptDraft = null;
    // A reload or a closed tab would take the draft with it.
    this._warnUnload = (ev) => { if (this.unsaved) { ev.preventDefault(); ev.returnValue = ""; } };
    window.addEventListener("beforeunload", this._warnUnload);
    this._keys = (e) => this._onKey(e);
    window.addEventListener("keydown", this._keys);
  }

  disconnectedCallback() {
    super.disconnectedCallback();
    this._mq?.removeEventListener("change", this._onMq);
    clearTimeout(this._alignTimer);
    clearInterval(this._radarTimer);
    clearInterval(this._autosaveTimer);
    window.removeEventListener("beforeunload", this._warnUnload);
    window.removeEventListener("keydown", this._keys);
    // The corners of a shape being drawn live in the map, which goes now:
    // kept here so the rebuilt map (connectedCallback) takes them back.
    this._keptDraft = this._map?.draft?.length ? this._map.draft.map((q) => ({ ...q })) : null;
    this._map?.destroy();   // kept, not nulled: a late reply may still call it
    this._tornDown = true;
  }

  /** Whether the draft holds changes that are not saved. */
  get unsaved() { return !!this._dirty || this._drawing(); }

  /** Nothing in hand that a reload would lose: no unsaved draft, no tool or placement
   * waiting for a click, nothing to redo, no Add-a-floor form half filled, no question open. */
  get atRest() {
    return !this.unsaved && this._tool === "select" && !this._wizard && !this._measure && !this._placing
      && !this._placingAp && !this._calib && !this._proposal && !this._busy && !this._redo?.length
      && !document.querySelector('[role="alertdialog"]')
      && ![...(this.renderRoot?.querySelectorAll("form input") || [])].some((i) => i.value);
  }

  /** Corners of a room or spot drawn but not yet closed (they live in the map). */
  _drawing() { return !!this._map?.draft?.length; }

  /** Ask before something would throw the draft away (another floor, another
   * page). True to go ahead. */
  async confirmLeave(what = "Leave") {
    if (!this.unsaved) return true;
    const msg = this._dirty
      ? `${what} without saving? The changes to this floor plan will be lost.`
      : `${what}? The shape you are drawing is not finished and will be lost.`;
    return confirmAsync(msg, { ok: "Leave", danger: true });
  }

  updated(changed) {
    if (!this._map) return;
    // The focused room was deleted or made a no-go: back to the whole floor.
    if (this._focus && !(this._floorObj()?.zones || []).some((z) => z.zone_id === this._focus && !z.no_go)) this._setFocus(null);
    if (changed.has("data")) this._syncDraft(!this._dirty);
    if (changed.has("floor")) { this._pushFloor(); this._proposal = null; }
    if (changed.has("hass")) this._map.setAreas(this.hass?.areas);
    if (changed.has("data")) this._map.setAccessPoints(Array.isArray(this.data?.access_points) ? this.data.access_points : null);
    if (changed.has("floor") || changed.has("data")) this._loadBiasView();
    if (changed.has("spots") || changed.has("floor")) this._map.setSuggestions((this.spots || []).filter((s) => s.floor === this.floor).map((s) => ({ x: s.x, y: s.y, label: s.label || `add a proxy here · ${s.room}` })));
    if (changed.has("_tool")) { this._map.setTool(["measure", "receiver", "pin", "remark", "radar", "ap"].includes(this._tool) ? "select" : this._tool); }
    if (changed.has("_selection")) this._watchRadar();
  }

  _syncDraft(replace) {
    if (replace || !this._draft) {
      this._draft = JSON.parse(JSON.stringify(this.data?.layout || { floor: [] }));
      // What the stored plan looked like when this draft was taken: a save
      // checks the store still looks like this (see _save).
      this._base = planKey(this.data?.layout);
      this._dirty = false;
      this._selection = null;
      this._undo = [];
      this._redo = [];
    }
    this._pushFloor();
  }

  _floorObj() { return (this._draft?.floor || []).find((f) => f.name === this.floor) || null; }

  _pushFloor() {
    const f = this._floorObj();
    if (f) {
      // Mark placements Bermuda does not know, for the orange marker.
      const known = new Set(Object.keys(this.data?.scanners || {}));
      const knownSlugs = new Set(Object.values(this.data?.scanners || {}).map((s) => s.slug));
      for (const r of f.receivers || []) {
        r.unmatched = !((r.address && known.has(r.address)) || knownSlugs.has(r.entity_id));
        r.label = proxyName(this.data, r.address || r.entity_id);   // the map shows the friendly name, not the slug
      }
    }
    this._map?.setFloor(f, mapUrlFor(this.floor, this.data?.maps, f?.map_sha));
    this._map?.setOffline(this.data?.offline_receivers || []);
    this._map?.setSelection(null);
    this._selection = null;
    if (this._focus && !(f?.zones || []).some((z) => z.zone_id === this._focus)) this._setFocus(null);
    // The last report already covers every floor: show THIS floor's rings now
    // rather than leaving the previous floor's drawn until the next reply.
    this._markPins();
    this._refreshAlignment();
  }

  // --- pins: how the floors stack ----------------------------------------------

  /** Transient marks the map draws pins with; stripped again before Save. */
  _markPins() {
    const rep = this._alignment;
    for (const fl of this._draft?.floor || []) {
      const misses = rep?.floors?.[fl.name]?.misses || {};
      for (const pin of fl.pins || []) {
        pin.linked = (rep?.pins?.[pin.name] || []).length > 1;
        pin.miss = misses[pin.name] ?? null;
        pin.missLabel = pin.miss == null ? null : fmtLen(pin.miss, this.hass, 2);
      }
    }
    this._map?.setPinGhosts(rep?.floors?.[this.floor]?.ghosts || []);
  }

  /** Ask the backend to grade the DRAFT, so a pin's effect on the fit shows
   * while it is still being placed. Debounced: a drag fires per pixel. */
  _refreshAlignment() {
    clearTimeout(this._alignTimer);
    // Replies can overtake each other while a pin is dragged; only the answer
    // to the LATEST question may be shown, or the card flickers back to a
    // grading of where the pin was half a second ago.
    const asked = (this._alignAsked = (this._alignAsked || 0) + 1);
    this._alignTimer = setTimeout(async () => {
      const draft = this._draft;
      if (!draft || !(draft.floor || []).some((fl) => (fl.pins || []).length)) { this._alignment = null; this._markPins(); return; }
      const clean = { floor: draft.floor.map((fl) => ({ name: fl.name, scale: fl.scale, level: fl.level, elevation: fl.elevation, pins: (fl.pins || []).map((q) => ({ name: q.name, cords: q.cords })) })) };
      let report = null;
      try {
        report = await this.hass.callWS({ type: "sextant/registration", layout: clean });
      } catch (_e) {
        report = null;   // an older backend: the pins still save, they just are not graded
      }
      if (asked !== this._alignAsked || !this.isConnected) return;   // superseded, or the page has gone
      this._alignment = report;
      this._markPins();
    }, 250);
  }

  /** A fresh name no floor uses yet. */
  _freshPinName() {
    const all = new Set((this._draft.floor || []).flatMap((fl) => (fl.pins || []).map((q) => q.name)));
    let n = 1;
    while (all.has(`Anchor ${n}`)) n++;
    return `Anchor ${n}`;
  }

  /** What the next click with the Pin tool will be called: the name picked
   * under the tool while it is still waiting here, a fresh one for "New anchor",
   * else the first name another floor is waiting on (so linking a floor is a
   * row of clicks in the same order), else a fresh one. */
  _nextPinName(f) {
    const waiting = this._pinNamesElsewhere(f);
    if (this._nextPin === NEW_PIN) return this._freshPinName();
    if (this._nextPin && waiting.includes(this._nextPin)) return this._nextPin;
    return waiting[0] || this._freshPinName();
  }

  /** Names pinned on other floors and not yet on this one: what to offer next.
   * Names marked "not on this floor" (f.pins_absent) are skipped. */
  _pinNamesElsewhere(f) {
    const here = new Set([...(f.pins || []).map((q) => q.name), ...(f.pins_absent || [])]);
    const names = [];
    for (const fl of this._draft?.floor || []) if (fl !== f) for (const q of fl.pins || []) if (q.name && !here.has(q.name) && !names.includes(q.name)) names.push(q.name);
    return names;
  }

  _placePin(e) {
    const f = this._floorObj();
    if (!f || this._map.hover?.kind === "pin") return;   // a click on a pin selects it
    let p = this._mapPoint(e);
    if (!this._map._free(e)) p = snapToVertex(p, f.zones, 12 / this._map.view.k) || p;
    this._snapshot();
    f.pins = f.pins || [];
    const name = this._nextPinName(f);
    f.pins.push({ pin_id: uid("pin"), name, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
    this._dirty = true;
    this._selection = { kind: "pin", index: f.pins.length - 1 };
    this._map.setSelection(this._selection);
    this._refreshAlignment();
    this.requestUpdate();
  }

  /** A note on the plan, where the click was. Notes carry no geometry and no
   * name of their own - nothing but a person reads them - so placing one is
   * just a point and an empty line of text waiting in the inspector. */
  _placeRemark(e) {
    const f = this._floorObj();
    if (!f || this._map.hover?.kind === "remark") return;   // a click on a note selects it
    const p = this._mapPoint(e);
    this._snapshot();
    f.remarks = f.remarks || [];
    f.remarks.push({ remark_id: uid("remark"), text: "", cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
    this._dirty = true;
    this._selection = { kind: "remark", index: f.remarks.length - 1 };
    this._map.setSelection(this._selection);
    this.requestUpdate();
    // Straight into typing: a note placed and then lost because the text box
    // was never found is worse than no note.
    this.updateComplete.then(() => this.renderRoot?.querySelector(".remark-text input, .remark-text textarea")?.focus());
  }

  /** An mmWave sensor where the click was, facing up the plan until told
   * otherwise; the device is picked in the inspector. */
  _placeRadar(e) {
    const f = this._floorObj();
    if (!f || this._map.hover?.kind === "radar") return;   // a click on one selects it
    const p = this._mapPoint(e);
    this._snapshot();
    f.radars = f.radars || [];
    f.radars.push({ radar_id: uid("radar"), device_id: null, heading: 0, flip: false, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
    this._dirty = true;
    this._selection = { kind: "radar", index: f.radars.length - 1 };
    this._map.setSelection(this._selection);
    this.requestUpdate();
  }

  async _loadRadarDevices() {
    const r = this.hass ? await callWS(this, this.hass, { type: "sextant/radar/devices" }) : null;
    this._radarDevices = r?.devices || [];
    this._map?.setRadarInfo(Object.fromEntries(this._radarDevices.map((d) => [d.device_id, { name: d.name, range_m: d.range_m, fov_deg: d.fov_deg }])));
  }

  /** While an mmWave sensor is selected, show its targets as they are now,
   * placed as the draft has it: walk in front of it and watch yourself move. */
  _watchRadar() {
    clearInterval(this._radarTimer);
    this._radarTimer = null;
    this._calibCancel();
    if (this._selection?.kind !== "radar") { this._radarLive = null; this._map?.setRadarLive(null); return; }
    this._pollRadar();
    this._radarTimer = setInterval(() => this._pollRadar(), 2000);
  }

  async _pollRadar() {
    const f = this._floorObj(), sel = this._selection;
    const item = sel?.kind === "radar" ? f?.radars?.[sel.index] : null;
    if (!item?.device_id || !item.cords) { this._radarLive = null; this._map?.setRadarLive(null); return; }
    const r = await this.hass.callWS({ type: "sextant/radar/targets", device_id: item.device_id, floor: this.floor,
      x: item.cords.x, y: item.cords.y, heading: item.heading || 0, flip: !!item.flip,
      height_m: item.height_m ?? null, room: item.room ?? null, mount: item.mount ?? null, z_ref: item.z_ref ?? null }).catch(() => null);
    if (this._selection !== sel) return;
    this._radarLive = (r?.targets || []).map((t) => ({ ...t,
      heightLabel: t.height_m != null ? `${t.posture ? `${t.posture} · ` : ""}${fmtLen(t.height_m, this.hass)} up` : null }));
    this._radarRoom = r?.room ?? null;
    this._map?.setRadarLive({ radar_id: item.radar_id, targets: this._radarLive });
  }

  // --- lining a radar up ---------------------------------------------------------
  //
  // Stand still where the sensor sees you, freeze the dot it puts you at, and
  // tap where you really are: the turn between the two is how far its facing
  // is off (radarCalibration), and for a sensor on the wall the distance says
  // whether the mounting height is right. Nothing changes until Apply, and
  // nothing is kept until the plan is saved.

  _calibStart() { this._setTool("select"); this._map?.setTool("select"); this._calib = { stage: "freeze" }; this._map?.setRadarCalib(null); }

  _calibFreeze(t) {
    const f = this._floorObj(), item = f?.radars?.[this._selection?.index];
    if (!item?.cords) return;
    this._calib = { stage: "place", index: t.index, frozen: [...t.cords], x_m: t.x_m, y_m: t.y_m,
      from: [item.cords.x, item.cords.y], heading: item.heading || 0 };
    this._map?.setRadarCalib({ from: this._calib.from, frozen: this._calib.frozen, at: null });
  }

  _calibAt(pt) {
    const c = this._calib, f = this._floorObj(), item = f?.radars?.[this._selection?.index];
    if (c?.stage !== "place" || !item) return;
    const dev = (this._radarDevices || []).find((d) => d.device_id === item.device_id);
    const at = [Math.round(pt.x * 10) / 10, Math.round(pt.y * 10) / 10];
    const result = radarCalibration({ from: c.from, frozen: c.frozen, at, heading: c.heading, scale: f.scale,
      x_m: c.x_m, y_m: c.y_m, mount: item.mount, has_z: !!dev?.has_z });
    this._calib = { ...c, stage: "done", at, result };
    this._map?.setRadarCalib({ from: c.from, frozen: c.frozen, at });
  }

  _calibApply(useHeight) {
    const r = this._calib?.result;
    if (!r || r.tooClose) return;
    this._edit("heading", r.heading);
    if (useHeight && r.height != null) this._edit("height_m", r.height);
    this._calibCancel();
    this._pollRadar();
  }

  _calibCancel() { this._calib = null; this._map?.setRadarCalib(null); }

  _renderCalib(item, live, dev) {
    const c = this._calib;
    if (!item.device_id || !item.cords) return nothing;
    if (!c) {
      return html`<div class="row">${uiButton({ label: "Line it up", icon: "mdi:crosshairs-gps", onClick: () => this._calibStart() })}
        <span class="muted small">Stand where it sees you, freeze your dot, tap where you are: it works out the facing${(item.mount || "wall") === "wall" && !dev?.has_z ? " and the height" : ""}.</span></div>`;
    }
    const cancel = uiButton({ label: "Cancel", onClick: () => this._calibCancel() });
    if (c.stage === "freeze") {
      return html`<div class="calib"><div class="small"><b>1.</b> Stand still a couple of metres out, off to one side of its centre line, and freeze the dot that's you - hollow or not: while it faces the wrong way, you may be shown outside the room.</div>
        <div class="row">${live.length ? live.map((t) => uiButton({ label: `Freeze ${t.index}${t.outside ? " (outside the room)" : ""}`, icon: "mdi:snowflake", onClick: () => this._calibFreeze(t) })) : html`<span class="muted small">No target yet - step into its view.</span>`}
        <span class="grow"></span>${cancel}</div></div>`;
    }
    if (c.stage === "place") {
      return html`<div class="calib"><div class="small"><b>2.</b> Now tap the plan where you were standing (the orange dot is where it put you).</div>
        <div class="row"><span class="grow"></span>${cancel}</div></div>`;
    }
    const r = c.result || {};
    if (r.tooClose) {
      return html`<div class="calib"><div class="small">That's too close to the sensor to judge the direction. Stand at least a metre and a half out and try again.</div>
        <div class="row">${uiButton({ label: "Again", onClick: () => this._calibStart() })}<span class="grow"></span>${cancel}</div></div>`;
    }
    const pct = Math.round((r.reportedM / r.actualM - 1) * 100);
    // Two places in the user's unit: fmtLen rounds feet past five to whole ones, and a few inches is the point here.
    const len = (m) => `${Number(toDisplayLen(m, this.hass)).toFixed(2)} ${lenUnit(this.hass)}`;
    return html`<div class="calib">
      <div class="small">${r.turn === 0 ? html`It's facing the right way.` : html`Turn it <b>${Math.abs(r.turn)}° ${r.turn > 0 ? "clockwise" : "anticlockwise"}</b>, to ${r.heading}°.`}
        ${Math.abs(pct) >= 5 ? html` It read the distance ${Math.abs(pct)} % ${pct > 0 ? "long" : "short"} (${len(r.reportedM)} against ${len(r.actualM)}).` : nothing}
        ${r.height != null ? html` A mount height of <b>${len(r.height)}</b> (now ${item.height_m != null ? len(item.height_m) : "unset"}) would account for that.` : Math.abs(pct) >= 10 ? html` Check the floor's scale${(item.mount || "wall") === "wall" && !dev?.has_z ? " and the mount height" : ""}.` : nothing}</div>
      <div class="row">${uiButton({ label: r.turn === 0 ? "OK" : "Apply the turn", kind: "primary", onClick: () => this._calibApply(false) })}
        ${r.height != null ? uiButton({ label: "Apply turn and height", onClick: () => this._calibApply(true) }) : nothing}
        ${uiButton({ label: "Again", onClick: () => this._calibStart() })}<span class="grow"></span>${cancel}</div>
      <div class="muted small">Applied changes go into the plan; Save keeps them. One spot is a rough answer - do it again from somewhere else to check.</div></div>`;
  }

  /** uiSelect's Find box for this item's device picker; each item keeps its own text. */
  _find(item) {
    return { search: this._finds.get(item) || "", onSearch: (q) => { this._finds.set(item, q); this.requestUpdate(); } };
  }

  _renderRadar(item) {
    const devices = this._radarDevices || [];
    const dev = devices.find((d) => d.device_id === item.device_id);
    const placed = new Set((this._draft?.floor || []).flatMap((fl) => (fl.radars || []).filter((r) => r !== item).map((r) => r.device_id)));
    const turn = (deg) => this._edit("heading", ((((item.heading || 0) + deg) % 360) + 360) % 360);
    const live = this._radarLive || [];
    const counted = live.filter((t) => !t.outside);
    const rooms = (this._floorObj()?.zones || []).filter((z) => !z.no_go && z.entity_id).map((z) => z.entity_id);
    const auto = item.room == null || item.room === "";
    const ceiling = item.mount === "ceiling";
    const zRef = item.z_ref || (ceiling ? "down" : "up");
    return html`<div class="card">
      <h4>mmWave sensor</h4>
      <div class="row">${uiSelect({ label: "Device", value: item.device_id || "", options: [{ value: "", label: devices.length ? "pick one" : "no mmWave sensors found" }, ...devices.map((d) => ({ value: d.device_id, find: d.macs, label: `${d.name}${d.model ? ` · ${d.model}` : ""}${placed.has(d.device_id) ? " (placed elsewhere)" : ""}` }))], onChange: (v) => { this._edit("device_id", v || null); this._pollRadar(); }, style: "flex: 1", ...this._find(item) })}</div>
      <div class="row">
        ${uiSelect({ label: "Mounted", value: ceiling ? "ceiling" : "wall", style: "width: 180px",
          options: [{ value: "wall", label: "On the wall" }, { value: "ceiling", label: "On the ceiling" }],
          onChange: (v) => { this._edit("mount", v === "ceiling" ? "ceiling" : undefined); this._pollRadar(); } })}
        ${uiField({ label: ceiling ? "Its y axis points (degrees clockwise from up)" : "Facing (degrees clockwise from up)", type: "number", step: 1, min: 0, max: 359, value: item.heading ?? 0, onChange: (v) => { this._edit("heading", (((Number(v) || 0) % 360) + 360) % 360); this._pollRadar(); }, style: "flex: 1; min-width: 200px" })}
      </div>
      ${ceiling && dev && !dev.has_z ? html`<div class="warn small">This sensor reports only x and y (an LD2450-type radar). Those are made to look out from a wall: looking down, one floor direction is lost, so its positions will be off. A 3D radar such as the LD6004 is made for the ceiling.</div>` : nothing}
      <div class="iconrow">
        ${[["mdi:arrow-up", 0, "up"], ["mdi:arrow-right", 90, "right"], ["mdi:arrow-down", 180, "down"], ["mdi:arrow-left", 270, "left"]].map(([icon, a, way]) =>
          uiIconButton({ icon, box: true, active: (item.heading ?? 0) === a, title: `Face ${way} the plan (${a}°)`, onClick: () => { this._edit("heading", a); this._pollRadar(); } }))}
        <span class="gap"></span>
        ${uiIconButton({ icon: "mdi:rotate-left", box: true, title: "Turn 15° anticlockwise", onClick: () => { turn(-15); this._pollRadar(); } })}
        ${uiIconButton({ icon: "mdi:rotate-right", box: true, title: "Turn 15° clockwise", onClick: () => { turn(15); this._pollRadar(); } })}
      </div>
      ${uiSwitch({ label: "Flip left/right", checked: !!item.flip, onChange: (v) => { this._edit("flip", !!v); this._pollRadar(); } })}
      <div class="row">
        ${uiField({ label: `Mount height (${lenUnit(this.hass)})`, type: "number", step: 0.05, min: 0, max: isImperial(this.hass) ? 16 : 5,
          value: toDisplayLen(item.height_m, this.hass), onChange: (v) => { this._edit("height_m", v === "" ? undefined : fromDisplayLen(v, this.hass)); this._pollRadar(); }, style: "width: 170px" })}
        ${uiSelect({ label: "Counts people in", value: auto ? "auto" : item.room, style: "flex: 1",
          // "auto", not "": HA's select shows an option with an empty value as blank.
          options: [{ value: "auto", label: `The room it's in${auto && this._radarRoom ? ` (${this._radarRoom})` : ""}` }, ...rooms.map((n) => ({ value: n, label: n })), { value: "*", label: "Everywhere it sees" }],
          onChange: (v) => { this._edit("room", v && v !== "auto" ? v : undefined); this._pollRadar(); } })}
      </div>
      ${dev?.has_z ? html`<div class="row">${uiSelect({ label: "Its z is", value: zRef, style: "flex: 1",
          options: [{ value: "down", label: "Down from the sensor" }, { value: "up", label: "Up from the sensor" }, { value: "floor", label: "Height above the floor" }],
          onChange: (v) => { this._edit("z_ref", v === (ceiling ? "down" : "up") ? undefined : v); this._pollRadar(); } })}</div>
        <div class="muted small">It's a 3D sensor: it reports how high each target is. Stand under it and check the height on your dot reads about chest height (around ${fmtLen(1.2, this.hass)}); if not, pick the other reading of z.${zRef !== "floor" ? " Measured from the sensor, the mount height must be set." : ""}</div>` : nothing}
      <div class="muted small">${ceiling ? html`On the ceiling it sees a circle below it; set the mount height to size it. ` : dev?.has_z ? html`It reports positions across the floor already, so the height only sizes the wedge. ` : html`The height turns what it measures - a straight line down to your chest - into distance across the floor; from 2 m up, someone a metre out otherwise reads 40 % too far. `}It sees through drywall, so targets outside the room are ignored (hollow dots here, and the ${ceiling ? "circle" : "wedge"} is filled only inside the room).</div>
      <div class="muted small">${dev ? html`Sees ${fmtLen(dev.range_m, this.hass)} out, ±${Math.round((dev.fov_deg || 120) / 2)}° either side (the range set on the device).${dev.installation_angle ? html` Its installation angle is set to ${dev.installation_angle}° on the device, which already turns the coordinates it reports: face this marker the way that turned frame points.` : nothing}` : "Pick the device, then turn the marker the way the sensor faces."}</div>
      ${item.device_id ? html`<div class="small"><b>${counted.length}</b> target${counted.length === 1 ? "" : "s"} right now${live.length > counted.length ? html` (and ${live.length - counted.length} outside the room)` : nothing}${live.length ? html` - the pink dots. ${ceiling ? "Walk across below it: the dot should follow you; if it goes the wrong way, turn the marker, and if it mirrors you, flip." : "Walk straight away from it: the dot should move along the wedge's centre line; if it goes off at an angle, turn the marker; if it moves the wrong way sideways, flip."}` : html` - walk in front of it to see yourself as a pink dot.`}</div>` : nothing}
      ${this._renderCalib(item, live, dev)}
      <div class="muted small">Save the plan to put it to work: a thing whose Bluetooth fix is near a target is placed on the target, one still target and one still thing make a location pin, and a target nobody's device accounts for counts in sensor.sextant_untracked_people.</div>
      <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => this._deleteSelection() })}</div>
    </div>`;
  }

  // --- Wi-Fi access points ------------------------------------------------------

  /** The access point's name: what UniFi (or the HA device) calls it now, else
   * the name kept when it was placed, else its MAC. */
  _apName(item) {
    const info = (this.data?.access_points || []).find((a) => a.mac === item?.mac);
    return info?.name || item?.name || item?.mac || "access point";
  }

  /** MAC -> the floor it is placed on, over the whole draft. */
  _apPlaced() {
    const out = new Map();
    for (const fl of this._draft?.floor || []) for (const ap of fl.access_points || []) if (ap.mac && !out.has(ap.mac)) out.set(ap.mac, fl.name);
    return out;
  }

  _renderApPicker() {
    const aps = this.data?.access_points || [];
    const placed = this._apPlaced();
    if (!aps.length) return html`<div class="hint">${Array.isArray(this.data?.access_points)
      ? "The UniFi controller lists no access points."
      : "No access points to place yet. They come from Home Assistant's UniFi Network integration: add it (or wait for it to finish starting), then reload this page."}</div>`;
    const left = aps.filter((a) => !placed.has(a.mac)).length;
    const hit = optionMatcher(this._apFilter);
    return html`<div class="hint">
      <input type="search" placeholder="Search access points…" aria-label="Search access points" .value=${this._apFilter || ""} @input=${(e) => { this._apFilter = e.target.value; }}>
      <select aria-label="Access point to place" @change=${(e) => { this._placingAp = e.target.value || null; }}>
        <option value="" ?selected=${!this._placingAp}>Pick an access point, then click the map…</option>
        ${aps.filter((a) => a.mac === this._placingAp || hit({ label: a.name, find: a.mac })).map((a) => html`<option value=${a.mac} ?selected=${this._placingAp === a.mac} ?disabled=${placed.has(a.mac)}>${a.name}${placed.has(a.mac) ? ` (placed${placed.get(a.mac) !== this.floor ? ` on ${placed.get(a.mac)}` : ""})` : ""}${a.area_id && this.hass?.areas?.[a.area_id] ? ` · ${this.hass.areas[a.area_id].name}` : ""}</option>`)}
      </select>
      <span class="muted small">${left ? `${left} of ${aps.length} not placed yet` : `All ${aps.length} placed`}</span></div>`;
  }

  _placeAp(e) {
    const f = this._floorObj();
    if (!f || this._map.hover?.kind === "ap") return;   // a click on one selects it
    const mac = this._placingAp;
    if (this._apPlaced().has(mac)) { this._placingAp = null; return; }
    const info = (this.data?.access_points || []).find((a) => a.mac === mac);
    const p = this._mapPoint(e);
    this._snapshot();
    f.access_points = f.access_points || [];
    f.access_points.push({ ap_id: uid("ap"), mac, name: info?.name || mac, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
    this._dirty = true;
    // The picker empties again, as the Proxy tool's does: the next click on
    // the map must not drop an access point nobody picked.
    this._placingAp = null;
    this._selection = { kind: "ap", index: f.access_points.length - 1 };
    this._map.setSelection(this._selection);
    this._map.invalidate();
    this.requestUpdate();
  }

  _renderAp(item, f) {
    const aps = this.data?.access_points || [];
    const info = aps.find((a) => a.mac === item.mac);
    const placed = this._apPlaced();
    const others = new Set((this._draft?.floor || []).flatMap((fl) => (fl.access_points || []).filter((a) => a !== item).map((a) => a.mac)));
    const area = info?.area_id ? this.hass?.areas?.[info.area_id] : null;
    const fp = this.data?.wifi?.footprints?.[item.mac];
    const floors = Object.entries(fp?.floors || {}).sort((a, b) => b[1] - a[1]);
    const total = floors.reduce((n, [, c]) => n + c, 0);
    const clients = Object.values(this.data?.wifi?.candidates || {}).filter((c) => c.ap === item.mac).map((c) => c.name);
    return html`<div class="card">
      <h4>Wi-Fi access point</h4>
      <div class="row">${uiSelect({ label: "Access point", value: item.mac || "", style: "flex: 1",
        options: [...(info || !item.mac ? [] : [{ value: item.mac, label: `${item.name || item.mac} (not found in UniFi)` }]),
          ...aps.map((a) => ({ value: a.mac, find: a.mac, label: `${a.name}${others.has(a.mac) ? " (placed elsewhere)" : ""}` }))], ...this._find(item),
        onChange: (v) => { const a = aps.find((x) => x.mac === v); if (!a || others.has(v)) return toast(this, "That access point is already on the plan"); this._snapshot(); item.mac = a.mac; item.name = a.name; this._dirty = true; this._map.invalidate(); this.requestUpdate(); } })}</div>
      <div class="small">${info
        ? html`${info.online ? "Online" : html`<span class="warn">Offline</span>`}${info.clients != null ? html` · ${info.clients} client${info.clients === 1 ? "" : "s"} on it now` : nothing}${area ? html` · Home Assistant area ${area.name}` : nothing}`
        : html`<span class="warn">UniFi does not list this access point any more.</span> Replaced or removed? Pick its replacement above, or delete it.`}</div>
      <div class="muted small">${item.mac}</div>
      ${clients.length ? html`<div class="small">Phones and watches on it now: ${clients.join(", ")}</div>` : nothing}
      ${floors.length && total ? html`<div class="small">Where people are when their phone is on it: ${floors.slice(0, 3).map(([n, c]) => `${n} ${Math.round((100 * c) / total)} %`).join(", ")}${floors[0][0] !== f.name && floors[0][1] / total >= 0.6 ? html` <span class="warn">- mostly ${floors[0][0]}, not ${f.name}: is it on the right floor?</span>` : nothing}</div>` : nothing}
      <div class="muted small">Nothing positions by an access point. Placed, it tells the Wi-Fi floor hint which floor and room it is on until Sextant has learned where it reaches. The signal it gives is on the Live page's Signal map.</div>
      <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => this._deleteSelection() })}</div>
    </div>`;
  }

  /** The draft as it should be stored: without the marks the map draws with.
   * Both save paths go through here - adding a floor posts the draft too, and
   * used to send `unmatched`, `label` and the pin marks along with it. */
  _cleanDraft() {
    const draft = this._draft;
    for (const f of draft.floor) {
      for (const r of f.receivers || []) { delete r.unmatched; delete r.label; }
      for (const q of f.pins || []) { delete q.linked; delete q.miss; delete q.missLabel; }
    }
    return draft;
  }

  _listFor(kind, f) { return kind === "receiver" ? f.receivers : kind === "zone" ? f.zones : kind === "pin" ? f.pins : kind === "remark" ? f.remarks : kind === "radar" ? (f.radars = f.radars || []) : kind === "ap" ? (f.access_points = f.access_points || []) : f.subzones; }

  // --- tools -------------------------------------------------------------------

  _setTool(tool) {
    if ((tool === "circle") !== (this._tool === "circle")) this._map?.cancelDraft();   // a room's corners are not a round spot's centre
    this._tool = tool;
    this._measure = null;
    if (tool !== "receiver") this._placing = null;
    if (tool !== "ap") this._placingAp = null;
    if (["receiver", "measure", "pin", "remark", "radar", "ap"].includes(tool)) this._map.setTool("select");
    if (tool === "pin" && this._locks.pin) this._setLock("pin", false);   // you are placing pins: they must be reachable
  }

  _onCanvasClick(e) {
    if (this._map?.lastDragMoved) return; // a pan, not a click
    if (this._tool === "receiver" && this._placing) this._placeReceiver(e);
    else if (this._tool === "measure") this._measureClick(e);
    else if (this._tool === "pin") this._placePin(e);
    else if (this._tool === "remark") this._placeRemark(e);
    else if (this._tool === "radar") this._placeRadar(e);
    else if (this._tool === "ap" && this._placingAp) this._placeAp(e);
  }

  _mapPoint(e) {
    const r = this._map.canvas.getBoundingClientRect();
    return this._map.toMap({ x: e.clientX - r.left, y: e.clientY - r.top });
  }

  _placeReceiver(e) {
    const f = this._floorObj();
    if (!f) return;
    const p = this._mapPoint(e);
    const info = this.data?.scanners?.[this._placing];
    const slug = info?.slug || this._placing.replace(/:/g, "_");
    this._snapshot();
    f.receivers = f.receivers || [];
    f.receivers.push({ entity_id: slug, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 }, type: "receiver", address: this._placing });
    this._placing = null;
    this._tool = "select";
    this._dirty = true;
    this._pushFloor();
    this._selection = { kind: "receiver", index: f.receivers.length - 1 };
    this._map.setSelection(this._selection);
  }

  _measureClick(e) {
    const p = this._mapPoint(e);
    if (!this._measure || this._measure.b) this._measure = { a: p, b: null };
    else this._measure = { ...this._measure, b: p };
  }

  _applyMeasure(shown) {
    const metres = fromDisplayLen(shown, this.hass);
    const m = this._measure, f = this._floorObj();
    if (!m?.b || !f || !(metres > 0)) return;
    this._snapshot();
    const px = Math.hypot(m.b.x - m.a.x, m.b.y - m.a.y);
    f.scale = Math.round((px / metres) * 10000) / 10000;
    this._dirty = true;
    this._measure = null;
    this._tool = "select";
    toast(this, `Scale set to ${fmtScale(f.scale, this.hass)}`);
  }

  _closeDraft() {
    const pts = this._map.finishDraft();
    const f = this._floorObj();
    if (!pts || !f) return;
    this._snapshot();
    const tool = this._tool;
    if (tool === "zone" || tool === "nogo") {
      f.zones = f.zones || [];
      const name = freeName(tool === "nogo" ? "No-go" : "Room", f.zones);
      f.zones.push({ zone_id: uid("zone"), entity_id: name, poly: true, cords: pts, type: "zone", ...(tool === "nogo" ? { no_go: true } : {}) });
      if (this._locks.zone) this._setLock("zone", false);   // you just drew one: you are editing rooms
      this._selection = { kind: "zone", index: f.zones.length - 1 };
    } else if (tool === "subzone" || tool === "circle") {
      f.subzones = f.subzones || [];
      // A spot belongs to one room: the one under its first corner (the
      // centroid's if that corner sits outside every room). Save clips the
      // spot to that room.
      const rooms = (f.zones || []).filter((z) => !z.no_go);
      const probes = tool === "circle" ? [polygonCentroid(pts)] : [pts[0], polygonCentroid(pts)];   // a round spot's first corner is on its edge: its centre says the room
      const parent = probes.map((q) => rooms.find((z) => this._inside(q, z.cords))).find(Boolean);
      f.subzones.push({ sub_zone_id: uid("subzone"), entity_id: freeName("Spot", f.subzones), parent: parent?.zone_id || null, poly: true,
        color: `hsl(${Math.floor(Math.random() * 360)}, 70%, 45%)`, cords: pts, type: "subzone" });
      if (this._locks.subzone) this._setLock("subzone", false);   // you just drew one: you are editing spots
      this._selection = { kind: "subzone", index: f.subzones.length - 1 };
    }
    this._dirty = true;
    this._tool = "select";
    this._map.setTool("select");
    this._map.setSelection(this._selection);
    this._map.invalidate();
  }

  _inside(pt, cords) {
    let inside = false;
    for (let i = 0, j = cords.length - 1; i < cords.length; j = i++) {
      const a = cords[i], b = cords[j];
      if ((a.y > pt.y) !== (b.y > pt.y) && pt.x < ((b.x - a.x) * (pt.y - a.y)) / (b.y - a.y) + a.x) inside = !inside;
    }
    return inside;
  }

  _context(hit) {
    if (!hit) return;
    if (hit.vertex != null) {
      const f = this._floorObj();
      const list = hit.kind === "zone" ? f.zones : f.subzones;
      if (list[hit.index].cords.length > 3) { this._snapshot(); list[hit.index].cords.splice(hit.vertex, 1); this._dirty = true; this._map.invalidate(); }
    }
  }

  /** Straighten the selected room or spot's near-straight edges (see squareUp). */
  _squareUp() {
    const sel = this._selection, f = this._floorObj();
    if (!sel || !f || (sel.kind !== "zone" && sel.kind !== "subzone")) return;
    const item = this._listFor(sel.kind, f)[sel.index];
    const squared = squareUp(item.cords || []);
    const moved = squared.reduce((m, q, i) => Math.max(m, Math.hypot(q.x - item.cords[i].x, q.y - item.cords[i].y)), 0);
    if (moved < 0.01) return toast(this, "Already square");
    this._snapshot();
    item.cords = squared;
    this._dirty = true;
    this._map.invalidate();
    this.requestUpdate();
    const m = f.scale ? moved / f.scale : null;
    toast(this, m != null ? `Squared up; no corner moved more than ${Math.round(m * 100)} cm. Save to keep it` : "Squared up. Save to keep it");
  }

  /** Home Assistant's areas, by name. */
  _areas() { return Object.values(this.hass?.areas || {}).sort((a, b) => String(a.name).localeCompare(String(b.name))); }

  /** Link a room to a Home Assistant area: its sensors then carry the area's id, and its label the area's icon. */
  _renderAreaLink(item) {
    const here = this._floorObj()?.floor_id;
    const areas = this._areas().sort((a, b) => (a.floor_id !== here) - (b.floor_id !== here));   // this floor's areas first; stable, so still by name
    if (!areas.length) return nothing;
    const floors = this.hass?.floors || {};
    const area = this.hass?.areas?.[item.area_id];
    return html`<div class="row" style="align-items: center">
      ${uiSelect({ label: "Home Assistant area", value: item.area_id || "", options: [{ value: "", label: "not linked" },
        ...areas.map((a) => ({ value: a.area_id, label: a.floor_id && floors[a.floor_id] ? `${a.name} (${floors[a.floor_id].name})` : a.name }))],
        onChange: (v) => {
          const first = !item.area_id;
          this._edit("area_id", v || undefined);
          const picked = this.hass?.areas?.[v];
          if (picked && first && /^Room \d+$/.test(item.entity_id || "")) this._edit("entity_id", picked.name);   // a room not named yet takes the area's name
          this._map.invalidate();
        }, style: "flex: 1" })}
      ${area?.icon ? html`<ha-icon icon=${area.icon} title="The area's icon, shown in this room's label"></ha-icon>` : nothing}
      ${area?.name && area.name !== item.entity_id ? html`<button class="chip" title=${`Rename this room ${area.name}, after the area`} @click=${() => this._edit("entity_id", area.name)}>Use area name</button>` : nothing}
    </div>`;
  }

  /** This room's occupancy sensor: its own timing, other sensors that say someone is here, and a door that holds it. */
  _renderOccupancyOptions(item, part) {
    const wizard = this._wizard?.zone === item ? this._wizard : null;
    // Outside the wizard the card shows the heading with the Wizard button; every field waits under More options.
    if (!wizard && part === "head") return html`<div class="row" style="margin-top: 8px; align-items: center">
        <span class="muted small">Occupancy sensor</span><span class="grow"></span>${uiButton({ label: "Wizard", icon: "mdi:wizard-hat", onClick: () => { this._wizard = { zone: item, step: 0 }; } })}</div>`;
    if (!!wizard !== (part === "head")) return nothing;
    const steps = wizard ? [ROOM_STEPS[wizard.step]] : ROOM_STEPS;
    const go = (step) => { this._wizard = step == null ? null : { zone: item, step }; };
    return html`${wizard ? html`<div class="row" style="margin-top: 8px; align-items: center">
        <span class="muted small">Occupancy sensor · step ${wizard.step + 1} of ${ROOM_STEPS.length}: <b>${steps[0].title}</b></span><span class="grow"></span>
      </div>` : nothing}
      ${steps.map((step) => this._renderRoomStep(item, step, !!wizard))}
      ${wizard ? html`<div class="row">
          ${uiButton({ label: "Back", disabled: wizard.step === 0, onClick: () => go(wizard.step - 1) })}<span class="grow"></span>
          ${uiButton({ label: "Show all", kind: "text", onClick: () => { go(null); this.updateComplete.then(() => { const d = this.renderRoot.querySelector("details.more.room"); if (d) d.open = true; }); } })}
          ${wizard.step < ROOM_STEPS.length - 1 ? uiButton({ label: "Next", kind: "primary", onClick: () => go(wizard.step + 1) })
            : uiButton({ label: "Done", kind: "primary", onClick: () => { go(null); toast(this, "Room set up. Save to keep it"); } })}
        </div>` : html`
        ${uiSwitch({ label: "Has an outside door (someone whose phone goes quiet here has gone out)", checked: !!item.exit, onChange: (v) => this._edit("exit", v || undefined) })}
        ${item.exit ? uiField({ label: "Outside door contact (entity id; with one, they have gone out only if an outside door opened)", value: item.exit_door ?? "",
          placeholder: "binary_sensor.front_door", onChange: (v) => this._edit("exit_door", v.trim() || undefined), style: "width: 100%" }) : nothing}
        <div class="muted small">Blank timings use the Tuning page's. The wizard explains each setting and offers the sensors in the room's area.</div>`}`;
  }

  /** One group of a room's occupancy fields (ROOM_STEPS); in the wizard, with what it is for and the area's sensors to click. */
  _renderRoomStep(item, step, guided) {
    const tuning = this.data?.layout?.tuning || {};
    const spec = this.data?.tuning_spec || {};
    const usual = (key) => { const v = tuning[key] ?? spec[key]?.default; return v == null ? "" : v < 0 ? "as usual" : String(v); };
    const show = (v) => (Array.isArray(v) ? v.join(", ") : v ?? "");
    const field = (f) => f.num
      ? uiField({ label: f.label, type: "number", step: 1, min: f.num[0], max: f.num[1], value: item[f.key] ?? "", placeholder: usual(f.tuning), style: "width: 190px",
          onChange: (v) => this._edit(f.key, v === "" || !Number.isFinite(Number(v)) ? undefined : Math.min(f.num[1], Math.max(f.num[0], Number(v)))) })
      : uiField({ label: f.label, value: show(item[f.key]), placeholder: f.placeholder, onChange: (v) => this._edit(f.key, v.trim() || undefined), style: "width: 100%" });
    const offers = step.pick ? suggestions(step.key, areaEntities(this.hass, item.area_id)) : [];
    const chip = (o) => html`<button class="chip ${picked(item[step.pick], o.value) ? "on" : ""}" title=${o.value}
          aria-pressed=${picked(item[step.pick], o.value)} @click=${() => this._edit(step.pick, toggled(item[step.pick], o.value, step.many))}>${o.label}</button>`;
    // Every other fitting entity, drawn only while open: Home Assistant can have thousands of states.
    const elsewhere = () => suggestions(step.key, Object.values(this.hass?.states || {}).filter((s) => !/_sextant_/.test(s.entity_id) && this.hass?.entities?.[s.entity_id]?.platform !== "sextant"))
      .filter((o) => !offers.some((a) => a.value === o.value)).slice(0, 300);
    return html`
      ${guided ? html`<div class="muted small">${step.help}</div>` : nothing}
      ${offers.length ? html`<div class="chips">${offers.map(chip)}</div>`
        : guided && step.pick ? html`<div class="muted small">${item.area_id ? "Nothing of this kind in the room's area: type an entity id, or leave it blank." : "Link the room to its Home Assistant area (above) and its sensors are offered here."}</div>` : nothing}
      ${step.pick ? html`<details class="more" @toggle=${(e) => { this._elsewhere = { ...this._elsewhere, [step.key]: e.target.open }; this.requestUpdate(); }}>
        <summary>Pick from the other sensors</summary>
        ${this._elsewhere?.[step.key] ? html`<div class="chips">${elsewhere().map(chip)}</div>` : nothing}</details>` : nothing}
      ${step.fields.some((f) => f.num) ? html`<div class="row">${step.fields.filter((f) => f.num).map(field)}</div>` : nothing}
      ${step.fields.filter((f) => !f.num).map(field)}`;
  }

  /** Rooms named exactly like an area (whatever the case) are linked to it; linked rooms are left alone. */
  _linkAreasByName() {
    const f = this._floorObj();
    if (!f) return;
    const byName = new Map(this._areas().map((a) => [String(a.name).trim().toLowerCase(), a.area_id]));
    const todo = (f.zones || []).filter((z) => !z.no_go && !z.area_id && byName.has(String(z.entity_id).trim().toLowerCase()));
    if (!todo.length) return toast(this, "No unlinked room on this floor is named like an area");
    this._snapshot();
    for (const z of todo) z.area_id = byName.get(String(z.entity_id).trim().toLowerCase());
    this._dirty = true;
    this._map.invalidate();
    this.requestUpdate();
    toast(this, `Linked ${todo.length} room${todo.length === 1 ? "" : "s"} to the area of the same name. Save to keep it`);
  }

  // --- snap mode and auto-save -------------------------------------------------

  /** Tell the map what snaps (SNAP_MODES): walls for proxies, corners for shapes and anchors. */
  _applySnap() {
    const m = this._snapMode;
    this._map?.setOptions({ wallSnap: m === "all" || m === "walls", cornerSnap: m === "all" || m === "corners" });
  }

  _cycleSnap() {
    const i = SNAP_MODES.findIndex(([k]) => k === this._snapMode);
    this._snapMode = SNAP_MODES[(i + 1) % SNAP_MODES.length][0];
    try { localStorage.setItem("sextant.edit.snap", this._snapMode); } catch { /* ignore */ }
    this._applySnap();
  }

  _setAutosave(on) {
    this._autosave = !!on;
    try { localStorage.setItem("sextant.edit.autosave", on ? "on" : "off"); } catch { /* ignore */ }
    if (on && this._dirty) toast(this, "Auto-save is on: unsaved changes go to the store in a moment");
  }

  /** Auto-save: the plan is written a pause after the last change, once nothing
   * is mid-drag or mid-draw. A save that would break a shape is never made
   * quietly: it waits for the Save button, which asks. */
  _autosaveTick() {
    if (!this._autosave || !this._dirty || this._busy || this._map?.dragging || this._drawing()) return;
    if (performance.now() - this._editedAt < AUTOSAVE_DELAY_MS) return;
    const draft = this._cleanDraft();
    const key = layoutKey(draft);
    if (key === this._autosaveHeld) return;
    const lost = lostShapes(this.data?.layout, draft);
    if (lost.length) {
      this._autosaveHeld = key;
      toast(this, `Not saved automatically: this change would break ${lost.length === 1 ? "a shape" : `${lost.length} shapes`} (${lost[0]}${lost.length > 1 ? " …" : ""}). Save by hand to keep or undo it`, 8000);
      return;
    }
    this._autosaveHeld = null;
    this._save(null, true);
  }

  /** The floors this floor can be compared with, nearest level first (Basement and Second Floor both want Ground). */
  _biasPartners(f) {
    const lvl = (x) => (typeof x.level === "number" ? x.level : 0);
    return (this._draft?.floor || []).filter((o) => o.name !== f.name)
      .sort((a, b) => Math.abs(lvl(a) - lvl(f)) - Math.abs(lvl(b) - lvl(f)) || lvl(b) - lvl(a));
  }

  async _loadBiasView() {
    const f = this._floorObj(), v = this._biasView;
    if (!v?.on || !f) { this._map?.setBiasMap(null); return; }
    const partners = this._biasPartners(f);
    const other = partners.some((o) => o.name === v.other) ? v.other : partners[0]?.name;
    if (!other) { this._map?.setBiasMap(null); return; }
    const r = await this.hass.callWS({ type: "sextant/floor_bias_map", floor: f.name, other }).catch((e) => { toast(this, `bias map: ${e?.message || e}`); return null; });
    if (!this._biasView?.on || this._floorObj()?.name !== f.name) return;
    this._biasView = { ...this._biasView, other, result: r };
    this._map?.setBiasMap(r ? { size: r.cell_px, cells: r.cells } : null);
  }

  /** Where this floor's election prior leans against a neighbour's: saved values, so Save before looking. */
  _renderBiasView(f) {
    const v = this._biasView || {};
    const partners = this._biasPartners(f);
    if (!partners.length) return nothing;
    const r = v.on ? v.result : null;
    const pct = (x) => `${x >= 1 ? "+" : "−"}${Math.round(Math.abs(x - 1) * 100)}%`;
    return html`<div class="card">
      <div class="row" style="align-items: center; gap: 8px; flex-wrap: wrap">
        ${uiSwitch({ label: "Show floor bias", checked: !!v.on, onChange: (on) => { this._biasView = { ...v, on }; this._loadBiasView(); } })}
        ${v.on && partners.length > 1 ? uiSelect({ label: "Against", value: v.other || partners[0].name, options: partners.map((o) => ({ value: o.name, label: o.name })), onChange: (other) => { this._biasView = { ...this._biasView, other }; this._loadBiasView(); }, style: "width: 170px" }) : nothing}
        ${v.on && partners.length === 1 ? html`<span class="muted small">against ${partners[0].name}</span>` : nothing}
      </div>
      ${r ? html`<div class="muted small">Grey: ${f.name} and ${v.other} even. <span style="color:#1eaa46">Green</span>: a thing here leans to ${v.other}; <span style="color:#d72828">red</span>: to ${f.name}. Here it runs from ${pct(r.min)} to ${pct(r.max)}.${r.registered ? "" : " The floors are not lined up with anchors, so places are matched by distance from each plan's corner."} Shows the saved layout.</div>` : nothing}
    </div>`;
  }

  /** Spot size in the unit a tape measure reads: inches when imperial, cm otherwise. */
  _sizeUnit() { return isImperial(this.hass) ? { name: "in", perM: 39.3701 } : { name: "cm", perM: 100 }; }

  _spotBox(item) {
    const xs = (item.cords || []).map((q) => q.x), ys = (item.cords || []).map((q) => q.y);
    return { x0: Math.min(...xs), x1: Math.max(...xs), y0: Math.min(...ys), y1: Math.max(...ys) };
  }

  /** Type the real table's size: the spot becomes that exact rectangle, one corner held where it is. */
  _renderSpotSize(item, f) {
    if (!f.scale || (item.cords || []).length < 3) return nothing;
    const u = this._sizeUnit(), b = this._spotBox(item);
    const cur = { w: Math.round(((b.x1 - b.x0) / f.scale) * u.perM), d: Math.round(((b.y1 - b.y0) / f.scale) * u.perM) };
    const s = this._size?.id === item.sub_zone_id ? this._size : { id: item.sub_zone_id, corner: "tl" };
    // From the latest edit, not this render's: Width then Depth typed before a render must both count.
    const set = (k, v) => { this._size = { ...(this._size?.id === item.sub_zone_id ? this._size : s), [k]: v }; };
    return html`<div class="row">
      ${uiField({ label: `Width (${u.name}, across the plan)`, type: "number", step: 1, min: 1, value: s.w ?? cur.w, onChange: (v) => set("w", Number(v)), style: "width: 150px" })}
      ${uiField({ label: `Depth (${u.name}, up the plan)`, type: "number", step: 1, min: 1, value: s.d ?? cur.d, onChange: (v) => set("d", Number(v)), style: "width: 150px" })}
      ${uiSelect({ label: "Keep this corner", value: s.corner, options: [{ value: "tl", label: "Top left" }, { value: "tr", label: "Top right" }, { value: "bl", label: "Bottom left" }, { value: "br", label: "Bottom right" }], onChange: (v) => set("corner", v), style: "width: 140px" })}
      ${uiButton({ label: "Set size", icon: "mdi:ruler-square", onClick: () => this._resizeSpot(), title: "Make the spot an exact rectangle of this size, measured on the real furniture" })}
      ${uiButton({ label: "Make round", icon: "mdi:circle-outline", onClick: () => this._resizeSpot(true), title: "Make the spot a circle (an oval if width and depth differ) of this size, around its centre: a Christmas tree, a round table" })}
    </div>`;
  }

  /** The proxy on the spot (its readings count as being on it) and the spot's own entry share. */
  _renderSpotEvidence(item, f) {
    const c = polygonCentroid(item.cords || []);
    const linked = Array.isArray(item.proxy) ? item.proxy : item.proxy ? [item.proxy] : [];
    const near = (f.receivers || []).filter((r) => r.cords)
      .map((r) => ({ id: r.entity_id, name: proxyName(this.data, r.address || r.entity_id), d: Math.hypot(r.cords.x - c.x, r.cords.y - c.y) }))
      .sort((a, b) => a.d - b.d).slice(0, 6);
    for (const id of linked) if (!near.some((n) => n.id === id)) near.push({ id, name: proxyName(this.data, id), d: null });
    const toggle = (id) => {
      const next = linked.includes(id) ? linked.filter((x) => x !== id) : [...linked, id];
      this._edit("proxy", next.length ? next : undefined);
    };
    const global = this.data?.layout?.tuning?.subzone_enter_prob ?? this.data?.tuning_spec?.subzone_enter_prob?.default ?? 0.5;
    return html`<div class="field"><span class="small">Proxies on this spot</span>
      <div class="proxypick">${near.map((n) => html`<button class="chip ${linked.includes(n.id) ? "on" : ""}" aria-pressed=${linked.includes(n.id)} @click=${() => toggle(n.id)}
        title=${linked.includes(n.id) ? "On this spot: click to unlink" : "Click if this proxy sits on the furniture"}>${n.name}${n.d != null && f.scale ? html` <span class="muted">${fmtLen(n.d / f.scale, this.hass)}</span>` : nothing}</button>`)}</div></div>
    <div class="row">
      ${!this.expert ? nothing : uiField({ label: "Entry share", type: "number", step: 0.05, min: 0.05, max: 0.95, value: item.enter_prob ?? "", placeholder: `${global} (default)`, onChange: (v) => this._edit("enter_prob", v === "" || v == null ? undefined : Number(v)), style: "width: 150px" })}
    </div>
    <div class="muted small">Proxies sitting on or against the furniture (a nightstand, both ends of a couch): a thing one of them hears close by, and clearly closer than any proxy not on the spot, counts as here.${this.expert ? " Entry share: how much of a thing's likely position must fall in the spot to enter it; blank uses the Tuning page's value." : nothing}</div>`;
  }

  _resizeSpot(round = false) {
    const sel = this._selection, f = this._floorObj();
    if (!sel || sel.kind !== "subzone" || !f?.scale) return;
    const item = f.subzones[sel.index], u = this._sizeUnit(), b = this._spotBox(item);
    const s = this._size?.id === item.sub_zone_id ? this._size : {};
    const w = ((s.w ?? ((b.x1 - b.x0) / f.scale) * u.perM) / u.perM) * f.scale;
    const d = ((s.d ?? ((b.y1 - b.y0) / f.scale) * u.perM) / u.perM) * f.scale;
    if (!(w > 0 && d > 0)) return toast(this, "Width and depth must be above zero");
    const corner = s.corner || "tl";
    const x0 = corner[1] === "l" ? b.x0 : b.x1 - w, y0 = corner[0] === "t" ? b.y0 : b.y1 - d;
    const r = (v) => Math.round(v * 1000) / 1000;
    this._snapshot();
    item.cords = round ? roundShape((b.x0 + b.x1) / 2, (b.y0 + b.y1) / 2, w / 2, d / 2)
      : [{ x: r(x0), y: r(y0) }, { x: r(x0 + w), y: r(y0) }, { x: r(x0 + w), y: r(y0 + d) }, { x: r(x0), y: r(y0 + d) }];
    item.poly = true;
    this._size = null;
    this._dirty = true;
    this._map.invalidate();
    this.requestUpdate();
    toast(this, "Spot resized. Drag it into place if needed, then Save");
  }

  async _deleteSelection() {
    const sel = this._selection, f = this._floorObj();
    if (!sel || !f) return;
    const list = this._listFor(sel.kind, f);
    const item = list[sel.index];
    const what = { receiver: "proxy", zone: "room", pin: "anchor", remark: "note", radar: "mmWave sensor", ap: "access point" }[sel.kind] || "spot";
    // An empty note has nothing to name and nothing to lose: no dialog for it.
    const named = sel.kind === "ap" ? this._apName(item) : item.entity_id ?? item.name ?? item.text;
    if (named && !(await confirmAsync(`Delete ${what} "${named}"?`, { ok: "Delete", danger: true }))) return;
    this._snapshot();
    list.splice(sel.index, 1);
    if (sel.kind === "pin") this._refreshAlignment();
    if (sel.kind === "zone") for (const s of f.subzones || []) if (s.parent === item.zone_id) s.parent = null;
    this._selection = null;
    this._dirty = true;
    this._map.setSelection(null);
    this._map.invalidate();
  }

  _edit(field, value) {
    const sel = this._selection, f = this._floorObj();
    if (!sel || !f) return;
    const list = this._listFor(sel.kind, f);
    const item = list[sel.index];
    this._snapshot();
    if (sel.kind === "pin") this._refreshAlignment();
    if (field === "calibrate" || field === "solve" || field === "floor_vote") { if (value === undefined) delete item[field]; else item[field] = value; }
    else if (field === "height" || field === "correction" || field === "hold_s" || field === "near_only_m") item[field] = value === "" || value == null ? undefined : Number(value);
    else if (field === "no_go") item.no_go = !!value;
    else if (field === "entity_id" && sel.kind === "zone") {
      // A radar limited to this room follows it to its new name - when this is
      // the room the radar resolves to (the first of that name that is not a no-go area).
      const target = (f.zones || []).find((z) => !z.no_go && z.entity_id === item.entity_id);
      const free = value && value !== "*" && value !== "auto" && !(f.zones || []).some((z) => z !== item && !z.no_go && z.entity_id === value);
      if (target === item && free) for (const r of f.radars || []) if (r.room && r.room === item.entity_id) r.room = value;
      item.entity_id = value;
    }
    else item[field] = value;
    if (item.height === undefined) delete item.height;
    if (item.correction === undefined) delete item.correction;
    if (item.near_only_m === undefined) delete item.near_only_m;
    if (item.color === undefined) delete item.color;
    if (item[field] === undefined) delete item[field];
    this._dirty = true;
    this._map.invalidate();
    this.requestUpdate();
  }

  // --- floors ------------------------------------------------------------------

  async _renameFloorDialog() {
    const f = this._floorObj();
    if (!f || this._busy || this.unsaved) return;
    const input = document.createElement("input");
    input.value = f.name;
    input.maxLength = 128;
    input.required = true;
    input.setAttribute("aria-label", "Floor name");
    input.style.cssText = "box-sizing:border-box;width:100%;padding:8px;margin-bottom:14px;font:inherit;color:inherit;background:var(--card-background-color,#fff);border:1px solid var(--divider-color,#888);border-radius:8px";
    if (await confirmAsync("Rename floor", { ok: "Rename", input })) await this._renameFloor(input.value);
  }

  async _renameFloor(name) {
    const f = this._floorObj();
    name = String(name ?? "").trim();
    if (!f || this._busy || name === f.name) return;
    if (this.unsaved) return toast(this, "Save or discard your changes before renaming a floor");
    this._busy = true;
    try {
      const baseline = this._base == null ? null : JSON.parse(this._base);
      const oldName = f.name;
      const r = await callWS(this, this.hass, { type: "sextant/floor/rename", floor: f.name, name });
      if (!r?.changed) return;
      const keepEdits = this.unsaved;
      const renamed = (this._draft?.floor || []).find((fl) => fl.name === f.name);
      if (renamed) renamed.name = r.name;
      this.floor = r.name;
      this.data = { ...this.data, layout: r.layout, maps: r.maps, version: r.version };
      if (keepEdits) {
        const baseFloor = baseline?.find((fl) => fl.name === oldName);
        if (baseFloor) baseFloor.name = r.name;
        this._base = baseline == null ? null : planKey({ floor: baseline });
        this._undo = [];
        this._redo = [];
        this._pushFloor();
      } else this._syncDraft(true);
      this._history = null;
      this.dispatchEvent(new CustomEvent("floor-changed", { detail: r.name }));
      this.dispatchEvent(new CustomEvent("layout-changed"));
      toast(this, `Floor renamed to ${r.name}`);
    } finally {
      this._busy = false;
    }
  }

  async _addFloor(name, file) {
    if (!name || !file) return toast(this, "A floor needs a name and a map image");
    if ((this._draft?.floor || []).some((f) => String(f.name).trim().toLowerCase() === String(name).trim().toLowerCase())) return toast(this, `There is already a floor named ${name}`);
    // Adding a floor sends every floor too (see _save).
    if ((await this._changedElsewhere()) && !(await confirmAsync(CHANGED_ELSEWHERE))) return;
    const draft = this._cleanDraft();
    const ext = file.name.includes(".") ? file.name.slice(file.name.lastIndexOf(".")) : ".png";
    const filename = `${name}${ext}`;
    // Named like a Home Assistant floor: linked to it, at its level.
    const ha = Object.values(this.hass?.floors || {}).find((x) => !draft.floor.some((f) => f.floor_id === x.floor_id) && String(x.name).trim().toLowerCase() === String(name).trim().toLowerCase());
    draft.floor.push({ name, scale: null, receivers: [], zones: [], subzones: [],
      ...(ha ? { floor_id: ha.floor_id, ...(Number.isFinite(ha.level) ? { level: ha.level } : {}) } : {}) });
    const form = new FormData();
    form.append("coordinates", JSON.stringify(draft));
    form.append("new_floor", "true");
    form.append("file", file, filename);
    this._busy = true;
    try {
      const resp = await this.hass.fetchWithAuth("/api/sextant/save_text", { method: "POST", body: form });
      if (!resp.ok) throw new Error(await resp.text());
      toast(this, `Floor ${name} added`);
      this._dirty = false;
      this.dispatchEvent(new CustomEvent("layout-changed"));
      this.dispatchEvent(new CustomEvent("floor-changed", { detail: name }));
    } catch (e) {
      draft.floor.pop();
      toast(this, `Add floor failed: ${e.message || e}`, 6000);
    } finally {
      this._busy = false;
    }
  }

  async _removeFloor() {
    const f = this._floorObj();
    if (!f || !(await confirmAsync(`Delete floor "${f.name}" with its ${(f.receivers || []).length} proxies and ${(f.zones || []).length} rooms?`, { ok: "Delete", danger: true }))) return;
    const maps = this.data?.maps || [];
    const url = mapUrlFor(f.name, maps);
    const mapFile = url ? decodeURIComponent(url.split("/").pop()) : null;
    const before = this._draft.floor;
    this._draft.floor = before.filter((x) => x !== f);
    // A failed save leaves the floor where it was, in the draft as in the store.
    if (!(await this._save(mapFile))) { this._draft.floor = before; this._pushFloor(); this.requestUpdate(); return; }
    this.dispatchEvent(new CustomEvent("floor-changed", { detail: this._draft.floor[0]?.name || null }));
  }

  /** True when the stored plan is no longer the one this draft was taken from. */
  async _changedElsewhere() {
    if (this._base == null) return false;
    const fresh = await this.hass.callWS({ type: "sextant/layout/get" }).catch(() => null);
    return !!fresh && planKey(fresh.layout) !== this._base;
  }

  async _save(removeMap = null, auto = false) {
    const draft = this._cleanDraft();
    // Asked before anything is sent. The server keeps a copy of the plan it
    // replaces, but a spot that draws as nothing is still a spot you have to
    // notice is missing: this is the question that would have caught the two
    // bedside tables that went out as one point each. (Auto-save checked
    // already and holds off rather than asking: see _autosaveTick.)
    const lost = auto ? [] : lostShapes(this.data?.layout, draft);
    if (lost.length && !(await confirmAsync(`This save would break ${lost.length === 1 ? "a shape" : `${lost.length} shapes`}:\n\n${lost.join("\n")}\n\nSave anyway? The plan as it is now is kept under History.`))) return null;
    this._busy = true;
    const sent = layoutKey(draft);
    // A save sends every floor whole, so it would undo whatever another tab,
    // another person or the Health page's "Move it there" wrote since this
    // draft was taken. Look first: auto-save holds off, Save asks.
    // shortcut: read then write, so a change in the moment between is missed; a version check in sextant/layout/save would close it.
    if (await this._changedElsewhere()) {
      if (auto) {
        this._busy = false;
        this._autosaveHeld = sent;
        toast(this, "Not saved automatically: the floor plan was changed somewhere else since this page loaded it. Save to write your copy over it, or Discard to load the other one.", 9000);
        return null;
      }
      if (!(await confirmAsync(CHANGED_ELSEWHERE))) { this._busy = false; return null; }
    }
    const r = await callWS(this, this.hass, { type: "sextant/layout/save", layout: draft, ...(removeMap ? { remove_map: removeMap } : {}) });
    this._busy = false;
    if (r) {
      // The store as this save left it (spots may have been fitted to rooms),
      // read at once: the panel's own reload comes later, and by then
      // someone else's change could pass for ours.
      this._base = null;
      const now = await this.hass.callWS({ type: "sextant/layout/get" }).catch(() => null);
      if (now) this._base = planKey(now.layout);
      const n = r.confined?.length || 0;
      toast(this, n ? `Floor plan saved; ${n === 1 ? `${r.confined[0]} was` : `${n} spots were`} fitted inside ${n === 1 ? "its room" : "their rooms"}` : auto ? "Saved" : "Floor plan saved", auto && !n ? 1200 : undefined);
      // The server's own check, in case a shape went wrong on the way in.
      if (r.lost?.length) toast(this, `Saved, but ${r.lost.length === 1 ? "a shape was" : `${r.lost.length} shapes were`} lost: ${r.lost[0]}${r.lost.length > 1 ? " …" : ""}. Restore the earlier copy from History if that was not meant.`, 10000);
      this._history = null;   // stale now: a copy was just added
      // Anything changed while the save was on its way is still unsaved, and
      // the reload that follows must not replace it (updated() keeps a dirty
      // draft).
      this._dirty = layoutKey(this._cleanDraft()) !== sent;
      this.dispatchEvent(new CustomEvent("layout-changed"));
    }
    return r;
  }

  /** The kept copies of the plan (see snapshots.py): every save keeps the plan
   * it replaced - all of today's, hourly for a week, daily for three months. */
  async _toggleHistory() {
    if (this._history) { this._history = null; return; }
    const r = await callWS(this, this.hass, { type: "sextant/snapshots/list" });
    if (r) this._history = r.snapshots || [];
  }

  async _restoreSnapshot(snap) {
    const when = new Date(snap.at * 1000).toLocaleString();
    if (this._dirty && !(await confirmAsync(`You have unsaved changes; restoring throws them away. Restore the plan from ${when}?`))) return;
    if (!this._dirty && !(await confirmAsync(`Restore the plan from ${when}? The plan as it is now is kept, so this can be undone the same way.`))) return;
    this._busy = true;
    const r = await callWS(this, this.hass, { type: "sextant/snapshots/restore", id: snap.id });
    this._busy = false;
    if (!r) return;
    toast(this, `Restored the plan from ${when}`);
    // Not dirty: the fresh layout the panel fetches next replaces the draft
    // (see updated()), the same way a discard does.
    this._dirty = false;
    this._history = null;
    this.dispatchEvent(new CustomEvent("layout-changed"));
  }

  _renderHistory() {
    const h = this._history;
    const fmt = (s) => `${new Date(s.at * 1000).toLocaleString()} · v${s.version}${s.bytes ? ` · ${Math.round(s.bytes / 1024)} KB` : ""}`;
    return html`<div class="card small">
      <h4>History<span class="grow"></span>${uiButton({ label: h ? "Hide" : "Show", kind: "text", disabled: this._busy, onClick: () => this._toggleHistory() })}</h4>
      ${h === null || h === undefined
        ? html`<div class="muted">Every save keeps the plan it replaced: all of today's, hourly for a week, daily for three months. Any of them can be put back.</div>`
        : h.length
          ? html`<ul class="plain">${h.slice(0, 40).map((s) => html`<li class="row">
              <span class="grow">${fmt(s)}</span>
              ${uiButton({ label: "Restore", kind: "outline", disabled: this._busy, onClick: () => this._restoreSnapshot(s), title: "Put this copy of the plan back; the current one is kept" })}
            </li>`)}</ul>${h.length > 40 ? html`<div class="muted">…and ${h.length - 40} older</div>` : nothing}`
          : html`<div class="muted">No kept copies yet: the first one is made the next time the plan is saved.</div>`}
    </div>`;
  }

  async _discard() {
    if (this._dirty && !(await confirmAsync("Discard unsaved changes?", { ok: "Discard", danger: true }))) return;
    // Reloads too, so Discard after "changed somewhere else" shows the other copy.
    this._dirty = false;
    this._syncDraft(true);
    this.dispatchEvent(new CustomEvent("layout-changed"));
  }

  async _adjust(target) {
    const f = this._floorObj();
    if (!f) return;
    this._busy = true;
    const floor = f.name, rev = this._serial();
    const r = await callWS(this, this.hass, { type: "sextant/adjust_zones", target, zones: f.zones || [], subzones: f.subzones || [], options: {} });
    this._busy = false;
    // The floor it was made for: Accept applies it there and nowhere else. A
    // reply that comes back after a floor switch, or after the plan was edited
    // while it was being worked out, is dropped: accepting it would undo that.
    if (r && floor === this.floor && rev === this._serial()) this._proposal = { target, floor, rev, ...r };
  }

  _acceptProposal() {
    const p = this._proposal, f = p && p.floor === this.floor && (this._draft?.floor || []).find((x) => x.name === p.floor);
    if (!f || !p) { this._proposal = null; return; }
    // Worked out from the plan as it was when it arrived: anything edited
    // since would be replaced by it, so it is dropped instead.
    if (p.rev !== undefined && p.rev !== this._serial()) {
      this._proposal = null;
      toast(this, "The plan has changed since this was proposed: run it again to see it against the plan as it is now", 6000);
      return;
    }
    this._snapshot();
    if (p.zones) f.zones = p.zones;
    if (p.subzones) f.subzones = p.subzones;
    this._proposal = null;
    this._dirty = true;
    this._pushFloor();
  }

  // --- render -----------------------------------------------------------------

  render() {
    const f = this._floorObj();
    const sel = this._selection;
    const listing = this._listing;
    const rooms = (f?.zones || []).filter((z) => !z.no_go && z.cords?.length >= 3);
    const focused = rooms.find((z) => z.zone_id === this._focus);
    const locked = LOCKS.filter(([kind]) => this._locks[kind]).map(([, label]) => label);
    this.toggleAttribute("list", listing);
    const scanners = Object.entries(this.data?.scanners || {}).sort((a, b) => (a[1].name || "").localeCompare(b[1].name || ""));
    const placedAddr = new Set((this._draft?.floor || []).flatMap((fl) => (fl.receivers || []).map((r) => r.address)));
    const proxyHit = optionMatcher(this._proxyFilter);
    return html`
      <div class="modebar">
        ${uiSegmented({ value: listing ? "list" : "map", onChange: (v) => this._setList(v === "list"), options: [{ value: "list", label: "Rooms" }, { value: "map", label: "Map" }] })}
        <span class="grow"></span>
        ${uiButton({ label: "Save", kind: "primary", disabled: !this._dirty || this._busy, onClick: () => this._save() })}
      </div>
      <div class="stage">
        <canvas @click=${(e) => this._onCanvasClick(e)}></canvas>
        <div class="mapcorner">${renderScaleBar(this._floorObj()?.scale, this._map?.view?.k, isImperial(this.hass),
          () => this._setTool("measure"), "This floor has no scale yet: click to measure a known distance with the Scale tool")}</div>
        <div class="zoom" role="group" aria-label="Zoom">
          <button title="Fit the whole floor into view" aria-label="Fit the whole floor" ?disabled=${!!this._map?.isFit()} @click=${() => (this._focus ? this._setFocus(null) : this._map.fit())}><ha-icon icon="mdi:fit-to-screen-outline"></ha-icon></button>
          <button title="Zoom in" aria-label="Zoom in" @click=${() => this._map.zoomBy(1.3)}><ha-icon icon="mdi:plus"></ha-icon></button>
          <button title="Zoom out" aria-label="Zoom out" @click=${() => this._map.zoomBy(1 / 1.3)}><ha-icon icon="mdi:minus"></ha-icon></button>
        </div>
        <div class="toolbar">
          ${[...BASIC_TOOLS.map((id) => TOOLS.find((t) => t[0] === id)), ...TOOLS.filter(([id]) => id === this._tool && !BASIC_TOOLS.includes(id))]
            .map(([id, label, icon, tip]) => html`<button class="tool ${this._tool === id ? "active" : ""}" title=${`${label}: ${tip.split(". ")[0]}`} aria-label=${label} aria-pressed=${this._tool === id} @click=${() => this._setTool(id)}><ha-icon icon=${icon}></ha-icon><span>${label}</span></button>`)}
          ${uiMenu({ label: "More tools", icon: "mdi:dots-horizontal", items: TOOLS.filter(([id]) => !BASIC_TOOLS.includes(id))
            .map(([id, label, icon, tip]) => ({ label, icon, title: tip, onClick: () => this._setTool(id) })) })}
          <span class="sep"></span>
          ${rooms.length ? uiMenu({ label: "Show one room: zoom to it and fade the rest", icon: "mdi:image-filter-center-focus",
            items: [{ label: "Whole floor", icon: "mdi:floor-plan", onClick: () => this._setFocus(null) }, { divider: true },
              ...rooms.map((z) => ({ label: z.entity_id, icon: z.zone_id === this._focus ? "mdi:radiobox-marked" : "mdi:radiobox-blank", onClick: () => this._setFocus(z.zone_id) }))] }) : nothing}
          ${focused ? html`<button class="tool active chip" title="Back to the whole floor" @click=${() => this._setFocus(null)}><ha-icon icon="mdi:close"></ha-icon><span>${focused.entity_id}</span></button>` : nothing}
          ${uiMenu({ label: `Layers: lock one to select what is under it${locked.length ? `. Locked: ${locked.join(", ")}` : ""}`, icon: locked.length ? "mdi:lock" : "mdi:lock-open-variant-outline",
            items: LOCKS.map(([kind, label]) => ({ label: `${label}: ${this._locks[kind] ? "locked" : "can be edited"}`, icon: this._locks[kind] ? "mdi:lock" : "mdi:lock-open-variant-outline",
              title: this._locks[kind] ? `${label} are locked: click to allow ${kind === "zone" ? "moving and reshaping" : "selecting and moving"} them` : `${label} can be moved: click to lock them`, onClick: () => this._setLock(kind, !this._locks[kind]) })) })}
          <span class="sep"></span>
          ${(([, label, icon, tip]) => html`<button class="tool ${this._snapMode === "off" ? "" : "active"}" aria-label=${label} title=${`${label}: ${tip}. Click for the next mode`} @click=${() => this._cycleSnap()}><ha-icon icon=${icon}></ha-icon><span>${label.replace("Snap: ", "")}</span></button>`)(SNAP_MODES.find(([k]) => k === this._snapMode) || SNAP_MODES[0])}
          <span class="sep"></span>
          <button class="tool" aria-label="Undo" title="Undo the last change (${this._undo.length} step${this._undo.length === 1 ? "" : "s"}) - Ctrl/Cmd+Z" ?disabled=${!this._undo.length && !this._map?.draft?.length} @click=${() => this._undoAction()}><ha-icon icon="mdi:undo"></ha-icon><span>Undo</span></button>
          <button class="tool" aria-label="Redo" title="Redo what was undone (${this._redo.length} step${this._redo.length === 1 ? "" : "s"}) - Ctrl/Cmd+Shift+Z or Ctrl+Y" ?disabled=${!this._redo.length || !!this._map?.draft?.length} @click=${() => this._redoAction()}><ha-icon icon="mdi:redo"></ha-icon><span>Redo</span></button>
          ${uiButton({ label: "Save", kind: "primary", disabled: !this._dirty || this._busy, onClick: () => this._save(), title: "Write the floor plan to the store" })}
          ${uiButton({ label: "Discard", kind: "text", disabled: !this._dirty, onClick: () => this._discard() })}
          <button class="tool ${this._autosave ? "active" : ""}" aria-label="Auto-save" aria-pressed=${this._autosave} title=${this._autosave ? "Auto-save is on: the plan is written a couple of seconds after each change. Click to turn it off" : "Auto-save is off: changes wait for Save. Click to write the plan a couple of seconds after each change (every write keeps a copy under History)"} @click=${() => this._setAutosave(!this._autosave)}><ha-icon icon=${this._autosave ? "mdi:content-save-check-outline" : "mdi:content-save-off-outline"}></ha-icon><span>Auto</span></button>
        </div>
        ${this._tool === "receiver" ? html`<div class="hint">
          ${uiSegmented({ value: this._proxyShow, onChange: (v) => { this._proxyShow = v; }, options: [
            { value: "unplaced", label: "Unplaced", title: "Unplaced proxies heard in the last 15 minutes" },
            { value: "all", label: "All", title: "Every proxy, placed ones greyed out" },
          ] })}
          <input type="search" placeholder="Search proxies…" aria-label="Search proxies" .value=${this._proxyFilter} @input=${(e) => { this._proxyFilter = e.target.value; }}>
          <select @change=${(e) => { this._placing = e.target.value || null; }}>
            <option value="" ?selected=${!this._placing}>Pick a proxy, then click the map…</option>
            ${scanners
              .filter(([addr, s]) => addr === this._placing || this._proxyShow === "all"
                || (!placedAddr.has(addr) && (s.last_seen_age ?? Infinity) < 900))
              .filter(([addr, s]) => addr === this._placing || proxyHit({ label: `${s.name || ""} ${s.slug || ""} ${s.area || ""}`, find: [addr, s.wifi_mac] }))
              .sort((a, b) => placedAddr.has(a[0]) - placedAddr.has(b[0])) /* unplaced first; stable, so still by name */
              .map(([addr, s]) => html`<option value=${addr} ?selected=${addr === this._placing} ?disabled=${placedAddr.has(addr)}>${s.name || s.slug}${placedAddr.has(addr) ? " (placed)" : ""}${s.area ? ` · ${s.area}` : ""}</option>`)}
          </select></div>` : nothing}
        ${this._tool === "ap" ? this._renderApPicker() : nothing}
        ${this._tool === "select" && !sel ? html`<div class="hint passive">Click a proxy, room or spot to edit it; drag it to move it.${locked.length ? ` Locked: ${locked.join(", ")} (the padlock in the toolbar).` : ""}${this._locks.zone ? " A locked room still opens its settings." : ""}</div>` : nothing}
        ${this._tool === "radar" ? html`<div class="hint">Click where the mmWave sensor is mounted, then pick the device and the way it faces in the side panel.</div>` : nothing}
        ${this._tool === "remark" ? html`<div class="hint">Click where the note goes, then type it in the side panel.</div>` : nothing}
        ${this._tool === "measure" ? html`<div class="hint">
          ${this._measure?.b ? html`${uiField({ label: `Distance between the two points (${lenUnit(this.hass)})`, type: "number", step: 0.01, min: 0.1, onChange: (v) => { this._metres = v; }, style: "width: 240px" })} ${uiButton({ label: "Set scale", kind: "primary", onClick: () => this._applyMeasure(this._metres) })}`
            : this._measure ? "Click the second point." : `Click two points a known distance apart. Current scale: ${fmtScale(f?.scale, this.hass)}`}
        </div>` : nothing}
        ${this._tool === "pin" ? html`<div class="hint">Click a point you can find on every floor: an outside corner, a stair post, a chimney. It lands on a room corner when one is near (Alt places it freely). Then switch floor and anchor the same points - the names carry over in order.${this._renderNextPin()}</div>` : nothing}
        ${this._tool === "circle" ? html`<div class="hint">${this._map?.draft?.length ? "Click the edge: the radius is shown as you move." : "Click the centre."} It is saved as a 16-sided spot; to type its size, set Width and Depth on the spot and press Make round. ${uiButton({ label: "Cancel", kind: "text", onClick: () => { this._map.cancelDraft(); } })}</div>` : nothing}
        ${["zone", "subzone", "nogo"].includes(this._tool) ? html`<div class="hint">Click each corner, then the first corner again to close. Alt places a corner freely. ${uiButton({ label: "Cancel", kind: "text", onClick: () => { this._map.cancelDraft(); } })}</div>` : nothing}
      </div>
      <aside class="side">
        ${listing ? this._renderRoomList(f, sel?.kind === "zone" ? sel : null) : nothing}
        <div ?hidden=${listing}>
        ${sel ? this._renderSelection(sel, f) : nothing}
        ${f ? html`
          <div class="card">
            <h4>${f.name} <span class="muted small">${fmtScale(f.scale, this.hass)}</span><span class="grow"></span>
              ${uiMenu({ items: [
                { label: "Link rooms to areas", icon: "mdi:link-variant", disabled: this._busy, onClick: () => this._linkAreasByName(), title: "Link every unlinked room on this floor to the Home Assistant area of the same name" },
                { label: "Adjust rooms", icon: "mdi:vector-square", disabled: this._busy, onClick: () => this._adjust("zones"), title: "Square up rooms and snap shared walls" },
                { label: "Adjust spots", icon: "mdi:vector-rectangle", disabled: this._busy, onClick: () => this._adjust("subzones") },
                { divider: true },
                { label: "Rename floor", icon: "mdi:pencil-outline", disabled: this._busy || this.unsaved, onClick: () => this._renameFloorDialog(), title: "Save or discard other changes before renaming" },
                { label: "Delete floor", icon: "mdi:delete-outline", danger: true, disabled: this._busy, onClick: () => this._removeFloor() },
              ] })}</h4>
            <div class="row small muted">${(f.receivers || []).length} proxies · ${(f.zones || []).filter((z) => !z.no_go).length} rooms · ${(f.zones || []).filter((z) => z.no_go).length} no-go · ${(f.subzones || []).length} spots${(f.access_points || []).length ? ` · ${f.access_points.length} access point${f.access_points.length === 1 ? "" : "s"}` : ""}</div>
            <details class="more"><summary>More options</summary>
            <div class="row small muted">Level: storey number, 0 = ground, -1 = basement; orders the floor picker top-down. Elevation: this floor's finished floor above the ground floor's, so ceiling height plus the floor structure; blank assumes 3 m a storey. Bias: election prior, 1.2 = a 20 % head start every cycle.</div>
            <div class="row">
              ${/* Measuring two points gives a float with a dozen decimals; a
                    hundredth of a pixel per metre is already far finer than any
                    measurement behind it, so show and store it rounded. */ ""}
              ${uiField({ label: "Scale (px per m)", type: "number", step: 0.01, value: f.scale == null ? "" : Math.round(f.scale * 100) / 100, onChange: (v) => { this._snapshot(); f.scale = Number(v) || null; this._dirty = true; this.requestUpdate(); }, style: "width: 150px" })}
              ${uiField({ label: "Level", type: "number", step: 1, value: f.level ?? "", placeholder: "0", onChange: (v) => { this._snapshot(); if (v === "" || v == null) delete f.level; else f.level = Math.round(Number(v)); this._dirty = true; this.requestUpdate(); }, style: "width: 90px" })}
              ${uiField({ label: `Elevation (${lenUnit(this.hass)})`, type: "number", step: 0.05, value: toDisplayLen(f.elevation, this.hass), placeholder: String(toDisplayLen((f.level || 0) * 3, this.hass)), onChange: (v) => { this._snapshot(); const m = fromDisplayLen(v, this.hass); if (m == null || isNaN(m)) delete f.elevation; else f.elevation = m; this._dirty = true; this._refreshAlignment(); this.requestUpdate(); }, style: "width: 130px" })}
              ${!this.expert ? nothing : uiField({ label: "Election bias", type: "number", step: 0.05, min: 0.25, max: 4, value: f.bias ?? "", placeholder: "1", onChange: (v) => { this._snapshot(); if (v === "" || v == null) delete f.bias; else f.bias = Number(v); this._dirty = true; this.requestUpdate(); }, style: "width: 120px" })}
              ${Object.keys(this.hass?.floors || {}).length ? uiSelect({ label: "Home Assistant floor", value: f.floor_id || "", options: [{ value: "", label: "not linked" }, ...Object.values(this.hass.floors).map((x) => ({ value: x.floor_id, label: x.name }))], onChange: (v) => { this._snapshot(); if (v) f.floor_id = v; else delete f.floor_id; this._dirty = true; this.requestUpdate(); }, style: "width: 170px" }) : nothing}
              ${/* Rooms on this floor with no mode of their own take this one (Party, Holidays). */ ""}
              ${uiField({ label: "Floor mode from (entity id)", value: f.mode_entity || "", placeholder: "input_select.first_floor_mode", onChange: (v) => { this._snapshot(); const t = String(v ?? "").trim(); if (t) f.mode_entity = t; else delete f.mode_entity; this._dirty = true; this.requestUpdate(); }, style: "width: 240px" })}
              ${uiField({ label: "Label while an on/off entity is on", value: f.mode_label || "", placeholder: "Party", onChange: (v) => { this._snapshot(); const t = String(v ?? "").trim(); if (t) f.mode_label = t; else delete f.mode_label; this._dirty = true; this.requestUpdate(); }, style: "width: 200px" })}
            </div>
            </details>
          </div>` : html`<div class="card muted">No floor yet. Add one under Floor setup.</div>`}
        ${this._proposal ? html`<div class="card">
          <h4>Proposed ${this._proposal.target}</h4>
          <ul class="plain small">${(this._proposal.report || this._proposal.changes || []).slice(0, 12).map((c) => html`<li>${typeof c === "string" ? c : `${c.name || c.zone || ""}: ${c.change || c.note || JSON.stringify(c)}`}</li>`)}</ul>
          <div class="row">${uiButton({ label: "Accept", kind: "primary", onClick: () => this._acceptProposal() })}${uiButton({ label: "Reject", kind: "text", onClick: () => { this._proposal = null; } })}</div>
        </div>` : nothing}
        <details class="more setup" ?open=${!f || this._tool === "pin" || sel?.kind === "pin" || (this.expert && !!this._biasView?.on)}><summary>Floor setup: alignment, add a floor, history</summary>
        ${f && this.expert ? this._renderBiasView(f) : nothing}
        ${f ? this._renderAlignment(f) : nothing}
        <div class="card">
          <h4>Add a floor</h4>
          <form @submit=${(e) => { e.preventDefault(); const fd = new FormData(e.target); this._addFloor(fd.get("name"), fd.get("file")); }}>
            <div class="row"><input class="grow" type="text" name="name" list="hafloors" placeholder="Floor name" required>
              <datalist id="hafloors">${Object.values(this.hass?.floors || {}).filter((x) => !(this._draft?.floor || []).some((fl) => fl.floor_id === x.floor_id)).map((x) => html`<option value=${x.name}></option>`)}</datalist><input type="file" name="file" accept="image/*" required></div>
            <div class="row">${uiButton({ label: "Add floor", kind: "primary", disabled: this._busy, onClick: (e) => e.target.closest("form").requestSubmit() })}<span class="muted small">Pick one of your Home Assistant floors, or type a name. The image is stored as the floor's map.</span></div>
          </form>
        </div>
        ${this._renderHistory()}
        </details>
        ${(this.data?.scanner_diagnostics?.unplaced_scanners || []).length ? html`<div class="card small"><h4>Proxies reporting, not placed</h4>${this.data.scanner_diagnostics.unplaced_scanners.map((s) => proxyName(this.data, s)).join(", ")}</div>` : nothing}
        </div>
      </aside>
    `;
  }

  /** Say a pin another floor has is not on this one (a basement-only post, a
   * corner that moved upstairs), so the Pin tool stops offering it; or undo that. */
  _setPinAbsent(f, name, absent) {
    this._snapshot();
    const list = new Set(f.pins_absent || []);
    if (absent) list.add(name); else list.delete(name);
    if (list.size) f.pins_absent = [...list].sort(); else delete f.pins_absent;
    if (this._nextPin === name) this._nextPin = undefined;
    this._dirty = true;
    this.requestUpdate();
  }

  /** Under the Pin tool: which name the next click takes - one another floor
   * is waiting on, or a new pin (sticks while you place several) - and the
   * names marked as not on this floor. */
  _renderNextPin() {
    const f = this._floorObj();
    if (!f) return nothing;
    const waiting = this._pinNamesElsewhere(f);
    const placed = new Set((f.pins || []).map((q) => q.name));
    const absent = (f.pins_absent || []).filter((n) => !placed.has(n));
    if (!waiting.length && !absent.length) return nothing;   // every click is a new pin anyway
    const next = this._nextPinName(f);
    const isNew = this._nextPin === NEW_PIN;
    const where = (name) => (this._draft?.floor || []).filter((fl) => fl !== f && (fl.pins || []).some((q) => q.name === name)).map((fl) => fl.name).join(", ");
    return html`<div class="row small next-pin"><span class="muted">Next anchor:</span>
      ${waiting.map((n) => html`<span class="pair"><button class="chip ${!isNew && n === next ? "on" : ""}" title="Anchored on ${where(n)}: the same point here" @click=${() => { this._nextPin = n; }}>${n}</button><button class="chip skip" title="${n} is not on this floor: stop offering it here" aria-label="${n} is not on this floor" @click=${() => this._setPinAbsent(f, n, true)}>not here</button></span>`)}
      <button class="chip ${isNew || !waiting.length ? "on" : ""}" title="A point not anchored on any other floor yet, named ${this._freshPinName()}" @click=${() => { this._nextPin = NEW_PIN; }}>New anchor</button>
    </div>
    ${absent.length ? html`<div class="row small next-pin"><span class="muted">Not on this floor:</span>${absent.map((n) => html`<button class="chip" title="Offer ${n} on this floor again" @click=${() => this._setPinAbsent(f, n, false)}>${n} ↺</button>`)}</div>` : nothing}`;
  }

  /** How this floor stacks against the others, and what the pins say about it. */
  _renderAlignment(f) {
    const rep = this._alignment, pins = f.pins || [];
    const row = rep?.floors?.[f.name];
    const waiting = this._pinNamesElsewhere(f);
    if (!pins.length && !waiting.length) {
      return html`<div class="card small muted"><h4>Alignment</h4>Floors are drawn separately and nothing says how they stack. Anchor two or more points that line up through the house (the Anchor tool), with the same names on each floor.</div>`;
    }
    const useScale = (px) => { this._snapshot(); f.scale = px; this._dirty = true; this._refreshAlignment(); this.requestUpdate(); toast(this, `Scale set to ${fmtScale(px, this.hass)}. Save, then re-run calibration for this floor: its corrections were learned at the old scale`, 8000); };
    const off = row?.implied_scale && row.scale ? Math.abs(row.implied_scale / row.scale - 1) : 0;
    return html`<div class="card small">
      <h4>Alignment <span class="muted small">${pins.length} anchor${pins.length === 1 ? "" : "s"}</span></h4>
      ${!row ? html`<div class="muted">Checking…</div>`
        : row.reference ? html`<div>This is the reference floor: the others are lined up against it.</div>`
        : row.ok ? html`${(row.suspects || []).length ? html`<div class="warn"><b>${row.suspects.join(" and ")}</b> ${row.suspects.length === 1 ? "does" : "do"} not line up with the rest (${row.suspects.map((n) => fmtLen(row.misses?.[n], this.hass, 1)).join(", ")} off) and ${row.suspects.length === 1 ? "was" : "were"} left out of the fit. Most often the corner clicked here is not above the one on the other floor: a room that is longer upstairs, a wall set in from the one below. The grey rings on the plan show where the other floors put each anchor.</div>` : nothing}<div>Lined up on ${row.shared - (row.suspects || []).length} agreeing anchors, typically within <b>${fmtLen(row.rms_m, this.hass, 2)}</b>${row.worst && row.max_m >= 0.05 ? html`; worst is <b>${row.worst}</b> at ${fmtLen(row.max_m, this.hass, 2)}` : nothing}${Math.abs(row.rotation_deg) >= 0.5 ? html`. This plan is turned ${fmtNum(row.rotation_deg, 1)}° against the reference` : nothing}.</div>`
        : row.rms_m != null && row.implied_scale && row.agree_rms_m != null && row.agree_rms_m <= 0.3 ? html`<div class="warn">The anchors agree with each other (within ${fmtLen(row.agree_rms_m, this.hass, 2)}) but not at this floor's scale, so the floor cannot be lined up yet. That points at the scale, not at any anchor.</div>`
        : row.rms_m != null ? html`<div class="warn">The anchors disagree by ${fmtLen(row.rms_m, this.hass, 2)} - too much to use. Check <b>${row.worst}</b> first (${fmtLen(row.max_m, this.hass, 2)} off), or anchors that sit very close together.</div>`
        : html`<div class="muted">Not lined up yet: ${row.why}.</div>`}
      ${off >= 0.01 ? html`<div class="row">The anchors fit best at <b>${fmtScale(row.implied_scale, this.hass)}</b>; this floor is set to ${fmtScale(row.scale, this.hass)} (${fmtNum(off * 100, 1)} % apart). ${uiButton({ label: "Use the anchors' scale", kind: "text", onClick: () => useScale(row.implied_scale), title: "Set this floor's scale from its anchors. Four or more well-spread anchors usually beat one tape measurement" })}</div>` : nothing}
      ${waiting.length ? html`<div class="muted">Anchored on other floors, not here yet: ${waiting.join(", ")}.</div>` : nothing}
      ${(rep?.unlinked || []).filter((n) => pins.some((q) => q.name === n)).length ? html`<div class="muted">Only on this floor so far: ${rep.unlinked.filter((n) => pins.some((q) => q.name === n)).join(", ")}.</div>` : nothing}
    </div>`;
  }

  _renderSelection(sel, f) {
    const list = this._listFor(sel.kind, f);
    const item = list?.[sel.index];
    if (!item) return nothing;
    if (sel.kind === "radar") return this._renderRadar(item);
    if (sel.kind === "ap") return this._renderAp(item, f);
    if (sel.kind === "remark") {
      return html`<div class="card">
        <h4>Note</h4>
        <div class="row remark-text">${uiField({ label: "Note", value: item.text || "", onChange: (v) => this._edit("text", String(v || "")), style: "flex: 1" })}</div>
        <div class="muted small">For people only - the solver, the rooms and the spots all ignore it. x ${fmtNum(item.cords?.x, 0)}, y ${fmtNum(item.cords?.y, 0)}</div>
        <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => this._deleteSelection() })}</div>
      </div>`;
    }
    if (sel.kind === "pin") {
      const others = [...new Set((this._draft?.floor || []).filter((fl) => fl !== f).flatMap((fl) => (fl.pins || []).map((q) => q.name)))].filter(Boolean);
      const taken = new Set((f.pins || []).filter((q) => q !== item).map((q) => q.name));
      return html`<div class="card">
        <h4>Anchor</h4>
        <div class="row">${uiField({ label: "Name (the same on every floor)", value: item.name || "", onChange: (v) => { const name = String(v || "").trim(); if (!name) return; if (taken.has(name)) return toast(this, `This floor already has an anchor called ${name}`); this._edit("name", name); }, style: "flex: 1" })}</div>
        <div class="row small"><span class="muted">${others.filter((n) => !taken.has(n) && n !== item.name).length ? "On other floors:" : "Name:"}</span>${others.filter((n) => !taken.has(n) && n !== item.name).map((n) => html`<button class="chip" @click=${() => this._edit("name", n)}>${n}</button>`)}<button class="chip" title="Not the same point as any anchor on another floor: give it a name of its own" @click=${() => this._edit("name", this._freshPinName())}>New anchor</button></div>
        <div class="muted small">${item.linked ? "Linked: this name is anchored on another floor too." : "Not linked yet: anchor the same point on another floor and give it this name."}${item.miss != null && item.miss >= 0.05 ? ` Misses the fit by ${fmtLen(item.miss, this.hass, 2)}.` : ""} x ${fmtNum(item.cords?.x, 0)}, y ${fmtNum(item.cords?.y, 0)}</div>
        <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => this._deleteSelection() })}</div>
      </div>`;
    }
    const zones = (f.zones || []).filter((z) => !z.no_go);
    return html`<div class="card">
      <h4>${sel.kind === "receiver" ? "Proxy" : sel.kind === "zone" ? (item.no_go ? "No-go area" : "Room") : "Spot"}</h4>
      ${sel.kind === "zone" && !item.no_go ? this._renderAreaLink(item) : nothing}
      <div class="row">
        ${uiField({ label: "Name", value: item.entity_id || "", onChange: (v) => this._edit("entity_id", v), style: "flex: 1" })}
      </div>
      ${sel.kind !== "receiver" && sameName(list, item) ? html`<div class="warn small">Another ${sel.kind === "zone" ? "room" : "spot"} on this floor is named ${item.entity_id}: the two act as one.</div>` : nothing}
      ${sel.kind !== "receiver" && slugTwin(list, item) ? html`<div class="warn small">${item.entity_id} and ${slugTwin(list, item)} on this floor make the same sensor id, so both ids get a code added to tell them apart. Rename one to avoid that.</div>` : nothing}
      ${sel.kind === "receiver" ? html`
        <div class="row">
          ${uiSelect({ label: "Bermuda proxy", value: item.address || "", options: [{ value: "", label: "none" }, ...Object.entries(this.data?.scanners || {}).map(([addr, s]) => ({ value: addr, find: s.wifi_mac, label: `${s.name || s.slug} · ${addr}` }))], onChange: (v) => this._edit("address", v || undefined), style: "flex: 1", ...this._find(item) })}
        </div>
        <div class="row">
          ${uiField({ label: `Mount height (${lenUnit(this.hass)})`, type: "number", step: 0.05, min: 0, max: isImperial(this.hass) ? 33 : 10, value: toDisplayLen(item.height, this.hass), onChange: (v) => this._edit("height", v === "" ? "" : fromDisplayLen(v, this.hass)), style: "width: 150px" })}
        </div>
        <details class="more"><summary>More options</summary>
        <div class="row">
          ${!this.expert ? nothing : uiField({ label: "Correction ×", type: "number", step: 0.001, min: 0.5, max: 2, value: item.correction ?? "", onChange: (v) => this._edit("correction", v), style: "width: 150px" })}
        </div>
        ${uiSwitch({ label: "Use in positioning", checked: item.solve !== false,
          onChange: (v) => this._edit("solve", v ? undefined : false) })}
        <div class="muted small">Off keeps this proxy out of the solve, the floor election, anchoring and spot evidence, while it stays placed, drawn, calibrated and self-tested. For a proxy that hears fine but reads wrong where it sits - metal under the counter, a range hood - and keeps dragging the fix its way.</div>
        ${uiSwitch({ label: "Use for floor choice", checked: item.floor_vote !== false, disabled: item.solve === false,
          onChange: (v) => this._edit("floor_vote", v ? undefined : false) })}
        <div class="muted small">Off keeps this proxy helping with where on its floor a thing is, but its readings stop counting toward which floor wins. For a proxy between storeys - a basement ceiling light just under the floor above - that hears the room overhead almost as well as its own.</div>
        <div class="row">
          ${uiField({ label: `Counts only within (${lenUnit(this.hass)})`, type: "number", step: 0.05, min: 0, max: isImperial(this.hass) ? 33 : 10, value: toDisplayLen(item.near_only_m, this.hass), placeholder: "always", disabled: item.solve === false, onChange: (v) => this._edit("near_only_m", v === "" || Number(v) <= 0 ? "" : fromDisplayLen(v, this.hass)), style: "width: 200px" })}
        </div>
        <div class="muted small">Past this distance (Bermuda's reading, before any correction) the proxy has no say in where a thing is or which floor it is on; closer than it, it counts as usual. For a wall tablet or phone panel that only needs to tell you someone is standing at it, and reads things across the room as close. Empty: always counts.</div>
        ${uiSwitch({ label: "Leave this proxy's correction alone", checked: item.calibrate === false,
          onChange: (v) => this._edit("calibrate", v ? false : undefined) })}
        <div class="muted small">Calibration skips it: it is left out of the fit and its correction is never overwritten. For a radio whose distances are the wrong shape rather than the wrong scale - a tablet or a phone, which read long up close and far too short across a room - where no single multiplier fits.</div>
        </details>
        <div class="muted small">${item.unmatched ? "Bermuda does not report this proxy right now." : "Linked."} x ${fmtNum(item.cords?.x, 0)}, y ${fmtNum(item.cords?.y, 0)}</div>` : nothing}
      ${sel.kind === "zone" && !item.no_go ? this._renderOccupancyOptions(item, "head") : nothing}
      ${sel.kind === "zone" ? html`<details class="more room"><summary>More options</summary>
      ${sel.kind === "zone" && !this._listing ? uiSwitch({ label: "No-go area (things can never be here)", checked: !!item.no_go, onChange: (v) => this._edit("no_go", v) }) : nothing}
      ${sel.kind === "zone" && !item.no_go ? html`<div class="row">${uiColour({ host: this, value: item.color || null, auto: "Automatic (from the name)", autoSwatch: `hsl(${thingHue(item.entity_id || "")}, 60%, 55%)`, custom: this._customColourFor === item, onCustom: (on) => { this._customColourFor = on ? item : null; this.requestUpdate(); }, onChange: (v) => this._edit("color", v || undefined) })}</div>` : nothing}
      ${item.no_go ? nothing : html`<div class="muted small">A thing in a room linked to an area reports the area's id (<code>area_id</code> on its room and location sensors), so an automation can act on the area itself.</div>`}
      ${sel.kind === "zone" && !item.no_go ? this._renderOccupancyOptions(item, "rest") : nothing}
      ${sel.kind === "zone" && !item.no_go ? html`
        <div class="row">
          ${uiField({ label: "Stays occupied for (s)", type: "number", step: 1, min: 0, max: 3600, value: item.hold_s ?? "", placeholder: String(this.data?.layout?.tuning?.mmwave_hold_s ?? this.data?.tuning_spec?.mmwave_hold_s?.default ?? 10), onChange: (v) => this._edit("hold_s", v), style: "width: 200px" })}
        </div>
        <div class="row">
          ${uiSelect({ label: "Presence sensor", value: item.presence_entity || "", options: [{ value: "", label: "none" },
            ...Object.values(this.hass?.states || {}).filter((s) => s.entity_id.startsWith("binary_sensor.") && ["occupancy", "presence", "motion"].includes(s.attributes?.device_class) && !s.entity_id.endsWith("_sextant_occupancy"))
              .map((s) => ({ value: s.entity_id, label: s.attributes.friendly_name || s.entity_id })).sort((a, b) => a.label.localeCompare(b.label))],
            onChange: (v) => this._edit("presence_entity", v || undefined), style: "flex: 1" })}
        </div>
        <div class="muted small">An occupancy sensor that says someone is here without saying where (the LD2412 half of an Apollo R PRO-1): the room is occupied while it is on, and for the time above after it goes off. It sees someone sitting still, which a tracking sensor loses.</div>
        <div class="muted small">After an mmWave sensor loses everyone in this room, how long the room stays occupied and the last person stays on the map. Blank follows <code>mmwave_hold_s</code> on the Tuning page. Give a bedroom or a reading corner minutes: someone lying still drops out of a radar's view.</div>` : nothing}
      </details>` : nothing}
      ${sel.kind === "subzone" ? html`
        <div class="row">
          ${uiSelect({ label: "Parent room", value: item.parent || "", options: [{ value: "", label: "none" }, ...zones.map((z) => ({ value: z.zone_id, label: z.entity_id }))], onChange: (v) => this._edit("parent", v || null), style: "flex: 1" })}
          ${uiColour({ host: this, value: item.color ? this._hex(item.color) : null, customHex: this._hex(item.color), custom: this._customColourFor === item, onCustom: (on) => { this._customColourFor = on ? item : null; this.requestUpdate(); }, onChange: (v) => this._edit("color", v || undefined) })}
        </div>
        <div class="classes">
          <div class="muted small">Takes which things? None picked means any of them. A bedside table is for a phone, a watch and keys; a cat bed is for the cat.</div>
          <div class="classpick">${this._classPicker(item)}</div>
          <div class="muted small">A ringed group goes together: pick Person or Pet and its kinds count too, shown without the grey background. Person also takes a person's phone and watch.</div>
        </div>
        ${uiSwitch({ label: "On (off: ignored everywhere, kept for next time - a Christmas tree in January)", checked: !item.off, onChange: (v) => this._edit("off", v ? undefined : true) })}
        ${this._locks.subzone ? nothing : this._renderSpotSize(item, f)}
        <details class="more"><summary>More options</summary>${this._renderSpotEvidence(item, f)}</details>` : nothing}
      ${this._locks[sel.kind] && !this._listing ? html`<div class="muted small">Rooms are locked: settings can be changed here, the shape cannot be moved or deleted. Unlock rooms with the padlock in the toolbar.</div>` : nothing}
      <div class="row" ?hidden=${this._listing || this._locks[sel.kind]}><span class="muted small">${(item.cords?.length ?? 1)} point(s)</span><span class="grow"></span>${sel.kind === "zone" || sel.kind === "subzone" ? uiButton({ label: "Square up", icon: "mdi:vector-square", onClick: () => this._squareUp(), title: "Make every edge that is nearly horizontal, vertical or 45° exactly that. Other angles stay as drawn" }) : nothing}${uiButton({ label: "Delete", kind: "danger", onClick: () => this._deleteSelection() })}</div>
    </div>`;
  }

  /** The class icons for a spot: each family (Person with man, woman, child;
   * Pet with the dog and the cat) inside its own dotted ring so it is obvious
   * which icons travel together, then the rest on their own. Picking the
   * family lights its members too, so the spot's reach is on the screen. */
  _classPicker(item) {
    const chosen = item.classes || [];
    const members = new Set(Object.values(CLASS_FAMILIES).flat());
    const byKey = Object.fromEntries(THING_CLASSES.filter(([k]) => k).map((c) => [c[0], c]));
    const icon = (key) => {
      const [k, label, mdi] = byKey[key];
      const picked = chosen.includes(k);
      const implied = !picked && chosen.some((c) => (CLASS_FAMILIES[c] || []).includes(k));
      const title = implied ? `${label} — comes with the family` : label;
      return html`<button class="cls ${picked ? "on" : implied ? "implied" : ""}" title=${title}
                          aria-label=${title} aria-pressed=${picked || implied}
                          @click=${() => this._edit("classes", this._toggleClass(chosen, k, !picked))}>
        <ha-icon icon=${mdi}></ha-icon>
      </button>`;
    };
    // The families on their own line and the rest on the next: a ring cannot
    // break across lines, so mixing them left a ragged hole in the row.
    return html`
      <div class="picked-row">
        ${Object.entries(CLASS_FAMILIES).map(([parent, kin]) => html`
          <span class="family">${[parent, ...kin].map(icon)}</span>`)}
      </div>
      <div class="picked-row">
        ${THING_CLASSES.filter(([k]) => k && !CLASS_FAMILIES[k] && !members.has(k)).map(([k]) => icon(k))}
      </div>
    `;
  }

  /** The spot's class list with `cls` added or removed; undefined when empty,
   * so a spot that takes anything carries no key at all. */
  _toggleClass(current, cls, on) {
    const next = (current || []).filter((c) => c !== cls);
    if (on) next.push(cls);
    return next.length ? next : undefined;
  }

  _hex(color) {
    if (!color) return "#2a9d8f";
    if (color.startsWith("#")) return color;
    const m = /hsl\((\d+),\s*(\d+)%,\s*(\d+)%\)/.exec(color);
    if (!m) return "#2a9d8f";
    const h = Number(m[1]) / 360, s = Number(m[2]) / 100, l = Number(m[3]) / 100;
    const f = (n) => { const k = (n + h * 12) % 12; const a = s * Math.min(l, 1 - l); const c = l - a * Math.max(-1, Math.min(k - 3, 9 - k, 1)); return Math.round(c * 255).toString(16).padStart(2, "0"); };
    return `#${f(0)}${f(8)}${f(4)}`;
  }

  static styles = [sharedStyles, widgetStyles, mapOverlayStyles, css`
    /* Over the zoom buttons: the tool hint has the bottom-left corner here. */
    .mapcorner { left: auto; right: 10px; bottom: 58px; align-items: flex-end; }
    .colourfield { display: inline-flex; align-items: center; gap: 8px; }
    .colourfield .swatch { flex: none; width: 20px; height: 20px; border-radius: 50%; border: 1px solid var(--divider-color); }
    .colourfield input[type="color"] { width: 36px; height: 32px; padding: 0; border: 0; background: none; }
    .classes { margin-top: 8px; display: flex; flex-direction: column; gap: 6px; }
    /* One icon per class rather than seventeen labelled switches: picked is
       the page's own ink, the rest sit back in grey. The name is on hover. */
    .classpick { display: flex; flex-direction: column; gap: 6px; }
    .picked-row { display: flex; flex-wrap: wrap; gap: 4px; align-items: center; }
    .family { display: inline-flex; gap: 1px; padding: 2px; border: 1.5px solid var(--divider-color); border-radius: 11px; }
    /* Sized so both family rings sit on one line of the 320px side panel. */
    .proxypick { display: flex; flex-wrap: wrap; gap: 4px; margin: 2px 0 4px; }
    /* Inside the hint, which floats over the canvas: a row in the stage's own
       flow would add height, and the canvas is sized to the stage. */
    .hint .next-pin { flex-basis: 100%; flex-wrap: wrap; gap: 6px; align-items: center; margin-top: 2px; }
    .next-pin .pair { display: inline-flex; }
    .next-pin .pair .chip:first-child { border-top-right-radius: 0; border-bottom-right-radius: 0; }
    .next-pin .pair .chip.skip { border-left: 0; border-top-left-radius: 0; border-bottom-left-radius: 0; color: var(--secondary-text-color); }
    .next-pin .chip.on { background: var(--primary-color, #03a9f4); border-color: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); }
    .proxypick .chip { border: 1px solid var(--divider-color, #ccc); border-radius: 14px; padding: 3px 9px; background: transparent; color: var(--primary-text-color); cursor: pointer; font: inherit; font-size: 12px; }
    .proxypick .chip.on { background: var(--primary-color, #03a9f4); border-color: var(--primary-color, #03a9f4); color: var(--text-primary-color, #fff); }
    .proxypick .chip.on .muted { color: inherit; opacity: .8; }
    .classpick .cls { padding: 3px; border: 1px solid transparent; border-radius: 7px; background: transparent; line-height: 0; cursor: pointer; color: var(--disabled-text-color, #c4c4c4); }
    .classpick .cls ha-icon { --mdc-icon-size: 20px; }
    .classpick .cls.on { color: var(--primary-text-color); background: var(--secondary-background-color); border-color: var(--divider-color); }
    /* Pulled in by a family: the same ink as a picked one, but no fill, so it
       reads as "counts, though you did not pick it yourself". */
    .classpick .cls.implied { color: var(--primary-text-color); background: transparent; }
    .classpick .cls:hover { border-color: var(--primary-color); }
    :host { display: grid; grid-template-columns: 1fr 320px; min-height: 0; }
    .stage { position: relative; min-width: 0; }
    canvas { width: 100%; height: 100%; display: block; --sextant-map-bg: var(--card-background-color, #fff); }
    /* The tools as one compact floating panel of icon-only buttons, the
       active one filled - names in the tooltips and aria labels. Save and
       Discard keep their words: they are actions, not modes. */
    .toolbar { position: absolute; left: 10px; top: 10px; display: flex; gap: 2px; padding: 4px; border-radius: 12px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,0.25)); align-items: center; z-index: 2; }
    .toolbar button.tool.chip { width: auto; padding: 0 10px; gap: 4px; }
    .toolbar button.tool.chip > span:not(.lockicons) { display: inline; position: static; font-size: 13px; white-space: nowrap; }
    .toolbar button.tool { display: flex; align-items: center; justify-content: center; width: 36px; height: 36px; min-width: 0; padding: 0; border: 0; border-radius: 8px; background: transparent; color: var(--primary-text-color); cursor: pointer; }
    .toolbar button.tool > span:not(.lockicons) { display: none; }
    .toolbar button.tool:hover:not([disabled]) { background: var(--secondary-background-color, rgba(0,0,0,0.06)); }
    .toolbar button.tool[disabled] { opacity: 0.4; cursor: default; }
    .toolbar button.tool:focus-visible, .zoom button:focus-visible { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: 1px; }
    .toolbar button.tool ha-icon { --mdc-icon-size: 21px; }
    .zoom { position: absolute; right: 10px; bottom: 10px; display: flex; gap: 2px; padding: 4px; border-radius: 12px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,0.25)); z-index: 2; }
    .zoom button { display: flex; align-items: center; justify-content: center; width: 32px; height: 32px; padding: 0; border: 0; border-radius: 8px; background: transparent; color: var(--primary-text-color); cursor: pointer; }
    .zoom button:hover { background: var(--secondary-background-color, rgba(0,0,0,0.06)); }
    .zoom button:disabled { opacity: 0.35; cursor: default; background: transparent; }
    .zoom ha-icon { --mdc-icon-size: 20px; }
    .toolbar button.active { background: var(--primary-color); color: var(--text-primary-color, #fff); border-color: var(--primary-color); }
    .toolbar button.lock.locked { background: var(--secondary-background-color); color: var(--secondary-text-color); }
    .card h4 { display: flex; align-items: center; gap: 6px; }
    .lockicons { position: relative; display: inline-block; }
    .lockicons .badge { position: absolute; right: -8px; bottom: -4px; --mdc-icon-size: 13px; background: var(--card-background-color); border-radius: 50%; }
    .toolbar button.lock.locked .lockicons .badge { color: var(--error-color, #b00020); }
    .sep { width: 1px; height: 24px; background: var(--divider-color); margin: 0 4px; }
    .hint { position: absolute; left: 10px; bottom: 10px; right: 128px; padding: 8px 10px; border-radius: 8px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 1px 4px rgba(0,0,0,0.2)); font-size: 13px; display: flex; gap: 8px; align-items: center; flex-wrap: wrap; }
    .hint select { max-width: 100%; }
    .hint input[type="search"] { width: 200px; max-width: 100%; padding: 4px 6px; font: inherit; }
    details.more { margin-top: 6px; }
    details.more.setup > summary { padding: 6px 12px; }
    .hint.passive { pointer-events: none; }   /* nothing to click in it, and what is under it must stay reachable */
    /* On a phone a toolbar menu opens from the toolbar's left edge: from its own button it ran off the screen. */
    @media (max-width: 720px) { .toolbar { position: relative !important; } .toolbar details.menu { position: static; } }
    details.more > summary { cursor: pointer; padding: 6px 0; font-size: 13px; color: var(--secondary-text-color); }
    .toolbar details.menu .menu-items { left: 0; right: auto; }
    .toolbar details.menu > summary { width: 36px; height: 36px; color: var(--primary-text-color); }
    .chip { padding: 2px 9px; border-radius: 999px; border: 1px solid var(--divider-color); background: var(--secondary-background-color); color: var(--primary-text-color); font: inherit; font-size: 12px; cursor: pointer; }
    .chip.on { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
    .chip:hover { border-color: var(--primary-color); }
    .warn { color: var(--warning-color, #9a5b00); }
    .calib { display: flex; flex-direction: column; gap: 6px; padding: 8px 10px; border-radius: 8px; border: 1px solid rgba(240,140,0,0.45); background: rgba(240,140,0,0.06); }
    .side { border-left: 1px solid var(--divider-color); overflow: auto; padding: 12px; }
    ul.plain { list-style: none; padding: 0; margin: 4px 0; }
    @media (max-width: 720px) { :host { grid-template-columns: 1fr; grid-template-rows: 1fr auto; } .side { border-left: 0; border-top: 1px solid var(--divider-color); max-height: 45vh; } .toolbar { flex-wrap: wrap; max-width: calc(100% - 20px); gap: 3px; padding: 4px; } .toolbar button.tool { width: 34px; height: 34px; } }
    .modebar { display: none; }
    .roomrow { display: flex; align-items: center; width: 100%; min-height: 48px; padding: 6px 4px; border: 0; border-top: 1px solid var(--divider-color); background: none; color: var(--primary-text-color); font: inherit; text-align: start; cursor: pointer; }
    [hidden] { display: none !important; }
    @media (max-width: 720px) {
      :host { grid-template-rows: auto 1fr auto; }
      .modebar { display: flex; align-items: center; gap: 8px; padding: 6px 10px; border-bottom: 1px solid var(--divider-color); }
      :host([list]) { grid-template-rows: auto 26vh 1fr; }
      :host([list]) .toolbar, :host([list]) .zoom, :host([list]) .hint, :host([list]) .mapcorner { display: none; }
      :host([list]) canvas { pointer-events: none; }
      :host([list]) .side { max-height: none; }
    }
    /* On a phone the tools sit above the map, not over a third of it. */
    @media (max-width: 720px) { .stage { display: flex; flex-direction: column; min-height: 0; } .stage canvas { flex: 1 1 0; min-height: 0; height: auto; } .toolbar { position: static; order: -1; max-width: none; border-radius: 0; box-shadow: none; border-bottom: 1px solid var(--divider-color); } }
  `];
}

if (!customElements.get("sextant-edit")) customElements.define("sextant-edit", SextantEdit);
