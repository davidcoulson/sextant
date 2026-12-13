import { test } from "node:test";
import assert from "node:assert/strict";

const listeners = {};
globalThis.window = { addEventListener: (type, fn) => { listeners[type] = fn; } };
const { debugInfo, reportUrl, scrub } = await import("../../custom_components/sextant/frontend/sextant-debug.js");

const win = { innerWidth: 390, innerHeight: 844, screen: { width: 390, height: 844 }, devicePixelRatio: 3,
  visualViewport: { scale: 1.5 }, navigator: { userAgent: "TestBrowser/1" } };
const hass = { config: { version: "2026.11.3", unit_system: { length: "mi" } }, language: "fr", themes: { darkMode: true } };
const data = { running_version: "2026.12.1.8", layout: { floor: [{ zones: [{}, {}] }, { zones: [{}] }] } };

test("the debug block says what a layout bug depends on", () => {
  const text = debugInfo(hass, data, win);
  assert.match(text, /server 2026\.12\.1\.8/);
  assert.match(text, /Home Assistant: 2026\.11\.3, language fr, imperial, dark theme/);
  assert.match(text, /Window: 390×844, screen 390×844, pixel ratio 3, pinch zoom 1\.50/);
  assert.match(text, /2 floor\(s\), 3 room\(s\)/);
  assert.match(text, /errors in this browser: none/);
});

test("only Sextant's own errors are kept, without the host, ten at most", () => {
  listeners.error({ message: "not ours", filename: "http://ha:8123/frontend_latest/app.js", lineno: 1 });
  for (let i = 0; i < 12; i++) listeners.error({ message: `boom ${i}`, filename: "http://10.0.0.1:8123/sextant/v/1/sextant-map.js?x=1", lineno: 40 });
  const text = debugInfo(hass, data, win);
  assert.doesNotMatch(text, /not ours|boom 1\b|10\.0\.0\.1/);
  assert.match(text, /boom 11 \(\/sextant\/v\/1\/sextant-map\.js:40\)/);
  assert.equal(text.split("\n").filter((l) => l.includes("boom")).length, 10);
});

test("the report link prefills the issue form's debug field", () => {
  assert.equal(reportUrl("a b&c"), "https://github.com/davidcoulson/sextant/issues/new?template=bug_report.yml&debug=a%20b%26c");
});

test("rejections keep the first frame of ours, Chrome or Firefox, and odd reasons do not throw", () => {
  listeners.unhandledrejection({ reason: { message: "ff sensor.alex_phone", stack: "refresh@http://ha.local:8123/sextant/v/1/sextant-edit.js:12:3\nx@y" } });
  listeners.unhandledrejection({ reason: { message: "arr", stack: ["sextant-edit.js"] } });
  listeners.unhandledrejection({ reason: null });
  listeners.unhandledrejection({ reason: "a string" });
  const text = debugInfo(hass, data, win);
  assert.match(text, /ff <entity> \(refresh@\/sextant\/v\/1\/sextant-edit\.js:12:3\)/);
  assert.doesNotMatch(text, /ha\.local|alex|arr/);
});

test("scrub takes out hosts, entity ids and addresses but keeps file names", () => {
  assert.equal(scrub("x at http://10.0.0.1:8123/sextant/a.js?v=1:3 for sensor.alex_phone aa:bb:cc:dd:ee:ff"),
    "x at /sextant/a.js:3 for <entity> <address>");
});

test("a long block is cut by whole lines to a link GitHub takes, emoji and all", () => {
  const info = Array.from({ length: 200 }, (_, i) => `- line ${i} 😀漢字`.repeat(5)).join("\n");
  const url = reportUrl(info);
  assert.ok(url.length <= 7000 && url.includes("line%200"));
  assert.doesNotThrow(() => decodeURIComponent(url.split("debug=")[1]));
});
