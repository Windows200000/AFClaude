import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { FOLLOW_MS, installFlow, isOn } from "./flow.ts";
import { setMotion } from "./motion.ts";

interface Made {
  readonly on: Fake;
  readonly frames: Record<string, string | number>[];
  readonly options: { duration: number; delay: number; fill: string };
  cancelled: boolean;
  playState: string;
  currentTime: number;
  readonly effect: { getTiming: () => { fill: string }; updateTiming: (next: { fill: string }) => void };
  cancel(): void;
}

const made: Made[] = [];
const handlers = new Map<string, (event: unknown) => void>();
let observe: (records: unknown[]) => void = () => {};

/** Just what flow.ts asks of a button: matched by the class names it has. */
class Fake {
  readonly attributes = new Map<string, string>();
  clientHeight = 40;
  parentElement: Fake | null = null;
  readonly children: Fake[] = [];
  readonly classes: string;
  readonly left: number;
  constructor(classes: string, left = 0) {
    this.classes = classes;
    this.left = left;
  }
  matches(selector: string): boolean {
    if (selector.startsWith(":disabled")) return false;
    if (selector === ".toned") return false;
    return selector.split(", ").some((one) => this.classes.split(" ").some((name) =>
      one === name || one === `.${name}` || one.startsWith(`.${name}:`) || one.startsWith(`[${name}]`)));
  }
  closest(selector: string): Fake | null { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  querySelectorAll(): Fake[] { return this.children; }
  hasAttribute(name: string): boolean { return this.attributes.has(name); }
  getAttribute(name: string): string | null { return this.attributes.get(name) ?? null; }
  setAttribute(name: string, value: string): void { this.attributes.set(name, value); }
  removeAttribute(name: string): void { this.attributes.delete(name); }
  getBoundingClientRect() { return { left: this.left, top: 0, width: 100, height: 40 }; }
  animate(frames: Made["frames"], options: Made["options"]): Made {
    let fill = options.fill;
    const animation: Made = { on: this, frames, options, cancelled: false, playState: "running", currentTime: 0,
      effect: { getTiming: () => ({ fill }), updateTiming: (next) => { fill = next.fill; } },
      cancel() { this.cancelled = true; this.playState = "idle"; } };
    made.push(animation);
    return animation;
  }
}

Object.assign(globalThis, {
  Element: Fake,
  getComputedStyle: () => ({ color: "black", backgroundColor: "red" }),
  MutationObserver: class {
    constructor(run: (records: unknown[]) => void) { observe = run; }
    observe(): void {}
    takeRecords(): void {}
  },
  document: { body: {}, addEventListener: (name: string, run: (event: unknown) => void) => handlers.set(name, run) },
});
installFlow();

const fire = (name: string, target: Fake) => handlers.get(name)!({ target, clientX: target.left + 10, clientY: 30 });
const tick = () => new Promise((done) => setTimeout(done, 150));
const shapesOf = (of: Fake) => made.filter((one) => one.on === of && "clipPath" in one.frames[0]!);

function fresh(level: "vivid" | "minimal" | "off"): void {
  setMotion(level);
  made.length = 0;
}

test("one movement from the touch: the click neither restarts nor changes it", async () => {
  fresh("vivid");
  const button = new Fake("button");
  fire("pointerdown", button);
  assert.equal(made.length, 1);
  fire("pointerup", button);
  fire("click", button);
  await tick();
  assert.equal(made.length, 1);
  assert.equal(made[0]!.cancelled, false);
  assert.ok(made[0]!.options.duration >= 600 && made[0]!.options.duration <= 1100);
});

test("a change that was foreseen simply goes on; a press that comes to nothing recedes", async () => {
  fresh("vivid");
  const button = new Fake("button flow");
  button.setAttribute("aria-pressed", "false");
  fire("pointerdown", button);
  fire("pointerup", button);
  fire("click", button);
  button.setAttribute("aria-pressed", "true");
  observe([{ target: button, attributeName: "aria-pressed", oldValue: "false" }]);
  await tick();
  assert.equal(shapesOf(button).length, 1);
  assert.equal(shapesOf(button)[0]!.cancelled, false);

  fresh("vivid");
  const scrolled = new Fake("button");
  fire("pointerdown", scrolled);
  made[0]!.currentTime = 200;
  fire("pointercancel", scrolled);
  assert.equal(made.length, 2);
  assert.ok(made[0]!.cancelled);
  const [before, after] = made.map((one) => one.frames);
  // it starts where the paint was and ends where nothing is
  assert.equal(after![0]!["clipPath"], before![12]!["clipPath"]);
});

test("a choice: the old one leaves at once, the new one follows before it is done", () => {
  fresh("vivid");
  const group = new Fake("data-one");
  const [old, next] = [new Fake("button flow"), new Fake("button flow", 120)];
  for (const [one, on] of [[old, "true"], [next, "false"]] as const) {
    one.setAttribute("aria-pressed", on);
    one.parentElement = group;
    group.children.push(one);
  }
  fire("pointerdown", next);
  const [leaving, entering] = [shapesOf(old)[0]!, shapesOf(next)[0]!];
  assert.equal(leaving.options.delay, 0);
  assert.equal(entering.options.delay, FOLLOW_MS);
  assert.ok(FOLLOW_MS <= 100 && FOLLOW_MS < leaving.options.duration / 2);
  fire("pointercancel", next);
});

test("minimal is one short fade, off is at once", () => {
  fresh("minimal");
  const button = new Fake("button");
  fire("pointerdown", button);
  assert.ok(made[0]!.options.duration < 200 && made[0]!.frames.every((frame) => frame["clipPath"] === "none"));
  fire("pointercancel", button);
  fresh("off");
  fire("pointerdown", new Fake("button"));
  assert.equal(made.length, 0);
  setMotion(null);
});

test("aria-current counts as on whatever it names", () => {
  assert.deepEqual([null, "false", "true", "page"].map(isOn), [false, false, true, true]);
});

test("everything that can be pressed has a look for the press, also without movement", async () => {
  const css = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  const rule = css.split("\n").find((line) => line.includes(":is(:active,[data-pressing])::before {")) ?? "";
  for (const kind of ["button", "summary", "a[href]", '[role="button"]']) assert.ok(rule.includes(kind), kind);
  // only where nothing moves: elsewhere the paint that starts with the touch is the press's look
  assert.ok(rule.startsWith(':root[data-motion="off"] '));
});
