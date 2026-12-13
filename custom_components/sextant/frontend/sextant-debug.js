/**
 * "Copy debug info" and "Report a problem": what a bug report about the panel
 * needs from the browser, which the HA diagnostics download cannot see
 * (window size, scaling, theme, the errors the panel itself threw).
 * No lit here, so node can test it.
 */
import { VERSION } from "./sextant-version.js";

export const REPO_URL = "https://github.com/davidcoulson/sextant";
const KEEP = 10;
const MAX_URL = 7000;   // GitHub refuses much longer new-issue links

// Errors from Sextant's own files, newest last. Kept on window so a hot reload
// (a new module URL) adds no second set of listeners and keeps what was caught.
const errors = (window.__sextantErrors ||= []);
const ours = (text) => /\/sextant\/|sextant-[a-z-]+\.js/.test(text);
// Hosts, entity ids and Bluetooth addresses out: the block goes into a public issue.
export const scrub = (text) => String(text ?? "")
  .replace(/[a-z][a-z0-9+.-]*:\/\/[^/\s)]+/gi, "")
  // Only HA entity domains, so "e.map is not a function" keeps its meaning.
  .replace(/\b(?:sensor|binary_sensor|device_tracker|person|light|switch|zone|area|input_[a-z]+|button|number|select|climate|cover|fan|lock|media_player|camera|automation|script)\.[a-z0-9_]+/g, "<entity>")
  .replace(/\b(?:[0-9a-f]{2}[:_-]){5}[0-9a-f]{2}\b/gi, "<address>")
  .replace(/\?[^\s:)]*/g, "");
function keep(message, source) {
  errors.push({ at: new Date().toISOString().slice(11, 19), message: Array.from(scrub(message)).slice(0, 200).join(""), source: scrub(source) });
  if (errors.length > KEEP) errors.splice(0, errors.length - KEEP);
}
if (!window.__sextantErrorsListening) {
  window.__sextantErrorsListening = true;
  window.addEventListener("error", (e) => {
    const stack = typeof e.error?.stack === "string" ? e.error.stack : "";
    if (ours(String(e.filename || "")) || ours(stack)) keep(e.message, e.filename ? `${e.filename}:${e.lineno}` : "");
  });
  window.addEventListener("unhandledrejection", (e) => {
    const stack = typeof e.reason?.stack === "string" ? e.reason.stack : "";
    // Chrome's first line is the message, Firefox's is a frame: take the first frame of ours.
    const frame = stack.split("\n").find((l) => ours(l) && /:\d+/.test(l));
    if (frame) keep(e.reason?.message ?? e.reason, frame.trim().replace(/^at /, ""));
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

/** A new-issue link with the debug block already in the form, cut to a length GitHub takes. */
export function reportUrl(info) {
  const base = `${REPO_URL}/issues/new?template=bug_report.yml&debug=`;
  let lines = String(info).split("\n");
  while (lines.length > 1 && (base + encodeURIComponent(lines.join("\n"))).length > MAX_URL) lines = lines.slice(0, -1);
  return base + encodeURIComponent(lines.join("\n"));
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
    try {
      area.select();
      return document.execCommand("copy");
    } catch {
      return false;
    } finally {
      area.remove();
    }
  }
}
