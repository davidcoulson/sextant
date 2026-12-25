/**
 * The Calibration tab: proxy calibration runs and their corrections, for the floor picked in the header.
 *
 * Loaded when the tab is opened. Lit and the widgets are the panel's own, handed to define: no second copy of either.
 */
import { pageState, worse } from "./calibration-model.js";

/** Define the tab's element with the panel's Lit and widgets, once a page: its tag name. */
export function define({ lit, ui }) {
  const TAG = "sextant-calibration-tab";
  if (customElements.get(TAG)) return TAG;
  const { LitElement, html, css, nothing } = lit;
  const { sharedStyles, widgetStyles, fmtAge, fmtNum, fmtLen, toast, confirmAsync, uiField, uiSwitch, uiButton, proxyName } = ui;
  const kept = pageState();
  // Out of this element and the panel's wrapper around it.
  const changed = () => new CustomEvent("layout-changed", { bubbles: true, composed: true });

  class SextantCalibrationTab extends LitElement {
    static properties = {
      hass: { attribute: false },
      data: { attribute: false },
      floor: { type: String },
      _cal: { state: true },
      _busy: { state: true },
      _calDuration: { state: true },
      _down: { state: true },
    };

    connectedCallback() {
      super.connectedCallback();
      kept.show(this);
      this._poll();
      this._onVisible = () => { if (document.visibilityState === "visible") this._poll(); };
      this._timer = setInterval(this._onVisible, 10000);
      document.addEventListener("visibilitychange", this._onVisible);
    }

    disconnectedCallback() {
      super.disconnectedCallback();
      kept.hide(this);
      clearInterval(this._timer);
      document.removeEventListener("visibilitychange", this._onVisible);
    }

    async _poll() {
      if (!this.hass) return;
      const n = kept.ask();
      try {
        const cal = await this.hass.callWS({ type: "sextant/calibration/status" });
        if (cal) kept.answer(this, n, cal, true);
      } catch (err) { kept.down(this, n, err?.message || String(err)); }   // refused while the add-on is not running
    }

    /** The floor calibration acts on: the one picked in the header. */
    get _calFloor() { return this.floor || this._cal?.floor || this.data?.layout?.floor?.[0]?.name || null; }

    async _calAction(action, extra = {}) {
      const n = kept.ask();
      kept.busy(this, action);
      let r = null;
      // What it has to say goes through the model: this element can be closed by the time the answer comes.
      try { r = await this.hass.callWS({ type: "sextant/calibration/action", action, ...extra }); }
      catch (err) { kept.tell(this, (el) => toast(el, err?.message || String(err), 6000)); }
      kept.idle(this);
      if (r) {
        kept.answer(this, n, r);
        const said = action === "apply" ? `Applied corrections to ${r.applied} proxy(ies)` : action === "reset" ? `Reset ${r.reset} proxy(ies)` : null;
        if (said) kept.tell(this, (el) => { toast(el, said); el.dispatchEvent(changed()); });
      }
      // The switch moved by itself at the click; a refusal leaves the status as it was, so nothing else puts it back.
      const drawn = this.renderRoot?.querySelector?.("ha-switch, input[type=checkbox]");
      if (drawn) drawn.checked = this._cal?.mode === "auto";
    }

    render() {
      const cal = this._cal;
      const results = cal?.results || {};
      const sampling = cal?.state === "sampling";
      const floor = this._calFloor;
      const cur = results[floor];
      const bad = worse(cur);
      // A result is applied once, to the layout it was solved for: the status says which still can be.
      const can = !!cur && (!cal?.appliable || cal.appliable.includes(floor));   // a status from before it said: any result
      const off = !!this._busy || !!this._down;
      // A status that was refused: said above the last one there was, which stays, with its controls off.
      const down = (page) => (this._down ? html`<div class="row"><span class="pill bad">Calibration is not available: ${this._down}</span></div>${page}` : page);
      const verdict = (r) => (r?.selftest ? html` <span class="muted small">self-test median: none ${fmtLen(r.selftest.none_m, this.hass, 2)}${r.selftest.current_m != null ? ` · in place ${fmtLen(r.selftest.current_m, this.hass, 2)}` : ""} · this solve ${fmtLen(r.selftest.new_m, this.hass, 2)}${r.selftest.truth ? html`<br>truth marks (${r.selftest.truth.marks}), report only: none ${fmtLen(r.selftest.truth.none_m, this.hass, 2)}${r.selftest.truth.current_m != null ? ` · in place ${fmtLen(r.selftest.truth.current_m, this.hass, 2)}` : ""} · this solve ${fmtLen(r.selftest.truth.new_m, this.hass, 2)}` : nothing}</span>` : nothing);
      const decision = (name) => { const d = cal?.auto_decisions?.[name]; return d ? html` <span class="pill ${d.action === "apply" ? "ok" : d.action === "revert" ? "warn" : ""}" title=${d.reason}>auto: ${d.action === "apply" ? "applied" : d.action === "revert" ? "removed its corrections" : "held back"}</span>` : nothing; };
      return html`<div class="page"><div class="cols"><section class="card wide">
        <h3>Proxy calibration <span class="muted small">${floor ? `for ${floor}, picked in the header` : ""}</span></h3>
        <p class="small muted">Every proxy hears every other proxy's beacon at a known distance; a run collects those readings and solves one range correction per proxy. Apply only when the error factor after is lower than before, otherwise the corrections are absorbing placement error, not radio bias.</p>
        ${down(cal ? html`
          <div class="row">
            <span class="pill ${sampling ? "warn" : cal.mode === "auto" ? "ok" : ""}">${cal.mode === "auto" ? `auto${cal.started_at ? ` · sampling for ${fmtAge(Date.now() / 1000 - cal.started_at)}` : ""}${cal.started_at && !cal.last_solved_at && cal.first_solve_after ? ` · first solve in ${fmtAge(Math.max(0, cal.started_at + cal.first_solve_after - Date.now() / 1000))}` : ""}` : cal.state}${sampling && cal.seconds_left != null ? ` · ${fmtAge(cal.seconds_left)} left` : ""}</span>
            <span class="muted small">${Object.keys(cal.pair_counts || {}).length} pairs sampled · ${cal.receiver_count} proxies${cal.last_solved_at ? ` · solved ${fmtAge(Date.now() / 1000 - cal.last_solved_at)} ago` : ""}</span>
            ${cal.error ? html`<span class="pill bad">${cal.error}</span>` : nothing}
          </div>
          <div class="row">
            ${uiField({ label: "Duration (s)", type: "number", min: 60, max: 3600, step: 30, value: this._calDuration, onChange: (v) => { kept.set(this, { _calDuration: Number(v) }); }, style: "width: 130px" })}
            ${uiButton({ label: "Start run", kind: "primary", disabled: sampling || off, onClick: () => this._calAction("start", { floor, duration: this._calDuration }) })}
            ${uiButton({ label: "Cancel", kind: "text", disabled: off, onClick: () => this._calAction("cancel") })}
            <span class="chips">${uiSwitch({ label: "Auto calibration", checked: cal.mode === "auto", disabled: !!this._down, onChange: (v) => this._calAction("auto", { enabled: v }) })}</span>
          </div>
          <div class="row">
            ${uiButton({ label: "Solve now", disabled: off, onClick: () => this._calAction("solve", { floor }) })}
            ${uiButton({ label: bad ? "Apply anyway" : "Apply corrections", kind: bad ? "danger" : "outline", icon: bad ? "mdi:alert" : undefined, disabled: off || !can,
              title: cur && !can ? "This result was applied already, or is from before a restart or a change of the layout. Solve again" : bad ? `This solve made ${floor} worse (×${fmtNum(cur.error_factor_before, 2)} → ×${fmtNum(cur.error_factor_after, 2)}); the corrections are absorbing placement error` : cur ? `Store the ${floor} factors with the layout` : "Solve a floor first",
              onClick: async () => { if (!bad || await confirmAsync(`This solve made ${floor} worse: error ×${fmtNum(cur.error_factor_before, 2)} → ×${fmtNum(cur.error_factor_after, 2)}. Corrections that make the fit worse are absorbing placement error, not radio bias. Apply anyway?`, { ok: "Apply anyway", danger: true })) this._calAction("apply", { floor }); } })}
            ${uiButton({ label: "Reset", kind: "danger", disabled: off, onClick: async () => { if (await confirmAsync(`Reset corrections on ${floor}?`, { ok: "Reset", danger: true })) this._calAction("reset", { floor }); } })}
          </div>
          ${Object.entries(results).map(([name, r]) => html`<details ?open=${kept.isOpen(name, name === floor)} @toggle=${(e) => kept.putRow(name, name === floor, e.target.open)}>
            <summary>${name}: ${r.pairs_used} pairs, error ×${fmtNum(r.error_factor_before, 2)} → ×${fmtNum(r.error_factor_after, 2)}${worse(r) ? html` <span class="pill warn">would not help: do not apply</span>` : nothing}${r.low_confidence?.length ? html` <span class="pill warn">${r.low_confidence.length} low confidence</span>` : nothing}${decision(name)}${verdict(r)}</summary>
            <div class="wrap"><table><tr><th>Proxy</th><th class="num">Factor</th><th class="num">≈ dB</th></tr>
              ${Object.entries(r.receivers || {}).sort((a, b) => Math.abs(b[1] - 1) - Math.abs(a[1] - 1)).map(([slug, f]) => html`<tr><td>${proxyName(this.data, slug)}${(r.low_confidence || []).includes(slug) ? html` <span class="pill warn">low</span>` : nothing}</td><td class="num">${fmtNum(f, 3)}</td><td class="num">${fmtNum(r.rx_bias_db_equident?.[slug], 1)}</td></tr>`)}
            </table></div>
            ${(r.missing_no_data || []).length ? html`<p class="small muted">No samples: ${r.missing_no_data.join(", ")}</p>` : nothing}
            ${(r.missing_unmatched || []).length ? html`<p class="small muted">Unmatched: ${r.missing_unmatched.join(", ")}</p>` : nothing}
          </details>`)}
        ` : this._down ? nothing : html`<div class="muted">Loading…</div>`)}
      </section></div></div>`;
    }

    static styles = [sharedStyles, widgetStyles, css`
      :host { display: block; overflow: auto; }
      .cols { grid-template-columns: repeat(auto-fit, minmax(460px, 1fr)); }
      .card.wide { grid-column: 1 / -1; }
      details { margin-top: 8px; }
      summary { cursor: pointer; }
      @media (max-width: 720px) { .cols { grid-template-columns: 1fr; } }
    `];
  }

  customElements.define(TAG, SextantCalibrationTab);
  return TAG;
}
