import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { CHECKS, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, STATUS_COLORS, type CheckId } from "./colorMath.ts";
import {
  AREA_HEIGHT, AREA_WIDTH, areaColor, areaPixels, ColorPicker, keyStep, markerText, MAX_AREA_CHROMA, MAX_LIGHTNESS,
  MIN_LIGHTNESS, notThisStrong, positionHex, spotAt,
} from "./colorPicker.ts";
import { settle, type FakeElement } from "./testing/dom.ts";
import { mount } from "./testing/mount.ts";

const OTHERS = [{ name: "Garden planner", color: "#1e90a0" }];

/** An event with the fields the handler reads, which the test DOM's own dispatch has not. */
async function fire(element: FakeElement, type: string, fields: object = {}): Promise<boolean> {
  let prevented = false;
  const listeners = (element as unknown as { listeners: Map<string, (event: object) => void> }).listeners;
  const listener = listeners.get(type.toLowerCase());
  assert.ok(listener !== undefined, `nothing listens to ${type}`);
  listener.call(element, { type, currentTarget: element, preventDefault: () => { prevented = true; }, ...fields });
  await settle();
  return prevented;
}

function picker(value = "#2a8fa8", checks?: CheckId[]) {
  const chosen: string[] = [];
  const switched: CheckId[][] = [];
  const view = mount(h(ColorPicker, {
    value, others: OTHERS, onChange: (color) => chosen.push(color),
    ...(checks === undefined ? {} : { checks }), onChecksChange: (next) => switched.push(next),
  }));
  const one = (match: (element: FakeElement) => boolean): FakeElement => {
    const found = view.root.all().find(match);
    assert.ok(found !== undefined);
    return found;
  };
  const area = one((element) => element.getAttribute("role") === "application");
  area.getBoundingClientRect = () => ({ top: 0, bottom: AREA_HEIGHT, left: 0, width: AREA_WIDTH,
    height: AREA_HEIGHT });
  return { view, chosen, switched, area, one };
}

test("the area: hue across, colourfulness up", () => {
  assert.deepEqual(areaColor(0.5, 0, 0.6), { l: 0.6, c: MAX_AREA_CHROMA, h: 180 });
  assert.deepEqual(areaColor(2, 2, 0.6), { l: 0.6, c: 0, h: 360 });
});

test("arrow keys step, shift steps further, other keys pass", () => {
  const at = { l: 0.6, c: 0.05, h: 1 };
  assert.equal(keyStep(at, "ArrowRight", false)?.h, 4);
  assert.equal(keyStep(at, "ArrowLeft", true)?.h, 346);
  assert.ok(Math.abs((keyStep(at, "ArrowUp", false)?.c ?? 0) - 0.06) < 1e-9);
  assert.equal(keyStep({ ...at, c: 0 }, "ArrowDown", false)?.c, 0);
  assert.equal(keyStep(at, "Tab", false), null);
});

test("the picture: clear where no colour exists, hatched where it clashes", () => {
  const pixels = new Uint8ClampedArray(4 * AREA_WIDTH * AREA_HEIGHT);
  areaPixels(0.6, judge([], [], []), pixels);
  const alpha = (x: number, y: number): number => pixels[4 * (y * AREA_WIDTH + x) + 3]!;
  assert.equal(alpha(AREA_WIDTH * 195 / 360, 0), 0);
  assert.equal(alpha(10, AREA_HEIGHT - 1), 255);
  const hatched = new Uint8ClampedArray(pixels.length);
  areaPixels(0.6, judge(OTHERS, ["others"], []), hatched);
  const { c, h: hue } = hexToLch(OTHERS[0]!.color);
  const x = Math.round(hue / 360 * AREA_WIDTH);
  const y = Math.round((1 - c / MAX_AREA_CHROMA) * AREA_HEIGHT);
  // a stripe passes within nine pixels of any clashing spot
  const around = (all: Uint8ClampedArray): number[] =>
    [...all.slice(4 * (y * AREA_WIDTH + x), 4 * (y * AREA_WIDTH + x + 9))];
  assert.notDeepEqual(around(hatched), around(pixels));
  assert.deepEqual([...hatched.slice(-4)], [...pixels.slice(-4)]);
});

test("the chosen colour's clash is said in words, and is no lock", () => {
  const { view, area } = picker();
  assert.match(view.text(), /Clashes: too close to Garden planner\. You can still take it\./);
  assert.equal(area.getAttribute("tabIndex"), "0");
});

test("an arrow key on the area gives a new colour", async () => {
  const { chosen, area } = picker();
  assert.equal(await fire(area, "KeyDown", { key: "ArrowRight", shiftKey: true }), true);
  assert.equal(chosen.length, 1);
  assert.ok(Math.abs(hexToLch(chosen[0]!).h - hexToLch("#2a8fa8").h - 15) < 1.5, chosen[0]);
  assert.equal(await fire(area, "KeyDown", { key: "Tab", shiftKey: false }), false);
  assert.equal(chosen.length, 1);
});

test("a press picks, a move says why, an unavailable spot changes nothing", async () => {
  const { view, chosen, area } = picker("#888888");
  const l = hexToLch("#888888").l;
  await fire(area, "PointerMove", { clientX: AREA_WIDTH * 195 / 360, clientY: 1, pointerType: "mouse" });
  assert.match(view.text(), /Not this strong/);
  assert.doesNotMatch(view.text(), /Not available/);
  await fire(area, "PointerDown", { clientX: AREA_WIDTH * 195 / 360, clientY: 1, pointerId: 1 });
  assert.equal(chosen.length, 0);
  const x = AREA_WIDTH * 300 / 360;
  const y = AREA_HEIGHT / 2;
  await fire(area, "PointerMove", { clientX: x, clientY: y, pointerType: "mouse" });
  assert.equal(chosen[0], positionHex(areaColor(x / AREA_WIDTH, y / AREA_HEIGHT, l)));
  await fire(area, "PointerUp");
  const other = hexToLch(OTHERS[0]!.color);
  await fire(area, "PointerMove", { clientX: AREA_WIDTH * other.h / 360,
    clientY: AREA_HEIGHT * (1 - other.c / MAX_AREA_CHROMA), pointerType: "mouse" });
  assert.match(view.text(), /Garden planner[.,]/);
});

test("the lightness slider", async () => {
  const { chosen, one } = picker();
  const slider = one((element) => element.type === "range");
  slider.value = "75";
  await fire(slider, "input");
  assert.ok(Math.abs(hexToLch(chosen[0]!).l - 0.75) < 0.01);
});

test("checks: the defaults, one switched, all on and off", async () => {
  const { view, switched, one } = picker();
  const box = (name: string): FakeElement => one((element) => element.name === name);
  assert.deepEqual(CHECKS.filter((check) => box(check.id).checked).map((check) => check.id),
    ["others", "status", "contrast"]);
  const others = box("others");
  others.checked = false;
  await fire(others, "Change");
  assert.deepEqual(switched.at(-1), ["status", "contrast"]);
  assert.doesNotMatch(view.text(), /too close to/);
  await view.press(view.button("All on"));
  assert.equal(switched.at(-1)?.length, CHECKS.length);
  await view.press(view.button("All off"));
  assert.deepEqual(switched.at(-1), []);
  assert.match(view.text(), /No clashes/);
});

test("remembered checks come from the caller", () => {
  const { view } = picker("#2a8fa8", []);
  assert.match(view.text(), /No clashes/);
});

test("suggest gives a free colour", async () => {
  const { view, chosen } = picker();
  await view.press(view.button("Suggest a free one"));
  assert.deepEqual(judge(OTHERS, ["others", "status", "contrast"]).reasons(
    hexToRgb(chosen[0]!)), []);
});

test("a marker always sits where there is colour, at any lightness", () => {
  for (const { color } of [...STATUS_COLORS, ...OTHERS]) {
    for (let l = MIN_LIGHTNESS; l <= MAX_LIGHTNESS + 0.001; l += 0.05) {
      const at = spotAt(color, l);
      const spot = areaColor(at.x / AREA_WIDTH, at.y / AREA_HEIGHT, l);
      assert.ok(spot.c <= maxChroma(l, spot.h) + 1e-6, `${color} at ${l}`);
      assert.ok(inGamut(lchToRgb({ ...spot, c: Math.max(0, spot.c - 0.001) })), `${color} at ${l}`);
    }
  }
});

test("a marker says what it is and whether it is lighter or darker", () => {
  assert.equal(markerText("the app's purple", 0.01), "The app's purple.");
  assert.equal(markerText("the app's purple", -0.08), "The app's purple, a little darker than this.");
  assert.equal(markerText("Bike log", 0.2), "Bike log, lighter than this.");
});

test("hovering a marker never says it doesn't exist, also far from its lightness", async () => {
  // a grey of lightness 0.7: the slider stands there, well above the purple's 0.58
  const { view, area } = picker("#9e9e9e");
  const at = spotAt("#7654ff", hexToLch("#9e9e9e").l);
  await fire(area, "PointerMove", { clientX: at.x, clientY: at.y - 3, pointerType: "mouse" });
  assert.match(view.text(), /The app's purple, (a little )?darker than this\./);
  assert.doesNotMatch(view.text(), /Not this strong/);
});

test("a spot that is too strong names the way on the slider that helps", () => {
  const { h: hue } = hexToLch("#7654ff");
  assert.equal(notThisStrong(0.7, 0.22, hue),
    "Not this strong at this lightness. Make it darker for a stronger purple.");
  assert.match(notThisStrong(0.45, 0.2, hexToLch("#22c55e").h), /lighter|any lightness/);
  assert.equal(notThisStrong(0.6, 0.39, hue), "Not this strong at any lightness.");
});
