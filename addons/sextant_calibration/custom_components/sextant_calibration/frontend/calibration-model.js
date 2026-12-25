// Pure: no Lit and no import, so it loads in node tests and costs every page little.

/** The tab, in place of the core's own; the contract is the header of the core's sextant-addons.js. */
export const tab = {
  id: "calibration", label: "Calibration", icon: "mdi:tune-vertical", admin: true, setup: true, floors: true,
  load: async (core) => (await import("./calibration-tab.js")).define(core),
};

/** Offer a tab to Sextant's panel, in place of an earlier one with its id: a page can load this module twice.
 *  Anyone can write the global, so a broken one costs the tab, never the page. */
export function register(mine) {
  try {
    const tabs = ((globalThis.sextantAddons ||= { interface: 1, pictures: [], tabs: [] }).tabs ||= []);
    if (!Array.isArray(tabs)) return;
    const at = tabs.findIndex((t) => t?.id === mine.id);
    at < 0 ? tabs.push(mine) : (tabs[at] = mine);
    window.dispatchEvent(new Event("sextant-addons"));
  } catch (err) { console.warn("Sextant Calibration: could not offer its tab", err); }
}

/** Whether a floor's result would not help: the self-test says this solve would not place the floor's proxies better
 *  than what is in place (or than nothing); without a verdict, the fit's own error factor decides. */
export function worse(r) {
  return r?.selftest ? r.selftest.new_m > Math.min(r.selftest.none_m, r.selftest.current_m ?? Infinity) : !!r && r.error_factor_after > r.error_factor_before;
}
