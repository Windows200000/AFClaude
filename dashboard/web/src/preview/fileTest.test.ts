import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { asks, browserText, detect, NOT_TRIED, pack, summary, toggled, unpack, VARIANTS }
  from "./fileTestModel.ts";
import { PreviewApp } from "./previewApp.ts";
import { micError } from "./soundTest.ts";

test("the browser is preselected only where it is certain", () => {
  const samsung = detect("Mozilla/5.0 (Linux; Android 10; K) SamsungBrowser/31.0 Chrome/148.0 Mobile Safari/537.36");
  assert.equal(samsung.sure, "Samsung Internet");
  assert.equal(browserText(samsung, samsung.sure), "Samsung Internet 31.0, Android");
  const chrome = "Mozilla/5.0 (Linux; Android 10; K) Chrome/148.0 Mobile Safari/537.36";
  assert.equal(detect(chrome).sure, undefined);
  assert.equal(detect(chrome, ["Chromium", "Google Chrome"]).sure, "Chrome");
  assert.equal(detect(`${chrome} DuckDuckGo/5`).sure, "DuckDuckGo");
  assert.equal(detect("Mozilla/5.0 (Android 15; Mobile) Gecko/140.0 Firefox/140.0").sure, "Firefox");
  assert.equal(browserText(detect(chrome), "DuckDuckGo"), "DuckDuckGo (says Chrome 148.0), Android");
  assert.equal(browserText(detect(""), undefined), "browser not chosen (says Unknown browser), not a phone or unknown");
});

test("the variants are numbered in order", () => {
  assert.deepEqual(VARIANTS.map((variant) => variant.n), VARIANTS.map((_, index) => index + 1));
  assert.equal(asks({ n: 1, label: "", accept: "audio/*", capture: "environment" }),
    'accept="audio/*" capture="environment"');
});

test("the line holds what was noted, in the order of the buttons", () => {
  const line = summary("B", {
    7: { opened: ["nothing"], files: [] },
    2: { opened: ["d-files"] },
    1: { opened: ["c-myfiles", "c-camera"], files: [{ name: "private.jpg", type: "image/jpeg", size: 1 }] },
    3: { opened: ["else"], other: "gallery" },
    4: { opened: [], files: [] },
    14: { error: "SecurityError" },
  }, NOT_TRIED);
  assert.equal(line, "B; 1: choose camera+my files; 2: direct files; 3: else (gallery); 7: nothing; "
    + "14: error SecurityError");
  assert.equal(summary("B", {}, "ok"), "B; nothing noted; record: ok");
});

test("nothing stands alone", () => {
  assert.deepEqual(toggled(["c-camera", "d-files"], "nothing"), ["nothing"]);
  assert.deepEqual(toggled(["nothing"], "c-files"), ["c-files"]);
  assert.deepEqual(toggled(["c-files", "d-files"], "c-files"), ["d-files"]);
});

test("a reload keeps the entries and no file names", () => {
  const text = pack({ browser: "Firefox", recording: "ok",
    results: { 1: { opened: ["c-files"], files: [{ name: "private.jpg", type: "", size: 1 }] } } });
  assert.ok(!text.includes("private"));
  assert.deepEqual(unpack(text), { browser: "Firefox", recording: "ok", results: { 1: { opened: ["c-files"] } } });
  assert.deepEqual(unpack("null"), { browser: undefined, recording: NOT_TRIED, results: {} });
});

test("a refused microphone says why", () => {
  assert.match(micError("NotAllowedError", true), /headers forbid/);
  assert.match(micError("NotAllowedError", false), /blocked/);
  assert.match(micError("OddError", false), /OddError/);
});

test("the preview has the page at its own address, with one button per variant", () => {
  const env = { pathname: () => "/filetest", pushState: () => {}, replaceState: () => {},
    onPopState: () => () => {} };
  const html = render(h(PreviewApp, { env }));
  for (const variant of VARIANTS) assert.ok(html.includes(`${variant.n}: ${variant.label}`), variant.label);
  assert.ok(html.includes("Record sound in the page"));
  assert.equal((html.match(/type="file"/g) ?? []).length, VARIANTS.filter((v) => v.picker !== true).length);
});
