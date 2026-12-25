// Finger or mouse: by what was really used, never by what the device says about hovering.
import assert from "node:assert/strict";
import { afterEach, test } from "node:test";
import { byKey, forgetInput, hasFinger, inputKind, onInput, saw, watchInput } from "./input.ts";

const globals = globalThis as unknown as Record<string, unknown>;
const before = Object.fromEntries(["window", "navigator", "screen"].map((name) =>
  [name, Object.getOwnPropertyDescriptor(globalThis, name)]));

/** A device: what its media queries say, its touch points and its screen. */
function device(queries: readonly string[], points: number, width: number, height: number): void {
  forgetInput();
  const set = (name: string, value: unknown): void => {
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
  };
  set("window", { matchMedia: (query: string) => ({ matches: queries.includes(query) }) });
  set("navigator", { maxTouchPoints: points });
  set("screen", { width, height });
}

/** A phone that says it can hover and point finely (one with a pen, some browsers). */
const phone = (): void => device(["(hover: hover)", "(pointer: fine)"], 5, 384, 824);
const laptop = (): void => device(["(hover: hover)", "(pointer: fine)"], 10, 1366, 768);
const desktop = (): void => device(["(hover: hover)", "(pointer: fine)"], 0, 1920, 1080);

afterEach(() => {
  forgetInput();
  for (const [name, descriptor] of Object.entries(before)) {
    if (descriptor === undefined) delete globals[name];
    else Object.defineProperty(globalThis, name, descriptor);
  }
});

test("a phone that says it can hover is used by finger", () => {
  phone();
  assert.equal(inputKind(), "touch", "before anything is used");
  assert.equal(hasFinger(), true);
  saw("touch", 1000);
  saw("mouse", 1010);
  assert.equal(inputKind(), "touch", "the mouse event a browser makes up after a touch");
  assert.equal(inputKind("pen"), "touch");
});

test("a laptop with a touch screen goes by what is used, and says so when it changes", () => {
  laptop();
  assert.equal(hasFinger(), false, "nothing has to be larger before it is touched");
  const told: string[] = [];
  const stop = onInput((input) => told.push(input));
  saw("mouse", 1000);
  saw("mouse", 1100);
  assert.equal(inputKind(), "mouse");
  saw("touch", 2000);
  assert.deepEqual([inputKind(), hasFinger()], ["touch", true]);
  saw("mouse", 5000);
  assert.deepEqual([inputKind(), hasFinger()], ["mouse", true], "the page does not shrink again");
  stop();
  saw("touch", 9000);
  assert.deepEqual(told, ["mouse", "touch", "mouse"]);
});

test("a desktop is a mouse's", () => {
  desktop();
  assert.deepEqual([inputKind(), hasFinger()], ["mouse", false]);
  assert.equal(inputKind(""), "mouse", "a click with no pointer");
});

test("the page is marked, and a key is told from a repeated tap", () => {
  phone();
  const marks = new Map<string, string>();
  const heard = new Map<string, (event: object) => void>();
  watchInput({
    documentElement: { setAttribute: (name: string, value: string) => marks.set(name, value) },
    addEventListener: (type: string, run: (event: object) => void) => heard.set(type, run),
  } as unknown as Document);
  assert.deepEqual(Object.fromEntries(marks), { "data-input": "touch", "data-finger": "true" });
  assert.equal(byKey(), true, "nothing used: a click with no pointer is a key's");
  heard.get("pointerdown")!({ pointerType: "touch" });
  assert.equal(byKey(), false);
  heard.get("keydown")!({});
  assert.equal(byKey(), true);
});
