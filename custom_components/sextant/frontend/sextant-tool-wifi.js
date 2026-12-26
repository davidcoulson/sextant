// The Edit page's Wi-Fi tool (sextant-addons.js "tools").
import { builtin } from "./sextant-addons.js";
import { optionMatcher } from "./sextant-find.js";

function create({ lit: { html, nothing }, ui: { uiButton, uiSelect }, editor }) {
  const finds = new WeakMap();   // access point -> what was typed in its picker's Find box

  return {
    mac: null,     // the access point chosen for the next click
    filter: "",    // the picker's search box

    placing() { return !!this.mac; },

    left() { this.mac = null; editor.refresh(); },

    /** uiSelect's Find box for this item's picker; each item keeps its own text. */
    find(item) {
      return { search: finds.get(item) || "", onSearch: (q) => { finds.set(item, q); editor.refresh(); } };
    },

    /** The access point's name: what UniFi (or the HA device) calls it now, else
     * the name kept when it was placed, else its MAC. */
    name(item) {
      const info = (editor.data?.access_points || []).find((a) => a.mac === item?.mac);
      return info?.name || item?.name || item?.mac || "access point";
    },

    /** MAC -> the floor it is placed on, over the whole draft. */
    placed() {
      const out = new Map();
      for (const fl of editor.floors()) for (const ap of fl.access_points || []) if (ap.mac && !out.has(ap.mac)) out.set(ap.mac, fl.name);
      return out;
    },

    renderPicker() {
      const aps = editor.data?.access_points || [];
      const placed = this.placed();
      if (!aps.length) return html`<div class="hint">${Array.isArray(editor.data?.access_points)
        ? "The UniFi controller lists no access points."
        : "No access points to place yet. They come from Home Assistant's UniFi Network integration: add it (or wait for it to finish starting), then reload this page."}</div>`;
      const left = aps.filter((a) => !placed.has(a.mac)).length;
      const hit = optionMatcher(this.filter);
      return html`<div class="hint">
        <input type="search" placeholder="Search access points…" aria-label="Search access points" .value=${this.filter} @input=${(e) => { this.filter = e.target.value; editor.refresh(); }}>
        <select aria-label="Access point to place" @change=${(e) => { this.mac = e.target.value || null; editor.refresh(); }}>
          <option value="" ?selected=${!this.mac}>Pick an access point, then click the map…</option>
          ${aps.filter((a) => a.mac === this.mac || hit({ label: a.name, find: a.mac })).map((a) => html`<option value=${a.mac} ?selected=${this.mac === a.mac} ?disabled=${placed.has(a.mac)}>${a.name}${placed.has(a.mac) ? ` (placed${placed.get(a.mac) !== editor.floor()?.name ? ` on ${placed.get(a.mac)}` : ""})` : ""}${a.area_id && editor.hass?.areas?.[a.area_id] ? ` · ${editor.hass.areas[a.area_id].name}` : ""}</option>`)}
        </select>
        <span class="muted small">${left ? `${left} of ${aps.length} not placed yet` : `All ${aps.length} placed`}</span></div>`;
    },

    place(p) {
      const f = editor.floor(), mac = this.mac;
      if (!f || !mac) return;
      if (this.placed().has(mac)) { this.left(); return; }
      const info = (editor.data?.access_points || []).find((a) => a.mac === mac);
      editor.change(() => {
        f.access_points = f.access_points || [];
        f.access_points.push({ ap_id: `ap_${Date.now()}_${Math.random().toString(36).slice(2, 8)}`, mac, name: info?.name || mac, cords: { x: Math.round(p.x * 1000) / 1000, y: Math.round(p.y * 1000) / 1000 } });
      });
      // The picker empties again, as the Proxy tool's does: the next click on
      // the map must not drop an access point nobody picked.
      this.left();
      editor.select("ap", f.access_points.length - 1);
    },

    renderSelection(item, f) {
      const aps = editor.data?.access_points || [];
      const info = aps.find((a) => a.mac === item.mac);
      const others = new Set(editor.floors().flatMap((fl) => (fl.access_points || []).filter((a) => a !== item).map((a) => a.mac)));
      const area = info?.area_id ? editor.hass?.areas?.[info.area_id] : null;
      const fp = editor.data?.wifi?.footprints?.[item.mac];
      const floors = Object.entries(fp?.floors || {}).sort((a, b) => b[1] - a[1]);
      const total = floors.reduce((n, [, c]) => n + c, 0);
      const clients = Object.values(editor.data?.wifi?.candidates || {}).filter((c) => c.ap === item.mac).map((c) => c.name);
      return html`<div class="card">
        <h4>Wi-Fi access point</h4>
        <div class="row">${uiSelect({ label: "Access point", value: item.mac || "", style: "flex: 1",
          options: [...(info || !item.mac ? [] : [{ value: item.mac, label: `${item.name || item.mac} (not found in UniFi)` }]),
            ...aps.map((a) => ({ value: a.mac, find: a.mac, label: `${a.name}${others.has(a.mac) ? " (placed elsewhere)" : ""}` }))], ...this.find(item),
          onChange: (v) => { const a = aps.find((x) => x.mac === v); if (!a || others.has(v)) return editor.message("That access point is already on the plan"); editor.change(() => { item.mac = a.mac; item.name = a.name; }); } })}</div>
        <div class="small">${info
          ? html`${info.online ? "Online" : html`<span class="warn">Offline</span>`}${info.clients != null ? html` · ${info.clients} client${info.clients === 1 ? "" : "s"} on it now` : nothing}${area ? html` · Home Assistant area ${area.name}` : nothing}`
          : html`<span class="warn">UniFi does not list this access point any more.</span> Replaced or removed? Pick its replacement above, or delete it.`}</div>
        <div class="muted small">${item.mac}</div>
        ${clients.length ? html`<div class="small">Phones and watches on it now: ${clients.join(", ")}</div>` : nothing}
        ${floors.length && total ? html`<div class="small">Where people are when their phone is on it: ${floors.slice(0, 3).map(([n, c]) => `${n} ${Math.round((100 * c) / total)} %`).join(", ")}${floors[0][0] !== f.name && floors[0][1] / total >= 0.6 ? html` <span class="warn">- mostly ${floors[0][0]}, not ${f.name}: is it on the right floor?</span>` : nothing}</div>` : nothing}
        <div class="muted small">Nothing positions by an access point. Placed, it tells the Wi-Fi floor hint which floor and room it is on until Sextant has learned where it reaches. The signal it gives is on the Live page's Signal map.</div>
        <div class="row"><span class="grow"></span>${uiButton({ label: "Delete", kind: "danger", onClick: () => editor.remove() })}</div>
      </div>`;
    },
  };
}

builtin("tools", {
  id: "ap", order: 90, label: "Wi-Fi", icon: "mdi:wifi", kind: "ap", noun: "access point",
  tip: "Place a Wi-Fi access point: pick one UniFi knows, then click the map. Nothing positions by it - it shows where the access points are, and tells the Wi-Fi floor hint exactly which floor and room each is on",
  create,
});
