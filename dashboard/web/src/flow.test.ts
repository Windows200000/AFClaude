import { readFileSync } from "node:fs";
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { FOLLOW_MS, installFlow, isOn, pourOut, spotOf } from "./flow.ts";
import { setMotion } from "./motion.ts";
import { SPLAT_MS } from "./splat.ts";
import { paintMs } from "./ooze.ts";

interface Made {
  readonly on: Fake;
  readonly frames: Record<string, string | number>[];
  readonly options: { duration: number; delay: number; fill: string };
  cancelled: boolean;
  readonly pseudo?: string | undefined;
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
  previousElementSibling: Fake | null = null;
  readonly tagName = "BUTTON";
  readonly style = { transition: "" };
  readonly children: Fake[] = [];
  readonly classes: string;
  readonly left: number;
  constructor(classes: string, left = 0) {
    this.classes = classes;
    this.left = left;
  }
  matches(selector: string): boolean {
    if (selector === "button") return this.classes.startsWith("button");
    if (selector.startsWith(":disabled")) return this.getAttribute("aria-disabled") === "true" || this.hasAttribute("disabled");
    const opens = selector.split(", ").find((one) => one.startsWith("[aria-expanded]"));
    if (opens !== undefined && this.hasAttribute("aria-expanded")
      && !opens.includes(`:not(.${this.classes.split(" ").at(-1)})`)) return true;
    if (selector === ".toned") return false;
    return selector.split(", ").some((one) => this.classes.split(" ").some((name) =>
      one === name || one === `.${name}` || one.startsWith(`.${name}:`) || one.startsWith(`[${name}]`)));
  }
  closest(selector: string): Fake | null { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  querySelectorAll(): Fake[] { return this.children; }
  hasAttribute(name: string): boolean { return this.attributes.has(name); }
  getAttribute(name: string): string | null {
    return name === "class" ? this.classes : this.attributes.get(name) ?? null;
  }
  setAttribute(name: string, value: string): void { this.attributes.set(name, value); }
  removeAttribute(name: string): void { this.attributes.delete(name); }
  contains(other: unknown): boolean { return other === this; }
  getBoundingClientRect() { return { left: this.left, top: 0, width: 100, height: 40 }; }
  animate(frames: Made["frames"], options: Made["options"]): Made {
    let fill = options.fill;
    const animation: Made = { on: this, frames, options, cancelled: false,
      pseudo: (options as { pseudoElement?: string }).pseudoElement, playState: "running", currentTime: 0,
      effect: { getTiming: () => ({ fill }), updateTiming: (next) => { fill = next.fill; } },
      cancel() { this.cancelled = true; this.playState = "idle"; } };
    made.push(animation);
    return animation;
  }
}

Object.assign(globalThis, {
  Element: Fake,
  getComputedStyle: (element: Fake) => element.getAttribute("disabled") !== null
      || element.getAttribute("aria-disabled") === "true"
    ? { color: "grey", backgroundColor: "rgb(9, 9, 9)", borderTopColor: "grey", getPropertyValue: () => "" }
    : { color: "black", backgroundColor: "red", borderTopColor: "red",
      getPropertyValue: (name: string) => `${name}-${element.getAttribute("data-tone")}` },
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

function toggle(classes = "button flow"): Fake {
  const button = new Fake(classes);
  button.setAttribute("aria-pressed", "false");
  return button;
}

test("one movement from the touch: the click neither restarts nor changes it", async () => {
  fresh("vivid");
  const button = toggle();
  fire("pointerdown", button);
  fire("pointerup", button);
  fire("click", button);
  button.setAttribute("aria-pressed", "true");
  observe([{ target: button, attributeName: "aria-pressed", oldValue: "false" }]);
  await tick();
  assert.equal(shapesOf(button).length, 1);
  assert.equal(shapesOf(button)[0]!.cancelled, false);
  assert.ok(made[0]!.options.duration >= paintMs(600) && made[0]!.options.duration <= paintMs(1400));
});

test("a press that comes to nothing recedes from where the paint was", () => {
  fresh("vivid");
  const scrolled = toggle();
  fire("pointerdown", scrolled);
  made[0]!.currentTime = 200;
  fire("pointercancel", scrolled);
  const [before, after] = shapesOf(scrolled).map((one) => one.frames);
  assert.ok(made[0]!.cancelled);
  assert.equal(after![0]!["clipPath"], before![12]!["clipPath"]);
});

test("a one-off press splats where it was pressed, only once it has happened, and soaks in quickly", () => {
  fresh("vivid");
  const button = new Fake("button");
  fire("pointerdown", button);
  assert.equal(made.length, 0, "nothing for a finger that may yet scroll");
  fire("click", button);
  const [splat] = made;
  assert.ok(splat!.options.duration <= 700);
  assert.ok(splat!.frames.every((frame) => String(frame["clipPath"]).startsWith('path("M ')));
  assert.equal(splat!.frames.at(-1)!["opacity"], 0);
  // blot and two or three drops, round where the finger was (10, 30)
  const parts = String(splat!.frames[1]!["clipPath"]).match(/M [\d.-]+ [\d.-]+/g)!;
  assert.ok(parts.length === 3 || parts.length === 4);
  assert.ok(Math.abs(Number(parts[0]!.split(" ")[1]) - 10) < 30);
});

test("a press that puts its own button out of use splats, and neither that nor its return washes it", () => {
  fresh("vivid");
  // a button without a ground of its own: both looks stand on the same
  const bare = new Fake("button");
  const off = (on: boolean) => {
    if (on) bare.setAttribute("disabled", "");
    else bare.removeAttribute("disabled");
    observe([{ target: bare, attributeName: "disabled", oldValue: on ? null : "" }]);
  };
  const real = globalThis.getComputedStyle;
  Object.assign(globalThis, { getComputedStyle: () => ({ color: "black", backgroundColor: "rgb(0, 0, 0)",
    borderTopColor: "black", getPropertyValue: () => "" }) });
  fire("pointerdown", bare);
  off(true);
  fire("click", bare);
  assert.equal(made.length, 1, "the splat and nothing else");
  assert.equal(made[0]!.options.duration, SPLAT_MS);
  off(false);
  assert.equal(made.length, 1, "it comes back quietly");
  Object.assign(globalThis, { getComputedStyle: real });
});

test("what opens something fills with the press, stays while open and drains when closed, however", () => {
  fresh("vivid");
  const opener = new Fake("button");
  opener.setAttribute("aria-expanded", "false");
  fire("pointerdown", opener);
  fire("pointerup", opener);
  fire("click", opener);
  opener.setAttribute("aria-expanded", "true");
  observe([{ target: opener, attributeName: "aria-expanded", oldValue: "false" }]);
  assert.equal(shapesOf(opener).length, 1);
  made.length = 0;
  // closed by Escape: only the state says so
  opener.setAttribute("aria-expanded", "false");
  observe([{ target: opener, attributeName: "aria-expanded", oldValue: "true" }]);
  const [drain] = shapesOf(opener);
  assert.equal(drain!.pseudo, "::before");
  assert.ok(drain!.options.duration > paintMs(600));
});

test("a block's cover without paint of its own gets none, pressed, opened or closed (D-674)", () => {
  fresh("vivid");
  const cover = new Fake("block-link block-link--bare");
  cover.setAttribute("aria-expanded", "false");
  fire("pointerdown", cover);
  fire("pointerup", cover);
  fire("click", cover);
  cover.setAttribute("aria-expanded", "true");
  observe([{ target: cover, attributeName: "aria-expanded", oldValue: "false" }]);
  cover.setAttribute("aria-expanded", "false");
  observe([{ target: cover, attributeName: "aria-expanded", oldValue: "true" }]);
  assert.equal(made.length, 0);
});

test("minimal and off: no paint at all, the style sheet has the look (D-628)", () => {
  for (const level of ["minimal", "off"] as const) {
    fresh(level);
    const button = new Fake("button");
    fire("pointerdown", button);
    fire("click", button);
    const choice = toggle();
    fire("pointerdown", choice);
    choice.setAttribute("aria-pressed", "true");
    observe([{ target: choice, attributeName: "aria-pressed", oldValue: "false" }]);
    assert.equal(made.length, 0, level);
  }
  setMotion(null);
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

/** A chat's tint, and the layers put into it. */
function tinted(): { readonly host: HTMLElement; readonly layers: (Fake & { removed: boolean })[] } {
  const layers: (Fake & { removed: boolean })[] = [];
  const host = Object.assign(new Fake("ch-tint"), {
    ownerDocument: { createElement: () => Object.assign(new Fake(""), { removed: false,
      style: { transition: "", setProperty(this: Record<string, string>, name: string, value: string) { this[name] = value; } },
      remove(this: { removed: boolean }) { this.removed = true; } }) },
    appendChild: (layer: Fake & { removed: boolean }) => { layers.push(layer); },
  });
  return { host: host as unknown as HTMLElement, layers };
}

test("a change of status pours its colour in and runs it out into the edges, one layer per change (D-565)", () => {
  setMotion("vivid");
  const { host, layers } = tinted();
  made.length = 0;
  pourOut(host, "teal");
  assert.equal(layers.length, 1);
  assert.equal((layers[0]!.style as unknown as Record<string, string>)["--flow-fill"], "teal");
  const [fill, hole] = made as [Made, Made];
  assert.equal(made.length, 2);
  assert.equal(fill.pseudo, "::before");
  assert.ok(String(hole.frames[0]!["clipPath"]).startsWith("polygon(evenodd"));
  // the hole opens before the paint is all there, and ends after it
  assert.ok(hole.options.delay < fill.options.duration);
  assert.ok(hole.options.delay + hole.options.duration > fill.options.duration);
  // a second change goes on top, the first one untouched
  pourOut(host, "grey");
  assert.equal(layers.length, 2);
  assert.ok(!fill.cancelled && !hole.cancelled);
  (hole as unknown as { onfinish: () => void }).onfinish();
  assert.deepEqual(layers.map((layer) => layer.removed), [true, false]);
});

test("a change of status has no paint when minimal or off: the outline's colour says it", () => {
  const { host, layers } = tinted();
  made.length = 0;
  for (const level of ["minimal", "off"] as const) {
    setMotion(level);
    pourOut(host, "teal");
  }
  assert.equal(layers.length + made.length, 0);
  setMotion("vivid");
});

test("a button's spot hangs on what it is: not on what stands around it, on a new element or after a reload (D-517)", () => {
  const named = (name: string) => {
    const button = new Fake("button flow");
    button.setAttribute("aria-label", name);
    return button;
  };
  const alone = spotOf(named("Highlight Garden") as never);
  // something of its own kind comes before it, then it is made anew inside another wrapper
  const after = named("Highlight Garden");
  after.previousElementSibling = named("Highlight Photos");
  after.parentElement = new Fake("div pp-panel");
  after.parentElement.previousElementSibling = new Fake("div pp-panel");
  assert.deepEqual(spotOf(after as never), alone);
  const spots = new Set(["One", "Two", "Three", "Four", "Five", "Six"].map((name) =>
    JSON.stringify(spotOf(named(name) as never))));
  assert.ok(spots.size > 2, "neighbours differ");
  // counts don't move it, and a fixed name goes before the words
  assert.deepEqual(spotOf(named("Inbox: 3") as never), spotOf(named("Inbox: 12") as never));
  const worded = (words: string) => {
    const button = named(words);
    button.setAttribute("data-spot", "queued");
    return spotOf(button as never);
  };
  assert.deepEqual(worded("Show"), worded("Hide"));
});

test("On / Paused: the green fills from the left and drains back to the left, also pressed again halfway (D-641)", () => {
  const sided = () => {
    const pill = new Fake("button pill toned flow");
    const real = pill.matches.bind(pill);
    pill.matches = (selector: string) => selector === ".toned" || real(selector);
    pill.setAttribute("data-side", "left");
    return pill;
  };
  const press = (pill: Fake, tone: string, next: string) => {
    pill.setAttribute("data-tone", tone);
    pill.setAttribute("data-next", next);
    made.length = 0;
    fire("pointerdown", pill);
    return shapesOf(pill).at(-1)!;
  };
  // how far right the paint reaches in one step
  const reach = (frame: Record<string, string | number>) => Math.max(...[...String(frame.clipPath)
    .matchAll(/(-?[\d.]+)px (-?[\d.]+)px/g)].map((point) => Number(point[1])));
  fresh("vivid");
  const drain = press(sided(), "ok", "warn").frames;
  assert.ok(reach(drain[0]!) > 100 && reach(drain.at(-1)!) <= 0, "drains to the left");
  fire("pointercancel", new Fake("div"));
  const fill = press(sided(), "warn", "ok").frames;
  assert.ok(reach(fill[0]!) <= 0 && reach(fill.at(-1)!) > 100, "fills from the left");
  fire("pointercancel", new Fake("div"));
  // turned round halfway it goes on from where it is, to the same side
  const pill = sided();
  const out = press(pill, "ok", "warn");
  pill.setAttribute("data-tone", "warn");
  observe([{ target: pill, attributeName: "data-tone", oldValue: "ok" }]);
  out.currentTime = 96;
  const back = press(pill, "warn", "ok").frames;
  assert.ok(out.frames.some((frame) => frame.clipPath === back[0]!.clipPath), "no jump");
  assert.ok(reach(back.at(-1)!) > 100);
});

test("D-544: what is filled because it stands open has the fill's text colour, or the page's on a grey fill", () => {
  const css = readFileSync(new URL("./styles.css", import.meta.url), "utf8");
  const rule = (selector: string): string => css.slice(css.indexOf(selector)).split("}")[0]!;
  assert.match(rule(".flow:is([aria-pressed=\"true\"],[aria-checked=\"true\"],[data-on=\"true\"],[aria-expanded=\"true\"]),"),
    /\.people :is\(\.head-button, \.button--quiet, \.pl-who\)\[aria-expanded="true"\],\s*button\.sv-tile\[aria-expanded="true"\] \{\s*color: var\(--flow-ink, var\(--on-accent\)\);/);
  assert.match(rule(":is(.link-button, .attach-button, .phase, .pp-line, .pr-icon)[aria-expanded=\"true\"],"),
    /\[aria-expanded="true"\] \* \{\s*color: var\(--fg\);/);
});

test("a choice that another control frees or bars is not washed: paint over and back reads as choosing it", () => {
  setMotion("vivid");
  const group = new Fake("data-one");
  // no ground in either state, as an outline chip: its disabled look is dimming alone
  const choice = new Fake("button chip flow");
  choice.parentElement = group;
  const ground = getComputedStyle;
  (globalThis as unknown as { getComputedStyle: unknown }).getComputedStyle = () =>
    ({ color: "black", backgroundColor: "transparent", borderTopColor: "grey", getPropertyValue: () => "" });
  made.length = 0;
  for (const on of [true, false]) {
    if (on) choice.setAttribute("disabled", "");
    else choice.removeAttribute("disabled");
    observe([{ target: choice, attributeName: "disabled", oldValue: on ? null : "" }]);
  }
  (globalThis as unknown as { getComputedStyle: unknown }).getComputedStyle = ground;
  assert.equal(shapesOf(choice).length, 0);
});
