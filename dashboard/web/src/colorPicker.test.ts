import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import {
  CHECKS, DEFAULT_CHECKS, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, STATUS_COLORS, type CheckId,
} from "./colorMath.ts";
import {
  AREA_HEIGHT, AREA_WIDTH, areaColor, areaLabels, areaPoint, BEST_SHARE, borders, brushes, cellColor, chromaScale,
  COLOR_COLUMNS, COLOR_ROWS, ColorPicker, colorRows, COLUMNS, drawSlice, FREE_BELOW, hatchLevel, hueTable, keyStep, MAX_LIGHTNESS,
  MIN_LIGHTNESS, notOnScreen, overlay, placeLabels, positionHex, shortReasons, slice, underWhite,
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
  assert.ok(Math.abs(corner.l - MIN_LIGHTNESS) < 1e-9 && corner.c === chromaScale(200));
  const at = areaPoint(areaColor(0.3, 0.6, 10), 10);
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

/** The cells of a slice where a screen has a colour at the middle. */
const middles = (hue: number): number[] => [...hueTable(hue).exists.keys()].filter((at) => hueTable(hue).exists[at] === 2);

const PROJECTS = ["#9c585f", "#8885e1", "#8c8b25", "#1e90a0"].map((color, at) => ({ name: `p${at}`, color }));

test("the overlay agrees with judge() for every cell, whatever the hue, the projects and the checks", () => {
  const sets: [readonly { name: string; color: string }[], readonly CheckId[]][] = [
    [PROJECTS, DEFAULT_CHECKS], [OTHERS, ["others"]], [PROJECTS, ["deutan", "mono"]], [[], ["contrast", "high"]]];
  for (const hue of [20, 144, 262]) {
    for (const [others, checks] of sets) {
      const rules = judge(others, checks);
      const shade = overlay(hue, rules);
      const scores = middles(hue).map((at) => {
        const said = rules.assess(lchToRgb(cellColor(at % COLUMNS, Math.floor(at / COLUMNS), hue)));
        const distances = rules.distances(lchToRgb(cellColor(at % COLUMNS, Math.floor(at / COLUMNS), hue)));
        assert.equal(shade.regions[at], distances.indexOf(Math.min(...distances)), `hue ${hue} cell ${at}`);
        return { at, score: said.score };
      });
      const free = scores.map((cell) => cell.score).sort((one, two) => one - two)[Math.floor(scores.length
        * BEST_SHARE)]!;
      for (const { at, score } of scores) {
        const level = Math.fround(score) <= Math.fround(free) && score < FREE_BELOW ? 0 : hatchLevel(score);
        assert.equal(shade.levels[at], level, `hue ${hue} cell ${at}: ${score}`);
      }
    }
  }
});

test("the best spots of a slice stay unhatched where their clash is small", () => {
  const rules = judge(PROJECTS.slice(0, 3), DEFAULT_CHECKS);
  for (const hue of [0, 90, 200, 300]) {
    const cells = middles(hue);
    const { levels } = overlay(hue, rules);
    const free = cells.filter((at) => levels[at] === 0);
    assert.ok(free.length >= cells.length * 0.03 && free.length <= cells.length * 0.3, `${hue}: ${free.length}`);
    for (const at of free) {
      assert.ok(rules.assess(lchToRgb(cellColor(at % COLUMNS, Math.floor(at / COLUMNS), hue))).score < FREE_BELOW);
    }
  }
});

test("every check hatches on its own what fails it", () => {
  // projects at the slice's own hue, so that there is something to be too close to
  const others = [0.45, 0.6, 0.75].map((l, at) => ({ name: `p${at}`, color: positionHex({ l, c: 0.1, h: 30 }) }));
  for (const check of CHECKS) {
    const rules = judge(others, [check.id]);
    const hatched = [30, 140, 260].flatMap((hue) => {
      const { levels } = overlay(hue, rules);
      return middles(hue).filter((at) => levels[at]! > 0);
    });
    assert.ok(hatched.length > 30, `${check.id}: ${hatched.length}`);
  }
});

test("the colours: the look's own shade, and how far a screen has them", () => {
  const dark = new Uint8ClampedArray(4 * COLOR_COLUMNS * COLOR_ROWS);
  const light = new Uint8ClampedArray(4 * COLOR_COLUMNS * COLOR_ROWS);
  const widths = colorRows(30, "dark", dark);
  colorRows(30, "light", light);
  assert.ok(widths.every((width) => width > 0 && width <= AREA_WIDTH));
  const at = 4 * (COLOR_COLUMNS * COLOR_ROWS / 2 + 3);
  assert.ok(light[at]! > dark[at]!);
  assert.equal(dark[at + 3], 255);
});

test("borders run where the most similar colour changes", () => {
  const rules = judge(OTHERS, [], STATUS_COLORS);
  const hue = 150;
  const shade = overlay(hue, rules);
  const lines = borders(shade, rules.against.length);
  assert.ok(lines.length > 0 && lines.length % 4 === 0);
  assert.ok(lines.every((value) => value >= 0 && value <= AREA_WIDTH), "inside the area");
  assert.equal(borders({ ...shade, regions: shade.regions.map(() => 2) }, rules.against.length).length, 0);
});

/** A canvas that only notes what is asked of it. */
function recorder(): { context: CanvasRenderingContext2D; calls: string[] } {
  const calls: string[] = [];
  const context = new Proxy({} as Record<string, unknown>, {
    get: (target, name: string) => target[name] ?? ((...args: unknown[]) => {
      calls.push(name);
      if (name === "createImageData") return { data: new Uint8ClampedArray(4 * Number(args[0]) * Number(args[1])) };
      return name === "createPattern" ? {} : undefined;
    }),
  });
  return { context: context as unknown as CanvasRenderingContext2D, calls };
}

test("colours, stripes and borders are drawn in one go", () => {
  const { context, calls } = recorder();
  const brush = brushes(context, () => ({ getContext: () => context }) as unknown as HTMLCanvasElement);
  const rules = judge(OTHERS, DEFAULT_CHECKS);
  calls.length = 0;
  drawSlice(context, brush, 210, "dark", slice(210, rules));
  for (const name of ["clip", "drawImage", "fill", "stroke", "restore"]) assert.ok(calls.includes(name), name);
});

test("a new hue's overlay is quick once worked out, with 10 projects and every check on", () => {
  const others = Array.from({ length: 10 }, (_, at) => ({ name: `p${at}`,
    color: positionHex({ l: 0.6, c: 0.12, h: at * 36 }) }));
  const rules = judge(others, DEFAULT_CHECKS);
  const hues = Array.from({ length: 30 }, (_, at) => at * 12);
  for (const hue of hues) hueTable(hue);
  for (const hue of hues) overlay(hue, rules);
  const start = performance.now();
  for (const hue of hues) slice(hue, rules);
  const each = (performance.now() - start) / hues.length;
  // some 4 ms on the server it was built on; far above that only if the work per step has grown a lot
  assert.ok(each < 40, `${each.toFixed(1)} ms per slice`);
});

test("hatching gets denser with the score", () => {
  assert.deepEqual([0, 0.4, 0.6, 1.5, 5].map(hatchLevel), [0, 0, 1, 2, 3]);
});

test("the regions of the most similar colour are named", () => {
  const rules = judge(OTHERS, [], STATUS_COLORS);
  const hue = 210;
  const labels = areaLabels(hue, "dark", rules, overlay(hue, rules));
  assert.ok(labels.some((label) => label.text === "Garden planner"), JSON.stringify(labels));
  assert.ok(labels.length <= 5);
  assert.equal(labels.find((label) => label.text === "Garden planner")?.color, rules.against[0]!.shade.dark);
  assert.equal(rules.distances(hexToRgb("#1e90a0")).indexOf(Math.min(...rules.distances(hexToRgb("#1e90a0")))), 0);
});

test("names stay where they were while their region is still wide there", () => {
  const what = [{ text: "a", color: "#000000" }];
  const all = Array.from({ length: 200 }, () => 0);
  const first = placeLabels(all, 20, what);
  const before = [{ ...first[0]!, x: 0.4 }];
  assert.equal(placeLabels(all, 20, what, before)[0]?.x, 0.4);
  // the old spot belongs to another region now: the name moves
  const half = all.map((_, at) => at % 20 < 12 ? -1 : 0);
  assert.ok(placeLabels(half, 20, what, before)[0]!.x > 0.6);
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
  assert.match(view.text(), /Most similar: the colour of Garden planner\. Clashes: too close to Garden planner/);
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
  await fire(area, "PointerMove", { clientX: AREA_WIDTH - 1, clientY: 1, pointerType: "mouse" });
  assert.match(view.text(), /No screen shows/);
  await fire(area, "PointerDown", { clientX: AREA_WIDTH - 1, clientY: 1, pointerId: 1 });
  assert.equal(chosen.length, 0);
  const x = AREA_WIDTH * 0.2;
  const y = AREA_HEIGHT / 2;
  await fire(area, "PointerMove", { clientX: x, clientY: y, pointerType: "mouse" });
  const there = positionHex(areaColor(x / AREA_WIDTH, y / AREA_HEIGHT, hue));
  // the drag shows the colour at once and tells the caller only where it ends
  assert.match(view.text(), new RegExp(there));
  assert.equal(chosen.length, 0);
  await fire(area, "PointerUp", { pointerId: 1 });
  assert.deepEqual(chosen, [there]);
});

test("sliding the hue shows every step and tells the caller once", async () => {
  const seen: string[] = [];
  const chosen: string[] = [];
  const view = mount(h(ColorPicker, { value: "#2a8fa8", others: OTHERS, onChange: (color) => chosen.push(color),
    onPreview: (color) => seen.push(color) }));
  const slider = view.root.all().find((element) => element.type === "range")!;
  await fire(slider, "PointerDown", { pointerId: 1 });
  for (const hue of ["30", "90"]) {
    slider.value = hue;
    await fire(slider, "input");
  }
  assert.equal(chosen.length, 0);
  assert.ok(seen.length >= 2);
  await fire(slider, "PointerUp", { pointerId: 1 });
  assert.deepEqual(chosen, [seen.at(-1)]);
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
