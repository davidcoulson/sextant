// What an add-on's template is drawn in (sextant-addons.js, drawn). Lit draws a template after the add-on's function has
// returned, so a getter, a directive or a nested value that throws then would stop the page's whole render. Here it
// stops this element's only.
import { html, render } from "./lit.js";
import { boxWith, guarded } from "./sextant-addons.js";

class SextantAddonBox extends HTMLElement {
  // No shadow root: the page's styles reach what is drawn, and display: contents leaves the layout to it.
  set draw({ registration, what, value }) {
    this.style.display = "contents";
    guarded(registration, what, () => {
      try {
        if (!this._content) {
          this._content = this.appendChild(document.createElement("sextant-addon-content"));
          this._content.style.display = "contents";
        }
        this._part = render(value, this._content);
      } catch (err) {
        // Lit may be half way through: the next answer gets a new element to draw in.
        this._part?.setConnected(false);
        this._content?.remove();
        this._content = this._part = null;
        throw err;
      }
    });
  }

  // Directives that wait (until, asyncReplace) pause with the page.
  connectedCallback() { this._part?.setConnected(true); }
  disconnectedCallback() { this._part?.setConnected(false); }
}

if (!customElements.get("sextant-addon-box")) customElements.define("sextant-addon-box", SextantAddonBox);
boxWith((drawing) => html`<sextant-addon-box .draw=${drawing}></sextant-addon-box>`);
