// What the frame and Home show in each of their states (docs/phase6a_plan.md S1), rendered to a
// string through the preview's made-up data: the texts per state, a tooltip wherever something
// needs one (D-230) and no internal word anywhere on screen.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { h, render as preactRender, type VNode } from "preact";
import render from "preact-render-to-string";
import { pickSide, Tooltip } from "../components/tooltip.ts";
import { STAY_MS } from "../components/tipControl.ts";
import { applyAction } from "../preview/previewActions.ts";
import { PreviewApp, shellState } from "../preview/previewApp.ts";
import type { StepUpView } from "../auth/stepup.ts";
import { StepUpDialog, type StepUpActions } from "./stepUp.ts";
import { sampleAccount } from "../preview/previewAuth.ts";
import { sample, SCENARIOS, type Scenario } from "../preview/samples.ts";
import { ROUTES, type NavigationEnv } from "../router.ts";
import { Shell } from "../shell.ts";
import { SERVER_STATES, serverSample } from "../preview/serverDemo.ts";
import { ServerPage, type ServerActions } from "./server.ts";
import { PROMPT_STATES, promptProjects, promptsSample } from "../preview/promptsDemo.ts";
import { PromptsPage } from "./prompts.ts";
import { cssRules, drawsBox } from "../testing/css.ts";
import { FakeElement, fakeDom, settle } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { shown } from "../colorMath.ts";
import { Account, type AccountActions } from "./account.ts";
import { Home } from "./home.ts";
import { Overview } from "./overview.ts";
import { Bubbles, isQueued, NOTED_MS, Queued, SendState, ThreadCard } from "./messages.ts";
import type { HomeData, HomeActions, Thread } from "./types.ts";

const SCENARIO_NAMES = SCENARIOS.map((scenario) => scenario.id);

function env(path = "/"): NavigationEnv {
  return { pathname: () => path, pushState: () => {}, replaceState: () => {}, onPopState: () => () => {} };
}

const nothing = (): void => {};
const NO_ACTIONS: HomeActions = {
  answer: nothing, decide: nothing, dismissNotice: nothing, replyNotice: nothing, send: nothing,
  followUp: nothing, dismissThread: nothing, retry: nothing, reload: nothing,
};

const page = (scenario: Scenario, path = "/") => render(h(PreviewApp, { env: env(path), scenario }));

interface Element {
  readonly tag: string;
  readonly attributes: Readonly<Record<string, string>>;
  readonly children: (Element | string)[];
  readonly parent: Element | null;
}

const VOID = new Set(["input", "br", "hr", "img", "meta", "link"]);

/** A tree of render-to-string's own, well-formed output. */
function parse(html: string): Element {
  const root: Element = { tag: "root", attributes: {}, children: [], parent: null };
  let current = root;
  for (const [token, close, tag, attributes] of html.matchAll(/<(\/?)([a-zA-Z0-9]+)((?:[^>"]|"[^"]*")*)>|[^<]+/g)) {
    if (tag === undefined) {
      current.children.push(token);
      continue;
    }
    if (close === "/") {
      current = current.parent ?? root;
      continue;
    }
    const found: Record<string, string> = {};
    for (const [, name, value] of (attributes ?? "").matchAll(/([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:="([^"]*)")?/g)) {
      found[name ?? ""] = value ?? "";
    }
    const element: Element = { tag, attributes: found, children: [], parent: current };
    current.children.push(element);
    if (!VOID.has(tag) && attributes?.endsWith("/") !== true) current = element;
  }
  return root;
}

/** Without the marks around words explained further. */
const unmarked = (html: string): string => html.replace(/<span class="kw [^>]*>([^<]*)<\/span>/g, "$1");

function all(element: Element): Element[] {
  return element.children.flatMap((child) => (typeof child === "string" ? [] : [child, ...all(child)]));
}

const classes = (element: Element) => (element.attributes["class"] ?? "").split(" ");
const textOf = (element: Element): string =>
  element.children.map((child) => (typeof child === "string" ? child : textOf(child))).join(" ");

/** The text on the page itself, without the tooltips' own. */
const onPage = (element: Element): string => element.attributes["role"] === "tooltip" ? ""
  : element.children.map((child) => (typeof child === "string" ? child : onPage(child))).join(" ");

function inTooltip(element: Element): boolean {
  for (let at: Element | null = element; at !== null; at = at.parent) {
    if (classes(at).includes("tooltip")) return true;
  }
  return false;
}

/** Every word a reader can get to see: the text and the attributes that are shown or read out. */
function shownWords(html: string): string {
  const root = parse(html);
  const attributes = all(root).flatMap((element) =>
    ["aria-label", "placeholder", "title", "alt"].map((name) => element.attributes[name] ?? ""));
  return `${textOf(root)} ${attributes.join(" ")}`;
}

// D-442: one level of box. What draws one is read off styles.css. Not counted as boxes: what one presses or
// types into, small marks, the page and its two bars, and explanations (they float over the page).
const NOT_A_BOX = ["brand-mark", "pill", "toned-words", "toned-word", "badge", "dot", "sw-track", "sw-glass", "sw-old", "sw-liquid", "sw-knob", "bulb-glass", "bulb-paint", "ms", "ms-old", "ms-paint", "ms-knob", "step-paint", "count", "tag", "bar", "spin", "tooltip-bubble",
  "pl-letter",   // the role's letter on a patch: a mark (People's rows, on the Server page too)
  "topbar", "nav", "banner", "preview-banner",
  // the colour picker's example draws a line, a button and a phase tile on each look's background
  "cp-line", "cp-button", "cp-phase", "kw", "mk-drop",
  "mk-line-start", "mk-line-along", "mk-line-end", "mk-line-drop"];
const CONTROLS = ["html", "body", "root", "button", "input", "textarea", "select", "a"];
const MEDIA = [[], ["@media (max-width: 760px)", "@media (pointer: coarse)", "@media (hover: none)"],
  ["@media (min-width: 1080px)"]];

/** The boxes that sit inside another box, as "inner inside outer". */
async function nested(root: Element): Promise<string[]> {
  const rules = cssRules(await readFile(new URL("../styles.css", import.meta.url), "utf8"));
  return MEDIA.flatMap((media) => {
    const boxed = new Set(all(root).filter((element) => !CONTROLS.includes(element.tag)
      && !classes(element).some((name) => NOT_A_BOX.includes(name)) && drawsBox(element, rules, media)));
    return [...boxed].flatMap((element) => {
      for (let at = element.parent; at !== null; at = at.parent) {
        if (boxed.has(at)) return [`${element.attributes["class"]} inside ${at.attributes["class"]}`];
      }
      return [];
    });
  });
}

/** A part drawn into the test DOM, as the tree `parse` gives. */
function tree(node: FakeElement, parent: Element): Element {
  const attributes: Record<string, string> = Object.fromEntries(node.attrs);
  if (node.className !== "") attributes["class"] = node.className;
  const element: Element = { tag: node.localName, attributes, children: [], parent };
  for (const child of node.childNodes) {
    element.children.push(child instanceof FakeElement ? tree(child, element) : child.textContent);
  }
  return element;
}

test("no box sits inside another box, on any page or state", async () => {
  assert.deepEqual(await nested(parse('<div class="tile"><p><span class="bubble bubble--you">x</span></p></div>')),
    Array(3).fill("bubble bubble--you inside tile"), "the check sees a box in a box");
  assert.deepEqual(await nested(parse('<ul class="queued-list"><li><div class="problem"></div></li></ul>')),
    Array(3).fill("problem inside queued-list"));
  assert.deepEqual(await nested(parse('<div class="dialog"><div class="qr"></div></div>')).then((found) => found.length), 3);
  for (const scenario of SCENARIO_NAMES) {
    for (const path of ["/", "/login", "/setup", "/account", "/settings", "/status"]) {
      assert.deepEqual(await nested(parse(page(scenario, path))), [], `${scenario} ${path}`);
    }
  }
});

test("the opened waiting list and a follow-up field add no box in a box (D-442)", async () => {
  const { root, container } = fakeDom();
  const data = sample("typical");
  const clock = { now: data.now, timeZone: data.timeZone };
  const threads = data.projects[0]?.threads.filter(isQueued) ?? [];
  preactRender(h(Queued, { threads, clock, onFollowUp: nothing }), container);
  const press = async (text: string) => {
    root.all().find((node) => node.localName === "button" && node.textContent.startsWith(text))?.dispatch("click");
    await new Promise((done) => setTimeout(done, 60));
  };
  await press(`${threads.length} waiting`);
  await press("Follow up");
  const drawn = tree(root, { tag: "root", attributes: {}, children: [], parent: null });
  assert.ok(all(drawn).some((element) => element.tag === "textarea"));
  const rules = cssRules(await readFile(new URL("../styles.css", import.meta.url), "utf8"));
  assert.ok(all(drawn).some((element) => classes(element).includes("queued-list") && drawsBox(element, rules)));
  assert.deepEqual(await nested(drawn), []);
  preactRender(null, container);
});

test("a text box's edge and a usage bar's track can be seen, dark and light (D-445)", async () => {
  const css = await readFile(new URL("../styles.css", import.meta.url), "utf8");
  const luminance = (hex: string) => [1, 3, 5].map((at) => Number.parseInt(hex.slice(at, at + 2), 16) / 255)
    .map((part) => (part <= 0.04045 ? part / 12.92 : ((part + 0.055) / 1.055) ** 2.4))
    .reduce((sum, part, index) => sum + part * ([0.2126, 0.7152, 0.0722][index] ?? 0), 0);
  const contrast = (one: string, other: string) => {
    const [high = 0, low = 0] = [luminance(one), luminance(other)].sort((a, b) => b - a);
    return (high + 0.05) / (low + 0.05);
  };
  for (const head of [":root", ':root[data-theme="light"]']) {
    const rule = cssRules(css).find((found) => found.selector === head && found.media === "");
    const vars = new Map(rule?.declarations);
    const value = (name: string) => vars.get(name) ?? "#000000";
    for (const behind of ["--bg", "--surface", "--surface-2"]) {
      assert.ok(contrast(value("--field-border"), value(behind)) >= 3, `${head}: field edge on ${behind}`);
    }
    assert.ok(contrast(value("--track"), value("--surface")) >= 2, `${head}: bar track`);
  }
  assert.match(css, /\n\.field textarea \{[^}]*border: 1px solid var\(--field-border\)/);
  assert.match(css, /\n\.bar \{[^}]*background: var\(--track\)/);
});

test("the questions on top have a line at the left and no card (D-445)", async () => {
  const css = await readFile(new URL("../styles.css", import.meta.url), "utf8");
  const rule = /\n\.inbox \.item \{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(rule, /border-left: 3px solid/);
  assert.match(rule, /border: 0;/);
  assert.ok(!/background|box-shadow|border-radius/.test(rule));
  for (const element of all(parse(page("typical"))).filter((found) => classes(found).includes("question"))) {
    assert.equal(all(element).filter((found) => found.tag === "textarea").length, 1);
    assert.equal(element.parent?.attributes["class"], "inbox");
  }
});

test("no explanation is drawn over the phone's bottom bar", async () => {
  const css = await readFile(new URL("../styles.css", import.meta.url), "utf8");
  const phone = css.slice(css.indexOf("@media (max-width: 760px)"));
  const layer = (from: string, selector: RegExp) => {
    const at = from.search(selector);
    return Number(/z-index: (\d+);/.exec(from.slice(at, from.indexOf("}", at)))?.[1]);
  };
  assert.ok(layer(phone, /\n {2}\.nav \{/) > layer(css, /\n\.tooltip-bubble \{/));
});

test("a normal day shows what needs the owner, the usage, the plan and the projects", () => {
  const html = page("typical");
  for (const text of ["Needs your input", "Work waits", "How should the plant list be grouped?", "By sowing month",
    "Confirm a change", "Replies waiting for you", "Notices", "Session", "Week", "Holding until", "Up next",
    "Garden planner", "Current", "Message…", "Waiting for a reply", "Held until", "8 waiting for the next run", "Past"]) {
    assert.ok(html.includes(text), `missing: ${text}`);
  }
  assert.ok(!html.includes("Nothing needs you."));
  assert.ok(!html.includes("Claude is signed out"));
  const questions = all(parse(html)).filter((element) => classes(element).includes("question"));
  assert.equal(questions.length, 2);
  assert.equal(html.match(/placeholder="Your answer"/g)?.length, 2, "one answer field per question");
});

test("each project has one message box, and only an answered message one of its own (D-444)", () => {
  const data = sample("typical");
  const projects = all(parse(page("typical"))).filter((element) => classes(element).includes("project"));
  assert.equal(projects.length, data.projects.length);
  for (const [index, project] of projects.entries()) {
    const answered = data.projects[index]?.threads.filter((thread) => !thread.needsYou && !thread.quiet
      && thread.messages.some((message) => message.from === "assistant")).length ?? 0;
    const fields = all(project).filter((element) => element.tag === "textarea");
    assert.equal(fields.length, 1 + answered, data.projects[index]?.name);
    assert.equal(fields[0]?.attributes["aria-label"], `Message to ${data.projects[index]?.name}`);
  }
});

test("a message kept for the next run is still waiting, so it is yellow like the others (D-378)", async () => {
  const data = sample("typical");
  const noted = { from: "you" as const, text: "Later is fine", at: data.now, noted: true };
  const bubble = render(h(Bubbles, { messages: [noted], clock: { now: data.now, timeZone: data.timeZone } }));
  assert.ok(bubble.includes("✓ Noted") && bubble.includes("bubble--waiting"));
  // the line at the box that counts them, and its list
  const css = await readFile(new URL("../styles.css", import.meta.url), "utf8");
  assert.match(css, /\n\.queued > \.tooltip > \.link-button \{\n {2}color: var\(--waiting\);/);
  assert.match(css, /\n\.queued-list \{[^}]*border: 1px solid var\(--waiting\)/);
});

test("the cost beside \"Send\" says it is only if answered now, and the box explains itself (D-237, D-230)", () => {
  const cold = { ...sample("typical"), now: "2027-03-17T23:00:00+01:00" };
  const html = unmarked(render(h(Home, { data: cold, actions: NO_ACTIONS })));
  assert.ok(html.includes("an answer now takes about 2.1% of your 5 hours extra"));
  assert.ok(html.includes("+2.1% if now"));
  assert.ok(!html.includes("sending now costs"));
  const boxes = all(parse(html)).filter((element) => classes(element).includes("field-box")
    && all(element).some((field) => field.attributes["aria-label"]?.startsWith("Message to ") === true));
  assert.equal(boxes.length, cold.projects.length);
  for (const box of boxes) {
    assert.ok(all(box).some((element) => element.tag === "textarea" && element.attributes["aria-describedby"] !== undefined));
    assert.ok(textOf(box).includes("Just write. It is answered now"));
  }
});

test("messages kept for the next run wait in a closed list at the box, not among the threads (D-250)", () => {
  const data = sample("typical");
  const blocks = all(parse(page("typical"))).filter((element) => classes(element).includes("project"));
  const lines = blocks.map((block) => all(block).filter((element) => classes(element).includes("queued")));
  assert.deepEqual(lines.map((found) => found.length), [1, 0, 1, 0], "nothing waiting: no line");
  assert.ok(!page("typical").includes("queued-list"), "closed at first");
  const waiting = data.projects[0]?.threads.filter(isQueued) ?? [];
  for (const thread of waiting) assert.ok(!page("typical").includes(thread.messages[0]?.text ?? "?"));
});

test("the waiting list opens on a press and closes on Escape or a press outside (D-250)", async () => {
  const { document, root, container } = fakeDom();
  const threads = [kept("th-search", "Add a search")];
  preactRender(h(Queued, { threads, clock: CLOCK, onFollowUp: nothing }), container);
  const button = () => root.all().find((node) => node.localName === "button");
  const list = () => root.all().find((node) => node.localName === "ul");
  const open = async () => {
    button()?.dispatch("click");
    // without a browser Preact runs effects (which listen for Escape and the press outside) 35 ms later
    await new Promise((done) => setTimeout(done, 60));
    assert.equal(list()?.className, "queued-list");
    assert.ok(list()?.textContent.includes("Add a search"));
  };
  assert.equal(list(), undefined);
  await open();
  button()?.dispatch("click");
  await settle();
  assert.equal(list(), undefined, "a second press on the line closes it");
  await open();
  list()?.focus();
  document.dispatch("keydown", { key: "Escape" });
  await settle();
  assert.equal(list(), undefined);
  assert.ok(document.activeElement === button(), "the focus goes back to the line");
  await open();
  document.dispatch("pointerdown", { target: list() });
  await settle();
  assert.notEqual(list(), undefined, "a press in the list keeps it open");
  document.dispatch("pointerdown", { target: root });
  await settle();
  assert.equal(list(), undefined);
  preactRender(null, container);
});

const CLOCK = { now: "2027-03-17T12:00:00+01:00", timeZone: "UTC" };

const kept = (id: string, text: string): Thread => ({
  id, needsYou: false, quiet: false, messages: [{ from: "you", text, at: "2027-03-17T10:00:00+01:00", noted: true }],
});

test("each message in the waiting list can be followed up, and the typed text survives closing it (D-377)",
  async () => {
    const { root, container } = fakeDom();
    const sent: string[][] = [];
    preactRender(h(Queued, {
      threads: [kept("th-a", "Add a search"), kept("th-b", "Sort by name")], clock: CLOCK,
      onFollowUp: (id, text) => sent.push([id, text]),
    }), container);
    const buttons = (text: string) => root.all().filter((node) => node.localName === "button"
      && node.textContent.startsWith(text));
    const field = () => root.all().find((node) => node.localName === "textarea");
    const press = async (node: FakeElement | undefined) => {
      node?.dispatch("click");
      await new Promise((done) => setTimeout(done, 60));
    };
    const line = () => buttons("2 waiting")[0];
    await press(line());
    const list = root.all().find((node) => node.localName === "ul");
    assert.ok(list?.textContent.includes("Add a search2h"));
    assert.equal(buttons("Follow up").length, 2);
    assert.equal(field(), undefined, "closed until pressed");
    await press(buttons("Follow up")[1]);
    const box = field();
    assert.ok(box !== undefined);
    assert.equal(box.attrs.get("aria-label"), "Follow up on: Sort by name");
    box.value = "and by date";
    box.dispatch("input");
    await settle();
    await press(line());
    await press(line());
    assert.equal(field()?.value, "and by date");
    root.all().find((node) => node.localName === "form")?.dispatch("submit");
    await settle();
    assert.deepEqual(sent, [["th-b", "and by date"]]);
    assert.equal(field()?.value, "", "what was sent is gone from the box");
    preactRender(null, container);
  });

test("a reply that arrives, and a conversation that folds, leave what is being typed in its box", async () => {
  const project = sample("typical").projects[0]!;
  const you = { from: "you", text: "Is it in?", at: CLOCK.now } as const;
  const card = (messages: Thread["messages"], quiet = false) => h(ThreadCard, { project, clock: CLOCK,
    actions: NO_ACTIONS, thread: { id: "th-x", needsYou: false, quiet, messages } });
  const view = mount(card([you]));
  const box = () => view.root.all().find((node) => node.localName === "textarea");
  await view.press(view.button("Follow up"));
  await settle();
  box()!.value = "And the photo?";
  box()!.dispatch("input");
  await settle();
  const answered = [you, { from: "assistant", text: "Yes.", at: CLOCK.now } as const];
  await view.redraw(card(answered));
  assert.equal(box()?.value, "And the photo?");
  await view.redraw(card(answered, true));
  assert.equal(box()?.value, "And the photo?");
  view.root.querySelectorAll("form")[0]?.dispatch("submit");
  await settle();
  assert.ok(!view.text().includes("And the photo?"));
});

test("a guest is not told that a question or a change waits for them", () => {
  const data = sample("typical");
  const html = render(h(Home, { data: { ...data, role: "viewer",
    projects: data.projects.map((project) => ({ ...project, canWrite: false })) }, actions: NO_ACTIONS }));
  assert.ok(unmarked(html).includes("A question to those who run the project"));
  assert.ok(!html.includes("A question for you") && !html.includes("one of your decisions")
    && !html.includes("Until you press") && !html.includes("you decided"), "nothing about the guest's own decisions");
});

test("a message still waiting among the threads can be followed up too, a failed one not (D-377)", () => {
  const data = sample("typical");
  const project = data.projects[0];
  assert.ok(project !== undefined);
  const card = (failed: boolean) => render(h(ThreadCard, {
    project, actions: NO_ACTIONS, clock: CLOCK,
    thread: { id: "th-x", needsYou: false, quiet: false,
      messages: [{ from: "you", text: "Is it in?", at: CLOCK.now, failed }] },
  }));
  assert.ok(card(false).includes(">Follow up</span></button>"));
  assert.ok(!card(true).includes("Follow up"));
});

test("the count's arrow is not read out", () => {
  assert.ok(page("typical").includes('waiting for the next run <span aria-hidden="true">▴</span>'));
});

test("a message just sent shows a loading mark at the box, then \"Noted\" when it is kept (D-246)", async () => {
  const data = sample("typical");
  const id = data.projects[0]?.id ?? "";
  const before = data.projects[0]?.threads.length ?? 0;
  const sent = applyAction(data, { kind: "send", project: id, text: "Add a search" });
  const html = render(h(Home, { data: sent, actions: NO_ACTIONS }));
  assert.ok(html.includes("Sending…"));
  assert.ok(!html.includes(">Add a search<"), "not in the list or among the threads before it is sorted");
  assert.ok(html.includes("8 waiting for the next run"));
  const sorted = applyAction(sent, { kind: "sorted" });
  assert.ok(render(h(Home, { data: sorted, actions: NO_ACTIONS })).includes("9 waiting for the next run"));

  const { root, container } = fakeDom();
  // what the line says, its explanation (not drawn until asked for) left out
  const state = () => {
    const line = root.all().find((node) => node.attrs.get("role") === "status");
    if (line === undefined) return undefined;
    const tips = line.all().filter((node) => node.attrs.get("role") === "tooltip").map((node) => node.textContent);
    return { textContent: tips.reduce((text, tip) => text.replace(tip, ""), line.textContent) };
  };
  const draw = async (from: HomeData) => {
    preactRender(h(SendState, { threads: from.projects[0]?.threads ?? [] }), container);
    await new Promise((done) => setTimeout(done, 60));
  };
  const spins = () => root.all().some((node) => node.className === "spin");
  await draw(data);
  assert.equal(state()?.textContent, "", "nothing sent, nothing to say");
  await draw(sent);
  assert.equal(state()?.textContent, "Sending…");
  assert.ok(spins());
  await draw(sorted);
  assert.equal(state()?.textContent, "✓ Noted");
  assert.ok(!spins());
  await new Promise((done) => setTimeout(done, NOTED_MS + 100));
  assert.equal(state()?.textContent, "", "only for a moment");
  // one that is answered now becomes a conversation instead: no "Noted"
  const asked = applyAction(data, { kind: "send", project: id, text: "When is it done?" });
  await draw(asked);
  await draw(applyAction(asked, { kind: "sorted" }));
  assert.equal(state()?.textContent, "");
  const threads = applyAction(asked, { kind: "sorted" }).projects[0]?.threads ?? [];
  assert.equal(threads.length, before + 1);
  assert.ok(!isQueued(threads[before] as Thread));
  preactRender(null, container);
});

test("a tile's explanation takes the side that has room and stays off the usage bars", () => {
  const room = { top: 60, bottom: 700 };
  const rect = (top: number, height: number) => ({ top, bottom: top + height, left: 8, right: 268 });
  const bars = [rect(70, 80)];
  // the tile under the bars: above would cover them, so below
  assert.deepEqual(pickSide(rect(76, 90), rect(246, 90), rect(170, 70), room, bars), { side: "below", scroll: 0 });
  assert.deepEqual(pickSide(rect(300, 90), rect(480, 90), rect(400, 70), room, bars), { side: "above", scroll: 0 });
  // no room above, none above the menu below: the page moves up as far as needed
  assert.deepEqual(pickSide(rect(76, 90), rect(660, 90), rect(580, 70), room, bars), { side: "below", scroll: 50 });
  assert.deepEqual(pickSide(rect(20, 90), rect(200, 90), rect(120, 70), room, []), { side: "below", scroll: 0 });
});

test("with nothing waiting the page says so and shows no notices", () => {
  const html = page("quiet");
  assert.ok(html.includes("Nothing needs you."));
  assert.ok(html.includes("Running"));
  assert.ok(!html.includes(">Notices<"));
  assert.ok(!html.includes('class="badge"'));
});

test("when something is wrong the page says what and what to do", () => {
  const html = page("problem");
  for (const text of ["Safety copy is failing", "Claude is signed out", "sign in to Claude again", "Paused", "Not sent",
    "Try again", "Resume AFClaude"]) {
    assert.ok(html.includes(text), `missing: ${text}`);
  }
});

test("the failing backup is an owner's warning, the signed-out Claude everyone's (D-436)", () => {
  for (const role of ["owner", "manager", "editor", "viewer"] as const) {
    const data: HomeData = { ...sample("problem"), role };
    const html = render(h(Shell, { env: env(), state: shellState(data), home: h(Home, { data, actions: NO_ACTIONS }) }));
    assert.ok(html.includes("Claude is signed out"), role);
    assert.equal(html.includes("Safety copy is failing"), role === "owner", role);
  }
});

test("paused by a person: the bar and the tile say so, no third time on the page", () => {
  const frame = (data: HomeData) => parse(render(h(Shell, {
    env: env(), state: shellState(data), home: h(Home, { data, actions: NO_ACTIONS }),
  })));
  const data = applyAction(sample("typical"), { kind: "togglePause" });
  assert.equal(onPage(frame(data)).match(/\bPaused\b/g)?.length, 2);
  assert.ok(textOf(frame(data)).includes("Paused by you, since"), "who and since when, on hover");
  assert.ok(!all(frame(data)).some((element) => classes(element).includes("stopped")));
  // AFClaude stopped itself: the reason is news, so it gets a card, without the word again
  const stopped = all(parse(page("problem"))).filter((element) => classes(element).includes("stopped"));
  assert.equal(stopped.length, 1);
  assert.ok(stopped[0] !== undefined && textOf(stopped[0]).includes("Stopped after an error"));
  assert.ok(stopped[0] !== undefined && !textOf(stopped[0]).includes("Paused"));
});

test("someone who helps on two projects answers only where they may write, and can't pause", () => {
  const html = page("editor");
  const questions = all(parse(html)).filter((element) => classes(element).includes("question"));
  assert.deepEqual(questions.map((question) => textOf(question).includes("Answer")), [true, false]);
  for (const text of ["Bike log", "Pause AFClaude", "Context", "AFClaude / you"]) {
    assert.ok(!html.includes(text), `must not see: ${text}`);
  }
});

test("a guest reads and can't write", () => {
  const html = page("guest");
  assert.ok(html.includes("Open questions"));
  for (const text of ["Your answer", "Message…", "Keep as it is", "Follow up", ">Dismiss<",
    "Pause AFClaude", "Resume AFClaude", "<textarea"]) {
    assert.ok(!html.includes(text), `a guest must not see: ${text}`);
  }
});

test("the menu has the dark mode switch, on for a first visit", () => {
  const found = all(parse(page("typical"))).filter((element) => element.attributes["role"] === "switch");
  assert.equal(found.length, 1);
  assert.equal(found[0]?.attributes["aria-checked"], "true");
  assert.equal(found[0]?.attributes["aria-label"], "Dark mode");
});

test("until the data is there no value is shown as if it were current", () => {
  for (const [scenario, expected] of [["loading", "Loading"], ["offline", "Can&#39;t reach AFClaude"]] as const) {
    const html = page(scenario);
    assert.ok(html.includes(expected) || html.includes(expected.replace("&#39;", "'")), `${scenario}: ${expected}`);
    for (const text of ["Holding until", "Needs your input", "Nothing needs you", "~78%", 'class="tile']) {
      assert.ok(!html.includes(text), `${scenario} must not show: ${text}`);
    }
  }
  assert.ok(page("offline").includes("Try again"));
  // the state shows before the data only when something is wrong, with nothing to press (D-454)
  assert.ok(!page("loading").includes('class="pill'));
  assert.ok(page("offline").includes('class="pill pill--problem pill--static"'));
});

test("the top bar has one state mark: a problem goes before paused, and everyone sees it (D-454)", () => {
  const bar = (data: HomeData) => {
    const root = parse(render(h(Shell, { env: env(), state: shellState(data) })));
    const header = all(root).find((element) => classes(element).includes("topbar"));
    assert.ok(header !== undefined);
    assert.equal(all(header).filter((element) => classes(element).includes("pill")).length, 1);
    const pill = all(header).find((element) => classes(element).includes("pill"));
    assert.ok(pill !== undefined);
    // the button's colour; where it can't be pressed, the outline's
    const look = classes(pill).includes("pill--problem") ? "error" : classes(pill).includes("pill--paused") ? "warn" : "ok";
    assert.equal(pill.attributes["data-tone"], pill.tag === "button" ? look : undefined);
    return { pill, word: onPage(pill).trim().replace(/\s+/g, " "), look };
  };
  const typical = sample("typical");
  const paused = { since: typical.now, reason: "Paused by you", byError: false };
  for (const role of ["owner", "viewer"] as const) {
    const data: HomeData = { ...typical, role };
    assert.deepEqual([bar(data).word, bar(data).look], ["On", "ok"], role);
    assert.deepEqual([bar({ ...data, paused }).word, bar({ ...data, paused }).look], ["Paused", "warn"], role);
    const problem = bar({ ...data, paused, runner: "problem" });
    assert.deepEqual([problem.word, problem.look], ["Problem", "error"], role);
    assert.equal(problem.pill.tag, role === "owner" ? "button" : "span");
  }
  assert.equal(bar({ ...typical, runner: "problem" }).pill.attributes["aria-label"], "Problem. Pause AFClaude");
});

test("every notice says which project it is about (D-452)", () => {
  const data = sample("typical");
  const notices = all(parse(page("typical"))).filter((element) => classes(element).includes("notice"));
  assert.equal(notices.length, data.notices.length);
  const names = notices.map((notice) =>
    textOf(all(notice).find((element) => classes(element).includes("tag")) ?? notice).trim());
  assert.deepEqual(names, ["Garden planner", "All projects", "Recipe box", "Trip planner"]);
});

test("everything of a project carries its colour, what concerns all of them stays purple (D-457)", () => {
  const data = sample("typical");
  const colour = new Map(data.projects.map((project) => [project.id, project.color]));
  assert.equal(new Set(colour.values()).size, data.projects.length, "each its own");
  const elements = all(parse(page("typical")));
  const marked = (name: string) => elements.filter((element) => classes(element).includes(name));
  const of = (element: Element) => element.attributes["data-project"];
  assert.deepEqual(marked("project").map(of), data.projects.map((project) => project.id));
  assert.deepEqual(marked("notice").map(of), ["garden", undefined, "recipes", "trips"]);
  assert.deepEqual(marked("question").map(of), data.questions.map((question) => question.project));
  assert.deepEqual(marked("lineup-item").map(of), data.lineup.map((item) => item.project));
  assert.deepEqual(marked("past-item").map(of), data.past.map((item) => item.project));
  assert.deepEqual(marked("phases").map(of), [data.phases?.project]);
  for (const element of elements.filter((found) => of(found) !== undefined)) {
    assert.ok(classes(element).includes("themed"));
    const shade = shown(colour.get(of(element) ?? "") ?? "", "dark").line;
    assert.ok(element.attributes["style"]?.includes(`--p-dark:${shade};`), of(element));
  }
});

test("a project's colour is changed under Settings, Personalisation, and everything of it follows", () => {
  const settings = page("typical", "/settings/colours");
  assert.ok(settings.includes("Hide Garden planner"));
  assert.ok(settings.includes('class="cp"'), "the picker is there at once");
  const changed = applyAction(sample("typical"), { kind: "color", project: "garden", color: "#9d3d74" });
  const html = render(h(Home, { data: changed, actions: NO_ACTIONS }));
  assert.ok(html.includes(`--p-dark:${shown("#9d3d74", "dark").line};`));
  assert.ok(!html.includes(`--p-dark:${shown("#19838f", "dark").line};`));
});

test("the colour picker under Settings recolours at once and keeps its checks (D-460)", async () => {
  const { root, container } = fakeDom();
  preactRender(h(PreviewApp, { env: env("/settings/colours") }), container);
  const button = (start: string) => root.all().find((node) => node.localName === "button"
    && (node.attrs.get("aria-label") ?? node.textContent).startsWith(start)) as FakeElement;
  const press = async (start: string) => {
    button(start).dispatch("click");
    await new Promise((done) => setTimeout(done, 60));
  };
  const pressed = () => root.all().filter((node) => node.localName === "button"
    && (node.attrs.get("class") ?? node.className).startsWith("cp-check ")
    && node.attrs.get("aria-pressed") === "true").length;
  assert.ok(root.all().some((node) => node.className === "cp"));
  assert.equal(pressed(), 9, "every check, and All");
  await press("All");
  assert.equal(pressed(), 0);
  await press("Recipe box");
  assert.equal(pressed(), 0, "still off");
  const drawn = tree(root, { tag: "root", attributes: {}, children: [], parent: null });
  assert.deepEqual(await nested(drawn), [], "the open picker adds no box in a box");
  preactRender(null, container);
});

test("no explanation sits inside another one, and every one has a longer text (D-458)", () => {
  for (const scenario of SCENARIO_NAMES) {
    for (const path of ["/", "/settings/colours"]) {
      for (const element of all(parse(page(scenario, path))).filter((found) => classes(found).includes("tooltip"))) {
        for (let at = element.parent; at !== null; at = at.parent) {
          assert.ok(!classes(at).includes("tooltip"), `${scenario} ${path}: ${textOf(element)}`);
        }
      }
    }
  }
});

test("tap, then hold on a button explains it and does not press it (D-458)", async (t) => {
  const { document, root, container } = fakeDom();
  preactRender(h(Tooltip, { text: "Explains. At length.", control: true,
    children: h("button", null, "Go") }), container);
  const wrapper = root.all()[0] as FakeElement;
  const target = wrapper.all().find((element) => element.localName === "button");
  const at = { target, pointerType: "touch", clientX: 5, clientY: 5 };
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let kept = 0;
  const touch = { target, cancelable: true, preventDefault: () => { kept += 1; }, stopPropagation: () => {} };
  // Chromium's order: pointerdown, touchstart, pointerup, touchend
  document.dispatch("pointerdown", at);
  document.dispatch("touchstart", touch);
  document.dispatch("contextmenu", touch);
  assert.equal(kept, 0, "a plain hold stays the browser's");
  document.dispatch("pointerup", at);
  document.dispatch("pointerdown", at);
  document.dispatch("touchstart", touch);
  document.dispatch("contextmenu", touch);
  document.dispatch("selectstart", touch);
  assert.equal(kept, 3, "from the second touch on, nothing is selected and no menu comes");
  t.mock.timers.tick(STAY_MS);
  t.mock.timers.reset();
  await settle();
  assert.equal(wrapper.attrs.get("data-tooltip-open"), "true");
  document.dispatch("pointerup", at);
  let stopped = 0;
  document.dispatch("click", { target, preventDefault: () => { stopped += 1; }, stopPropagation: () => { stopped += 1; } });
  assert.equal(stopped, 2, "the click that ends the hold reaches nothing");
  await settle();
  assert.equal(wrapper.attrs.get("data-tooltip-open"), undefined, "letting go closes it");
  preactRender(null, container);
});

test("a phase tile opens only with parts, and counts them only while some are done (D-453)", () => {
  const tiles = all(parse(page("typical"))).filter((element) => classes(element).includes("phase"));
  assert.deepEqual(tiles.map((tile) => tile.tag),
    ["button", "button", "button", "button", "button", "button", "span"]);
  const counts = tiles.map((tile) => {
    const count = all(tile).find((element) => classes(element).includes("phase-count"));
    return count === undefined ? null : textOf(count);
  });
  // the third is finishing: it counts as done (D-395), so all of it does
  assert.deepEqual(counts, [null, null, null, "1/4", null, "1/3", null]);
  for (const tile of tiles.filter((found) => found.tag === "button")) {
    assert.equal(tile.attributes["aria-expanded"], "false");
  }
  assert.ok(!page("typical").includes("subtasks"));
});

test("pressing a phase shows its parts below the strip, one at a time, and again closes them (D-453)", async () => {
  const { root, container } = fakeDom();
  preactRender(h(Overview, { data: sample("typical") }), container);
  const tiles = () => root.all().filter((node) => node.localName === "button" && node.className.startsWith("phase "));
  const lists = () => root.all().filter((node) => node.className === "subtasks");
  const press = async (index: number) => {
    tiles()[index]?.dispatch("click");
    await settle();
  };
  assert.equal(lists().length, 0);
  await press(3);
  assert.equal(lists().length, 1);
  assert.ok(lists()[0]?.textContent.includes("Let a guest only look"));
  assert.equal(tiles()[3]?.attrs.get("aria-expanded"), "true");
  await press(5);
  assert.equal(lists().length, 1);
  assert.ok(lists()[0]?.textContent.includes("Read the forecast"));
  assert.equal(tiles()[3]?.attrs.get("aria-expanded"), "false");
  await press(5);
  assert.equal(lists().length, 0);
  preactRender(null, container);
});

test("a page that is not built yet, and an unknown one, say so in plain words", () => {
  // the preview has every page by now: a frame that was given none for this path
  const bare = render(h(Shell, { env: env("/host"), state: shellState(sample("typical")) }));
  assert.ok(bare.includes("This page isn"));
  assert.ok(!page("typical", "/host").includes("This page isn"));
  assert.ok(page("typical", "/nope").includes("No such page."));
});

test("every tooltip says something, and everything that needs one sits in one", () => {
  for (const scenario of SCENARIO_NAMES) {
    const elements = all(parse(page(scenario)));
    for (const tooltip of elements.filter((element) => classes(element).includes("tooltip"))) {
      const bubble = all(tooltip).find((element) => element.attributes["role"] === "tooltip");
      assert.ok(bubble !== undefined && textOf(bubble).trim() !== "", `${scenario}: an empty tooltip`);
    }
    for (const element of elements) {
      // dots, badges, the pill, the figures in the top bar and buttons with no words of their own
      const needsOne = ["dot", "badge", "pill", "stat", "icon-button"].some((name) => classes(element).includes(name))
        || (element.tag === "button" && textOf(element).trim() === "");
      if (needsOne) {
        assert.ok(inTooltip(element), `${scenario}: no tooltip on ${element.tag}.${element.attributes["class"]}`);
      }
      // the browser's own tooltip is slow (D-230 wants them instant)
      assert.equal(element.attributes["title"], undefined, `${scenario}: a title= attribute on ${element.tag}`);
    }
  }
});

// Names that only mean something to whoever builds AFClaude.
const INTERNAL = [
  /\.(py|sh|ts|js|json|md|db|ya?ml)\b/i, /\b[DPQM]-\d+/, /\b[FSW]\d{1,2}\b/, /\bphase \d/i, /\b6[abc]\b/i,
  /\b(scaffold|endpoint|mock|fixture|backend|frontend|cron|crontab|tmux|nginx|quickview|docker|dispatcher|watcher|stub|todo|placeholder|api|json|csrf)\b/i,
  /\b[a-z]+_[a-z_]+\b/, /\bundefined\b|\bnull\b|\bNaN\b|\[object/,
];

test("no internal word is shown anywhere, tooltips included", () => {
  for (const scenario of SCENARIO_NAMES) {
    for (const path of scenario === "typical" ? ["/", "/nope", ...ROUTES.map((route) => route.path)] : ["/"]) {
      const shown = shownWords(page(scenario, path));
      // the Server page names the one program its reader may have to install (D-164)
      const words = path === "/host" ? shown.replace(/\btmux\b/g, "") : shown;
      for (const pattern of INTERNAL) {
        assert.equal(pattern.exec(words)?.[0], undefined, `${scenario} ${path} shows an internal word`);
      }
    }
  }
});

test("the Prompts page adds no box in a box, on the list or an opened text (D-442)", async () => {
  const actions = { save: async () => true, reset: async () => true, undo: nothing, dismiss: nothing, reload: nothing };
  const projects = promptProjects(sample("typical").projects);
  for (const { id } of PROMPT_STATES) {
    const data = promptsSample(id, sample("typical").now, projects);
    for (const open of [undefined, "continue", "session_end_save"]) {
      const html = render(h(PromptsPage, { data, actions, ...(open === undefined ? {} : { open }) }));
      assert.deepEqual(await nested(parse(html)), [], `${id} ${open}`);
    }
  }
});

test("the Server page adds no box in a box in any state (D-442)", async () => {
  const actions = new Proxy({}, { get: () => nothing }) as ServerActions;
  for (const { id } of SERVER_STATES) {
    const data = serverSample(id, sample("typical").now, "Europe/Berlin");
    assert.deepEqual(await nested(parse(render(h(ServerPage, { data, actions })))), [], id);
  }
});

test("the account page's other states add no box in a box either (D-442)", async () => {
  const actions = new Proxy({}, { get: () => nothing }) as AccountActions;
  const app = { qr: "data:image/svg+xml,x", secret: "ABCD" };
  const data = sampleAccount("owner", sample("typical").now, "Europe/Berlin");
  const states = [{ app: { step: "adding", app } }, { codes: { step: "saving", codes: ["AAAA"], set_id: "a" } }] as const;
  for (const more of states) {
    const html = render(h(Account, { data: { ...data, ...more }, actions }));
    assert.deepEqual(await nested(parse(html)), [], Object.keys(more).join());
  }
  const view: StepUpView = { passkey: true, pairs: [{ password: true, kind: "totp", passkey: false },
    { password: true, kind: "recovery_code", passkey: false }], pair: 0, provider: { label: "SSO", state: "blocked" },
    unsupported: false, busy: false, asking: false, error: { kind: "wrong" } };
  const dialog = render(h(StepUpDialog, { view, name: "alex",
    actions: new Proxy({}, { get: () => nothing }) as StepUpActions }));
  assert.deepEqual(await nested(parse(dialog)), []);
});

// On a phone a page wider than the screen zooms the view out, and the bottom menu lands below what is visible.
test("nothing widens a phone's page, and pinch zoom in still works", async () => {
  for (const path of ["../index.template.html", "../preview/index.template.html"]) {
    const html = await readFile(new URL(path, import.meta.url), "utf8");
    const viewport = /<meta name="viewport" content="([^"]*)"/.exec(html)?.[1] ?? "";
    assert.match(viewport, /(^|, )minimum-scale=1(,|$)/, path);
    assert.ok(!/maximum-scale|user-scalable/.test(viewport), path);
  }
  const css = await readFile(new URL("../styles.css", import.meta.url), "utf8");
  const shell = /\n\.shell \{([^}]*)\}/.exec(css)?.[1] ?? "";
  assert.match(shell, /overflow-x: clip;/);
});

test("the last run shows one block a project with its number, and a notice put away is kept under Past", () => {
  const data = sample("typical");
  const html = render(h(Home, { data, actions: NO_ACTIONS }) as VNode);
  assert.ok(html.indexOf("Last run") > 0 && html.includes("Stopped"));
  assert.ok(!html.includes("A first print of the plan"), "details only when opened");
  assert.ok(!render(h(Home, { data: { ...data, lastRun: null }, actions: NO_ACTIONS }) as VNode).includes("Last run"));
  const notice = data.notices[0]!;
  const after = applyAction(data, { kind: "dismissNotice", id: notice.id });
  assert.equal(after.past[0]?.more?.text, notice.text);
  assert.ok(!sample("guest").past.some((item) => item.more !== undefined));
});

test("the signed-out card and the pause banner put a command in a box with its Copy button (D-680)", () => {
  const data = sample("problem");
  const html = render(h(Home, { data: { ...data, paused: { ...data.paused!, reason: "Stopped.\n```\ndo this\n```" } },
    actions: NO_ACTIONS }));
  assert.match(html, /aria-label="Copy CLAUDE_CONFIG_DIR=[^"]* claude auth login"/);
  assert.match(html, /<strong[^>]*>Stopped\.<\/strong>/);
  assert.match(html, /aria-label="Copy do this"/);
  assert.equal(html.includes("```"), false);
});
