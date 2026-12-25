// The newest conversation first under each project's box, and files at a message box (D-451): the menu and
// its inputs, choosing and removing, and sending files without a word of text.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { decodeInTurn, fileDrop, fileId, formatSize, guardDrops, outOfSight, shortName, SOURCES }
  from "../components/attach.ts";
import { applyAction, names } from "../preview/previewActions.ts";
import { sample } from "../preview/samples.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { Home } from "./home.ts";
import { Field } from "./parts.ts";
import { newestFirst, repliesForYou, threadTimes, type HomeActions, type Thread } from "./types.ts";

const nothing = (): void => {};
const ACTIONS: HomeActions = {
  answer: nothing, decide: nothing, dismissNotice: nothing, replyNotice: nothing, send: nothing,
  followUp: nothing, dismissThread: nothing, retry: nothing, reload: nothing,
};
// without a browser Preact runs effects 35 ms later
const later = (): Promise<void> => new Promise((done) => setTimeout(done, 60));

function thread(id: string, ...at: string[]): Thread {
  return { id, needsYou: false, quiet: false,
    messages: at.map((time) => ({ from: "you", text: id, at: `2027-03-17T${time}:00+01:00` })) };
}

test("conversations go by their last message, the newest first", () => {
  const threads = [thread("old-start-new-reply", "08:00", "14:00"), thread("morning", "09:00"),
    thread("noon", "12:00"), thread("noon-later", "12:00")];
  assert.deepEqual(newestFirst(threads, threadTimes).map((item) => item.id),
    ["old-start-new-reply", "noon-later", "noon", "morning"]);
});

test("a project shows its box above its conversations, a new one on top", () => {
  const data = applyAction(applyAction(sample("typical"), { kind: "send", project: "recipes", text: "Newest?" }),
    { kind: "sorted" });
  const html = render(h(Home, { data, actions: ACTIONS }));
  const block = html.slice(html.indexOf('data-project="recipes"', html.indexOf('class="projects"')));
  const at = (text: string): number => block.indexOf(text);
  assert.ok(at("Message to Recipe box") >= 0 && at("Message to Recipe box") < at("Newest?"));
  assert.ok(at("Newest?") < at("Did the photo upload"), "the new one above the older one");
  assert.ok(at("Did the photo upload") < at("Yes, a photo now"), "inside one in reading order");
  const replies = repliesForYou(data).map((reply) => reply.thread);
  assert.deepEqual(replies, newestFirst(replies, threadTimes));
});

test("the menu is the same in every browser, each entry with its own input", async () => {
  const touchOnly = ["Photos", "Videos", "Take a photo", "Record a video"];
  for (const touch of [true, false]) {
    const view = mount(h(Field, { placeholder: "Message…", button: "Send", onSend: nothing }));
    Object.assign(globalThis, { window: { scrollBy: nothing, matchMedia: () => ({ matches: touch }) } });
    const clip = (): FakeElement =>
      view.root.all().find((node) => node.getAttribute("aria-label") === "Add files") as FakeElement;
    await view.press(clip());
    await later();
    const labels = view.root.all().filter((node) => node.localName === "ul")
      .flatMap((list) => list.querySelectorAll("button").map((button) => button.textContent));
    assert.deepEqual(labels, SOURCES.map((source) => source.label)
      .filter((label) => touch || !touchOnly.includes(label)));
    if (!touch) continue;
    const inputs = view.root.querySelectorAll("input");
    const of = inputs.map((input) => [input.getAttribute("data-source"), input.getAttribute("accept"),
      input.getAttribute("capture") ?? (input as unknown as { capture?: string }).capture ?? null,
      input.getAttribute("multiple") !== null || (input as unknown as { multiple?: boolean }).multiple === true]);
    assert.deepEqual(of, [["photos", "image/*", null, true], ["videos", "video/*", null, true],
      ["photo", "image/*", "environment", false], ["video", "video/*", "environment", false],
      ["files", null, null, true], ["sound", "audio/*", null, true]]);
    let pressed = 0;
    Object.assign(inputs[2] as object, { click: () => { pressed += 1; } });
    await view.press(view.button("Take a photo"));
    assert.equal(pressed, 1, "opened in the press itself");
    assert.equal(view.root.all().find((node) => node.localName === "ul"), undefined, "the menu closed");
  }
});

test("the menu does not stay once its paperclip has left the screen", () => {
  const clip = (top: number) => outOfSight({ top, bottom: top + 36 }, 56, 707);
  assert.deepEqual([clip(-80), clip(20), clip(21), clip(420), clip(706), clip(707)],
    [true, true, false, false, false, true]);
});

test("chosen files can be removed, and are sent with no text", async () => {
  const sent: [string, readonly string[]][] = [];
  const view = mount(h(Field, { placeholder: "Message…", button: "Send",
    onSend: (text, files) => sent.push([text, names(files)]) }));
  const input = view.root.querySelectorAll("input")[0] as FakeElement;
  const choose = async (...chosen: string[]) => {
    Object.assign(input, { files: chosen.map((name) => new File(["1234"], name)) });
    input.dispatch("change");
    await later();
    assert.equal(input.value, "", "emptied, so the same file can be chosen again");
  };
  const send = (): boolean => view.button("Send").getAttribute("disabled") === null
    && (view.button("Send") as unknown as { disabled?: boolean }).disabled !== true;
  assert.equal(send(), false);
  await choose("plan.pdf", "notes.txt");
  await choose("plan.pdf");
  assert.ok(view.text().includes("Preview: files are not sent yet."));
  assert.equal(send(), true);
  await view.press(view.root.all().find((node) => node.getAttribute("aria-label") === "Remove notes.txt")!);
  assert.ok(!view.text().includes("notes.txt"));
  view.root.querySelectorAll("form")[0]?.dispatch("submit");
  await later();
  assert.deepEqual(sent, [["", ["plan.pdf", "plan.pdf"]]]);
  assert.ok(!view.text().includes("plan.pdf"), "the row is empty again");
});

test("the sent message shows the file names, also after it was sorted", () => {
  const data = applyAction(applyAction(sample("typical"),
    { kind: "send", project: "trips", text: "Is this the one?", files: ["ticket.pdf"] }), { kind: "sorted" });
  assert.deepEqual(data.projects.find((project) => project.id === "trips")?.threads[0]?.messages[0]?.files,
    ["ticket.pdf"]);
  assert.ok(render(h(Home, { data, actions: ACTIONS })).includes("ticket.pdf"));
});

test("sizes and long names are short", () => {
  assert.deepEqual([formatSize(512), formatSize(48_000), formatSize(3_400_000)], ["512 B", "48 kB", "3.4 MB"]);
  const short = shortName("a-very-long-holiday-picture-from-the-garden.jpeg");
  assert.ok(short.length <= 24 && short.endsWith(".jpeg") && short.includes("…"), short);
});

test("pictures are decoded small and one after the other, and not those taken off", async (t) => {
  const order: string[] = [];
  let running = 0;
  Object.assign(globalThis, { createImageBitmap: async (file: File, options: { resizeHeight: number }) => {
    assert.equal(running, 0, file.name);
    running += 1;
    await later();
    running -= 1;
    order.push(`${file.name} ${options.resizeHeight}`);
    return { close: nothing };
  } });
  t.after(() => { delete (globalThis as { createImageBitmap?: unknown }).createImageBitmap; });
  const decode = (name: string, wanted = true): Promise<unknown> =>
    decodeInTurn(new File(["1"], name), () => wanted, nothing, nothing);
  decode("a");
  decode("b", false);
  await decode("c");
  assert.deepEqual(order, ["a 128", "c 128"]);
});

test("a file keeps its id; pasted words stay words; a drop beside a box does not leave the page", () => {
  const [one, two] = [new File(["1"], "x"), new File(["1"], "x")];
  assert.equal(fileId(one), fileId(one));
  assert.notEqual(fileId(one), fileId(two));

  Object.assign(globalThis, { window: { matchMedia: () => ({ matches: false }) } });
  const taken: File[] = [];
  let prevented = 0;
  const paste = (types: string[]): void => fileDrop((files) => taken.push(...files)).onPaste?.({
    clipboardData: { types, files: [new File(["1"], "p.png", { type: "image/png" })] },
    preventDefault: () => { prevented += 1; } } as unknown as ClipboardEvent);
  paste(["text/plain", "Files"]);
  assert.deepEqual([taken.length, prevented], [0, 0]);
  paste(["Files"]);
  assert.deepEqual([taken.length, prevented], [1, 1]);

  const listeners = new Map<string, (event: object) => void>();
  guardDrops({ addEventListener: (type: string, run: (event: object) => void) => listeners.set(type, run) } as
    unknown as Document);
  for (const type of ["dragover", "drop"]) {
    const transfer = { types: ["Files"], dropEffect: "copy" };
    let stopped = false;
    listeners.get(type)?.({ defaultPrevented: false, dataTransfer: transfer, preventDefault: () => { stopped = true; } });
    assert.deepEqual([stopped, transfer.dropEffect], [true, "none"], type);
  }
});
