// As much of a DOM as Lit needs to draw text, directives and lists: no template is parsed. Import it before lit.js.
class Node {
  childNodes = [];
  parentNode = null;
  nodeType = 1;
  style = { getPropertyValue: () => "", setProperty() {}, removeProperty() {} };
  constructor(data = "") { this.data = data; }
  get nextSibling() { const all = this.parentNode?.childNodes; return all ? all[all.indexOf(this) + 1] ?? null : null; }
  get textContent() { return this.childNodes.length ? this.childNodes.map((c) => c.textContent).join("") : this.data; }
  set textContent(v) { this.data = v; }
  insertBefore(n, ref) {
    n.remove();
    this.childNodes.splice(ref ? this.childNodes.indexOf(ref) : this.childNodes.length, 0, n);
    n.parentNode = this;
    return n;
  }
  appendChild(n) { return this.insertBefore(n, null); }
  remove() {
    const all = this.parentNode?.childNodes;
    if (!all) return;
    all.splice(all.indexOf(this), 1);
    this.parentNode = null;
  }
}

const elements = new Map();
globalThis.window = { addEventListener() {}, removeEventListener() {} };
globalThis.HTMLElement = class extends Node {
  attachShadow() { return { appendChild() {} }; }
  dispatchEvent() {}
  setAttribute() {}
  getBoundingClientRect() { return { left: 0, top: 0, width: 800, height: 800 }; }
};
globalThis.customElements = { get: (n) => elements.get(n), define: (n, c) => elements.set(n, c), whenDefined: () => new Promise(() => {}) };
const stub = new Proxy(function () {}, { get: (_, k) => (k === Symbol.toPrimitive ? () => "" : stub), apply: () => stub });
globalThis.document = {
  createTreeWalker: () => ({}), createComment: () => new Node(), createTextNode: (v) => new Node(String(v)),
  createElement: (name) => (elements.has(name) ? new (elements.get(name))() : name === "template" ? stub : new Node()),
  querySelector: () => null, addEventListener() {}, removeEventListener() {}, head: stub, body: stub,
};
export { elements, Node };
