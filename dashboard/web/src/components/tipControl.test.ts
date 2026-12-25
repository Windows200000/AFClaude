// Who is explained when: the shake, the held finger that slides on, letting go, the mouse's rests, and where
// the hint and the colour go.
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { motionLevel, ripplePath, setMotion, tipFlowOut, tipFlowOver, tipPop, tipRipple } from "../motion.ts";
import { clearOf, contrast, HINT_HEIGHT, HINT_WIDTH, hintPlace, inkFor, isColour, mix, parseColor, type Rgb, solid }
  from "./tipColor.ts";
import { LONG_PRESS_MS, QUIET_MS, REST_MS, ShakeDetector, SHAKE_MS, TipController, type TipHandle, WARM_MS,
  WARM_REST_MS } from "./tipControl.ts";

/** Positions 40 ms apart; whether any of them made a shake. */
function shaken(points: readonly (readonly [number, number])[], step = 40): boolean {
  const detector = new ShakeDetector();
  return points.map(([x, y], index) => detector.add(x, y, index * step)).includes(true);
}

const xs = (...values: number[]): (readonly [number, number])[] => values.map((x) => [x, 100] as const);

test("a quick back and forth is a shake, sideways or up and down", () => {
  assert.equal(shaken(xs(100, 140, 100, 140, 100)), true);
  assert.equal(shaken(xs(100, 140, 100, 140, 100).map(([x, y]) => [y, x] as const)), true);
  // small steps on the way, as real events come
  assert.equal(shaken(xs(100, 115, 130, 145, 125, 105, 120, 140, 118, 100), 30), true);
});

test("normal movement is not a shake: reading, going to a neighbour and back, trembling, slowness", () => {
  assert.equal(shaken(xs(10, 60, 120, 180, 240, 300, 360)), false, "along a line");
  assert.equal(shaken(xs(360, 200, 20, 90, 180, 300)), false, "the eyes' way back to the next line");
  assert.equal(shaken(xs(100, 160, 100, 160)), false, "to the next button, back and there again");
  assert.equal(shaken(xs(100, 112, 101, 113, 100, 114, 102, 112, 100)), false, "an unsteady hand");
  assert.equal(shaken(xs(100, 140, 100, 140, 100, 140, 100), SHAKE_MS / 2), false, "slowly");
});

function setup(t: TestContext) {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const log: string[] = [];
  /** The page's selection, and every time the controller put one back. */
  let selected: string | null = null;
  const restored: string[] = [];
  const tips = new Map<unknown, TipHandle>();
  const under = new Map<number, unknown>();
  const make = (name: string, kind: { control?: boolean; content?: boolean; focusable?: boolean } = {}): void => {
    const tip: TipHandle = {
      control: kind.control === true, content: kind.content === true, focusable: kind.focusable === true,
      contains: (node) => node === name,
      inBubble: (node) => node === `${name}:bubble`,
      show: (by) => { log.push(`show ${name} ${by}`); },
      hide: (why) => { log.push(`hide ${name} ${why}`); },
      stir: () => {},
      dodge: () => { log.push(`dodge ${name}`); },
    };
    tips.set(name, tip);
    tips.set(`${name}:bubble`, tip);
  };
  const controller = new TipController({
    anchorOf: (node) => tips.get(node) ?? null,
    hit: (x) => under.get(Math.floor(x / 100)) ?? null,
    selection: () => {
      const key = selected;
      return key === null ? null : { key, restore: () => { selected = key; restored.push(key); } };
    },
    now: () => Date.now(),
  });
  const at = (target: unknown, x = 0, y = 0, pointerType = "touch") =>
    ({ target, pointerType, clientX: x, clientY: y });
  const mouse = (target: unknown, x = 0, y = 0) => at(target, x, y, "mouse");
  return {
    log, controller, make, under, at, mouse,
    tick: (ms: number) => t.mock.timers.tick(ms),
    select: (value: string | null) => { selected = value; },
    selected: () => selected,
    restored,
    shake: (event: (x: number) => ReturnType<typeof at>) => {
      for (const x of [0, 40, 0, 40, 0]) {
        t.mock.timers.tick(30);
        controller.pointerMove(event(x));
      }
    },
  };
}

/** A click, and whether it was taken away. */
function click(controller: TipController, target: unknown, hover = false, verbose = false): boolean {
  let stopped = false;
  controller.click({ target, preventDefault: () => { stopped = true; }, stopPropagation: () => {} }, hover, verbose);
  return stopped;
}

test("a held finger slides from one thing to the next, pops on letting go and presses nothing", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.make("b", { content: true });
  s.under.set(1, "b").set(2, null);
  s.controller.pointerDown(s.at("a", 10, 10));
  s.tick(LONG_PRESS_MS);
  assert.equal(s.controller.owns, true, "the page does not scroll now");
  s.controller.pointerMove(s.at("a", 130, 10));
  s.controller.pointerMove(s.at("a", 230, 10));
  assert.deepEqual(s.log, ["show a touch", "hide a moved", "show b touch"], "nothing there: it stays");
  s.controller.pointerUp(s.at("a", 230, 10));
  assert.equal(s.log.at(-1), "hide b pop");
  assert.equal(click(s.controller, "a"), true);
  assert.equal(click(s.controller, "a"), false, "the next tap presses");
});

test("a touch the browser took over still ends at the touch's end", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.controller.pointerDown(s.at("a"));
  s.tick(LONG_PRESS_MS);
  s.controller.pointerCancel();
  assert.deepEqual(s.log, ["show a touch"]);
  s.controller.lift();
  assert.deepEqual(s.log, ["show a touch", "hide a pop"]);
});

test("a finger that moves before the long press scrolls as usual", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.controller.pointerDown(s.at("a", 10, 10));
  s.tick(LONG_PRESS_MS / 2);
  s.controller.pointerMove(s.at("a", 10, 40));
  s.tick(LONG_PRESS_MS);
  assert.equal(s.controller.owns, false);
  s.controller.pointerCancel();
  assert.deepEqual(s.log, []);
});

test("shaking pops it, under a finger and under a mouse, and it stays away for a moment", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.make("b", { control: true });
  s.controller.pointerDown(s.at("a"));
  s.tick(LONG_PRESS_MS);
  s.shake((x) => s.at("a", x));
  assert.deepEqual(s.log, ["show a touch", "hide a pop"]);
  s.controller.pointerUp(s.at("a"));
  assert.equal(click(s.controller, "a"), true, "still no press");

  s.log.length = 0;
  s.tick(QUIET_MS);
  s.controller.pointerOver(s.mouse("b"));
  s.shake((x) => s.mouse("b", x));
  assert.deepEqual(s.log, ["show b mouse", "hide b pop"]);
  s.controller.pointerOver(s.mouse("a"));
  assert.equal(s.log.length, 2, "quiet right after");
  s.tick(QUIET_MS);
  s.controller.pointerOver(s.mouse("b"));
  assert.equal(s.log.length, 2, "not the same one again while the pointer is on its way");
  s.controller.pointerOver(s.mouse("a"));
  assert.equal(s.log.at(-1), "show a mouse", "something new");
  s.shake((x) => s.mouse("a", x));
  s.tick(QUIET_MS + REST_MS);
  s.controller.pointerMove(s.mouse("a", 5));
  assert.equal(s.log.at(-1), "show a mouse", "or the same after a rest");
});

test("a mouse waits on a text, but not while one is showing or has just closed", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.make("b", { content: true });
  s.make("c", { content: true });
  s.controller.pointerOver(s.mouse("a"));
  s.tick(REST_MS - 1);
  assert.deepEqual(s.log, []);
  s.tick(1);
  assert.deepEqual(s.log, ["show a mouse"]);
  s.controller.pointerOver(s.mouse("b"));
  s.tick(WARM_REST_MS);
  assert.equal(s.log.at(-1), "show b mouse");
  s.controller.pointerOver(s.mouse("nothing"));
  assert.equal(s.log.at(-1), "hide b pop", "leaving is letting go");
  s.tick(WARM_MS - 100);
  s.controller.pointerOver(s.mouse("c"));
  s.tick(WARM_REST_MS);
  assert.equal(s.log.at(-1), "show c mouse", "still warm");
  s.controller.pointerOver(s.mouse("nothing"));
  s.tick(WARM_MS + 1);
  s.log.length = 0;
  s.controller.pointerOver(s.mouse("a"));
  s.tick(WARM_REST_MS);
  assert.deepEqual(s.log, [], "cold again");
  s.select("words");
  s.tick(REST_MS);
  assert.deepEqual(s.log, [], "selected words are not covered");
});

test("a mouse closes it by leaving, Escape, a wheel or a press", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  for (const [close, how] of [[() => s.controller.pointerLeft(), "pop"], [() => s.controller.key("Escape"), "plain"],
    [() => s.controller.close(), "plain"], [() => { click(s.controller, "a", true); }, "plain"]] as const) {
    s.controller.pointerOver(s.mouse("nothing"));
    s.controller.pointerOver(s.mouse("a"));
    s.log.length = 0;
    close();
    assert.deepEqual(s.log, [`hide a ${how}`]);
  }
});

test("a selection made by the hold is never touched: not by opening, sliding, shaking or letting go", (t) => {
  const s = setup(t);
  s.make("text", { content: true });
  s.make("b", { content: true });
  s.under.set(1, "b");
  let stopped = false;
  s.controller.pointerDown(s.at("text", 10, 10));
  s.tick(LONG_PRESS_MS);
  s.select("word");
  s.controller.selectionChanged();
  assert.equal(s.log.at(-1), "dodge text");
  s.controller.contextMenu({ preventDefault: () => { stopped = true; }, stopPropagation: () => {} });
  assert.equal(stopped, false, "the browser's copy menu");
  assert.equal(s.controller.owns, false, "nothing of the touch is prevented");
  s.controller.pointerMove(s.at("text", 130, 10));
  s.controller.pointerUp(s.at("text", 130, 10));
  assert.equal(s.selected(), "word");
  assert.deepEqual(s.restored, []);
});

test("a shake that drags the selection along gives back what was selected when it began", (t) => {
  const s = setup(t);
  s.make("text", { content: true });
  s.controller.pointerDown(s.at("text"));
  s.tick(LONG_PRESS_MS);
  s.select("word");
  // a slow extension first: the person's own
  s.tick(100);
  s.controller.pointerMove(s.at("text", 10));
  s.select("word and more");
  s.controller.selectionChanged();
  s.tick(SHAKE_MS);
  s.controller.pointerMove(s.at("text", 0));
  s.shake((x) => {
    if (x > 0) s.select("word and more, dragged");
    return s.at("text", x);
  });
  assert.equal(s.log.at(-1), "hide text pop");
  assert.equal(s.selected(), "word and more");
  s.select("word and more, dragged");
  s.controller.pointerUp(s.at("text"));
  assert.equal(s.selected(), "word and more", "also after the finger is lifted");
});

test("where the browser takes the touch over, it follows the touch's own moves or goes quietly", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.make("b", { content: true });
  s.under.set(1, "b");
  s.controller.pointerDown(s.at("a"));
  s.tick(LONG_PRESS_MS);
  s.controller.touchMove(130, 0);
  assert.equal(s.log.length, 1, "the pointer still reports the finger");
  s.controller.pointerCancel();
  s.controller.touchMove(130, 0);
  assert.deepEqual(s.log, ["show a touch", "hide a moved", "show b touch"]);
  s.controller.lift("plain");
  assert.equal(s.log.at(-1), "hide b plain");
});

test("a bubble over a selection moves clear of it, its handles and its menu", () => {
  const bubble = { left: 0, top: 300, width: 200, height: 60 };
  assert.equal(clearOf(bubble, { left: 0, top: 600, width: 50, height: 20 }, 60, 780), null);
  for (const top of [120, 330, 400, 700]) {
    const to = clearOf(bubble, { left: 0, top, width: 50, height: 20 }, 60, 780);
    if (to === null) continue;
    assert.ok(to + bubble.height <= top - 64 || to >= top + 20 + 36, `${top} -> ${to}`);
  }
});

test("the hint stays on the screen: above, below at the top, pushed in at the edges", () => {
  const bubble = { left: 100, top: 200, width: 150, height: 40 };
  assert.deepEqual(hintPlace(bubble, 56, 390), { side: "above", shift: 0 });
  assert.equal(hintPlace({ ...bubble, top: 56 + HINT_HEIGHT - 1 }, 56, 390).side, "below");
  for (const left of [0, 8, 340]) {
    const narrow = { left, top: 200, width: 42, height: 40 };
    const middle = left + 21 + hintPlace(narrow, 0, 390).shift;
    assert.ok(middle - HINT_WIDTH / 2 >= 8 && middle + HINT_WIDTH / 2 <= 382, String(left));
  }
});

test("a tooltip's words and hint read at 4.5:1 whatever the thing's colour", () => {
  const rgb = (hex: string): Rgb => parseColor(hex)!.rgb;
  const looks = [{ surface: "#1f1f2a", text: "#ececf4", page: "#0d0d12", share: 0.28 },
    { surface: "#efeff5", text: "#16161f", page: "#f4f4f8", share: 0.24 }];
  const colours = ["#ffffff", "#000000", "#facc15", "#22c55e", "#ef4444", "#7654ff", "#38bdf8", "#0369a1"];
  for (const look of looks) {
    for (const colour of colours) {
      assert.ok(contrast(rgb(look.text), mix(rgb(colour), rgb(look.surface), look.share)) >= 4.5, colour);
      const ink = parseColor(inkFor(colour, look.page, look.text))!.rgb;
      assert.ok(contrast(ink, rgb(look.page)) >= 4.5, `hint ${colour}`);
    }
  }
  assert.equal(solid("rgba(56, 189, 248, 0.14)"), "rgb(56, 189, 248)");
  assert.equal(isColour("rgb(236, 236, 244)"), false);
  assert.equal(isColour("rgb(169, 169, 189)"), false);
  assert.equal(isColour("rgba(0, 0, 0, 0)"), false);
  assert.equal(isColour("color(srgb 0.46 0.33 1 / 0.15)"), true);
});

test("a rippling outline stays within its waves of the box and closes on itself", () => {
  const points = (amplitude: number) => ripplePath(200, 60, 10, amplitude, 1).slice(1, -1).split("L")
    .map((point) => point.split(" ").map(Number) as [number, number]);
  for (const amplitude of [0, 2.5]) {
    for (const [x, y] of points(amplitude)) {
      assert.ok(x >= -amplitude - 0.1 && x <= 200 + amplitude + 0.1 && y >= -amplitude - 0.1
        && y <= 60 + amplitude + 0.1, `${x} ${y}`);
    }
  }
  assert.notDeepEqual(points(2.5), points(0));
});

test("with animations off or reduced motion a tooltip only appears and goes", (t) => {
  t.after(() => setMotion("on"));
  let animated = 0;
  const bubble = { animate: () => { animated += 1; return {}; }, append: () => { animated += 1; } } as
    unknown as HTMLElement;
  const box = { left: 0, top: 0, width: 100, height: 40 };
  setMotion("off");
  assert.equal(motionLevel(), "off");
  // no document: anything that drew would throw
  tipFlowOut(bubble, box, "#fff", box);
  tipFlowOver(bubble, box, "#fff", { box, color: "#000" });
  tipRipple(bubble);
  tipPop(box, "#fff");
  setMotion("calm");
  tipPop(box, "#fff");
  assert.equal(animated, 0);
});
