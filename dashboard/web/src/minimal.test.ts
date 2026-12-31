// "Minimal" runs no paint code, anywhere (D-628). Every animated place of the dashboard is in PLACES below; each
// is driven on a stand-in page with V8's own call counts on: under "vivid" its paint is seen to run (so the
// drive does reach it), under "minimal" not one function of the paint may be called and nothing but plain fades
// and slides may be asked of the browser. Two checks behind it keep the list whole: every place in the source
// that moves something is counted, and every movement the style sheet has outside "vivid" is judged.
import assert from "node:assert/strict";
import { readdir, readFile } from "node:fs/promises";
import { Session } from "node:inspector/promises";
import { after, before, test } from "node:test";
import { h } from "preact";
import { options } from "preact";
import { holdDrop, stirDrop, endDrop } from "./components/lens.ts";
import { flowOpen, flowShut } from "./components/menuFlow.ts";
import { showScene } from "./components/guideShow.ts";
import { slideFill, slideKnob, slideSwitch } from "./components/slide.ts";
import { comeOut, leave } from "./components/tooltip.ts";
import { installFlow, pourOut } from "./flow.ts";
import {
  choosing, droplets, installMotion, leaving, sending, setMotion, showSmear, showSplat, tipRecolor,
} from "./motion.ts";
import { turnTheme } from "./themeTurn.ts";
import { openOut } from "./views/shapes.ts";
import { splash } from "./welcome/pool.ts";
import { keepOld, signUp, squeezeIn } from "./welcome/squeeze.ts";
import { ThemeBulb } from "./components/themeBulb.ts";

// ---- the stand-in page ---------------------------------------------------------

interface Asked { readonly frames: readonly Record<string, unknown>[]; readonly options: unknown }
const asked: Asked[] = [];
const added: El[] = [];
const frames: ((time: number) => void)[] = [];

class El {
  classes: string;
  readonly attributes = new Map<string, string>();
  readonly children: El[] = [];
  parentElement: El | null = null;
  textContent = "Press";
  value = "words";
  id = "";
  inert = false;
  popover = "";
  isConnected = true;
  clientWidth = 200;
  clientHeight = 40;
  offsetWidth = 30;
  offsetHeight = 30;
  offsetLeft = 3;
  scrollTop = 0;
  readonly style: Record<string, unknown> & { cssText: string } = { cssText: "",
    setProperty() {}, removeProperty() {}, getPropertyValue: () => "#123456" };
  readonly classList = { contains: (name: string) => this.classes.split(" ").includes(name),
    add: (name: string) => { this.classes += ` ${name}`; }, remove() {}, toggle() {} };
  constructor(classes = "") { this.classes = classes; }
  set className(value: string) { this.classes = value; }
  get className(): string { return this.classes; }
  get localName(): string { return this.classes.split(" ")[0] ?? "div"; }
  get firstElementChild(): El | null { return this.children[0] ?? null; }
  get ownerDocument(): unknown { return doc; }
  get previousElementSibling(): El | null { return null; }
  matches(selector: string): boolean {
    return selector.split(", ").some((one) => {
      const simple = /^\.?([\w-]+)$/.exec(one);
      if (simple !== null) return this.classes.split(" ").includes(simple[1]!);
      const held = /^\[([\w-]+)\]$/.exec(one);
      return held !== null && this.attributes.has(held[1]!);
    });
  }
  closest(selector: string): El | null { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  append(...others: El[]): void {
    for (const other of others) {
      other.parentElement = this;
      this.children.push(other);
      added.push(other);
    }
  }
  appendChild(other: El): El { this.append(other); return other; }
  remove(): void {
    const at = this.parentElement?.children.indexOf(this) ?? -1;
    if (at >= 0) this.parentElement!.children.splice(at, 1);
    this.isConnected = false;
  }
  cloneNode(): El { return new El(this.classes); }
  contains(other: El): boolean { return other === this; }
  private all(): El[] { return this.children.flatMap((child) => [child, ...child.all()]); }
  querySelectorAll(selector: string): El[] {
    const open = /^\.([\w-]+):not\(\.([\w-]+)\)$/.exec(selector);
    return this.all().filter((one) => open === null ? one.matches(selector)
      : one.matches(`.${open[1]}`) && !one.matches(`.${open[2]}`));
  }
  querySelector(selector: string): El | null { return this.querySelectorAll(selector)[0] ?? null; }
  getAttribute(name: string): string | null {
    return name === "class" ? this.classes : this.attributes.get(name) ?? null;
  }
  setAttribute(name: string, value: string): void { this.attributes.set(name, value); }
  removeAttribute(name: string): void { this.attributes.delete(name); }
  hasAttribute(name: string): boolean { return this.attributes.has(name); }
  toggleAttribute(): void {}
  addEventListener(): void {}
  removeEventListener(): void {}
  focus(): void {}
  scrollIntoView(): void {}
  showPopover(): void {}
  hidePopover(): void {}
  getContext(): unknown { return new Proxy({}, { get: () => () => {}, set: () => true }); }
  replaceChildren(...more: El[]): void { this.children.splice(0); for (const one of more) this.append(one); }
  getAnimations(): unknown[] { return []; }
  getBoundingClientRect() {
    const top = 100 + 50 * (this.parentElement?.children.indexOf(this) ?? 0);
    return { left: 10, top, width: 200, height: 40, right: 210, bottom: top + 40 };
  }
  animate(way: Record<string, unknown>[], timing: unknown): unknown {
    asked.push({ frames: way, options: timing });
    return { playState: "running", currentTime: 0, onfinish: null, oncancel: null, id: "", cancel() {}, reverse() {},
      effect: { getTiming: () => ({ fill: "none" }), updateTiming() {} } };
  }
}

const body = new El("body");
const root = new El("html");
const handlers = new Map<string, ((event: unknown) => void)[]>();
const observers: { run: (records: unknown[]) => void; attributes: boolean }[] = [];
let main = new El("view");

/** The page the magnifier copies. */
const shell = Object.assign(new El("shell"), { childNodes: [], attributes: new Map<string, string>() });

const doc = {
  body, documentElement: Object.assign(root, { clientWidth: 412 }), activeElement: null,
  createElement: (name: string) => new El(name),
  createElementNS: (_: string, name: string) => new El(name),
  querySelector: (selector: string) => selector === "main" || selector === "main.view" ? main
    : selector === ".shell" ? shell : body.querySelector(selector),
  querySelectorAll: (selector: string) => body.querySelectorAll(selector),
  addEventListener: (name: string, run: (event: unknown) => void) => {
    handlers.set(name, [...handlers.get(name) ?? [], run]);
  },
  removeEventListener() {},
  getAnimations: () => [],
  startViewTransition: (change: () => void) => {
    change();
    return { ready: Promise.resolve(), finished: new Promise<void>((done) => setTimeout(done, 5)), skipTransition() {} };
  },
};

const styleOf = (element: El) => ({
  color: element.attributes.get("aria-pressed") === "true" ? "white" : "black",
  backgroundColor: "rgb(1, 2, 3)", borderTopColor: "red", borderRadius: "8px", position: "static", scale: "1",
  width: "412px", height: "900px", getPropertyValue: () => "#123456",
});

Object.assign(globalThis, {
  Element: El, HTMLElement: El, document: doc,
  window: { innerWidth: 412, innerHeight: 900, scrollX: 0, scrollY: 0, screen: { height: 900 },
    matchMedia: () => ({ matches: false, addEventListener() {} }), addEventListener() {}, removeEventListener() {},
    scrollBy() {}, getSelection: () => null },
  localStorage: { getItem: () => null, setItem() {} },
  getComputedStyle: styleOf,
  requestAnimationFrame: (run: (time: number) => void) => frames.push(run),
  cancelAnimationFrame: () => {},
  MutationObserver: class {
    private readonly run: (records: unknown[]) => void;
    constructor(run: (records: unknown[]) => void) { this.run = run; }
    observe(_: unknown, what: { attributes?: boolean }): void {
      observers.push({ run: this.run, attributes: what.attributes === true });
    }
    disconnect(): void {}
    takeRecords(): void {}
  },
});

installMotion();
installFlow();

const tick = () => new Promise((done) => setTimeout(done, 20));
/** Runs what waits for the next frames, a few rounds of it. */
function paintFrames(): void {
  for (let round = 0; round < 3; round += 1) for (const run of frames.splice(0)) run(performance.now() + round * 16);
}
const fire = (name: string, target: El) => {
  for (const run of handlers.get(name) ?? []) run({ type: name, target, clientX: 20, clientY: 120 });
};
const changed = (target: El, attributeName: string, oldValue: string | null) => {
  for (const one of observers.filter((observer) => observer.attributes)) {
    one.run([{ target, attributeName, oldValue }]);
  }
};
const put = <T extends El>(element: T, into: El = body): T => { into.append(element); return element; };
const button = (classes = "button", attributes: Record<string, string> = {}, into: El = body): El => {
  const one = put(new El(`button ${classes}`), into);
  for (const [name, value] of Object.entries(attributes)) one.setAttribute(name, value);
  return one;
};
const press = (target: El) => {
  fire("pointerdown", target);
  fire("pointerup", target);
  fire("click", target);
};
/** A press whose state change the page then draws. */
const turn = (target: El, name: string, next: string) => {
  const old = target.getAttribute(name);
  fire("pointerdown", target);
  fire("pointerup", target);
  fire("click", target);
  target.setAttribute(name, next);
  changed(target, name, old);
};
/** A redraw as motion.ts sees it. */
const redraw = async (change: () => void) => {
  options.debounceRendering!(change);
  await tick();
};

// ---- every place -------------------------------------------------------------

interface Place {
  readonly id: string;
  /** Whether Vivid has paint here: then the drive must be seen to reach it. */
  readonly paint: boolean;
  readonly drive: () => unknown;
}

const tip = (held: boolean): El => {
  const bubble = put(new El("tooltip-bubble"));
  if (held) bubble.setAttribute("data-held", "true");
  return bubble;
};
const box = { left: 10, top: 10, width: 40, height: 40 };

const PLACES: readonly Place[] = [
  { id: "a one-off button press", paint: true, drive: () => { press(button()); paintFrames(); } },
  { id: "choices in a row", paint: true, drive: () => {
    const group = put(new El("row"));
    group.setAttribute("data-one", "");
    const old = button("flow", { "aria-pressed": "true" }, group);
    const next = button("flow", { "aria-pressed": "false" }, group);
    turn(next, "aria-pressed", "true");
    old.setAttribute("aria-pressed", "false");
    changed(old, "aria-pressed", "true");
  } },
  { id: "a filling button on and off", paint: true,
    drive: () => turn(button("flow", { "aria-pressed": "false" }), "aria-pressed", "true") },
  { id: "On / Paused", paint: true, drive: () => turn(button("pill toned",
    { "data-tone": "ok", "data-next": "warn", "data-side": "left" }), "data-tone", "warn") },
  { id: "a button becoming usable", paint: true, drive: () => {
    const one = button("button", { disabled: "" });
    one.removeAttribute("disabled");
    changed(one, "disabled", "");
  } },
  { id: "a button that opens something", paint: true,
    drive: () => turn(button("flow", { "aria-expanded": "false" }), "aria-expanded", "true") },
  { id: "a chat's status change", paint: true, drive: () => pourOut(put(new El("ch-tint")) as never, "teal") },
  { id: "a part dismissed", paint: true, drive: () => {
    const list = put(new El("notices"));
    const part = put(new El("item"), list);
    part.setAttribute("data-part", "");
    const dismiss = button("button", {}, part);
    fire("click", dismiss);
    part.remove();
    for (const one of observers.filter((observer) => !observer.attributes)) {
      one.run([{ target: list, removedNodes: [part] }]);
    }
  } },
  { id: "a question answered", paint: true, drive: async () => {
    const list = put(new El("inbox"), (main = put(new El("view"))));
    const card = put(new El("question item"), list);
    await redraw(() => card.remove());
  } },
  { id: "a step finished", paint: true, drive: async () => {
    await new Promise((done) => setTimeout(done, 3300));
    const phase = put(new El("phase"));
    await redraw(() => { phase.classes = "phase phase--done"; });
  } },
  { id: "something arriving, closing and moving", paint: false, drive: async () => {
    const list = put(new El("lineup"));
    const first = put(new El("item"), list);
    put(new El("item"), list);
    await redraw(() => { first.remove(); put(new El("bubble"), list); });
  } },
  { id: "another page", paint: false, drive: async () => {
    main = put(new El("view"));
    await redraw(() => main.setAttribute("data-view", "other"));
  } },
  { id: "a message sent", paint: true, drive: async () => {
    const form = put(new El("composer"));
    put(new El("textarea"), form);
    put(new El("button[type=submit]"), form);
    form.querySelector = (selector: string) => form.children[selector === "textarea" ? 0 : 1]!;
    sending(form as never);
    await redraw(() => put(new El("item"), form));
  } },
  { id: "a suggested answer", paint: false, drive: () => choosing(button() as never) },
  { id: "a closing disclosure", paint: false, drive: () => leaving(put(new El("past"), put(new El("home"))) as never) },
  { id: "moving to another project", paint: true, drive: async () => {
    await new Promise((done) => setTimeout(done, 3300));
    const project = put(new El("project"));
    project.setAttribute("data-project", `p${body.children.length}`);
    const head = put(new El("h3"), project);
    project.querySelector = () => head;
    Object.assign(doc, { createRange: () => ({ selectNodeContents() {}, getBoundingClientRect: () => box }) });
    fire("click", head);
    paintFrames();
  } },
  { id: "the preview's splat and smear buttons", paint: true, drive: async () => {
    await new Promise((done) => setTimeout(done, 3300));
    put(new El("project"));
    showSplat();
    await new Promise((done) => setTimeout(done, 3300));
    showSmear();
  } },
  { id: "a hint coming out", paint: true, drive: () => {
    comeOut(tip(false) as never, box, null);
    paintFrames();
  } },
  { id: "a hint changing colour", paint: false, drive: () => tipRecolor(tip(false) as never, "red", "blue") },
  { id: "a hint held by a finger, its magnifier", paint: true, drive: () => {
    holdDrop(tip(true) as never, { x: 100, y: 300 }, true);
    stirDrop({ x: 150, y: 320 }, 1, [1, 0]);
    paintFrames();
    endDrop();
  } },
  { id: "a hint popping (let go, shaken)", paint: true, drive: () => {
    leave(tip(true) as never, "pop");
    leave(tip(false) as never, "burst");
  } },
  { id: "the paperclip's menu", paint: true, drive: () => {
    const clip = put(new El("clip"));
    const menu = put(new El("attach-menu"));
    put(new El("button"), menu);
    flowOpen(menu as never, clip as never);
    flowShut(menu as never, body as never, clip as never);
  } },
  { id: "the animations slider", paint: true, drive: () => {
    const track = put(new El("ms"));
    put(new El("ms-paint"), track);
    put(new El("ms-old"), track);
    const knob = put(new El("ms-knob"), track);
    slideFill(track as never, "off", 1);
    slideKnob(knob as never, undefined, 0, 1, 90, 2);
    droplets([10, 10], [200, 10], "purple");
  } },
  { id: "a sliding switch", paint: true, drive: () => {
    const track = put(new El("sw-track"));
    for (const name of ["sw-glass", "sw-old", "sw-liquid", "sw-knob"]) put(new El(name), track);
    slideSwitch(track as never, { level: "dark", side: "left" }, { level: "light", side: "right" });
  } },
  { id: "light and dark", paint: true, drive: async () => {
    turnTheme("light");
    paintFrames(); // the paint begins after the frame that answers the press
    await tick();
    turnTheme("dark");
    await tick();
  } },
  { id: "sign-in's last splash", paint: true, drive: () => {
    splash();
    paintFrames();
    frames.length = 0;
  } },
  { id: "a set-up step", paint: true, drive: () => {
    signUp(true);
    const step = (key: string): void => {
      const card = put(new El("auth"));
      Object.assign(card, { isConnected: true, cloneNode: () => put(new El("auth")) });
      squeezeIn(card as never, key);
      keepOld("next");
    };
    step("one");
    step("two");
    signUp(false);
  } },
  { id: "a page opening out of its block", paint: false, drive: () => {
    openOut(put(new El("tile")) as never);
    paintFrames();
  } },
  { id: "the guide's show", paint: true, drive: () => {
    for (const scene of ["hold", "slide", "shake"] as const) {
      showScene({ scene, touch: true, first: button() as never, second: button() as never, color: "red",
        from: button() as never, fromColor: "blue" }).stop();
    }
  } },
];

// ---- what counts as paint ----------------------------------------------------

/** Whole files of paint, and the functions of paint in files that also do other things. "" is the module itself. */
const PAINT_FILES = ["/src/ooze.ts", "/src/splat.ts", "/src/components/liquid.ts"];
const PAINT_FUNCTIONS: Readonly<Record<string, readonly string[]>> = {
  "/src/motion.ts": ["splatShapes", "smearShapes", "blob", "finger", "paint", "popOne", "skinOf", "riseSent", "flight"],
  "/src/flow.ts": ["inkFrames", "spotOf", "toneOf", "usability", "start", "splash", "oneOff"],
  "/src/leave.ts": ["spotByButton", "inkOf"],
  "/src/components/slide.ts": ["travel", "liquidShapes", "knobPose", "knobFrames"],
  "/src/components/drop.ts": ["dropStep", "shapeOf"],
  "/src/components/guideShow.ts": ["liquid", "hold", "slide", "shake"],
  "/src/welcome/squeeze.ts": ["squeeze", "outline", "shape", "ooze"],
  "/src/welcome/pool.ts": ["ragged", "splashAt", "draw", "step", "fieldOf", "outline"],
};

const session = new Session();
before(async () => {
  session.connect();
  await session.post("Profiler.enable");
  await session.post("Profiler.startPreciseCoverage", { callCount: true, detailed: false });
});
after(() => session.disconnect());

/** The paint functions called since the last look. */
async function paintCalled(): Promise<string[]> {
  const { result } = await session.post("Profiler.takePreciseCoverage");
  const called: string[] = [];
  for (const script of result) {
    const file = /\/src\/.*$/.exec(script.url)?.[0];
    if (file === undefined || file.endsWith(".test.ts")) continue;
    for (const one of script.functions) {
      if (one.functionName === "" || one.ranges[0]!.count === 0) continue;
      if (PAINT_FILES.includes(file) && one.functionName !== "paintMs"
        || PAINT_FUNCTIONS[file]?.includes(one.functionName) === true) called.push(`${file}:${one.functionName}`);
    }
  }
  return called;
}

/** What a plain fade or slide may change. A hint's colour easing into the next one is `--tip`. */
const PLAIN = new Set(["opacity", "translate", "transform", "offset", "easing", "--tip"]);
const PAINT_PARTS = ["motion-paint", "motion-skin", "motion-drop", "motion-sent", "leave-paint", "welcome-splash",
  "guide-goo", "card-squeeze"];

async function drive(place: Place, level: "vivid" | "minimal"): Promise<string[]> {
  body.children.length = 0;
  main = put(new El("view"));
  asked.length = 0;
  added.length = 0;
  frames.length = 0;
  setMotion(level);
  await paintCalled();
  await place.drive();
  await tick();
  return paintCalled();
}

for (const place of PLACES) {
  test(`${place.id}: minimal runs no paint`, async () => {
    if (place.paint) assert.notDeepEqual(await drive(place, "vivid"), [], "the drive reaches the place's paint");
    assert.deepEqual(await drive(place, "minimal"), []);
    for (const { frames: way } of asked) {
      for (const frame of way) {
        for (const [name, value] of Object.entries(frame)) {
          assert.ok(PLAIN.has(name), `${name} moves`);
          if (name === "transform") assert.match(String(value), /^(none|translate[XY]?\([^)]*\))$/);
        }
      }
    }
    for (const element of added) {
      // "flow" alone is the layer a chat's change of status pours on (the buttons of the drive have it too)
      assert.ok(element.classes !== "flow" && !PAINT_PARTS.some((name) => element.classes.split(" ").includes(name)),
        element.classes);
    }
  });
}

test("the light bulb asks no movement of the browser", async () => {
  const { mount } = await import("./testing/mount.ts");
  setMotion("minimal");
  const page = globalThis.document;
  const view = mount(h(ThemeBulb, { theme: "light" }));
  const paint = view.root.all().find((element) => element.className === "bulb-paint")!;
  let count = 0;
  Object.assign(paint, { animate: () => { count += 1; } });
  await paintCalled();
  await view.redraw(h(ThemeBulb, { theme: "dark" }));
  assert.deepEqual(await paintCalled(), []);
  assert.equal(count, 0);
  Object.assign(globalThis, { document: page });
});

// ---- the list is whole -------------------------------------------------------

const src = new URL("./", import.meta.url);

/** How often each file asks the browser to move something. A new one belongs in PLACES, or has its reason here. */
const MOVERS: Readonly<Record<string, number>> = {
  "colorPicker.ts": 1, // redraws the picker while it is dragged
  "components/guide.ts": 1, // waits for the page before it shows the guide
  "components/guideShow.ts": 4, "components/lens.ts": 3, "components/liquid.ts": 3, "components/menuFlow.ts": 5,
  "components/pictures.ts": 1, // the viewer: a fade, the growing only under "vivid"
  "components/slide.ts": 7, "components/themeBulb.ts": 1, "flow.ts": 7, "leave.ts": 5, "motion.ts": 2,
  "components/pageCopy.ts": 1, // the light copy's movements, standing still at the live ones' times
  "themeTurn.ts": 5, // "vivid" only: the light copy's clip, and the frames it begins after and follows the page on
  "views/auth.ts": 2, // set-up: parts fade in; the shaken head is "vivid" only
  "views/chats.ts": 1, // chats changing places: not under "minimal"
  "views/priority.ts": 3, // the list's rows: a fade in, a slide to the new place; scrolling while dragging
  "views/projectPage.ts": 1, // the drawer: "vivid" only
  "views/shapes.ts": 2, "welcome/pool.ts": 5,
  "welcome/squeeze.ts": 4, // "vivid" only: the change of card in set-up
};

test("every place in the source that moves something is known", async () => {
  const found: Record<string, number> = {};
  for (const name of await readdir(src, { recursive: true })) {
    if (!name.endsWith(".ts") || name.endsWith(".test.ts") || /^(testing|preview)\//.test(name)) continue;
    const text = await readFile(new URL(name, src), "utf8");
    const count = text.match(/\.animate\(|requestAnimationFrame\(/g)?.length ?? 0;
    if (count > 0) found[name] = count;
  }
  assert.deepEqual(found, MOVERS);
});

/** Movements the style sheet keeps in "minimal" although they are not a fade or a slide, each with why. */
const PLAIN_ANYWAY = new Set([
  "spin", // the waiting ring of any app
  "listen", // how far a recording has played
]);

test("the style sheet: every duration and keyframe it names is there", async () => {
  const css = await readFile(new URL("styles.css", src), "utf8");
  // a custom property that is not there takes the whole transition with it
  for (const [, name] of css.matchAll(/var\((--m-[a-z]+)\)/g)) assert.ok(css.includes(`${name}:`), name);
});

test("the style sheet: nothing outside vivid wipes, grows or springs, or minimal says otherwise", async () => {
  const css = (await readFile(new URL("styles.css", src), "utf8")).replaceAll(/\/\*[\s\S]*?\*\//g, "");
  const { cssRules } = await import("./testing/css.ts");
  const painted = /clip-path|scale|stroke-dash|border-radius|cubic-bezier/;
  const keyframes = new Map([...css.matchAll(/@keyframes ([\w-]+)\s*\{((?:[^{}]*\{[^{}]*\})*)\s*\}/g)]
    .map((found) => [found[1]!, found[2]!]));
  const rules = cssRules(css);
  const minimal = rules.filter((rule) => rule.selector.includes('[data-motion="minimal"]'));
  /** The last part of a selector: what it styles. */
  const subject = (selector: string): string[] => selector.match(/\.[\w-]+(?!.*\s)/g) ?? [selector.split(" ").at(-1)!];
  const answered = (selector: string): boolean => subject(selector).some((name) =>
    minimal.some((rule) => rule.selector.includes(name)));
  const open: string[] = [];
  for (const rule of rules) {
    if (/data-motion="(vivid|off|minimal)"\]/.test(rule.selector) && !rule.selector.includes(':not([data-motion')) continue;
    for (const [property, value] of rule.declarations) {
      if (property !== "transition" && property !== "animation" && property !== "transition-property") continue;
      const named = value.split(/[\s,]+/).find((word) => keyframes.has(word));
      const moves = named === undefined ? painted.test(value)
        : !PLAIN_ANYWAY.has(named) && painted.test(keyframes.get(named)!);
      if (moves && !answered(rule.selector)) open.push(`${rule.selector} { ${property}: ${value} }`);
    }
  }
  assert.deepEqual(open, []);
});
