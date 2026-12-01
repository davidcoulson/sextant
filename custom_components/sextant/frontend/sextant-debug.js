/**
 * "Copy debug info" and "Report a problem": what a bug report about the panel
 * needs from the browser, which the HA diagnostics download cannot see
 * (window size, scaling, theme, the errors the panel itself threw).
 * No lit here, so node can test it.
 */
import { VERSION } from "./sextant-version.js";

export const REPO_URL = "https://github.com/davidcoulson/sextant";
const KEEP = 10;

// Errors from Sextant's own files, newest last. Kept on window so a hot reload
// (a new module URL) adds no second set of listeners and keeps what was caught.
const errors = (window.__sextantErrors ||= []);
const ours = (text) => /\/sextant\/|sextant-[a-z-]+\.js/.test(String(text || ""));
const where = (text) => String(text || "").replace(/^https?:\/\/[^/]+/, "").replace(/\?.*$/, "");
function keep(message, source) {
  errors.push({ at: new Date().toISOString().slice(11, 19), message: String(message).slice(0, 300), source });
  if (errors.length > KEEP) errors.splice(0, errors.length - KEEP);
}
if (!window.__sextantErrorsListening) {
  window.__sextantErrorsListening = true;
  window.addEventListener("error", (e) => {
    if (ours(e.filename) || ours(e.error?.stack)) keep(e.message, e.filename ? `${where(e.filename)}:${e.lineno}` : "");
  });
  window.addEventListener("unhandledrejection", (e) => {
    if (ours(e.reason?.stack)) keep(e.reason?.message || e.reason, where(e.reason.stack.split("\n")[1]?.trim().replace(/^at .*\(|\)$/g, "")));
  });
}

/** The debug block, as Markdown to paste into an issue. */
export function debugInfo(hass, data, win = window) {
  const floors = data?.layout?.floor || [];
  const rooms = floors.reduce((n, f) => n + (f.zones || []).length, 0);
  const units = hass?.config?.unit_system?.length === "mi" ? "imperial" : "metric";
  const zoom = win.visualViewport?.scale;
  return [
    `- Sextant: panel ${VERSION}, server ${data?.running_version || "?"}${data?.restart_needed ? " (restart needed)" : ""}`,
    `- Home Assistant: ${hass?.config?.version || "?"}, language ${hass?.language || "?"}, ${units}, ${hass?.themes?.darkMode ? "dark" : "light"} theme`,
    `- Browser: ${win.navigator?.userAgent || "?"}`,
    `- Window: ${win.innerWidth}×${win.innerHeight}, screen ${win.screen?.width}×${win.screen?.height}, pixel ratio ${win.devicePixelRatio}${zoom && zoom !== 1 ? `, pinch zoom ${zoom.toFixed(2)}` : ""}`,
    `- Plan: ${floors.length} floor(s), ${rooms} room(s)`,
    `- Sextant errors in this browser: ${errors.length ? "" : "none"}`,
    ...errors.map((e) => `  - ${e.at} ${e.message}${e.source ? ` (${e.source})` : ""}`),
  ].join("\n");
}

/** A new-issue link with the debug block already in the form. */
export function reportUrl(info) {
  return `${REPO_URL}/issues/new?template=bug_report.yml&debug=${encodeURIComponent(info)}`;
}

/** Copy text; plain-http HA has no navigator.clipboard, so fall back to a selected textarea. */
export async function copyText(text) {
  try {
    await navigator.clipboard.writeText(text);
    return true;
  } catch {
    const area = document.createElement("textarea");
    area.value = text;
    area.style.cssText = "position:fixed;opacity:0";
    document.body.appendChild(area);
    area.select();
    const ok = document.execCommand("copy");
    area.remove();
    return ok;
  }
}
