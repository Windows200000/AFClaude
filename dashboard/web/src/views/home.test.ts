// What the frame and Home show in each of their states (docs/phase6a_plan.md S1), rendered to a
// string through the preview's made-up data: the texts per state, a tooltip wherever something
// needs one (D-230) and no internal word anywhere on screen.
import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { test } from "node:test";
import { h, render as preactRender } from "preact";
import render from "preact-render-to-string";
import { setVerboseTooltips } from "../components/tooltip.ts";
import { applyAction } from "../preview/previewActions.ts";
import { PreviewApp, shellState } from "../preview/previewApp.ts";
import { sample, SCENARIOS, type Scenario } from "../preview/samples.ts";
import { ROUTES, type NavigationEnv } from "../router.ts";
import { Shell } from "../shell.ts";
import { fakeDom, settle } from "../testing/dom.ts";
import { Home } from "./home.ts";
import { Bubbles, isQueued, Queued } from "./messages.ts";
import type { HomeData, HomeActions } from "./types.ts";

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

// D-442: one level of box. These are the classes styles.css draws a box for; none may sit in another.
const BOXES = ["problem", "stopped", "bubble", "tile", "queued-list"];

test("no box sits inside another box, on any page or state", () => {
  const boxed = (element: Element) => classes(element).some((name) => BOXES.includes(name));
  for (const scenario of SCENARIO_NAMES) {
    for (const path of ["/", "/login", "/setup", "/account"]) {
      for (const element of all(parse(page(scenario, path)))) {
        assert.ok(!classes(element).includes("card"), `${scenario} ${path}: a card`);
        if (!boxed(element)) continue;
        for (let at = element.parent; at !== null; at = at.parent) {
          assert.ok(!boxed(at), `${scenario} ${path}: ${element.attributes["class"]} inside ${at.attributes["class"]}`);
        }
      }
    }
  }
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
  for (const text of ["Needs your input", "Blocking", "How should the plant list be grouped?", "By sowing month",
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
    assert.equal(fields.at(-1)?.attributes["aria-label"], `Message to ${data.projects[index]?.name}`);
  }
  // a message kept for later waits for no reply, so it is not yellow (D-378)
  const noted = { from: "you" as const, text: "Later is fine", at: data.now, noted: true };
  const bubble = render(h(Bubbles, { messages: [noted], clock: { now: data.now, timeZone: data.timeZone } }));
  assert.ok(bubble.includes("✓ Noted") && !bubble.includes("bubble--waiting"));
});

test("messages kept for the next run wait in a closed list at the box, not among the threads (D-250)", () => {
  const data = sample("typical");
  const blocks = all(parse(page("typical"))).filter((element) => classes(element).includes("project"));
  const lines = blocks.map((block) => all(block).filter((element) => classes(element).includes("queued")));
  assert.deepEqual(lines.map((found) => found.length), [1, 0, 1], "nothing waiting: no line");
  assert.ok(!page("typical").includes("queued-list"), "closed at first");
  const waiting = data.projects[0]?.threads.filter(isQueued) ?? [];
  for (const thread of waiting) assert.ok(!page("typical").includes(thread.messages[0]?.text ?? "?"));
});

test("the waiting list opens on a press and closes on Escape or a press outside (D-250)", async () => {
  const { document, root, container } = fakeDom();
  const messages = [{ from: "you" as const, text: "Add a search", at: "2027-03-17T10:00:00+01:00", noted: true }];
  preactRender(h(Queued, { messages, clock: { now: "2027-03-17T12:00:00+01:00", timeZone: "UTC" } }), container);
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
  assert.equal(document.activeElement, button(), "the focus goes back to the line");
  await open();
  document.dispatch("pointerdown", { target: list() });
  await settle();
  assert.notEqual(list(), undefined, "a press in the list keeps it open");
  document.dispatch("pointerdown", { target: root });
  await settle();
  assert.equal(list(), undefined);
  preactRender(null, container);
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
  for (const text of ["Backup is failing", "Claude is signed out", "sign in to Claude again", "Paused", "Not sent",
    "Try again", "Resume AFClaude"]) {
    assert.ok(html.includes(text), `missing: ${text}`);
  }
});

test("the failing backup is an owner's warning, the signed-out Claude everyone's (D-436)", () => {
  for (const role of ["owner", "manager", "editor", "viewer"] as const) {
    const data: HomeData = { ...sample("problem"), role };
    const html = render(h(Shell, { env: env(), state: shellState(data), home: h(Home, { data, actions: NO_ACTIONS }) }));
    assert.ok(html.includes("Claude is signed out"), role);
    assert.equal(html.includes("Backup is failing"), role === "owner", role);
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
    for (const text of ["Holding until", "Needs your input", "Nothing needs you", "~78%",
      'class="tile', 'class="pill']) {
      assert.ok(!html.includes(text), `${scenario} must not show: ${text}`);
    }
  }
  assert.ok(page("offline").includes("Try again"));
});

test("a page that is not built yet, and an unknown one, say so in plain words", () => {
  assert.ok(page("typical", "/queue").includes("This page isn"));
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

test("no internal word is shown anywhere, short or longer tooltips", () => {
  try {
    for (const verbose of [false, true]) {
      setVerboseTooltips(verbose);
      for (const scenario of SCENARIO_NAMES) {
        for (const path of scenario === "typical" ? ["/", "/nope", ...ROUTES.map((route) => route.path)] : ["/"]) {
          const words = shownWords(page(scenario, path));
          for (const pattern of INTERNAL) {
            assert.equal(pattern.exec(words)?.[0], undefined, `${scenario} ${path} shows an internal word`);
          }
        }
      }
    }
  } finally {
    setVerboseTooltips(false);
  }
});
