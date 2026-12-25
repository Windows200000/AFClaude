import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { GONE, GROUPINGS } from "../preview/samplePictures.ts";
import { sample } from "../preview/samples.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { CLOSEST, FITTED, pairs, Pictures, SWIPE, swipeStep, zoom } from "./pictures.ts";

test("an option goes with the picture of its letter", () => {
  const found = pairs([{ key: "A", text: "By bed" }, { key: "D", text: "Something else" }], GROUPINGS);
  assert.deepEqual([...found.keys()], ["A"]);
  assert.equal(found.get("A"), GROUPINGS[0]);
});

test("a swipe goes to the next or the one before; a short or a steep one nowhere", () => {
  assert.equal(swipeStep(-SWIPE, 0), 1);
  assert.equal(swipeStep(SWIPE, 10), -1);
  assert.equal(swipeStep(SWIPE - 1, 0), 0);
  assert.equal(swipeStep(-60, 90), 0);
});

test("looking closer keeps the point under the fingers and never leaves the frame", () => {
  const close = zoom(FITTED, 2, 50, 0, 200, 300);
  assert.deepEqual(close, { scale: 2, x: -50, y: 0 });
  assert.equal(zoom(close, 100, 0, 0, 200, 300).scale, CLOSEST);
  assert.deepEqual(zoom(close, 0.1, 0, 0, 200, 300), FITTED);
  assert.equal(zoom(FITTED, 2, 1000, 0, 200, 300).x, -100);
});

const all = (element: FakeElement, tag: string): FakeElement[] => element.querySelectorAll(tag);

test("a small picture opens large, the arrows and the cross work", async () => {
  const page = mount(h(Pictures, { pictures: GROUPINGS }));
  const small = all(page.root, "button").filter((button) => button.getAttribute("class") === "picture"
    || button.className === "picture");
  assert.equal(small.length, 3);
  // the room is held before the picture loads
  for (const img of all(page.root, "img")) assert.ok(img.getAttribute("width") && img.getAttribute("height"));
  await page.press(small[1]!);
  const large = (): FakeElement | undefined => all(page.document.body, "dialog")[0];
  assert.ok(large()?.open);
  assert.match(page.document.body.textContent, /Picture B \u00b7 2 of 3/);
  const named = (name: string): FakeElement =>
    all(page.document.body, "button").find((button) => button.getAttribute("aria-label")?.startsWith(name) === true)!;
  const shown = (): string => page.document.body.textContent;
  await page.press(named("Next picture"));
  assert.match(shown(), /Picture C \u00b7 3 of 3/);
  await page.press(named("Next picture"));
  assert.match(shown(), /Picture A \u00b7 1 of 3/);
  await page.press(named("Previous picture"));
  assert.match(shown(), /Picture C \u00b7 3 of 3/);
  await page.press(named("Close"));
  assert.equal(large(), undefined);
});

test("a removed picture says so calmly in its place", () => {
  const page = mount(h(Pictures, { pictures: [GONE] }));
  assert.match(page.text(), /Picture A was removed 30 days after it was closed/);
  assert.equal(all(page.root, "img").length, 0);
});

test("the sample pictures are small and the sample has one of each kind", () => {
  const data = sample("typical");
  assert.ok(data.questions.some((question) => question.pictures?.length === 3));
  assert.ok(data.notices.some((notice) => notice.pictures?.some((picture) => picture.src === null)));
  assert.ok(data.notices.some((notice) => notice.text.includes("https://")));
  for (const picture of GROUPINGS) assert.ok(picture.src!.length < 8000);
});
