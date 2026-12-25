import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { asks, browserName, summary, VARIANTS } from "./fileTestModel.ts";
import { PreviewApp } from "./previewApp.ts";
import { micError } from "./soundTest.ts";

test("the browser is read from its own description", () => {
  assert.equal(browserName("Mozilla/5.0 (Linux; Android 10; K) AppleWebKit/537.36 (KHTML, like Gecko) "
    + "SamsungBrowser/31.0 Chrome/148.0 Mobile Safari/537.36"), "Samsung Internet 31.0, Android");
  assert.equal(browserName("Mozilla/5.0 (iPhone; CPU iPhone OS 18_0 like Mac OS X) Version/18.0 Safari/604.1"),
    "Safari 18.0, iOS");
  assert.equal(browserName("Mozilla/5.0 (Android 15; Mobile; rv:140.0) Gecko/140.0 Firefox/140.0"),
    "Firefox 140.0, Android");
  assert.equal(browserName(""), "Unknown browser, not a phone or unknown");
});

test("the variants are numbered in order", () => {
  assert.deepEqual(VARIANTS.map((variant) => variant.n), VARIANTS.map((_, index) => index + 1));
  assert.equal(asks({ n: 1, label: "", accept: "audio/*", capture: "environment" }),
    'accept="audio/*" capture="environment"');
});

test("the line holds what was noted and no file names", () => {
  const line = summary("B", {
    2: { seen: "Other", other: "camera", files: [] },
    1: { seen: "Gallery", files: [{ name: "private.jpg", type: "image/jpeg", size: 1 },
      { name: "other.jpg", type: "image/jpeg", size: 2 }] },
    14: { error: "SecurityError" },
  }, "not tried");
  assert.equal(line, "File test: B; 1=Gallery, 2x image/jpeg; 2=Other (camera), no file; "
    + "14=?, error SecurityError; record=not tried");
  assert.equal(summary("B", {}, "ok"), "File test: B; nothing tried; record=ok");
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
