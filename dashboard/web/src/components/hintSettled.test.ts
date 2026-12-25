// What the owner has settled about hints, pinned so that a later change can't undo it unnoticed. Release, shake,
// sliding and size are pinned further in tipControl.test.ts and moving.test.ts, under their decisions' numbers.
import assert from "node:assert/strict";
import { test } from "node:test";
import { kw, renderBubble, say } from "../glossary.ts";
import { stackAt } from "./drop.ts";
import { leave } from "./tooltip.ts";
import type { ClosedBy } from "./tipControl.ts";

/** A bubble as leave() reads it; `held`: a finger's, which stands where the finger has it. */
function left(why: ClosedBy, held: boolean): string[] {
  const attributes = new Set(held ? ["data-held"] : []);
  leave({ style: { getPropertyValue: () => "#123456" }, getBoundingClientRect: () => ({}),
    hasAttribute: (name: string) => attributes.has(name),
    setAttribute: (name: string) => attributes.add(name) } as unknown as HTMLElement, why);
  return [...attributes].filter((name) => name !== "data-held").sort();
}

test("D-552: let go of and shaken both pop", () => {
  for (const held of [true, false]) {
    for (const why of ["pop", "burst"] as const) assert.deepEqual(left(why, held), ["data-gone", "data-pop"], why);
  }
});

test("D-552 D-520: a hint that loses its place is gone at once, not faded where it would be seen at the top", () => {
  assert.deepEqual(left("moved", true), ["data-gone"]);
  assert.deepEqual(left("moved", false), ["data-gone"]);
  assert.deepEqual(left("plain", true), ["data-gone"]);
});

test("D-553: the marked words' explanations are always in the bubble, nothing to open", () => {
  const all = JSON.stringify(renderBubble(say`A ${kw("notice", "notice")} to read.`), ["type", "props", "className",
    "children"]);
  assert.match(all, /kw-more/);
  assert.doesNotMatch(all, /button|aria-expanded/);
});

test("D-521 D-542: a held hint is never placed off the screen, however large it is and wherever the finger", () => {
  const screen = { width: 390, ceiling: 70, floor: 780 };
  for (const height of [60, 250, 420]) {
    for (let y = 0; y <= 844; y += 7) {
      for (const before of [null, "above", "below"] as const) {
        const { bubble } = stackAt({ x: 100, y }, { width: 240, height }, screen, before);
        assert.ok(bubble.top >= screen.ceiling && bubble.top + height <= screen.floor, `${height} ${y} ${before}`);
        assert.ok(bubble.left >= 0 && bubble.left + 240 <= screen.width);
      }
    }
  }
});
