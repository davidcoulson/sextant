/**
 * Shared styles and helpers for the Sextant panel's modes.
 *
 * Plain HTML controls styled with Home Assistant's theme variables rather
 * than HA's own web components: the panel then renders identically across
 * frontend versions and the elements it needs are always defined.
 */
import { css } from "./lit.js";

export const sharedStyles = css`
  * { box-sizing: border-box; }
  h3 { margin: 0 0 8px; font-size: 14px; text-transform: uppercase; letter-spacing: 0.06em; color: var(--secondary-text-color); }
  h4 { margin: 0 0 6px; font-size: 15px; }
  .muted { color: var(--secondary-text-color); }
  .small { font-size: 12px; }
  .card { background: var(--card-background-color); border-radius: var(--ha-card-border-radius, 12px); box-shadow: var(--ha-card-box-shadow, 0 1px 4px rgba(0,0,0,0.15)); padding: 12px 14px; margin: 0 0 12px; }
  .row { display: flex; flex-wrap: wrap; gap: 8px; align-items: center; }
  .grow { flex: 1; min-width: 0; }
  button, .btn { font: inherit; padding: 6px 12px; border-radius: 8px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); cursor: pointer; }
  button:hover { border-color: var(--primary-color); }
  button:disabled { opacity: 0.5; cursor: default; }
  button.primary { background: var(--primary-color); border-color: var(--primary-color); color: var(--text-primary-color, #fff); }
  button.danger { border-color: var(--error-color, #b00020); color: var(--error-color, #b00020); }
  button.ghost { background: transparent; }
  button.icon { padding: 4px 6px; line-height: 0; }
  input[type="text"], input[type="number"], input[type="search"], select, textarea { font: inherit; padding: 6px 8px; border-radius: 6px; border: 1px solid var(--divider-color); background: var(--card-background-color); color: var(--primary-text-color); min-width: 0; }
  input[type="number"] { width: 90px; }
  textarea { width: 100%; min-height: 80px; font-family: ui-monospace, monospace; font-size: 12px; }
  label.field { display: flex; flex-direction: column; gap: 4px; font-size: 12px; color: var(--secondary-text-color); }
  label.field > * { color: var(--primary-text-color); font-size: 14px; }
  label.inline { display: inline-flex; align-items: center; gap: 6px; }
  table { border-collapse: collapse; width: 100%; font-size: 13px; }
  th, td { text-align: left; padding: 6px 8px; border-bottom: 1px solid var(--divider-color); vertical-align: middle; }
  th { font-weight: 600; color: var(--secondary-text-color); font-size: 12px; }
  td.num, th.num { text-align: right; font-variant-numeric: tabular-nums; }
  .wrap { overflow-x: auto; }
  .pill { display: inline-block; padding: 1px 8px; border-radius: 999px; font-size: 11px; font-weight: 600; background: var(--secondary-background-color); }
  .pill.quiet { background: rgba(224,165,74,0.22); color: var(--warning-color, #9a5b00); }
  /* A switch and its label as one bordered chip, so it is obvious which word each switch belongs to. */
  .chips { display: flex; flex-wrap: wrap; gap: 6px; align-items: center; }
  .chips > ha-formfield, .chips > label.inline { border: 1px solid var(--divider-color); border-radius: 999px; padding: 0 12px 0 2px; }
  .chips > label.inline { padding: 4px 12px 4px 8px; }
  /* ⋮ overflow menu (uiMenu): the rare actions live here instead of each
     taking a button of its own down the side of a card. */
  details.more { margin-top: 6px; }
  details.more > summary { cursor: pointer; padding: 6px 0; font-size: 13px; color: var(--secondary-text-color); }
  details.menu { position: relative; }
  details.menu > summary { list-style: none; display: inline-flex; align-items: center; justify-content: center; width: 32px; height: 32px; border: 0; border-radius: 8px; background: transparent; color: var(--secondary-text-color); cursor: pointer; }
  details.menu > summary::-webkit-details-marker, details.menu > summary::marker { display: none; content: ""; }
  details.menu > summary:hover { background: var(--secondary-background-color, rgba(0,0,0,0.06)); color: var(--primary-text-color); }
  details.menu .menu-items { max-height: 60vh; overflow-y: auto; position: absolute; right: 0; top: 36px; z-index: 5; min-width: 210px; padding: 4px; border-radius: 10px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 4px 14px rgba(0,0,0,0.3)); display: flex; flex-direction: column; }
  details.menu .menu-item { display: flex; align-items: center; gap: 10px; width: 100%; padding: 8px 10px; border: 0; border-radius: 6px; background: transparent; text-align: left; font: inherit; color: var(--primary-text-color); cursor: pointer; }
  details.menu .menu-item:hover:not([disabled]) { background: var(--secondary-background-color, rgba(0,0,0,0.06)); }
  details.menu .menu-item[disabled] { opacity: 0.45; cursor: default; }
  details.menu .menu-item.danger { color: var(--error-color, #b00020); }
  details.menu .menu-item ha-icon { --mdc-icon-size: 20px; }
  details.menu hr { width: 100%; border: 0; border-top: 1px solid var(--divider-color); margin: 4px 0; }
  button.iconbtn { padding: 6px; line-height: 0; border-radius: 50%; border: 0; background: transparent; color: var(--secondary-text-color); cursor: pointer; }
  button.iconbtn:hover:not([disabled]) { background: var(--secondary-background-color, rgba(0,0,0,0.06)); color: var(--primary-text-color); }
  button.iconbtn.on { background: var(--primary-text-color); color: var(--card-background-color); }
  button.iconbtn[disabled] { opacity: 0.4; cursor: default; }
  button.iconbtn ha-icon { --mdc-icon-size: 22px; }
  @media (pointer: coarse) { button.iconbtn { min-width: 40px; min-height: 40px; } }
  /* The boxed kind, for a row of controls in a card (turn this way, nudge that
     way): the Edit toolbar's rounded squares, with an outline so they read as
     buttons away from the toolbar's own panel. */
  button.iconbtn.box { display: inline-flex; align-items: center; justify-content: center; width: 36px; height: 36px; padding: 0; border-radius: 8px;
    border: 1px solid var(--divider-color, rgba(127,127,127,0.35)); color: var(--primary-text-color); }
  button.iconbtn.box ha-icon { --mdc-icon-size: 20px; }
  button.iconbtn.box.on { background: var(--primary-text-color); color: var(--card-background-color); border-color: var(--primary-text-color); }
  button.iconbtn:focus-visible { outline: 2px solid var(--primary-color, #03a9f4); outline-offset: 1px; }
  .iconrow { display: flex; flex-wrap: wrap; align-items: center; gap: 4px; margin: 4px 0 8px; }
  .iconrow .gap { width: 10px; }
  .iconbar { display: flex; align-items: center; gap: 2px; }
  .segctl-wrap { display: inline-flex; align-items: center; gap: 8px; }
  .segctl { display: inline-flex; border: 1px solid var(--divider-color); border-radius: 999px; overflow: hidden; }
  .segctl button { border: 0; background: transparent; padding: 4px 11px; font: inherit; font-size: 12px; color: var(--secondary-text-color); cursor: pointer; }
  .segctl button + button { border-left: 1px solid var(--divider-color); }
  .segctl button:hover:not([disabled]) { color: var(--primary-text-color); }
  .segctl button.on { background: var(--primary-text-color); color: var(--card-background-color); font-weight: 600; }
  .segctl button[disabled] { opacity: 0.4; cursor: default; }
  .pill.ok { background: rgba(44,110,73,0.18); color: var(--success-color, #2c6e49); }
  .pill.warn { background: rgba(224,165,74,0.22); color: var(--warning-color, #9a5b00); }
  .pill.bad { background: rgba(217,83,79,0.18); color: var(--error-color, #b00020); }
  .empty { padding: 24px; color: var(--secondary-text-color); text-align: center; }
  .page { padding: 12px 16px; overflow: auto; }
  .cols { display: grid; grid-template-columns: repeat(auto-fit, minmax(340px, 1fr)); gap: 12px; align-items: start; }
  code { font-family: ui-monospace, monospace; font-size: 12px; }
  .toasts { position: fixed; left: 50%; bottom: 24px; transform: translateX(-50%); z-index: 10; display: flex; flex-direction: column; gap: 6px; align-items: center; max-width: calc(100vw - 24px); pointer-events: none; }
  .toast { background: var(--primary-text-color); color: var(--primary-background-color); padding: 8px 14px; border-radius: 8px; font-size: 13px; box-shadow: 0 2px 8px rgba(0,0,0,0.3); }
  /* A wide table on a phone: the leading column (almost always the row's
     identity - a proxy, a thing, a device) stays put while the rest
     scrolls under it, and a fading edge says there is more to see. Pure
     CSS, no markup changes, so every .wrap table in the panel gets this. */
  @media (max-width: 720px) {
    .wrap { position: relative; background: linear-gradient(to right, var(--card-background-color) 30%, rgba(0,0,0,0)), linear-gradient(to right, rgba(0,0,0,0), var(--card-background-color) 70%) 100% 0; background-repeat: no-repeat; background-size: 20px 100%, 20px 100%; background-attachment: local, scroll; }
    .wrap table { border-collapse: separate; border-spacing: 0; }
    .wrap th:first-child, .wrap td:first-child { position: sticky; left: 0; background: var(--card-background-color); box-shadow: 2px 0 4px -2px rgba(0,0,0,0.2); }
    /* A grid item is as wide as its widest table unless told otherwise. */
    .cols > * { min-width: 0; }
  }
  @media (pointer: coarse) {
    details:not(.menu) > summary { padding: 8px 0; }
    input[type="checkbox"], input[type="radio"] { width: 18px; height: 18px; }
  }
`;

export function fmtAge(seconds) {
  if (seconds == null || !isFinite(seconds)) return "—";
  const s = Math.max(0, Math.round(seconds));
  if (s < 60) return `${s}s`;
  if (s < 3600) return `${Math.floor(s / 60)}m ${s % 60}s`;
  if (s < 86400) return `${Math.floor(s / 3600)}h ${Math.floor((s % 3600) / 60)}m`;
  return `${Math.floor(s / 86400)}d ${Math.floor((s % 86400) / 3600)}h`;
}

export function fmtNum(value, digits = 2) {
  if (value == null || !isFinite(value)) return "—";
  return Number(value).toFixed(digits);
}

/** Short messages at the bottom of the host element's shadow root. They stack
 * (at most three; the oldest goes first) inside one polite live region. */
export function toast(host, message, ms = 3500) {
  const root = host.renderRoot || host.shadowRoot || host;
  let box = root.querySelector(".toasts");
  if (!box) {
    box = document.createElement("div");
    box.className = "toasts";
    box.setAttribute("role", "status");
    box.setAttribute("aria-live", "polite");
    root.appendChild(box);
  }
  const el = document.createElement("div");
  el.className = "toast";
  el.textContent = message;
  box.appendChild(el);
  while (box.children.length > 3) box.firstElementChild.remove();
  setTimeout(() => { el.remove(); if (!box.children.length) box.remove(); }, ms);
}

/** hass.callWS with the error surfaced as a toast; resolves to null on failure. */
export async function callWS(host, hass, message) {
  try {
    return await hass.callWS(message);
  } catch (e) {
    toast(host, e?.message || String(e), 6000);
    return null;
  }
}

/** An in-page yes/no dialog. Resolves true on OK, false on Cancel, Escape or a
 * click outside. An optional input is focused first; otherwise the confirm
 * button is focused. Focus returns to where it was when the dialog closes. */
export function confirmAsync(text, { ok = "OK", cancel = "Cancel", danger = false, input = null } = {}) {
  return new Promise((resolve) => {
    const prev = document.activeElement;
    const overlay = document.createElement("div");
    overlay.style.cssText = "position:fixed;inset:0;z-index:1000;display:flex;align-items:center;justify-content:center;background:rgba(0,0,0,0.5);padding:16px";
    const box = document.createElement("div");
    box.setAttribute("role", "alertdialog");
    box.setAttribute("aria-modal", "true");
    box.setAttribute("aria-label", input ? text : "Confirm");
    box.style.cssText = "background:var(--card-background-color,#fff);color:var(--primary-text-color,#000);border-radius:var(--ha-card-border-radius,12px);padding:16px 18px;max-width:480px;width:100%;max-height:80vh;overflow:auto;box-shadow:0 8px 28px rgba(0,0,0,0.4);font:inherit";
    const msg = document.createElement("div");
    msg.style.cssText = "white-space:pre-wrap;font-size:14px;margin-bottom:14px";
    msg.textContent = text;
    const row = document.createElement("div");
    row.style.cssText = "display:flex;gap:8px;justify-content:flex-end";
    const mk = (label, primary) => {
      const b = document.createElement("button");
      b.type = "button";
      b.textContent = label;
      const col = danger && primary ? "var(--error-color,#b00020)" : "var(--primary-color,#03a9f4)";
      b.style.cssText = `font:inherit;padding:6px 14px;border-radius:8px;cursor:pointer;border:1px solid ${primary ? col : "var(--divider-color,#888)"};background:${primary ? col : "transparent"};color:${primary ? "var(--text-primary-color,#fff)" : "var(--primary-text-color,#000)"}`;
      return b;
    };
    const cancelBtn = mk(cancel, false), okBtn = mk(ok, true);
    row.append(cancelBtn, okBtn);
    box.append(msg, ...(input ? [input] : []), row);
    overlay.appendChild(box);
    let done = false;
    const finish = (v) => {
      if (done) return;
      done = true;
      document.removeEventListener("keydown", onKey, { capture: true });
      overlay.remove();
      try { prev?.focus?.(); } catch { /* element gone */ }
      resolve(v);
    };
    const accept = () => { if (!input || input.reportValidity()) finish(true); };
    function onKey(e) {
      if (e.key === "Escape") { e.preventDefault(); e.stopPropagation(); finish(false); }
      else if (e.key === "Enter" && e.target === input && !e.isComposing) { e.preventDefault(); accept(); }
      else if (e.key === "Tab") {
        const controls = input ? [input, cancelBtn, okBtn] : [cancelBtn, okBtn];
        e.preventDefault();
        controls[(controls.indexOf(document.activeElement) + (e.shiftKey ? -1 : 1) + controls.length) % controls.length].focus();
      }
    }
    okBtn.addEventListener("click", accept);
    cancelBtn.addEventListener("click", () => finish(false));
    overlay.addEventListener("click", (e) => { if (e.target === overlay) finish(false); });
    document.addEventListener("keydown", onKey, { capture: true });
    document.body.appendChild(overlay);
    (input || okBtn).focus();
    input?.select();
  });
}

export function slugLabel(slug) {
  return String(slug || "").replace(/^private_ble_device_/, "").replace(/^private_ble_/, "").replace(/_/g, " ");
}

// --- Home Assistant's own widgets --------------------------------------------
//
// The panel renders with HA's form elements (ha-textfield, ha-select,
// ha-switch, ha-button) so it looks like Settings. They are part of HA's
// frontend, not ours; ensureHaComponents() pulls the editor bundle that
// defines them, and each helper falls back to a plain element when one is
// missing, so the panel never renders an inert unknown tag.
import { html, nothing } from "./lit.js";
import { distanceColour } from "./sextant-map.js";
import { scaleBar } from "./sextant-geo.js";
import { optionMatcher } from "./sextant-find.js";

let _haReady = null;
export function ensureHaComponents() {
  if (_haReady) return _haReady;
  _haReady = (async () => {
    try {
      if (!(customElements.get("ha-input") || customElements.get("ha-textfield")) || !customElements.get("ha-select") || !customElements.get("ha-switch")) {
        const helpers = await window.loadCardHelpers?.();
        // Creating an entities-card editor loads the shared form elements.
        const card = helpers?.createCardElement?.({ type: "entities", entities: [] });
        await card?.constructor?.getConfigElement?.();
      }
      await Promise.race([
        Promise.all(["ha-select", "ha-switch", "ha-formfield", "ha-button"].map((t) => customElements.whenDefined(t))),
        new Promise((r) => setTimeout(r, 2500)),
      ]);
    } catch { /* fall back to plain elements */ }
    return { textfield: !!(customElements.get("ha-input") || customElements.get("ha-textfield")), select: !!customElements.get("ha-select"),
             switch: !!customElements.get("ha-switch") && !!customElements.get("ha-formfield"), button: !!customElements.get("ha-button") || !!customElements.get("mwc-button") };
  })();
  return _haReady;
}

const has = (tag) => !!customElements.get(tag);

/** Text or number field. HA 2026.3+ ships ha-input (a Web Awesome input);
 *  older frontends ship ha-textfield; both emit a composed change event. */
export function uiField({ label, value, type = "text", step, min, max, placeholder, onChange, onInput, disabled = false, style = "", suffix }) {
  const v = value == null ? "" : String(value);
  const typed = (e) => onInput?.(e.target.value);
  if (has("ha-input")) {
    return html`<ha-input .label=${label ?? ""} .value=${v} .type=${type} .step=${step ?? nothing} .min=${min ?? nothing} .max=${max ?? nothing}
        .placeholder=${placeholder ?? ""} ?disabled=${disabled} style=${style} withoutSpinButtons
        @change=${(e) => onChange?.(e.target.value)} @input=${typed}></ha-input>`;
  }
  if (has("ha-textfield")) {
    return html`<ha-textfield .label=${label ?? ""} .value=${v} .type=${type} .step=${step ?? nothing} .min=${min ?? nothing} .max=${max ?? nothing}
        .placeholder=${placeholder ?? ""} .suffix=${suffix ?? nothing} ?disabled=${disabled} style=${style}
        @change=${(e) => onChange?.(e.target.value)} @input=${typed}></ha-textfield>`;
  }
  return html`<label class="field" style=${style}>${label ?? ""}<input type=${type} step=${step ?? nothing} min=${min ?? nothing} max=${max ?? nothing}
        placeholder=${placeholder ?? ""} .value=${v} ?disabled=${disabled} @change=${(e) => onChange?.(e.target.value)} @input=${typed}></label>`;
}

/** Dropdown. options: [{value, label, disabled?, find?}]. With `onSearch` it
 *  gets a Find box in front that narrows the list to options matching `search`
 *  (see optionMatcher); the empty choice and the current one always stay. */
export function uiSelect({ label, value, options, onChange, disabled = false, style = "", search, onSearch }) {
  const v = value == null ? "" : String(value);
  if (onSearch) {
    const hit = optionMatcher(search);
    const shown = options.filter((o) => String(o.value) === "" || String(o.value) === v || hit(o));
    return html`${uiField({ label: "Find", type: "search", value: search, placeholder: "name or MAC", onInput: onSearch, disabled, style: "width: 130px" })}${uiSelect({ label, value, options: shown, onChange, disabled, style })}`;
  }
  const Sel = customElements.get("ha-select");
  const opts = options.map((o) => ({ value: String(o.value), label: o.label, disabled: !!o.disabled }));
  const fire = (e) => { const nv = e.detail?.value ?? e.target?.value; if (nv != null && String(nv) !== v) onChange?.(String(nv)); };
  if (Sel && Sel.elementProperties?.has?.("options")) {
    // HA 2026.3+: options are a property; a choice arrives as `selected` (detail.value) on 2026.9,
    // as value-changed on earlier builds. Listen for all of them; `fire` ignores a repeat of the current value.
    return html`<ha-select .label=${label ?? ""} .value=${v} .options=${opts} ?disabled=${disabled} style=${style}
        @selected=${fire} @value-changed=${fire} @change=${fire} @closed=${(e) => e.stopPropagation()}></ha-select>`;
  }
  if (Sel && has("mwc-list-item")) {
    return html`<ha-select .label=${label ?? ""} .value=${v} ?disabled=${disabled} style=${style} naturalMenuWidth fixedMenuPosition
        @selected=${(e) => { const nv = e.target.value; if (nv !== v) onChange?.(nv); }} @closed=${(e) => e.stopPropagation()}>
      ${options.map((o) => html`<mwc-list-item .value=${String(o.value)} ?disabled=${!!o.disabled}>${o.label}</mwc-list-item>`)}
    </ha-select>`;
  }
  return html`<label class="field" style=${style}>${label ?? ""}<select ?disabled=${disabled} @change=${(e) => onChange?.(e.target.value)}>
      ${options.map((o) => html`<option value=${String(o.value)} ?selected=${String(o.value) === v} ?disabled=${!!o.disabled}>${o.label}</option>`)}</select></label>`;
}

/** On/off toggle with a label. */
export function uiSwitch({ label, checked, onChange, disabled = false }) {
  if (has("ha-switch") && has("ha-formfield")) {
    return html`<ha-formfield .label=${label ?? ""}><ha-switch .checked=${!!checked} ?disabled=${disabled} @change=${(e) => onChange?.(e.target.checked)}></ha-switch></ha-formfield>`;
  }
  return html`<label class="inline"><input type="checkbox" .checked=${!!checked} ?disabled=${disabled} @change=${(e) => onChange?.(e.target.checked)}> ${label ?? ""}</label>`;
}

/** Button. kind: "primary" | "outline" | "text" | "danger" */
/** An overflow menu behind a ⋮ button: occasional actions that do not earn a
 * permanent button each. `items` are {label, onClick, icon?, title?, danger?,
 * disabled?} or {divider: true}. Built on <details> so it opens, closes and
 * takes focus without a click-outside listener. */
/** Expert mode: the solver's own knobs and read-outs, which most installs never need. Kept per browser. */
export function expertMode() { try { return localStorage.getItem("sextant.expert") === "1"; } catch { return false; } }
export function setExpertMode(on) { try { localStorage.setItem("sextant.expert", on ? "1" : "0"); } catch { /* private mode */ } }

export function uiMenu({ items, label = "More actions", icon = "mdi:dots-vertical" }) {
  // Opening one menu closes the others beside it, so two never overlap.
  return html`<details class="menu" @toggle=${(e) => { const d = e.currentTarget; if (d.open) d.getRootNode().querySelectorAll("details.menu[open]").forEach((o) => { if (o !== d) o.open = false; }); }}>
    <summary title=${label} aria-label=${label} role="button"><ha-icon icon=${icon}></ha-icon></summary>
    <div class="menu-items" @click=${(e) => { const d = e.currentTarget.parentElement; if (d) d.open = false; }}>
      ${(items || []).map((it) => it.divider
        ? html`<hr>`
        : html`<button class=${it.danger ? "menu-item danger" : "menu-item"} ?disabled=${it.disabled}
            title=${it.title ?? nothing} @click=${it.onClick}>
            ${it.icon ? html`<ha-icon icon=${it.icon}></ha-icon>` : nothing}<span>${it.label}</span></button>`)}
    </div>
  </details>`;
}

/** An action as an icon with a tooltip: for a row of actions on a card where
 * three pill buttons took a third of a phone screen. `title` is both the
 * tooltip and the accessible name, so it must say what the action does.
 * `active` marks a mode that is switched on (a marking in progress). */
export function uiIconButton({ icon, title, onClick, disabled = false, active = false, box = false }) {
  return html`<button class="iconbtn ${box ? "box" : ""} ${active ? "on" : ""}" ?disabled=${disabled} title=${title} aria-label=${title} aria-pressed=${active ? "true" : nothing} @click=${onClick}><ha-icon icon=${icon}></ha-icon></button>`;
}

/** A row of short choices, one of them on - Off · 6h · 24h · 7d - in the
 * space a dropdown's closed state takes, with every choice visible. Colours
 * come from the text colour inverted, the same as the floor tabs, so the
 * picked one reads on any theme without being a blue pill. */
export function uiSegmented({ label, value, options, onChange, disabled = false }) {
  return html`<span class="segctl-wrap">${label ? html`<span class="muted small">${label}</span>` : nothing}<span class="segctl" role="radiogroup" aria-label=${label ?? nothing}>
    ${options.map((o) => html`<button role="radio" class=${String(o.value) === String(value) ? "on" : ""} aria-checked=${String(o.value) === String(value)} ?disabled=${disabled} title=${o.title ?? nothing} @click=${() => onChange(o.value)}>${o.label}</button>`)}
  </span></span>`;
}

/** Home Assistant's own button in the look `kind` asks for. Since 2025.8 its
 * ha-button is a different element: it takes `appearance` (accent = filled,
 * outlined, plain) and `variant` (danger), puts an icon in the "start" slot,
 * and ignores the old raised/outlined flags - so every Sextant button had
 * become a filled blue pill, a "Cancel" as loud as the "Save" beside it. */
const NEW_HA_BUTTON = () => "appearance" in (customElements.get("ha-button")?.prototype || {});
const APPEARANCE = { primary: "accent", outline: "outlined", text: "plain", danger: "outlined" };

export function uiButton({ label, onClick, kind = "outline", disabled = false, icon, title }) {
  if (has("ha-button") && NEW_HA_BUTTON()) {
    return html`<ha-button appearance=${APPEARANCE[kind] || "outlined"} variant=${kind === "danger" ? "danger" : "brand"} size="small"
                           ?disabled=${disabled} title=${title ?? nothing} @click=${onClick}>${icon ? html`<ha-icon slot="start" icon=${icon}></ha-icon>` : nothing}${label}</ha-button>`;
  }
  if (has("ha-button") || has("mwc-button")) {
    const tag = has("ha-button") ? "ha-button" : "mwc-button";
    const raised = kind === "primary", outlined = kind === "outline" || kind === "danger";
    const cls = kind === "danger" ? "danger" : "";
    return tag === "ha-button"
      ? html`<ha-button ?raised=${raised} ?outlined=${outlined} ?disabled=${disabled} class=${cls} title=${title ?? nothing} @click=${onClick}>${icon ? html`<ha-icon slot="icon" icon=${icon}></ha-icon>` : nothing}${label}</ha-button>`
      : html`<mwc-button ?raised=${raised} ?outlined=${outlined} ?disabled=${disabled} class=${cls} title=${title ?? nothing} @click=${onClick}>${icon ? html`<ha-icon slot="icon" icon=${icon}></ha-icon>` : nothing}${label}</mwc-button>`;
  }
  return html`<button class=${kind === "primary" ? "primary" : kind === "danger" ? "danger" : kind === "text" ? "ghost" : ""} ?disabled=${disabled} title=${title ?? nothing} @click=${onClick}>${label}</button>`;
}

export const widgetStyles = css`
  ha-textfield { --mdc-text-field-fill-color: var(--card-background-color); min-width: 120px; }
  ha-textfield.narrow { width: 110px; }
  ha-select { min-width: 160px; }
  ha-button.danger, mwc-button.danger { --mdc-theme-primary: var(--error-color, #b00020); }
  ha-formfield { --mdc-typography-body2-font-size: 13px; }
`;

/** Floors top-down by their storey `level` (1 = the floor above ground, 0 = ground, -1 = basement); ties keep file order. */
// Kept in its own module so it can be tested without a DOM - the same reason
// the pronoun helpers live in sextant-pronouns.js.
export { sortFloors } from "./sextant-floors.js";

// --- Units and names ------------------------------------------------------------

/** True when Home Assistant's unit system is imperial (miles). Distances are metres inside Sextant. */
export function isImperial(hass) { return (hass?.config?.unit_system?.length || "km") === "mi"; }
export function lenUnit(hass) { return isImperial(hass) ? "ft" : "m"; }
/** Metres as the user's unit: "3.2 m", "10.5 ft", or inches under a foot. */
export function fmtLen(metres, hass, digits = 1) {
  if (metres == null || !isFinite(metres)) return "—";
  if (!isImperial(hass)) return `${Number(metres).toFixed(digits)} m`;
  const ft = metres * 3.28084;
  if (ft < 2) return `${Math.round(ft * 12)} in`;      // under two feet reads better in inches
  if (ft >= 5) return `${Math.round(ft)} ft`;          // past five feet a decimal is noise
  return `${ft.toFixed(digits)} ft`;
}
/** A distance across town: "350 m", "8.7 km", "24 km", or feet then miles when imperial. */
export function fmtDistance(metres, hass) {
  if (metres == null || !isFinite(metres)) return "—";
  const imp = isImperial(hass), big = imp ? metres / 1609.344 : metres / 1000;
  if (big < (imp ? 0.1 : 1)) return imp ? `${Math.round(metres * 3.28084)} ft` : `${Math.round(metres)} m`;
  return `${big < 10 ? big.toFixed(1) : Math.round(big)} ${imp ? "mi" : "km"}`;
}
/** Metres per second as the user's unit: "0.42 m/s", or mph when imperial.
 *  Miles per hour rather than feet per second: nobody has a feel for 4.6 ft/s,
 *  everybody has one for 3 mph. Two decimals under 1 mph, where a dog shifting
 *  on a landing and a person crossing a room are a tenth of a mile apart. */
export function fmtSpeed(mps, hass) {
  if (mps == null || !isFinite(mps)) return "—";
  if (!isImperial(hass)) return `${Number(mps).toFixed(2)} m/s`;
  const mph = mps * 2.236936;
  return `${mph.toFixed(mph < 1 ? 2 : 1)} mph`;
}
/** Metres -> the number shown in an input field (feet when imperial), and back. */
export function toDisplayLen(metres, hass) { return metres == null || metres === "" ? "" : isImperial(hass) ? Math.round(metres * 3.28084 * 100) / 100 : metres; }
export function fromDisplayLen(value, hass) { if (value === "" || value == null) return null; const n = Number(value); return isImperial(hass) ? Math.round((n / 3.28084) * 1000) / 1000 : n; }
/** px per metre shown as px per foot when imperial. */
export function fmtScale(pxPerM, hass) { if (!pxPerM) return "no scale"; return isImperial(hass) ? `${fmtNum(pxPerM * 0.3048, 1)} px/ft` : `${fmtNum(pxPerM, 1)} px/m`; }

/** A thing's display name: the device name Bermuda / Home Assistant knows, else the slug tidied up. */
export function thingName(data, ent) {
  const known = data?.names?.[ent];
  if (known) return known;
  return slugLabel(ent).replace(/\b\w/g, (c) => c.toUpperCase());
}
/** A proxy's display name from the scanner directory (by address or slug), else the slug. */
export function proxyName(data, slugOrAddress) {
  const scanners = data?.scanners || {};
  // Bermuda appends " (aa:bb:cc:dd:ee:ff)" when two devices share a name; the address is not part of the name.
  const tidy = (n) => String(n).replace(/\s*\([0-9a-f]{2}(:[0-9a-f]{2}){5}\)\s*$/i, "");
  if (scanners[slugOrAddress]?.name) return tidy(scanners[slugOrAddress].name);
  for (const info of Object.values(scanners)) if (info.slug === slugOrAddress && info.name) return tidy(info.name);
  return slugOrAddress;
}

/** Thing classes: what a thing is, drawn as that icon on the map. */
export const THING_CLASSES = [
  ["", "No class (initials)", null],
  ["person", "Person", "mdi:account"],
  ["man", "Man", "mdi:face-man"],
  ["woman", "Woman", "mdi:face-woman"],
  ["child", "Child", "mdi:human-child"],
  ["paw", "Pet", "mdi:paw"],
  ["dog", "Dog", "mdi:dog"],
  ["cat", "Cat", "mdi:cat"],
  ["phone", "Phone", "mdi:cellphone"],
  ["watch", "Watch", "mdi:watch"],
  ["headphones", "Headphones", "mdi:headphones"],   // AirPods, earbuds and their case
  ["tablet", "Tablet", "mdi:tablet"],
  ["laptop", "Laptop", "mdi:laptop"],
  ["keys", "Keys", "mdi:key-chain-variant"],
  ["wallet", "Wallet", "mdi:wallet"],
  ["bag", "Bag", "mdi:bag-personal"],
  ["backpack", "Backpack", "mdi:bag-personal-outline"],
  ["purse", "Purse", "mdi:purse"],
  ["luggage", "Luggage", "mdi:bag-suitcase"],
  ["tag", "Tag / Tile", "mdi:tag"],
  ["car", "Car", "mdi:car"],
  ["bike", "Bike", "mdi:bike"],
  ["robot", "Robot vacuum", "mdi:robot-vacuum"],
];
export function classIcon(cls) { return (THING_CLASSES.find(([k]) => k === cls) || [])[2] || null; }

export { PRONOUNS, pronounKey, pronounsFor } from "./sextant-pronouns.js";

/** Classes that stand for a family rather than one kind of thing: a spot that
 * takes a Person takes a man, a woman or a child too (see CLASS_FAMILIES in
 * __init__.py, which decides it). */
export const CLASS_FAMILIES = {
  person: ["man", "woman", "child"],
  paw: ["dog", "cat"],
  bag: ["backpack", "purse", "luggage"],
};

/** The corner of a map under its plan (bottom-left): the scale bar, with the
 * signal-lines legend above it when it shows. ``.lifted`` clears the history
 * scrubber. */
export const mapOverlayStyles = css`
  .mapcorner { position: absolute; left: 10px; bottom: 10px; z-index: 2; display: flex; flex-direction: column; align-items: flex-start; gap: 6px; pointer-events: none; }
  .mapcorner.lifted { bottom: 62px; }
  .mapcorner > * { pointer-events: auto; }
  .scalebar, .siglegend, .noscale { display: flex; align-items: center; gap: 6px; padding: 4px 8px; border-radius: 8px; background: var(--card-background-color); box-shadow: var(--ha-card-box-shadow, 0 2px 6px rgba(0,0,0,0.25)); font-size: 11px; color: var(--primary-text-color); font-variant-numeric: tabular-nums; }
  .scalebar { flex-direction: column; align-items: flex-start; gap: 2px; }
  .scalebar .line { height: 5px; border: 2px solid currentColor; border-top: 0; box-sizing: border-box; }
  .noscale { border: 0; font: inherit; font-size: 11px; cursor: pointer; --mdc-icon-size: 14px; }
  .noscale[disabled] { cursor: default; }
  .noscale:not([disabled]):hover { color: var(--primary-color); }
  .siglegend i.ramp { width: 90px; height: 8px; border-radius: 4px; }
  .siglegend .wifi { display: inline-block; width: 18px; border-top: 2px dashed #4f5bd5; }
`;

/** The scale bar for a floor at the current zoom (``k`` screen px per plan
 * px; ``scale`` plan px per metre), or, on a floor with no scale, a chip that
 * says so - a button when ``onNoScale`` is given (it leads to the Scale tool). */
export function renderScaleBar(scale, k, imperial, onNoScale, noScaleTitle) {
  if (!(scale > 0)) {
    return html`<button class="noscale" title=${noScaleTitle || "This floor has no scale yet"} ?disabled=${!onNoScale}
      @click=${() => onNoScale?.()}><ha-icon icon="mdi:ruler"></ha-icon>No scale</button>`;
  }
  const bar = scaleBar(scale * (k || 1), imperial);
  if (!bar) return nothing;
  return html`<div class="scalebar" role="img" aria-label=${`Scale: ${bar.label}`}><span>${bar.label}</span><span class="line" style=${`width:${bar.width}px`}></span></div>`;
}

/** What the signal lines' colours mean: close (green) to ten metres and
 * further (red), and the dashed Wi-Fi line. */
export function signalLegend(imperial = false) {
  const ramp = [10, 7.5, 5, 2.5, 1].map((m) => distanceColour(m)).join(", ");
  return html`<div class="siglegend" title="Signal lines: how far each proxy reads the selected thing. Thicker lines count for more in the position">
    <span>${imperial ? "33 ft+" : "10 m+"}</span><i class="ramp" style=${`background: linear-gradient(90deg, ${ramp})`}></i><span>near</span>
    <span class="wifi" aria-hidden="true"></span><span>Wi-Fi</span>
  </div>`;
}

/** Home Assistant's own colour list (what its colour pickers offer), each by
 * the theme variable that defines it, with HA's default as the fallback. A
 * room or spot stores the resolved #rrggbb, as the layout holds plain colours. */
export const HA_COLOURS = [
  ["red", "Red", "--red-color", "#f44336"], ["pink", "Pink", "--pink-color", "#e91e63"],
  ["purple", "Purple", "--purple-color", "#926bc7"], ["deep-purple", "Deep purple", "--deep-purple-color", "#6e41ab"],
  ["indigo", "Indigo", "--indigo-color", "#3f51b5"], ["blue", "Blue", "--blue-color", "#2196f3"],
  ["light-blue", "Light blue", "--light-blue-color", "#03a9f4"], ["cyan", "Cyan", "--cyan-color", "#00bcd4"],
  ["teal", "Teal", "--teal-color", "#009688"], ["green", "Green", "--green-color", "#4caf50"],
  ["light-green", "Light green", "--light-green-color", "#8bc34a"], ["lime", "Lime", "--lime-color", "#cddc39"],
  ["yellow", "Yellow", "--yellow-color", "#ffeb3b"], ["amber", "Amber", "--amber-color", "#ffc107"],
  ["orange", "Orange", "--orange-color", "#ff9800"], ["deep-orange", "Deep orange", "--deep-orange-color", "#ff6f22"],
  ["brown", "Brown", "--brown-color", "#795548"], ["grey", "Grey", "--grey-color", "#9e9e9e"],
  ["blue-grey", "Blue grey", "--blue-grey-color", "#607d8b"],
];

/** One of HA_COLOURS as #rrggbb under the current theme (``el`` is any
 * element inside the panel, for its computed style). */
export function haColourValue(el, key) {
  const c = HA_COLOURS.find(([k]) => k === key);
  if (!c) return null;
  let v = "";
  try { v = getComputedStyle(el).getPropertyValue(c[2]).trim(); } catch { /* not in a document */ }
  return /^#[0-9a-f]{6}$/i.test(v) ? v.toLowerCase() : c[3];
}

/** A colour field: Home Assistant's named colours, "Automatic" (when
 * ``auto`` names what that means), and "Custom" with the browser's picker.
 * ``custom`` keeps Custom chosen even while the colour equals a named one
 * (the host remembers the choice and gets it back through ``onCustom``). */
export function uiColour({ host, label = "Colour", value, onChange, auto = null, autoSwatch = null, customHex = "#2a9d8f", custom = false, onCustom = null }) {
  const current = value ? String(value).toLowerCase() : "";
  const named = HA_COLOURS.find(([k]) => haColourValue(host, k) === current);
  const choice = custom && current ? "custom" : !current ? (auto ? "auto" : "custom") : named ? named[0] : "custom";
  const options = [...(auto ? [{ value: "auto", label: auto }] : []), ...HA_COLOURS.map(([k, l]) => ({ value: k, label: l })), { value: "custom", label: "Custom…" }];
  const swatch = current || (auto ? autoSwatch || "transparent" : customHex);
  return html`<span class="colourfield">
    <i class="swatch" style=${`background:${swatch}`} aria-hidden="true"></i>
    ${uiSelect({ label, value: choice, options, onChange: (v) => {
      onCustom?.(v === "custom");
      if (v === "auto") onChange(null);
      else if (v === "custom") onChange(current || customHex);
      else onChange(haColourValue(host, v));
    } })}
    ${choice === "custom" ? html`<input type="color" title="Pick any colour" aria-label="Custom colour" .value=${/^#[0-9a-f]{6}$/i.test(current) ? current : customHex}
      @change=${(e) => onChange(e.target.value)}>` : nothing}
  </span>`;
}

/** The map file for a floor, matched loosely on its name; null when none. */
// rev: the floor's map_sha (set by an import), so a replaced plan under the same file name is fetched anew.
export function mapUrlFor(floorName, maps, rev) {
  if (!floorName || !maps) return null;
  const norm = (s) => String(s).toLowerCase().replace(/\.[a-z0-9]+$/, "").replace(/[\s_-]+/g, "");
  const want = norm(floorName);
  const hit = maps.find((m) => norm(m) === want) || maps.find((m) => norm(m).startsWith(want));
  return hit ? `/api/sextant/map/${encodeURIComponent(hit)}${rev ? `?v=${encodeURIComponent(rev)}` : ""}` : null;
}

// A failed layout fetch or subscription is not retried sooner than this: hass
// changes several times a second, and each change would otherwise try again.
const RETRY_MS = 30000;

/** True when a failure at `failedAt` (ms, 0 for none) is recent enough to wait. */
export function retryWait(failedAt, now = Date.now()) { return now - (failedAt || 0) < RETRY_MS; }

/** Fetch the layout for `host` (an element with hass); keeps host._loading,
 * host._error and host._loadFailedAt. Returns the data, or null on failure. */
export async function loadLayout(host) {
  host._loading = true;
  try {
    const data = await host.hass.callWS({ type: "sextant/layout/get" });
    host._loadFailedAt = 0;
    return data;
  } catch (e) {
    host._error = e?.message || String(e);
    host._loadFailedAt = Date.now();
    return null;
  } finally {
    host._loading = false;
  }
}

/** Subscribe `host` to the position push; keeps host._unsub and host._subFailedAt. */
export function subscribePositions(host, onPayload, onError, { detail = true } = {}) {
  if (!host.hass?.connection || host._unsub) return;
  // The radars push their tracks alone between cycles ({radar: true,
  // radar_targets}), every half second while someone moves: laid over the
  // last full payload, so the rows and the countdown stay as they were.
  let last = null;
  const onEvent = (payload) => {
    if (payload?.radar) { if (!last) return; payload = { ...last, radar_targets: payload.radar_targets }; }
    last = payload;
    onPayload(payload);
  };
  // detail: false asks for slim rows (no solver circles or fingerprint marks), a few KB a cycle instead of tens.
  host._unsub = host.hass.connection.subscribeMessage(onEvent, detail ? { type: "sextant/subscribe" } : { type: "sextant/subscribe", detail: false });
  const sub = host._unsub;   // a failure clears only its own subscription, not one that has replaced it since
  sub.then(() => { host._subFailedAt = 0; }, (e) => { if (host._unsub === sub) host._unsub = null; host._subFailedAt = Date.now(); onError?.(e); });
}
