// Every try to add something ends visibly: a file, or a notice at the box (and the same for the microphone:
// granted, refused, dismissed, none there, unsupported).
import assert from "node:assert/strict";
import { test, type TestContext } from "node:test";
import { h } from "preact";
import { nothingAdded, SOURCES, watchChoice } from "../components/attach.ts";
import { askMicrophone, micNotice, micReport, type MicFailure } from "../components/microphone.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { Field } from "./parts.ts";

const nothing = (): void => {};
const wait = (ms = 60): Promise<void> => new Promise((done) => setTimeout(done, ms));

function define(t: TestContext, values: Record<string, unknown>): void {
  for (const [name, value] of Object.entries(values)) {
    const before = Object.getOwnPropertyDescriptor(globalThis, name);
    Object.defineProperty(globalThis, name, { value, configurable: true, writable: true });
    t.after(() => {
      if (before === undefined) delete (globalThis as Record<string, unknown>)[name];
      else Object.defineProperty(globalThis, name, before);
    });
  }
}

class Recorded {
  static isTypeSupported = (type: string): boolean => type === "audio/mp4";
  static size = 4;
  ondataavailable: ((event: { data: Blob }) => void) | null = null;
  onstop: (() => void) | null = null;
  onerror: (() => void) | null = null;
  readonly mimeType: string;
  constructor(_stream: unknown, options?: { mimeType: string }) {
    this.mimeType = options?.mimeType ?? "audio/x";
  }
  start(): void {}
  stop(): void {
    this.ondataavailable?.({ data: new Blob(["1".repeat(Recorded.size)]) });
    this.onstop?.();
  }
}

/** A browser whose microphone answers as said. */
function microphone(t: TestContext, answer: "granted" | Error, states: readonly string[] = []) {
  let stopped = 0;
  let asked = 0;
  define(t, {
    MediaRecorder: Recorded,
    navigator: {
      mediaDevices: { getUserMedia: async () => {
        if (answer !== "granted") throw answer;
        return { getTracks: () => [{ stop: () => { stopped += 1; } }] };
      } },
      permissions: { query: async () => {
        const state = states[asked++];
        if (state === undefined) throw new TypeError("no such name");
        return { state };
      } },
    },
  });
  return { stopped: () => stopped };
}

function box() {
  const view = mount(h(Field, { placeholder: "Message…", button: "Send", onSend: nothing }));
  Object.assign(globalThis, { window: { scrollBy: nothing, matchMedia: () => ({ matches: true }) } });
  const press = async (label: string): Promise<void> => {
    await view.press(view.root.all().find((node) => node.getAttribute("aria-label") === "Add files") as FakeElement);
    await wait();
    await view.press(view.button(label));
    await wait();
  };
  const input = (source: string): FakeElement => view.root.querySelectorAll("input")
    .find((one) => one.getAttribute("data-source") === source) as FakeElement;
  return { view, press, input };
}

const named = (name: string, message = ""): Error => Object.assign(new Error(message), { name });

test("granted: the recording becomes a file of the message, in a format the browser says it records", async (t) => {
  const mic = microphone(t, "granted", ["prompt", "granted"]);
  const { view, press } = box();
  await press("Record sound");
  await view.press(view.button("Stop"));
  await wait();
  assert.match(view.text(), /sound-\d{6}\.m4a/);
  assert.ok(view.root.all().some((node) => node.getAttribute("aria-label") === "Play"), "it can be listened to");
  assert.ok(mic.stopped() > 0, "the microphone is closed again");
});

test("refused at once, and after a yes elsewhere: a notice with the way over a sound file, never 'you refused'",
  async (t) => {
    microphone(t, named("NotAllowedError", "Permission denied"), ["prompt", "prompt"]);
    const { view, press, input } = box();
    await press("Record sound");
    assert.match(view.text(), /no question was shown/);
    assert.doesNotMatch(view.text(), /you refused/i);
    let pressed = 0;
    Object.assign(input("sound") as object, { click: () => { pressed += 1; } });
    await view.press(view.button("Choose a sound"));
    assert.equal(pressed, 1);
    assert.doesNotMatch(view.text(), /no question was shown/, "gone with the next try");
  });

test("what is said tells the cases apart", async (t) => {
  const failure = (name: string, rest: Partial<MicFailure> = {}): MicFailure => ({ name, message: "", before: "unknown",
    after: "unknown", ms: 4000, secure: true, framed: false, policy: "unknown", ...rest });
  assert.match(micNotice(failure("NotAllowedError")), /Try again and allow it/); // dismissed
  assert.match(micNotice(failure("NotAllowedError", { after: "denied" })), /site's permissions/);
  assert.match(micNotice(failure("NotAllowedError", { after: "granted" })), /phone's settings/);
  assert.match(micNotice(failure("NotAllowedError", { ms: 20 })), /no question was shown/);
  assert.match(micNotice(failure("NotFoundError")), /No microphone/);
  assert.match(micNotice(failure("NotAllowedError", { policy: "blocked" })), /headers/);
  assert.match(micNotice(failure("unsupported", { secure: false })), /https/);
  let at = 0;
  microphone(t, named("NotAllowedError", "Permission; denied"), ["prompt"]);
  const answer = await askMicrophone(() => (at += 12));
  assert.equal(answer.stream, null);
  if (answer.stream === null) {
    assert.equal(micReport(answer.failure), 'NotAllowedError, "Permission denied", 12 ms, '
      + "permission prompt then unknown, secure yes, framed no, policy unknown");
  }
});

test("no microphone, and a page that can't record", async (t) => {
  microphone(t, named("NotFoundError"));
  const one = box();
  await one.press("Record sound");
  assert.match(one.view.text(), /No microphone was found/);
  define(t, { MediaRecorder: undefined });
  const two = box();
  await two.press("Record sound");
  assert.match(two.view.text(), /can't record in the page/);
  assert.ok(two.view.button("Choose a sound"));
});

test("a file window: cancel says nothing was added, a file takes the line away", async () => {
  const { view, press, input } = box();
  await press("Take a photo");
  input("photo").dispatch("cancel");
  await wait();
  assert.match(view.text(), /Nothing was added\. If the camera was blocked/);
  assert.ok(view.button("Choose a file"));
  Object.assign(input("photo") as object, { files: [new File(["1"], "late.pdf")] });
  input("photo").dispatch("change");
  await wait();
  assert.doesNotMatch(view.text(), /Nothing was added/);
  assert.match(view.text(), /late\.pdf/);
});

test("back on the page without a file: said after a while, not if the file comes first", async () => {
  const on = new Map<string, () => void>();
  const listen = { addEventListener: (type: string, run: () => void) => on.set(type, run),
    removeEventListener: (type: string) => on.delete(type) };
  Object.assign(globalThis, { window: listen, document: { ...listen, visibilityState: "visible" } });
  let said = 0;
  watchChoice(() => { said += 1; }, 30);
  on.get("focus")?.();
  assert.equal(said, 0);
  await wait();
  assert.equal(said, 1);
  assert.equal(on.size, 0);
  const stop = watchChoice(() => { said += 1; }, 30);
  on.get("pointerdown")?.();
  stop();
  await wait();
  assert.equal(said, 1);
  assert.equal(nothingAdded(SOURCES.at(-1)!).text, "Nothing was added.");
});

test("Files uses the file picker where there is one, else the input; a broken picker leads to the input",
  async (t) => {
    let calls = 0;
    define(t, { navigator: { userActivation: { isActive: false } } });
    const { view, press, input } = box();
    Object.assign((globalThis as unknown as { window: object }).window, { showOpenFilePicker: async () => {
      calls += 1;
      throw named(calls === 1 ? "AbortError" : "SecurityError");
    } });
    let pressed = 0;
    Object.assign(input("files") as object, { click: () => { pressed += 1; } });
    await press("Files");
    assert.match(view.text(), /Nothing was added/);
    await press("Files");
    assert.match(view.text(), /Tap Files once more/);
    assert.equal(pressed, 0);
    await view.press(view.button("Files"));
    assert.deepEqual([calls, pressed], [2, 1]);
  });
