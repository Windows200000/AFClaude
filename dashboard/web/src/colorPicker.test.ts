import assert from "node:assert/strict";
import { test } from "node:test";
import { readFileSync } from "node:fs";
import { h } from "preact";
import {
  CHECKS, DEFAULT_CHECKS, rgbToLab, shown, simulate, type Rgb, hexToLch, hexToRgb, inGamut, judge, lchToRgb, maxChroma, STATUS_COLORS, BACKGROUNDS, type CheckId,
} from "./colorMath.ts";
import {
  AREA_HEIGHT, AREA_WIDTH, areaPoint, areaSpot, BEST_SHARE, borders, brushes, cellColor,
  COLOR_COLUMNS, COLOR_ROWS, ColorPicker, colorRows, COLUMNS, drawSlice, FREE_BELOW, hatchLevel, keyStep, markStrengths,
  MARKS, MAX_LIGHTNESS, MIN_LIGHTNESS, overlay, parseColor, positionHex, ROWS, shortReasons, slice, spotLch, spotOf, underWhite, blocks, CHECK_BLOCKS, CHECK_CONTRASTS, CHECK_FADES, checkLook, inks,
} from "./colorPicker.ts";
import { chromaAt, saturationAt, stops, toe, toeInverse } from "./okhsl.ts";
import { ownLooks } from "./components/pageCopy.ts";
import { sample } from "./preview/samples.ts";
import { DEFAULT_PALETTE, projectsSeen, ROLE_COLORS, roleVariables, rolesSeen, statusColors, type Colors }
  from "./palette.ts";
import { contrast, mix } from "./projectColor.ts";
import { settle, type FakeElement } from "./testing/dom.ts";

const style = readFileSync(new URL("./styles.css", import.meta.url), "utf8");
import { mount } from "./testing/mount.ts";
import { ProjectSettings } from "./views/projectSettings.ts";
import type { Role } from "./views/types.ts";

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

/** What the code field shows. */
const codeOf = (view: { root: FakeElement }): string =>
  String(view.root.all().find((element) => element.getAttribute("aria-label") === "Colour code")!.value);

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

test("the area: one hue, saturation across, lightness up, always the whole rectangle", () => {
  const top = areaSpot(0, 0, 200);
  assert.ok(top.s === 0 && Math.abs(top.l - MAX_LIGHTNESS) < 1e-9);
  const corner = areaSpot(2, 2, 200);
  assert.ok(Math.abs(corner.l - MIN_LIGHTNESS) < 1e-9 && corner.s === 1);
  const at = areaPoint(areaSpot(0.3, 0.6, 10));
  assert.ok(Math.abs(at.x - 0.3) < 1e-9 && Math.abs(at.y - 0.6) < 1e-9);
  for (let hue = 0; hue < 360; hue += 15) {
    for (const x of [0, 0.5, 1]) {
      for (const y of [0, 0.5, 1]) assert.ok(inGamut(lchToRgb(spotLch(areaSpot(x, y, hue)))), `${hue} ${x} ${y}`);
    }
  }
});

test("Okhsl: saturation runs to what the screen has, evenly and both ways", () => {
  for (const hue of [30, 110, 264, 330]) {
    for (const l of [0.35, 0.6, 0.85]) {
      const row = stops(l, hue);
      assert.ok(Math.abs(chromaAt(1, row) - maxChroma(l, hue)) < 1e-6);
      let before = -1;
      for (let s = 0; s <= 1.0001; s += 0.05) {
        const c = chromaAt(s, row);
        assert.ok(c >= before);
        before = c;
        assert.ok(Math.abs(chromaAt(saturationAt(c, row), row) - c) < 1e-6);
      }
    }
  }
  assert.ok(Math.abs(toeInverse(toe(0.7)) - 0.7) < 1e-9);
  const spot = spotOf(hexToLch("#2a8fa8"));
  assert.equal(positionHex(spot), "#2a8fa8");
});

test("arrow keys step across the slice, page keys through the hues", () => {
  const at = { l: 0.6, s: 0.5, h: 1 };
  assert.ok(Math.abs((keyStep(at, "ArrowRight", false)?.s ?? 0) - 0.53) < 1e-9);
  assert.ok(Math.abs((keyStep(at, "ArrowUp", true)?.l ?? 0) - 0.65) < 1e-9);
  assert.equal(keyStep({ ...at, s: 0 }, "ArrowLeft", false)?.s, 0);
  assert.equal(keyStep(at, "PageDown", false)?.h, 351);
  assert.equal(keyStep(at, "Tab", false), null);
});

test("other colours show near their hue only, at most a few, fading", () => {
  assert.deepEqual(markStrengths([200, 215, 240], 200).map((value) => value.toFixed(1)), ["1.0", "0.8", "0.0"]);
  assert.equal(markStrengths([200, 201, 202, 203, 204], 200).filter((value) => value > 0).length, MARKS);
  assert.ok(markStrengths([359], 3)[0] === 1);
});

const cells = [...new Array(COLUMNS * ROWS).keys()];
const PROJECTS = ["#9c585f", "#8885e1", "#8c8b25", "#1e90a0"].map((color, at) => ({ name: `p${at}`, color }));

test("the overlay agrees with judge() for every cell, whatever the hue, the projects and the checks", () => {
  const sets: [readonly { name: string; color: string }[], readonly CheckId[]][] = [
    [PROJECTS, DEFAULT_CHECKS], [OTHERS, ["others"]], [PROJECTS, ["deutan", "mono"]], [[], ["contrast", "high"]]];
  for (const hue of [20, 144, 262]) {
    for (const [others, checks] of sets) {
      const rules = judge(others, checks);
      const shade = overlay(hue, rules);
      const scores = cells.map((at) => {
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
  const others = [0.45, 0.6, 0.75].map((l, at) => ({ name: `p${at}`, color: positionHex({ l, s: 0.6, h: 30 }) }));
  for (const check of CHECKS) {
    const rules = judge(others, [check.id]);
    const hatched = [30, 140, 260].flatMap((hue) => {
      const { levels } = overlay(hue, rules);
      return cells.filter((at) => levels[at]! > 0);
    });
    assert.ok(hatched.length > 30, `${check.id}: ${hatched.length}`);
  }
});

test("the colours: the look's own shade, over the whole rectangle", () => {
  const dark = new Uint8ClampedArray(4 * COLOR_COLUMNS * COLOR_ROWS);
  const light = new Uint8ClampedArray(4 * COLOR_COLUMNS * COLOR_ROWS);
  colorRows(30, "dark", dark);
  colorRows(30, "light", light);
  const at = 4 * (COLOR_COLUMNS * COLOR_ROWS / 2 + 3);
  assert.ok(light[at]! > dark[at]!);
  assert.ok(dark.every((value, index) => index % 4 !== 3 || value === 255));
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
  for (const name of ["drawImage", "fillRect", "putImageData", "stroke"]) assert.ok(calls.includes(name), name);
});

test("a new hue's overlay is quick once worked out, with 10 projects and every check on", () => {
  const others = Array.from({ length: 10 }, (_, at) => ({ name: `p${at}`,
    color: positionHex({ l: 0.6, s: 0.7, h: at * 36 }) }));
  const rules = judge(others, DEFAULT_CHECKS);
  const hues = Array.from({ length: 30 }, (_, at) => at * 12);
  for (const hue of hues) overlay(hue, rules);
  // this process's own computing time: the clock on the wall also counts what else the machine is doing
  const start = process.cpuUsage();
  for (const hue of hues) slice(hue, rules);
  const each = process.cpuUsage(start).user / 1000 / hues.length;
  // some 4 ms on the server it was built on; far above that only if the work per step has grown a lot
  assert.ok(each < 40, `${each.toFixed(1)} ms per slice`);
});

test("hatching gets denser with the score", () => {
  assert.deepEqual([0, 0.4, 0.6, 1.5, 5].map(hatchLevel), [0, 0, 1, 2, 3]);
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
  await fire(area, "PointerDown", { clientX: AREA_WIDTH - 1, clientY: 1, pointerId: 1 });
  assert.equal(chosen.length, 0);
  const x = AREA_WIDTH * 0.2;
  const y = AREA_HEIGHT / 2;
  await fire(area, "PointerMove", { clientX: x, clientY: y, pointerType: "mouse" });
  const there = positionHex(areaSpot(x / AREA_WIDTH, y / AREA_HEIGHT, hue));
  // the drag shows the colour at once and tells the caller only where it ends
  assert.equal(codeOf(view), there);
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

test("the hue slider keeps the chosen spot: same lightness and saturation", async () => {
  const { chosen, one } = picker("#2a8fa8");
  const slider = one((element) => element.type === "range");
  slider.value = "30";
  await fire(slider, "input");
  const picked = hexToLch(chosen[0]!);
  const before = spotOf(hexToLch("#2a8fa8"));
  assert.ok(Math.abs(picked.h - 30) < 2 && Math.abs(picked.l - before.l) < 0.01);
  assert.ok(Math.abs(spotOf(picked).s - before.s) < 0.03);
});

test("a typed or pasted code moves the picker at once; a wrong one changes nothing", async () => {
  assert.equal(parseColor("ABC"), "#aabbcc");
  assert.equal(parseColor(" #2a8fa8 "), "#2a8fa8");
  assert.equal(parseColor("#2a8f"), null);
  assert.equal(parseColor("red"), null);
  const { view, chosen, one } = picker();
  const field = one((element) => element.getAttribute("aria-label") === "Colour code");
  const type = async (value: string, inputType = "insertText") => {
    field.value = value;
    await fire(field, "input", { inputType });
  };
  await type("#c");
  await type("#c33");
  assert.equal(chosen.length, 0, "three typed characters may be the start of six");
  await fire(field, "KeyDown", { key: "Enter" });
  assert.deepEqual(chosen, ["#cc3333"]);
  await type("3a8f2a");
  assert.equal(chosen.at(-1), "#3a8f2a");
  await type("zz");
  assert.equal(chosen.length, 2);
  assert.match(view.text(), /Not a colour code/);
  await type("#abc", "insertFromPaste");
  assert.equal(chosen.at(-1), "#aabbcc");
  assert.doesNotMatch(view.text(), /Not a colour code/);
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

test("the contrast checks are their contrast, no colour vision is white, black and grey", () => {
  const { contrast: low, high } = CHECK_CONTRASTS;
  // on: black on purple at the check's own least, black on yellow far above it, in either look
  assert.ok(contrast(low.text, low.ground) >= 4.5 && contrast(low.text, low.ground) < 4.7);
  assert.ok(contrast(high.text, high.ground) >= 14);
  for (const id of ["contrast", "high"] as const) {
    const { ground, text } = CHECK_CONTRASTS[id];
    const look = checkLook(id);
    assert.deepEqual([look.fill, look.rim, look.ink, look.over], [ground, ground, text, undefined]);
    assert.equal(look.off, `color-mix(in srgb, ${ground} 28%, var(--surface))`);
    // off: a weak wash under the page's words, readable and clearly not the fill
    for (const theme of [":root {", ':root[data-theme="light"] {']) {
      const rules = style.slice(style.indexOf(theme));
      const value = (name: string) => new RegExp(`--${name}: (#[0-9a-f]{6});`).exec(rules)![1]!;
      const wash = mix(ground, value("surface"), 0.28);
      assert.ok(contrast(value("fg"), wash) >= 7, `${id} ${theme} ${contrast(value("fg"), wash)}`);
      // yellow's wash on white is pale, not darker: told apart as colours, not by lightness
      const [a, b] = [rgbToLab(hexToRgb(wash)), rgbToLab(hexToRgb(ground))];
      assert.ok(Math.hypot(...a.map((value, at) => value - b[at]!)) >= 0.12, `${id} ${theme}`);
    }
  }
  for (const color of CHECK_BLOCKS.mono) assert.match(color, /^#(..)\1\1$/);
  assert.doesNotMatch(checkLook("mono").fill, /#(?!(..)\1\1)/);
  assert.equal(blocks(["#000000", "#ffffff"]), "linear-gradient(105deg, #000000 0% 50%, #ffffff 50% 100%)");
});

test("the colour blindness checks fade between colours that get confused, under words that can be read", () => {
  for (const id of ["deutan", "protan", "tritan"] as const) {
    const [a, b] = CHECK_FADES[id];
    const look = checkLook(id);
    assert.equal(look.fill, `linear-gradient(105deg, ${a} 30%, ${b} 70%)`);
    assert.ok(contrast(look.ink, a) >= 4.5 && contrast(look.ink, b) >= 4.5, id);
    const apart = (one: Rgb, two: Rgb) => Math.hypot(...rgbToLab(one).map((value, at) => value - rgbToLab(two)[at]!));
    const seen = apart(simulate(hexToRgb(a), id), simulate(hexToRgb(b), id));
    assert.ok(seen < apart(hexToRgb(a), hexToRgb(b)), `${id} ${seen} ${apart(hexToRgb(a), hexToRgb(b))}`);
  }
});

test("words on blocks take one ink, or black and white block by block, always readable", () => {
  assert.deepEqual(inks(CHECK_BLOCKS.all), { ink: "#ffffff" });
  assert.deepEqual(inks(["#000000", "#ffffff", "#ffd400"]),
    { ink: "#000000", over: blocks(["#ffffff", "currentColor", "currentColor"]) });
  for (const mode of ["dark", "light"] as const) {
    const list = STATUS_COLORS.map((spot) => spot[mode]);
    const { ink, over } = inks(list);
    const other = ink === "#000000" ? "#ffffff" : "#000000";
    list.forEach((color) => assert.ok(contrast(ink, color) >= 4.5 || contrast(other, color) >= 4.5 && over !== undefined));
  }
});

test("status colours and other projects show the very colours the dashboard draws", () => {
  const { one } = picker();
  const fill = (name: string) => one((node) => node.name === name).getAttribute("data-fill");
  assert.equal(fill("status"), blocks(STATUS_COLORS.map((spot) => spot.dark)));
  assert.equal(fill("others"), blocks(OTHERS.map((other) => shown(other.color, "dark").fill)));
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

test("every fixed colour has a place on the area", () => {
  for (const color of [...STATUS_COLORS.map((spot) => spot.dark), "#19838f"]) {
    const own = hexToLch(color);
    assert.ok(own.c <= maxChroma(own.l, own.h) + 0.001);
    assert.ok(inGamut(lchToRgb({ ...own, c: own.c * 0.99 })));
  }
});

function settings(role: Role = "owner", start: Colors = { ...DEFAULT_PALETTE, checks: ["others"] }) {
  let projects = sample("typical").projects;
  const defaults = Object.fromEntries(projects.map((project) => [project.id, project.color]));
  let colors = start;
  const changes: [string, string][] = [];
  const onColor = (id: string, color: string): void => {
    changes.push([id, color]);
    projects = projects.map((project) => project.id === id ? { ...project, color } : project);
    void view.redraw(element());
  };
  const onColors = (next: Colors): void => {
    colors = next;
    void view.redraw(element());
  };
  const element = () => h(ProjectSettings, { projects, colors, onColors, onColor, defaults, role });
  const view = mount(element());
  const find = (match: (node: FakeElement) => boolean): FakeElement => {
    const found = view.root.all().find((node) => node.localName === "button" && match(node));
    assert.ok(found !== undefined);
    return found;
  };
  const named = (name: string) => find((node) => node.textContent === name);
  const hide = (name: string) => find((node) => node.getAttribute("aria-label") === `Hide ${name}`);
  return { view, changes, named, hide, find, colors: () => colors,
    project: (id: string) => projects.find((item) => item.id === id)! };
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

test("a meaning's colour is changed like a project's, and goes back to its default", async () => {
  const { view, named, colors } = settings();
  await view.press(named("errors"));
  await view.press(named("Suggest a colour"));
  assert.match(colors().shared.errors ?? "", /^#/);
  assert.equal(statusColors(rolesSeen(colors())).find((one) => one.label === "errors")!.dark
    === STATUS_COLORS[2]!.dark, false);
  await view.press(named("Back to default"));
  assert.deepEqual(colors().shared, {});
});

test("only owners change the shared colours; everyone may have their own, which are remembered", async () => {
  for (const role of ["viewer", "editor", "manager"] as const) {
    const { view, named, changes, colors, project } = settings(role);
    assert.ok(named("Personal colours"));
    assert.ok(!view.root.all().some((node) => node.getAttribute("role") === "application"), role);
    assert.match(view.text(), /Your role may not change them/);
    await view.press(named("Personal colours"));
    assert.ok(!colors().onlyMe, "the warning comes first");
    await view.press(named("Use personal colours"));
    assert.ok(colors().onlyMe);
    assert.match(view.text(), /Your own colours/);
    await view.press(named("Suggest a colour"));
    const mine = colors().own.projects.garden!;
    assert.equal(changes.length, 0, "the shared one stays");
    assert.equal(projectsSeen(colors(), [project("garden")])[0]!.color, mine);
    await view.press(named("Personal colours"));
    assert.equal(projectsSeen(colors(), [project("garden")])[0]!.color, project("garden").color);
    assert.equal(colors().own.projects.garden, mine);
  }
});

test("\"Personal colours\" is a filling button; its warning of more upkeep is a popup, asked before it fills", async () => {
  const { view, named, colors } = settings();
  const only = () => named("Personal colours");
  const popup = () => view.root.all().filter((node) => node.localName === "dialog");
  assert.ok(only().className.split(" ").includes("flow"));
  assert.equal(only().getAttribute("aria-pressed"), "false");
  assert.doesNotMatch(view.text(), /More upkeep/, "nothing stands beside the button (D-610)");
  await view.press(only());
  assert.equal(popup().length, 1);
  assert.match(view.text(), /More upkeep: you choose every new project's colour a second time/);
  await view.press(named("Keep shared colours"));
  assert.equal(popup().length, 0);
  assert.ok(!colors().onlyMe);
  await view.press(only());
  await view.press(named("Use personal colours"));
  assert.equal(only().getAttribute("aria-pressed"), "true");
  assert.equal(popup().length, 0);
  await view.press(only());
  assert.equal(popup().length, 0, "switching off asks nothing");
  assert.ok(!colors().onlyMe);
});

test("each set has its own checks: everyone's with the shared colours, one's own with one's own", async () => {
  const { view, named, colors } = settings("owner", DEFAULT_PALETTE);
  const check = (name: string) => view.root.all().find((node) => node.name === name)!;
  assert.match(view.text(), /Checks for everyone/);
  await view.press(check("mono"));
  assert.ok(!colors().checks.includes("mono"));
  assert.equal(colors().own.checks, undefined);
  await view.press(named("Personal colours"));
  await view.press(named("Use personal colours"));
  assert.match(view.text(), /Your own checks/);
  assert.ok(!pressed(check("mono")), "one's own start from everyone's");
  await view.press(check("tritan"));
  assert.ok(!colors().own.checks!.includes("tritan"));
  assert.ok(colors().checks.includes("tritan"), "everyone's stay");
  await view.press(named("Personal colours"));
  assert.ok(pressed(check("tritan")));
});

test("a chosen meaning colour takes over its variables, readable in both looks", () => {
  for (const mode of ["dark", "light"] as const) {
    for (const role of ROLE_COLORS) {
      for (const [name, value] of Object.entries(roleVariables(role.id, "#2a8fa8", mode))) {
        assert.ok(name.startsWith("--") && value.length > 0, name);
      }
    }
    assert.ok(contrast(roleVariables("errors", "#22c55e", mode)["--status-error"]!, BACKGROUNDS[mode]) >= 4.5);
    assert.ok(contrast(roleVariables("errors", "#22c55e", mode)["--blocked"]!, "#ffffff") >= 4.5);
  }
});

test("a highlighted project's colour chip leaks, the others do not (D-503)", () => {
  const [first, second] = sample("typical").projects;
  const projects = [{ ...first!, highlighted: true }, { ...second!, highlighted: false }];
  const view = mount(h(ProjectSettings, { colors: DEFAULT_PALETTE, onColors: () => {}, onColor: () => {}, defaults: {},
    role: "owner", projects }));
  const chips = view.root.all().filter((node) => node.className.includes("cp-project "));
  const leaks = (name: string) => chips.find((chip) => chip.textContent.includes(name))!.className.includes("marked-host");
  assert.deepEqual([leaks(first!.name), leaks(second!.name)], [true, false]);
});

// the light/dark change's copy of the page (components/pageCopy.ts): a clone has the live look's colours and
// words, so the list and the picker make their own double in the copy's look
test("in a change of look, the copy of the Personalisation page gets the other look's colours and words", () => {
  const view = mount(h(ProjectSettings, { projects: sample("typical").projects, colors: DEFAULT_PALETTE, onColors: () => {},
    onColor: () => {}, defaults: {}, role: "owner" }));
  const role = ROLE_COLORS[0]!;
  const press = view.root.all().find((one) => one.localName === "button" && one.textContent === role.label)!;
  press.dispatch("click");
  return settle().then(() => {
    const part = (name: string): FakeElement => view.root.all().find((one) =>
      String(one.className).split(" ").includes(name) || one.getAttribute("class") === name)!;
    for (const name of ["cp-choice", "cp"]) {
      const make = ownLooks.get(part(name) as unknown as Element);
      assert.ok(make !== undefined, `${name} makes no double`);
      const double = view.document.createElement("div");
      const undo = make(double as unknown as HTMLElement, "light");
      if (name === "cp") assert.equal(codeOf({ root: double }), role.light);
      else assert.ok(double.all().some((one) => one.getAttribute("data-color") === role.light));
      if (undo) undo();
      assert.equal(double.childNodes.length, 0);
    }
    assert.equal(codeOf(view), role.dark);
  });
});
