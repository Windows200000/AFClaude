// Who is explained when: the shake, the held finger that slides on, letting go, the mouse's rests, and where
// the hint and the colour go.
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { flight, motionLevel, setMotion, tipFlowOut, tipPop, tipRecolor } from "../motion.ts";
import { dropStep, FINGER, LENS, shapeOf, stackAt, stretch, Wobble } from "./drop.ts";
import { blobsFor, contrast, HINT_HEIGHT, HINT_WIDTH, hintPlace, inkFor, isColour, mix, parseColor, type Rgb, solid }
  from "./tipColor.ts";
import { hexToRgb, rgbToLab, simulate } from "../colorMath.ts";
import { AGAIN_MS, IMITATED_MS, LONG_PRESS_MS, PRESS_DELAY_MS, STAY_MS, QUIET_MS, REST_MS, TipController, type TipHandle, WARM_MS, WARM_REST_MS }
  from "./tipControl.ts";

/** Positions this far apart in time; whether any of them burst it, and how much it wobbled at most. */
function moved(points: readonly (readonly [number, number])[], step = 40): { burst: boolean; most: number } {
  const wobble = new Wobble();
  let [burst, most] = [false, 0];
  points.forEach(([x, y], index) => {
    burst = wobble.add(x, y, index * step) || burst;
    most = Math.max(most, wobble.energy(index * step));
  });
  return { burst, most };
}

const xs = (...values: number[]): (readonly [number, number])[] => values.map((x) => [x, 100] as const);

test("a fast zigzag bursts it, sideways or up and down", () => {
  assert.equal(moved(xs(100, 140, 100, 140, 100)).burst, true);
  assert.equal(moved(xs(100, 160, 100, 160), 80).burst, true, "two quick turns are enough");
  assert.equal(moved(xs(100, 140, 100, 140, 100).map(([x, y]) => [y, x] as const)).burst, true);
  // small steps on the way, as real events come
  assert.equal(moved(xs(100, 115, 130, 145, 125, 105, 120, 140, 118, 100), 30).burst, true);
});

test("one swipe, a curve, reading, a neighbour and back, trembling, slowness: little wobble and no burst", () => {
  const curve = Array.from({ length: 20 }, (_, index) =>
    [200 + 80 * Math.cos(index / 12), 200 + 80 * Math.sin(index / 12)] as const);
  for (const [name, points, step, most] of [
    ["one swipe", xs(10, 60, 120, 180, 240, 300, 360), 30, 0],
    ["a curve", curve, 30, 0.2],
    ["the eyes' way back to the next line", xs(20, 110, 200, 290, 360, 190, 20, 90, 180, 270, 360, 190, 20), 220, 1.2],
    ["an unsteady hand", xs(100, 112, 101, 113, 100, 114, 102, 112, 100), 40, 0.5],
    ["slowly to and fro", xs(100, 140, 100, 140, 100, 140, 100, 140, 100), 700, 1],
  ] as const) {
    const found = moved(points, step);
    assert.equal(found.burst, false, name);
    assert.ok(found.most <= most, `${name}: ${found.most}`);
  }
});

/** A shake as a finger makes it: there and back `turns` times a second over `wide` pixels, a flat oval
 * rather than a line, unsteady by a pixel or two, sampled 120 times a second. Turns back before it burst. */
function turnsToBurst(wide: number, turns: number, angle = 0, oval = 0.2, seconds = 3): number | null {
  const wobble = new Wobble();
  for (let time = 0; time < seconds * 1000; time += 1000 / 120) {
    const phase = Math.PI * turns * time / 1000;
    const along = -wide / 2 * Math.cos(phase) + 1.5 * Math.sin(time / 7);
    const across = oval * wide / 2 * Math.sin(phase) + 1.5 * Math.cos(time / 11);
    if (wobble.add(200 + along * Math.cos(angle) - across * Math.sin(angle),
      400 + along * Math.sin(angle) + across * Math.cos(angle), time)) return Math.floor(time * turns / 1000);
  }
  return null;
}

test("D-524: shakes of 40, 150 and 380 px at 3 to 6 turns a second burst it after two or three turns", () => {
  for (const wide of [40, 150, 380]) {
    for (const turns of [3, 4, 5, 6]) {
      for (const angle of [0, Math.PI / 2, 0.7]) {
        const found = turnsToBurst(wide, turns, angle);
        assert.ok(found !== null && found <= 3, `${wide} px, ${turns}/s, ${angle}: ${found}`);
      }
    }
  }
});

test("slow to and fro of any width, round and round, and a small fidget never burst it", () => {
  for (const wide of [40, 150, 380]) {
    assert.equal(turnsToBurst(wide, 1.5, 0, 0.2, 8), null, `slow, ${wide} px`);
    for (const turns of [1, 3, 5]) assert.equal(turnsToBurst(wide, turns, 0, 1, 6), null, `round, ${wide} ${turns}`);
  }
  for (const turns of [3, 6, 9]) assert.equal(turnsToBurst(12, turns), null, `fidget ${turns}`);
});

test("the drop lags, overshoots once and rests; it stretches along its way and keeps its volume", () => {
  const body = { x: 0, y: 0, vx: 0, vy: 0 };
  let furthest = 0;
  for (let frame = 0; frame < 60; frame += 1) {
    dropStep(body, 100, 0, 0.016);
    if (frame === 1) assert.ok(body.x < 50, "lags");
    furthest = Math.max(furthest, body.x);
  }
  assert.ok(furthest > 101 && furthest < 115, `one soft swing: ${furthest}`);
  assert.ok(Math.abs(body.x - 100) < 0.5 && Math.abs(body.vx) < 3, "rests");
  assert.equal(stretch(0, 0), "none");
  assert.equal(stretch(0, 0.25), "rotate(0.000rad) scale(1.250, 0.800) rotate(0.000rad)");
  assert.equal(shapeOf({ x: 0, y: 0, vx: 0, vy: 0 }, 0, [1, 0], 0, 0.1), "none");
});

test("D-521: finger, magnifier and tooltip: clear of the finger, on the screen, not flipping to and fro", () => {
  const screen = { width: 390, ceiling: 60, floor: 780 };
  const bubble = { width: 240, height: 80 };
  const high = stackAt({ x: 200, y: 600 }, bubble, screen, null);
  assert.equal(high.side, "above");
  assert.equal(high.lens.y + LENS.height / 2, 600 - FINGER);
  assert.ok(high.bubble.top + bubble.height < high.lens.y - LENS.height / 2);
  assert.equal(stackAt({ x: 100, y: 600 }, bubble, { ...screen, width: 200 }, null).lens.width, 184);
  assert.equal(high.lens.x, 200);
  const low = stackAt({ x: 5, y: 150 }, bubble, screen, "above");
  assert.equal(low.side, "below");
  assert.equal(low.lens.y - LENS.height / 2, 150 + FINGER);
  assert.deepEqual([low.lens.x, low.bubble.left], [8 + LENS.width / 2, 8]);
  // right at the edge between the two it stays as it was
  const edge = 60 + FINGER + LENS.height + 24 + bubble.height;
  assert.equal(stackAt({ x: 200, y: edge + 10 }, bubble, screen, "below").side, "below");
  assert.equal(stackAt({ x: 200, y: edge + 10 }, bubble, screen, "above").side, "above");
});

function setup(t: TestContext) {
  t.mock.timers.enable({ apis: ["setTimeout", "Date"] });
  const log: string[] = [];
  let selected = false;
  let guarded = false;
  const tips = new Map<unknown, TipHandle>();
  const under = new Map<number, unknown>();
  const make = (name: string, kind: { control?: boolean; content?: boolean; focusable?: boolean } = {}): void => {
    const tip: TipHandle = {
      control: kind.control === true, content: kind.content === true, focusable: kind.focusable === true,
      contains: (node) => tips.get(node) === tip,
      inBubble: (node) => node === `${name}:bubble`,
      show: (by) => { log.push(`show ${name} ${by}`); },
      hide: (why) => { log.push(`hide ${name} ${why}`); },
      stir: () => {},
          };
    tips.set(name, tip);
    tips.set(`${name}:bubble`, tip);
  };
  const controller = new TipController({
    anchorOf: (node) => tips.get(node) ?? null,
    hit: (x) => under.get(Math.floor(x / 100)) ?? null,
    selecting: () => selected,
    guard: (on) => { guarded = on; },
    now: () => Date.now(),
  });
  const at = (target: unknown, x = 0, y = 0, pointerType = "touch") =>
    ({ target, pointerType, clientX: x, clientY: y });
  const mouse = (target: unknown, x = 0, y = 0) => at(target, x, y, "mouse");
  return {
    log, controller, make, under, at, mouse,
    tick: (ms: number) => t.mock.timers.tick(ms),
    select: (value: boolean) => { selected = value; },
    guarded: () => guarded,
    alias: (node: unknown, name: string) => { tips.set(node, tips.get(name)!); },
    tip: (name: string) => tips.get(name)!,
    /** A tap, then the finger down again and staying. */
    tapHold: (target: unknown, x = 0, y = 0) => {
      controller.pointerDown(at(target, x, y));
      controller.pointerUp(at(target, x, y));
      t.mock.timers.tick(100);
      controller.pointerDown(at(target, x, y));
      t.mock.timers.tick(STAY_MS);
    },
    shake: (event: (x: number) => ReturnType<typeof at>) => {
      for (const x of [0, 40, 0, 40, 0]) {
        t.mock.timers.tick(30);
        controller.pointerMove(event(x));
      }
    },
  };
}

/** A click, and whether it was taken away. */
function click(controller: TipController, target: unknown, hover = false): boolean {
  let stopped = false;
  controller.click({ target, preventDefault: () => { stopped = true; }, stopPropagation: () => {} }, hover);
  return stopped;
}

test("D-520 D-552: a held finger slides from one thing to the next, pops on letting go and presses nothing", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.make("b", { content: true });
  s.under.set(1, "b").set(2, null);
  s.tapHold("a", 10, 10);
  assert.equal(s.controller.owns, true, "the page does not scroll now");
  s.controller.pointerMove(s.at("a", 130, 10));
  s.controller.pointerMove(s.at("a", 230, 10));
  assert.deepEqual(s.log, ["show a touch", "hide a moved", "show b touch"], "nothing there: it stays");
  s.controller.pointerUp(s.at("a", 230, 10));
  assert.equal(s.log.at(-1), "hide b pop");
  assert.equal(click(s.controller, "a"), true);
  assert.equal(click(s.controller, "a"), false, "the next tap presses");
});

test("D-552: letting go always closes it, marked words or not, and a tap opens nothing", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.make("b");
  for (const name of ["a", "b"]) {
    s.log.length = 0;
    s.tapHold(name, 10, 10);
    s.controller.pointerUp(s.at(name, 10, 10));
    assert.deepEqual(s.log, [`show ${name} touch`, `hide ${name} pop`]);
    s.tick(1000);
  }
  s.log.length = 0;
  s.controller.pointerDown(s.at("b", 10, 10));
  s.controller.pointerUp(s.at("b", 10, 10));
  assert.equal(click(s.controller, "b"), false);
  s.tick(1000);
  assert.deepEqual(s.log, []);
});

test("a touch the browser took over still ends at the touch's end", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.tapHold("a");
  s.controller.pointerCancel();
  assert.deepEqual(s.log, ["show a touch"]);
  s.controller.lift();
  assert.deepEqual(s.log, ["show a touch", "hide a pop"]);
});

test("a finger that moves before the long press scrolls as usual", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.controller.pointerDown(s.at("a", 10, 10));
  s.controller.pointerUp(s.at("a", 10, 10));
  s.controller.pointerDown(s.at("a", 10, 10));
  s.tick(STAY_MS / 2);
  s.controller.pointerMove(s.at("a", 10, 40));
  s.tick(LONG_PRESS_MS);
  assert.equal(s.controller.owns, false);
  s.controller.pointerCancel();
  assert.deepEqual(s.log, []);
});

test("D-552 D-520: shaking pops it, under a finger and under a mouse, and it stays away for a moment", (t) => {
  const s = setup(t);
  s.make("a", { control: true });
  s.make("b", { control: true });
  s.tapHold("a");
  s.shake((x) => s.at("a", x));
  assert.deepEqual(s.log, ["show a touch", "hide a burst"]);
  s.controller.pointerUp(s.at("a"));
  assert.equal(click(s.controller, "a"), true, "still no press");

  s.log.length = 0;
  s.tick(IMITATED_MS);
  s.controller.pointerOver(s.mouse("b"));
  s.shake((x) => s.mouse("b", x));
  assert.deepEqual(s.log, ["show b mouse", "hide b burst"]);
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
  s.select(true);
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

test("tap, then hold opens on anything that is not a button, and nothing is selected from then on", (t) => {
  const s = setup(t);
  s.make("text", { content: true });
  let stopped = 0;
  const event = { preventDefault: () => { stopped += 1; }, stopPropagation: () => {} };
  s.tapHold("text", 10, 10);
  assert.deepEqual(s.log, ["show text touch"]);
  assert.equal(s.guarded(), true);
  assert.equal(s.controller.owns, true, "no scrolling");
  s.controller.contextMenu(event);
  assert.equal(stopped, 1, "no menu");
  s.controller.pointerUp(s.at("text", 10, 10));
  assert.deepEqual(s.log, ["show text touch", "hide text pop"]);
  assert.equal(s.guarded(), false);
});

test("a plain long press on a text is the browser's: nothing opens and nothing is prevented", (t) => {
  const s = setup(t);
  s.make("text", { content: true });
  let stopped = false;
  s.controller.pointerDown(s.at("text"));
  s.tick(LONG_PRESS_MS * 3);
  s.controller.contextMenu({ preventDefault: () => { stopped = true; }, stopPropagation: () => {} });
  assert.deepEqual([s.log, stopped, s.controller.owns, s.guarded()], [[], false, false, false]);
});

test("a double tap that does not stay does nothing; a tap then a scroll scrolls; a late second touch is a first",
  (t) => {
    const s = setup(t);
    s.make("text", { content: true });
    const tap = (): void => {
      s.controller.pointerDown(s.at("text", 10, 10));
      s.tick(STAY_MS - 50);
      s.controller.pointerUp(s.at("text", 10, 10));
    };
    tap();
    tap();
    s.tick(LONG_PRESS_MS);
    assert.deepEqual([s.log, s.guarded()], [[], false]);
    tap();
    s.controller.pointerDown(s.at("text", 10, 10));
    s.controller.pointerMove(s.at("text", 10, 40));
    s.tick(LONG_PRESS_MS);
    assert.equal(s.controller.owns, false);
    s.controller.pointerCancel();
    assert.deepEqual([s.log, s.guarded()], [[], false]);
    tap();
    s.tick(AGAIN_MS + 1);
    s.controller.pointerDown(s.at("text", 10, 10));
    s.tick(LONG_PRESS_MS);
    assert.deepEqual(s.log, []);
  });

test("where the browser takes the touch over, it follows the touch's own moves and goes with the touch", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.make("b", { content: true });
  s.under.set(1, "b");
  s.tapHold("a");
  s.controller.touchMove(130, 0);
  assert.equal(s.log.length, 1, "the pointer still reports the finger");
  s.controller.pointerCancel();
  s.controller.touchMove(130, 0);
  assert.deepEqual(s.log, ["show a touch", "hide a moved", "show b touch"]);
  s.controller.lift();
  assert.equal(s.log.at(-1), "hide b pop");
});

for (const end of ["lifted", "given up"] as const) {
  test(`D-552: the hint closes the moment the touch ends: ${end}`, (t) => {
    const s = setup(t);
    s.make("a", { content: true });
    s.tapHold("a");
    if (end === "lifted") s.controller.pointerUp(s.at("a"));
    else s.controller.lift();
    assert.deepEqual(s.log, ["show a touch", "hide a pop"]);
    assert.equal(s.controller.current, null);
    assert.equal(s.guarded(), false);
  });
}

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

test("with animations off or reduced motion a tooltip only appears and goes", (t) => {
  t.after(() => setMotion("vivid"));
  let animated = 0;
  const bubble = { animate: () => { animated += 1; return {}; } } as unknown as HTMLElement;
  const box = { left: 0, top: 0, width: 100, height: 40 };
  setMotion("off");
  assert.equal(motionLevel(), "off");
  // no document: anything that drew would throw
  tipFlowOut(bubble, box);
  tipRecolor(bubble, "#fff", "#000");
  tipPop(box, "#fff", true, box);
  assert.equal(animated, 0);
  // a thrown drop flies out and falls
  assert.deepEqual(flight(0, 0, 0, 40, 1).map(Math.round), [40, 46]);
});

/** A button on the page: `presses` counts what it did. */
function button(s: ReturnType<typeof setup>, name: string) {
  s.make(name, { control: true });
  const node = { presses: 0, localName: "button", closest: (selector: string) => selector.startsWith("button") ? node : null,
    setAttribute: () => {}, removeAttribute: () => {}, click: () => {
      if (!tapped(true)) node.presses += 1;
    } };
  s.alias(node, name);
  const tapped = (replay = false): boolean => {
    let stopped = false;
    s.controller.click({ target: node, pointerType: replay ? "" : "touch",
      preventDefault: () => { stopped = true; }, stopPropagation: () => {} }, false);
    return stopped;
  };
  const x = name === "two" ? 300 : 0;
  const tap = (): void => {
    s.controller.pointerDown(s.at(node, x));
    s.controller.pointerUp(s.at(node, x));
    if (!tapped()) node.presses += 1;
  };
  return { node, tap };
}

test("a finger's press runs a moment after lifting, once; coming back to hold drops it and explains", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  const two = button(s, "two");
  one.tap();
  assert.equal(one.node.presses, 0);
  assert.equal(s.guarded(), false, "nothing stays protected after it");
  s.tick(PRESS_DELAY_MS);
  assert.equal(one.node.presses, 1);

  s.tick(AGAIN_MS);
  one.tap();
  s.tick(100);
  s.controller.pointerDown(s.at(one.node));
  assert.equal(s.guarded(), true);
  s.tick(STAY_MS);
  assert.equal(s.log.at(-1), "show one touch");
  s.controller.pointerUp(s.at(one.node));
  s.tick(PRESS_DELAY_MS * 2);
  assert.equal(one.node.presses, 1, "not pressed");

  s.tick(AGAIN_MS);
  one.tap();
  s.tick(50);
  two.tap();
  s.tick(PRESS_DELAY_MS);
  assert.deepEqual([one.node.presses, two.node.presses], [2, 1], "two buttons, both");
  one.tap();
  s.tick(50);
  s.controller.pointerDown(s.at(one.node));
  s.controller.pointerUp(s.at(one.node));
  s.tick(PRESS_DELAY_MS);
  assert.equal(one.node.presses, 3, "a second short tap presses once");
});

test("a plain hold on a button or a box is the browser's: no tooltip, nothing kept from it", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  const field = box(s);
  for (const target of [one.node, field]) {
    let stopped = false;
    s.controller.pointerDown(s.at(target));
    assert.equal(s.controller.again, false);
    s.tick(LONG_PRESS_MS * 2);
    s.controller.contextMenu({ preventDefault: () => { stopped = true; }, stopPropagation: () => {} });
    s.controller.pointerCancel();
    s.controller.lift();
    assert.deepEqual([s.log, stopped, s.guarded(), s.controller.owns, s.controller.hush], [[], false, false, false, false]);
    s.tick(1000);
  }
});

test("what is gone while held closes quietly", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.tapHold("a");
  s.controller.forget(s.tip("a"));
  assert.equal(s.log.at(-1), "hide a plain");
  assert.equal(s.controller.current, null);
});

function box(s: ReturnType<typeof setup>) {
  s.make("box", { content: true });
  const field = { focused: 0, writing: false, localName: "textarea", value: "",
    closest: (selector: string) => selector.startsWith("textarea") ? field : null,
    matches: () => field.writing, focus: () => { field.focused += 1; } };
  s.alias(field, "box");
  return field;
}

test("a tap on a text box writes in it a moment later; tap-hold explains it without focusing", (t) => {
  const s = setup(t);
  const field = box(s);
  s.controller.pointerDown(s.at(field));
  s.controller.pointerUp(s.at(field));
  assert.equal(s.controller.hush, true, "the browser does not focus it itself");
  assert.equal(field.focused, 0);
  s.tick(PRESS_DELAY_MS);
  assert.equal(field.focused, 1);

  s.tick(1000);
  s.log.length = 0;
  s.tapHold(field);
  assert.deepEqual(s.log, ["show box touch"]);
  s.controller.pointerUp(s.at(field));
  s.tick(1000);
  assert.equal(field.focused, 1);

  // two quick taps: written in at once
  s.controller.pointerDown(s.at(field));
  s.controller.pointerUp(s.at(field));
  s.tick(50);
  s.controller.pointerDown(s.at(field));
  s.controller.pointerUp(s.at(field));
  assert.equal(field.focused, 2);
});

test("a box being written in is left to the browser", (t) => {
  const s = setup(t);
  const field = box(s);
  field.writing = true;
  let stopped = false;
  s.controller.pointerDown(s.at(field));
  s.tick(LONG_PRESS_MS);
  s.controller.contextMenu({ preventDefault: () => { stopped = true; }, stopPropagation: () => {} });
  assert.deepEqual([s.log, stopped, s.guarded(), s.controller.hush], [[], false, false, false]);
});

test("Chromium's order for tap, then hold on a button: the tooltip shows, nothing is selected or pressed", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  let stopped = 0;
  const event = { preventDefault: () => { stopped += 1; }, stopPropagation: () => {} };
  // pointerdown, touchstart, pointerup, touchend, then the imitated mouse events and the click
  one.tap();
  s.controller.pointerOver(s.mouse(one.node));
  s.controller.pointerDown(s.mouse(one.node));
  s.controller.pointerUp(s.mouse(one.node));
  s.tick(120);
  s.controller.pointerDown(s.at(one.node));
  // the touchstart listener prevents it
  assert.equal(s.controller.again, true);
  s.tick(STAY_MS);
  assert.deepEqual(s.log, ["show one touch"]);
  s.tick(200);
  s.controller.pointerCancel();
  s.tick(250);
  s.controller.contextMenu(event);
  s.controller.touchMove(2, 1);
  assert.deepEqual([s.log, stopped, s.controller.owns], [["show one touch"], 1, true]);
  s.controller.lift();
  assert.deepEqual(s.log, ["show one touch", "hide one pop"], "gone with the touch");
  s.tick(1000);
  assert.equal(one.node.presses, 0);
});

test("two quick taps press once, though the browser is kept from the second", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  one.tap();
  s.tick(60);
  s.controller.pointerDown(s.at(one.node));
  s.tick(STAY_MS / 2);
  s.controller.pointerUp(s.at(one.node));
  assert.equal(one.node.presses, 1);
  s.tick(PRESS_DELAY_MS * 2);
  assert.equal(one.node.presses, 1);
});

test("tap-hold holds through the browser's imitated mouse events and a redraw of what was tapped", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  const two = button(s, "two");
  one.tap();
  s.controller.pointerOver(s.mouse(one.node));
  s.controller.pointerMove(s.mouse(one.node));
  s.controller.pointerDown(s.mouse(one.node));
  s.controller.pointerUp(s.mouse(one.node));
  s.tick(100);
  // drawn anew: another element at the same place
  s.controller.pointerDown(s.at(two.node));
  s.tick(STAY_MS);
  assert.deepEqual(s.log, ["show two touch"]);
  s.tick(PRESS_DELAY_MS * 2);
  assert.equal(one.node.presses, 0);
});

test("a mouse that dragged words of a button selects them and presses nothing", (t) => {
  const s = setup(t);
  const one = button(s, "one");
  const press = (to: number): boolean => {
    let stopped = false;
    s.controller.pointerDown(s.mouse(one.node, 10));
    s.controller.click({ target: one.node, pointerType: "mouse", clientX: to, clientY: 0,
      preventDefault: () => { stopped = true; }, stopPropagation: () => {} }, true);
    return stopped;
  };
  s.select(true);
  assert.deepEqual([press(60), press(12)], [true, false]);
  s.select(false);
  assert.equal(press(60), false);
});

test("the keyboard coming or going closes what is up", (t) => {
  const s = setup(t);
  s.make("a", { content: true });
  s.tapHold("a");
  s.controller.resized();
  assert.equal(s.log.at(-1), "hide a plain");
});

test("D-585: five blobs are real colours, readable and told apart from each other and the hint, whatever its colour", () => {
  const rgb = (text: string) => parseColor(text)!.rgb;
  const hex = (parts: Rgb) => `#${parts.map((part) => Math.round(part).toString(16).padStart(2, "0")).join("")}`;
  const apart = (one: string, other: string): number => {
    const [a, b] = [one, other].map((text) => hexToRgb(hex(rgb(text))));
    const far = (x: typeof a, y: typeof a) => {
      const [p, q] = [rgbToLab(x!), rgbToLab(y!)];
      return Math.hypot(p[0] - q[0], p[1] - q[1], p[2] - q[2]);
    };
    return Math.min(far(a, b), ...(["protan", "deutan", "tritan"] as const)
      .map((sight) => far(simulate(a!, sight), simulate(b!, sight)) * 1.6));
  };
  // every hue a project can have, at full strength, and a grey for what has no colour
  const tips = ["#808080", ...Array.from({ length: 24 }, (_, step) => hex([0, 8, 4].map((n) => {
    const k = (n + step / 2) % 12;
    return 255 * (0.5 - 0.4 * Math.max(-1, Math.min(k - 3, 9 - k, 1)));
  }) as unknown as Rgb))];
  for (const mode of ["dark", "light"] as const) {
    for (const tip of tips) {
      const { words, fills } = blobsFor(tip, mode);
      assert.equal(new Set(fills).size, 5);
      fills.forEach((fill, at) => {
        assert.ok(isColour(fill), `${fill} is no colour of its own`);
        assert.ok(contrast(rgb(fill), rgb(words)) >= 4.5, `${mode} ${fill}`);
        assert.ok(apart(fill, tip) >= 0.07, `${mode} ${fill} on ${tip}`);
        for (const other of fills.slice(at + 1)) assert.ok(apart(fill, other) >= 0.07, `${mode} ${fill} ${other}`);
      });
    }
  }
});
