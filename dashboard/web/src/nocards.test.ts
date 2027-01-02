// No cards (D-577, D-442): what only holds things together has no box of its own.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";

const css = (await readFile(new URL("./styles.css", import.meta.url), "utf8")).replaceAll(/\/\*[\s\S]*?\*\//g, "");

/** Everything the style sheet says in the rules of this selector alone. */
function rules(selector: string): string {
  const found = [...css.matchAll(/([^{}]+)\{([^{}]*)\}/g)].filter(([, names]) =>
    names!.split(",").some((name) => name.trim() === selector)).map(([, , body]) => body!);
  assert.ok(found.length > 0, `no rule for ${selector}`);
  return found.join("\n");
}

test("a wrapper of things is no card: no fill, frame or shadow", () => {
  for (const selector of [".pp-panel", ".lr-done", ".tidy-text", ".tidy-full pre"]) {
    assert.doesNotMatch(rules(selector), /(^|[\s;])(background|border(-radius)?|box-shadow)\s*:/, selector);
  }
});

test("a global decision to answer has the line on the left, not a frame (D-445)", () => {
  assert.match(rules(".global-card"), /border-left:/);
  assert.doesNotMatch(rules(".global-card"), /(^|[\s;])(background|border|border-radius|box-shadow)\s*:/);
});
