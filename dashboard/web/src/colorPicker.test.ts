import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import {
  CHECKS, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, STATUS_COLORS, type CheckId,
} from "./colorMath.ts";
import {
  AREA_HEIGHT, AREA_WIDTH, areaColor, areaPixels, areaPoint, ColorPicker, hatchLevel, keyStep, MAX_AREA_CHROMA,
  MAX_LIGHTNESS, MIN_LIGHTNESS, notOnScreen, placeLabels, positionHex, shortReasons, underWhite,
} from "./colorPicker.ts";
import { sample } from "./preview/samples.ts";
import { contrast } from "./projectColor.ts";
import { settle, type FakeElement } from "./testing/dom.ts";
import { mount } from "./testing/mount.ts";
import { ProjectSettings } from "./views/projectSettings.ts";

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

const pixels = (): Uint8ClampedArray => new Uint8ClampedArray(4 * AREA_WIDTH * AREA_HEIGHT);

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

test("the area: one hue, colourfulness across, lightness up", () => {
  assert.deepEqual(areaColor(0, 0, 200), { l: MAX_LIGHTNESS, c: 0, h: 200 });
  const corner = areaColor(2, 2, 200);
  assert.ok(Math.abs(corner.l - MIN_LIGHTNESS) < 1e-9 && corner.c === MAX_AREA_CHROMA);
  const at = areaPoint(areaColor(0.3, 0.6, 10));
  assert.ok(Math.abs(at.x - 0.3) < 1e-9 && Math.abs(at.y - 0.6) < 1e-9);
});

test("arrow keys step across the slice, page keys through the hues", () => {
  const at = { l: 0.6, c: 0.05, h: 1 };
  assert.ok(Math.abs((keyStep(at, "ArrowRight", false)?.c ?? 0) - 0.06) < 1e-9);
  assert.ok(Math.abs((keyStep(at, "ArrowUp", true)?.l ?? 0) - 0.65) < 1e-9);
  assert.equal(keyStep({ ...at, c: 0 }, "ArrowLeft", false)?.c, 0);
  assert.equal(keyStep(at, "PageDown", false)?.h, 351);
  assert.equal(keyStep(at, "Tab", false), null);
});

test("the picture: clear where no colour exists, hatched where it clashes", () => {
  const plain = pixels();
  areaPixels(200, "dark", judge([], [], []), plain);
  const alpha = (x: number, y: number): number => plain[4 * (y * AREA_WIDTH + x) + 3]!;
  assert.equal(alpha(AREA_WIDTH - 1, AREA_HEIGHT / 2), 0);
  assert.equal(alpha(10, AREA_HEIGHT / 2), 255);
  const { h: hue, c, l } = hexToLch(OTHERS[0]!.color);
  const before = pixels();
  areaPixels(hue, "dark", judge([], [], []), before);
  const hatched = pixels();
  areaPixels(hue, "dark", judge(OTHERS, ["others"], []), hatched);
  const point = areaPoint({ l, c, h: hue });
  const start = 4 * (Math.round(point.y * AREA_HEIGHT) * AREA_WIDTH + Math.round(point.x * AREA_WIDTH));
  // a stripe passes within a period of any clashing spot
  assert.notDeepEqual([...hatched.slice(start, start + 4 * 16)], [...before.slice(start, start + 4 * 16)]);
});

test("the two looks draw the same slice differently", () => {
  const dark = pixels();
  const light = pixels();
  areaPixels(30, "dark", judge([], [], []), dark);
  areaPixels(30, "light", judge([], [], []), light);
  const at = 4 * (AREA_WIDTH * AREA_HEIGHT / 2 + 40);
  assert.ok(light[at]! > dark[at]!);
});

test("hatching gets denser with the score", () => {
  assert.deepEqual([0, 0.1, 0.3, 1, 5].map(hatchLevel), [0, 0, 1, 2, 3]);
});

test("the regions of the most similar colour are named, borders drawn between them", () => {
  const rules = judge(OTHERS, [], STATUS_COLORS);
  const out = pixels();
  const labels = areaPixels(hexToLch("#1e90a0").h, "dark", rules, out);
  assert.ok(labels.some((label) => label.text === "Garden planner"), JSON.stringify(labels));
  assert.ok(labels.length <= 5);
  assert.equal(labels.find((label) => label.text === "Garden planner")?.color,
    rules.against[0]!.shade.dark);
  assert.equal(rules.distances(hexToRgb("#1e90a0")).indexOf(Math.min(...rules.distances(hexToRgb("#1e90a0")))), 0);
});

test("a label sits where its region is widest, and not over another", () => {
  // 20 x 10: the left half is region 0, the right half region 1
  const regions = Array.from({ length: 200 }, (_, at) => at % 20 < 10 ? 0 : 1);
  const labels = placeLabels(regions, 20, [{ text: "a", color: "#000000" }, { text: "b", color: "#ffffff" }]);
  assert.deepEqual(labels.map((label) => label.text).sort(), ["a", "b"]);
  const a = labels.find((label) => label.text === "a")!;
  assert.ok(a.x < 0.5 && a.y > 0.2 && a.y < 0.8, JSON.stringify(a));
  assert.deepEqual(placeLabels(Array.from({ length: 200 }, () => -1), 20, []), []);
});

test("an empty spot says why, and which way there is colour", () => {
  const { h: hue } = hexToLch("#7654ff");
  assert.match(notOnScreen({ l: 0.8, c: 0.2, h: hue }), /this light\. Go down or left/);
  assert.match(notOnScreen({ l: 0.35, c: 0.17, h: hexToLch("#22c55e").h }), /this dark\. Go up or left/);
  assert.match(notOnScreen({ l: 0.6, c: 0.4, h: hue }), /Go left, or move the hue slider/);
});

test("reasons are cut to the strongest and a count", () => {
  assert.equal(shortReasons(["a"]), "a");
  assert.equal(shortReasons(["a", "b", "c"]), "a (and 2 more)");
});

test("the text under the area: most similar colour, the clash, never a lock", () => {
  const { view, area } = picker();
  assert.match(view.text(), /Most like Garden planner\. Clashes: too close to Garden planner/);
  assert.equal(area.getAttribute("tabIndex"), "0");
});

test("an arrow key on the area gives a new colour", async () => {
  const { chosen, area } = picker();
  assert.equal(await fire(area, "KeyDown", { key: "ArrowUp", shiftKey: true }), true);
  assert.equal(chosen.length, 1);
  assert.ok(Math.abs(hexToLch(chosen[0]!).l - hexToLch("#2a8fa8").l - 0.05) < 0.01, chosen[0]);
  assert.equal(await fire(area, "KeyDown", { key: "Tab", shiftKey: false }), false);
  assert.equal(chosen.length, 1);
});

test("a press picks, a move says what is there, an unavailable spot changes nothing", async () => {
  const { view, chosen, area } = picker("#2a8fa8");
  const hue = hexToLch("#2a8fa8").h;
  await fire(area, "PointerMove", { clientX: AREA_WIDTH - 1, clientY: AREA_HEIGHT / 2, pointerType: "mouse" });
  assert.match(view.text(), /No screen shows/);
  await fire(area, "PointerDown", { clientX: AREA_WIDTH - 1, clientY: AREA_HEIGHT / 2, pointerId: 1 });
  assert.equal(chosen.length, 0);
  const x = AREA_WIDTH * 0.2;
  const y = AREA_HEIGHT / 2;
  await fire(area, "PointerMove", { clientX: x, clientY: y, pointerType: "mouse" });
  assert.equal(chosen[0], positionHex(areaColor(x / AREA_WIDTH, y / AREA_HEIGHT, hue)));
});

test("the hue slider keeps lightness and colourfulness", async () => {
  const { chosen, one } = picker("#2a8fa8");
  const slider = one((element) => element.type === "range");
  slider.value = "30";
  await fire(slider, "input");
  const picked = hexToLch(chosen[0]!);
  assert.ok(Math.abs(picked.h - 30) < 2 && Math.abs(picked.l - hexToLch("#2a8fa8").l) < 0.01);
});

const pressed = (element: FakeElement): boolean => element.getAttribute("aria-pressed") === "true";

test("checks are buttons: all on by default, filled or not, one switched, all on and off", async () => {
  const { view, switched, one } = picker();
  const box = (name: string): FakeElement => one((element) => element.name === name);
  assert.deepEqual(CHECKS.filter((check) => pressed(box(check.id))).length, CHECKS.length);
  assert.ok(pressed(box("all")));
  await view.press(box("others"));
  assert.ok(!switched.at(-1)!.includes("others"));
  assert.ok(!pressed(box("others")) && !pressed(box("all")));
  assert.doesNotMatch(view.text(), /too close to/);
  await view.press(box("all"));
  assert.equal(switched.at(-1)?.length, CHECKS.length);
  await view.press(box("all"));
  assert.deepEqual(switched.at(-1), []);
  assert.match(view.text(), /No clashes/);
});

test("remembered checks come from the caller", () => {
  const { view } = picker("#2a8fa8", []);
  assert.match(view.text(), /No clashes/);
});

test("suggest gives a free colour", async () => {
  const { view, chosen } = picker("#2a8fa8", ["others", "status", "contrast"]);
  await view.press(view.button("Suggest a colour"));
  assert.deepEqual(judge(OTHERS, ["others", "status", "contrast"]).reasons(hexToRgb(chosen[0]!)), []);
});

test("white can be read on a darkened check colour", () => {
  for (const color of ["#ffffff", "#ffd400", "#19838f", "#000000"]) {
    assert.ok(contrast(underWhite(color), "#ffffff") >= 4.5, color);
  }
});

test("every mark lies on a slice where there is colour", () => {
  for (const color of [...STATUS_COLORS.map((spot) => spot.dark), "#19838f"]) {
    const own = hexToLch(color);
    assert.ok(own.c <= maxChroma(own.l, own.h) + 0.001);
    assert.ok(inGamut(lchToRgb({ ...own, c: own.c * 0.99 })));
  }
});

function settings() {
  let projects = sample("typical").projects;
  const changes: [string, string][] = [];
  const onColor = (id: string, color: string): void => {
    changes.push([id, color]);
    projects = projects.map((project) => project.id === id ? { ...project, color } : project);
    void view.redraw(element());
  };
  const element = () => h(ProjectSettings, { projects, onColor, checks: ["others"] as CheckId[],
    onChecks: () => {} });
  const view = mount(element());
  const find = (match: (node: FakeElement) => boolean): FakeElement => {
    const found = view.root.all().find((node) => node.localName === "button" && match(node));
    assert.ok(found !== undefined);
    return found;
  };
  const named = (name: string) => find((node) => node.textContent === name);
  const hide = (name: string) => find((node) => node.getAttribute("aria-label") === `Hide ${name}`);
  return { view, changes, named, hide, project: (id: string) => projects.find((item) => item.id === id)! };
}

test("one place for all: pressing another project moves that one, undo and as it was take back", async () => {
  const { view, changes, named, project } = settings();
  const first = project("garden").color;
  assert.ok(pressed(named("Garden planner")) && !pressed(named("Recipe box")));
  await view.press(named("Recipe box"));
  assert.ok(pressed(named("Recipe box")) && !pressed(named("Garden planner")));
  await view.press(named("Suggest a colour"));
  assert.equal(changes.at(-1)?.[0], "recipes");
  const recipes = changes.at(-1)![1];
  await view.press(named("Garden planner"));
  await view.press(named("Suggest a colour"));
  await view.press(named("Undo"));
  assert.equal(project("garden").color, first);
  assert.equal(project("recipes").color, recipes);
  await view.press(named("As it was"));
  assert.equal(project("recipes").color, sample("typical").projects[1]!.color);
});

test("another project's colour can be hidden from the checks and shown again", async () => {
  const { view, named, hide } = settings();
  assert.ok(hide("Garden planner").getAttribute("disabled") !== null, "the edited one is always shown");
  const marks = (): number => view.root.all().filter((node) => node.localName === "circle").length;
  const before = marks();
  await view.press(hide("Recipe box"));
  assert.ok(pressed(hide("Recipe box")));
  assert.equal(marks(), before - 1);
  await view.press(hide("Recipe box"));
  assert.equal(marks(), before);
  assert.ok(!pressed(named("Recipe box")));
});
