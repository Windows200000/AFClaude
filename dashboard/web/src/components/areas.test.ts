// An explanation at every point: the innermost part that has one, and "nothing here..." only outside them all.
import assert from "node:assert/strict";
import { test } from "node:test";
import { areaOf, AREAS, NOTHING } from "./areas.ts";

const node = (selector: string, parentNode: unknown = null): Element =>
  ({ matches: (asked: string) => asked === selector, parentNode }) as unknown as Element;

test("the nearest part around the point explains itself; bare background is in none", () => {
  const lineup = node(".lineup");
  const inbox = node(".inbox", lineup);
  const gap = node("div", inbox);
  assert.equal(areaOf(gap)?.element, inbox);
  assert.equal(areaOf(node("div", lineup))?.element, lineup);
  assert.equal(areaOf(node("main")), null, "no part that says nothing of its own (D-514)");
  assert.equal(areaOf(node("body")), null);
  assert.equal(NOTHING, "nothing here...");
  assert.equal(new Set(AREAS.map(([selector]) => selector)).size, AREAS.length);
});
