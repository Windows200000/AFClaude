// Everything on screen explains itself (D-458): walks the rendered pages and fails on a text or a control
// that sits in no explanation, so that new things can't be added without one.
import { HEALTH_STATES, healthRole, healthSample } from "../preview/healthDemo.ts";
import { HealthPage } from "./health.ts";
import { PROMPT_STATES, promptProjects, promptsSample } from "../preview/promptsDemo.ts";
import { PromptsPage } from "./prompts.ts";
import { SERVER_STATES, serverSample } from "../preview/serverDemo.ts";
import { ServerPage, type ServerActions } from "./server.ts";
import { SESSION_STATES, sessionsRole, sessionsSample, viewerProjects } from "../preview/sessionsDemo.ts";
import { SessionsPage } from "./sessions.ts";
import { HISTORY_STATES, historyRole, historySample } from "../preview/historyDemo.ts";
import { HistoryPage } from "./history.ts";
import { PRIORITY_STATES, PriorityDemo, prioritySample } from "../preview/priorityDemo.ts";
import { PEOPLE_STATES, peopleSample } from "../preview/peopleDemo.ts";
import { PeoplePage, type PeopleActions } from "./people.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { PreviewApp } from "../preview/previewApp.ts";
import { sample, SCENARIOS } from "../preview/samples.ts";
import { sampleAccount } from "../preview/previewAuth.ts";
import type { StepUpView } from "../auth/stepup.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { bare, GLOSSARY, MAX_KEYWORDS_SHOWN, MAX_TEXT, mostShown, plain, refsOf, unmarked,
  type KeywordId, type Text } from "../glossary.ts";
import { AREAS } from "../components/areas.ts";
import { Account, AccountLoading, type AccountActions } from "./account.ts";
import { NoAccess, SecondStep, Setup, TimeZonePopup, type SetupState } from "./auth.ts";
import { messageTip, threadTip } from "./explain.ts";
import { Queued } from "./messages.ts";
import { NewProjectColor } from "./newProjectColor.ts";
import { DEFAULT_PALETTE } from "../palette.ts";
import { StepUpDialog, StepUpDone, type StepUpActions } from "./stepUp.ts";
import type { Message } from "./types.ts";

interface Node {
  readonly tag: string;
  readonly attributes: Readonly<Record<string, string>>;
  readonly children: (Node | string)[];
}

const VOID = new Set(["input", "br", "hr", "img", "meta", "link"]);

/** A tree of render-to-string's own, well-formed output. */
function parse(html: string): Node {
  const root: Node = { tag: "root", attributes: {}, children: [] };
  const open = [root];
  for (const [token, close, tag, attributes] of html.matchAll(/<(\/?)([a-zA-Z0-9]+)((?:[^>"]|"[^"]*")*)>|[^<]+/g)) {
    if (tag === undefined) open.at(-1)?.children.push(token);
    else if (close === "/") open.pop();
    else {
      const found: Record<string, string> = {};
      for (const [, name, value] of (attributes ?? "").matchAll(/([a-zA-Z_:][-a-zA-Z0-9_:.]*)(?:="([^"]*)")?/g)) {
        found[name ?? ""] = value ?? "";
      }
      const node: Node = { tag, attributes: found, children: [] };
      open.at(-1)?.children.push(node);
      if (!VOID.has(tag) && attributes?.endsWith("/") !== true) open.push(node);
    }
  }
  return root;
}

const classes = (node: Node): string[] => (node.attributes["class"] ?? "").split(" ");
const explains = (node: Node): boolean =>
  classes(node).includes("tooltip") || classes(node).includes("tooltip--content");
const CONTROLS = ["button", "a", "input", "select", "textarea", "summary", "img"];
const all = (node: Node): Node[] =>
  node.children.flatMap((child) => (typeof child === "string" ? [] : [child, ...all(child)]));

/** Left out on purpose: what a screen reader alone gets or is told to skip (icons, arrows, the colour
 * stripes), the explanations themselves and the choices inside a list box. */
const skipped = (node: Node): boolean => node.attributes["role"] === "tooltip" || "hidden" in node.attributes
  || node.attributes["aria-hidden"] === "true" || node.tag === "option"
  || classes(node).some((name) => name === "unseen");

function unexplained(node: Node, inside: Node | null = null): string[] {
  const own = explains(node) ? node : inside;
  const found: string[] = [];
  if (CONTROLS.includes(node.tag)) {
    // its own explanation, not only that of a whole block around it
    const near = own !== null && all(own).filter((other) => CONTROLS.includes(other.tag)
      && !skipped(other)).length <= 1;
    if (!near && !all(node).some(explains)) found.push(`${node.tag}.${node.attributes["class"] ?? ""}`);
  }
  for (const child of node.children) {
    if (typeof child === "string") {
      if (own === null && child.trim() !== "") found.push(`text "${child.trim()}" in ${node.tag}`);
    } else if (!skipped(child)) found.push(...unexplained(child, own));
  }
  return found;
}

/** Every explanation the pages below showed: its words and the marked ones among them. */
const bubbles: { readonly where: string; readonly words: string; readonly outside: string;
  readonly marks: KeywordId[] }[] = [];
const wordsOf = (node: Node, marked = true): string => node.children.map((child) => typeof child === "string" ? child
  : marked || child.attributes["data-kw"] === undefined ? wordsOf(child, marked) : " ").join("");
const unescaped = (words: string): string => words.replace(/&quot;/g, "\"").replace(/&lt;/g, "<").replace(/&amp;/g, "&");
const collect = (where: string, root: Node): void => {
  for (const node of all(root).filter((found) => found.attributes["role"] === "tooltip")) {
    const words = unescaped(wordsOf(node));
    const outside = unescaped(wordsOf(node, false));
    const marks = all(node).flatMap((found) => found.attributes["data-kw"] === undefined ? []
      : [found.attributes["data-kw"] as KeywordId]);
    bubbles.push({ where, words, outside, marks });
  }
};

const nothing = (): void => {};
const actions = <T>(): T => new Proxy({}, { get: () => nothing }) as T;
const check = (name: string, node: unknown): void => {
  const root = parse(render(node as VNode));
  collect(name, root);
  assert.deepEqual(unexplained(root), [], name);
};

test("the check sees what has no explanation", () => {
  assert.deepEqual(unexplained(parse('<div><p>Hi</p><button>Go</button></div>')),
    ['text "Hi" in p', "button.", 'text "Go" in button']);
  assert.deepEqual(unexplained(parse('<div class="tooltip--content"><button>a</button><button>b</button></div>')),
    ["button.", "button."], "a block's explanation is not a button's");
});

test("every page of the preview explains everything on it", () => {
  for (const scenario of SCENARIOS.map((item) => item.id)) {
    for (const path of ["/", "/login", "/setup", "/account", "/settings", "/decisions", "/docs", "/window", "/status", "/stalled", "/queue", "/queue/garden",
      "/queue/recipes", "/queue/photos", "/queue/blog", "/queue/self", "/queue/new", "/priority", "/nope"]) {
      const env = { pathname: () => path, pushState: nothing, replaceState: nothing, onPopState: () => nothing };
      check(`${scenario} ${path}`, h(PreviewApp, { env, scenario }));
    }
  }
});

test("the Prompts page explains everything: the list and each text, in each state", () => {
  const actions = { save: async () => true, reset: async () => true, undo: nothing, dismiss: nothing, reload: nothing };
  const projects = promptProjects(sample("typical").projects);
  for (const { id } of PROMPT_STATES) {
    const data = promptsSample(id, sample("typical").now, projects);
    check(`prompts ${id}`, h(PromptsPage, { data, actions }));
    for (const prompt of data.load === "ok" ? data.prompts : []) {
      check(`prompts ${id} ${prompt.key}`, h(PromptsPage, { data, actions, open: prompt.key }));
    }
  }
});

test("the Sessions page explains everything in each of its states", () => {
  const { now, projects } = sample("typical");
  for (const { id } of SESSION_STATES) {
    check(`sessions ${id}`, h(SessionsPage, { data: sessionsSample(id, now, projects), actions: { reload: nothing },
      clock: { now, timeZone: "Europe/Berlin" }, role: sessionsRole(id), projects: viewerProjects(projects) }));
  }
});

test("the History page explains everything in each of its states", () => {
  const { now, projects } = sample("typical");
  for (const { id } of HISTORY_STATES) {
    check(`history ${id}`, h(HistoryPage, { data: historySample(id, now, projects), clock: { now,
      timeZone: "Europe/Berlin" }, actions: { reload: nothing, older: nothing, undo: nothing },
      role: historyRole(id), projects: projects.slice(0, 1).map((project) => project.id) }));
  }
});

test("the Priority page explains everything in each of its states, with rows open", () => {
  for (const { id } of PRIORITY_STATES) {
    const all = new Set(prioritySample(id).order.map((leaf) => leaf.id));
    check(`priority ${id}`, h(PriorityDemo, { state: id, colors: (projects) => projects,
      link: () => ({ href: "#/queue", onClick: nothing }), opened: { runs: all, phases: all } }));
  }
});

test("the People page explains everything in each of its states", () => {
  const { now, projects } = sample("typical");
  for (const { id } of PEOPLE_STATES) {
    check(`people ${id}`, h(PeoplePage, { data: peopleSample(id, now, projects), actions: actions<PeopleActions>(),
      clock: { now, timeZone: "Europe/Berlin" } }));
  }
});

test("the Server page explains everything in each of its states", () => {
  const { now } = sample("typical");
  for (const { id } of SERVER_STATES) {
    check(`server ${id}`, h(ServerPage, { data: serverSample(id, now), actions: actions<ServerActions>(),
      links: { health: { href: "/status" }, general: { href: "/settings" } }, clock: { now, timeZone: "Europe/Berlin" } }));
  }
});

test("the Health page explains everything in each of its states", () => {
  for (const { id } of HEALTH_STATES) {
    check(`health ${id}`, h(HealthPage, { data: healthSample(id, sample("typical").now, "Europe/Berlin"),
      role: healthRole(id), actions: { check: nothing, reload: nothing } }));
  }
});

test("the other sign-in, setup, account and confirm screens explain everything too", () => {
  const app = { qr: "data:image/svg+xml,x", secret: "ABCD" };
  const states: SetupState[] = [{ step: "checking" }, { step: "checking", error: { kind: "away" } },
    { step: "dead" }, { step: "dead", expired: true }, { step: "closed", link: true }, { step: "no_link" },
    { step: "signed_in" }, { step: "offer", reset: false }, { step: "account", reset: true, passkey: true },
    { step: "app", app, warning: "It can be copied." }, { step: "done" }, { step: "done", unsure: true },
    { step: "codes", codes: ["AAAA"] }];
  for (const state of states) {
    check(`setup ${state.step}`, h(Setup, { state, onAccount: nothing, onPasskey: nothing, onChoose: nothing,
      onCode: nothing, onRetry: nothing, onStartOver: nothing, onSignOut: nothing, onDone: nothing }));
  }
  for (const second_factors of [["totp", "recovery_code"], []] as const) {
    check("second step", h(SecondStep, { second_factors, remember_days: 30, error: { kind: "wrong" },
      onCode: nothing, onPasskey: nothing, onStartOver: nothing }));
  }
  check("no access", h(NoAccess, { onSignOut: nothing }));
  check("time zone", h(TimeZonePopup, { browser: "UTC", current: "Europe/Berlin", movesRunHours: true,
    onSave: nothing, onKeep: nothing }));
  check("loading account", h(AccountLoading, { problem: null, busy: true, onRetry: nothing, onSignOut: nothing }));
  const data = sampleAccount("owner", sample("typical").now, "Europe/Berlin");
  for (const more of [{}, { app: { step: "adding", app } }, { app: { step: "done" } },
    { codes: { step: "saving", codes: ["AAAA"], set_id: "a" } }, { passkeys: [], canPasskey: false },
    { sessions: [], devices: [], synced: { warning: "It can be copied." } }] as const) {
    check(`account ${Object.keys(more).join()}`, h(Account, { data: { ...data, ...more },
      actions: actions<AccountActions>() }));
  }
  const view: StepUpView = { passkey: true, pairs: [{ password: true, kind: "totp", passkey: false },
    { password: true, kind: "recovery_code", passkey: false }], pair: 0, provider: { label: "SSO", state: "blocked" },
    unsupported: false, busy: false, asking: true, error: { kind: "wrong" } };
  check("confirm", h(StepUpDialog, { view, name: "alex", actions: actions<StepUpActions>() }));
  check("confirmed", h(StepUpDone, { error: "", heard: false }));
});

test("a new project's popup explains everything, in each of its three cases", () => {
  const projects = sample("typical").projects;
  for (const [role, onlyMe] of [["owner", true], ["owner", false], ["editor", true]] as const) {
    check(`new project ${role} ${onlyMe}`, h(NewProjectColor, { project: projects[0]!, projects, role,
      colors: { ...DEFAULT_PALETTE, onlyMe }, onShared: nothing, onChecks: nothing, onDone: nothing }));
  }
});

test("the opened waiting list and the file menu explain everything", async () => {
  const data = sample("typical");
  const threads = data.projects[0]?.threads.filter((thread) => thread.id.startsWith("th-") && !thread.needsYou) ?? [];
  const view = mount(h(Queued, { threads, clock: data, onFollowUp: nothing }));
  const press = async (node: FakeElement | undefined) => {
    node?.dispatch("click");
    await new Promise((done) => setTimeout(done, 60));
  };
  const button = (start: string) => view.root.all().find((node) => node.localName === "button"
    && (node.getAttribute("aria-label") ?? node.textContent).startsWith(start));
  await press(button(`${threads.length} waiting`));
  await press(button("Follow up"));
  await press(button("Add files"));
  const drawn = (element: FakeElement): Node => ({
    tag: element.localName,
    attributes: { ...Object.fromEntries(element.attrs), ...(element.className === "" ? {}
      : { class: element.className }) },
    children: element.childNodes.map((child) => "localName" in child ? drawn(child as FakeElement)
      : child.textContent),
  });
  assert.ok(view.text().includes("Record sound"));
  collect("waiting list and file menu", drawn(view.root));
  assert.deepEqual(unexplained(drawn(view.root)), []);
});

test("a message's explanation says whose it is and where it stands", () => {
  const clock = { now: "2027-03-17T12:00:00+01:00", timeZone: "Europe/Berlin" };
  const at = "2027-03-17T11:12:00+01:00";
  const you: Message = { from: "you", text: "x", at };
  const says = (messages: readonly Message[], index = 0) => plain(messageTip(messages, index, clock, true));
  const mine = "Your message, sent 48 minutes ago.";
  assert.equal(says([you, { from: "assistant", text: "y", at }]),
    `${mine} AFClaude answered it 48 minutes ago; write below to go on with it.`);
  assert.match(says([you, { from: "assistant", text: "y", at }], 1), /^AFClaude's reply, 48 minutes ago\. Write below/);
  assert.equal(says([{ ...you, noted: true }]),
    `${mine} It is read with the next run on this project; until then you can add to it.`);
  assert.equal(says([{ ...you, failed: true }]), `${mine} It did not arrive and is still here: press Try again.`);
  assert.equal(says([{ ...you, sorting: true }]), "Your message, on its way. AFClaude is deciding: now or next run.");
  assert.equal(says([{ ...you, heldUntil: "2027-03-17T23:00:00+01:00" }]),
    `${mine} Claude can't take it yet, so it is handed over today at 23:00.`);
  assert.equal(says([you]), `${mine} It stays marked until AFClaude has answered.`);
  const thread = (...messages: Message[]) => plain(threadTip({ id: "t", needsYou: false, quiet: false, messages }, clock));
  assert.ok(thread(you).includes("1 message, the last 48 minutes ago. Waiting for AFClaude."));
  assert.ok(thread({ ...you, failed: true }).endsWith("The last message did not arrive."));
  assert.ok(!thread(you).includes("Dismiss"), "no such button before there is a reply");
  assert.ok(thread(you, { from: "assistant", text: "y", at }).includes("Dismiss moves it to Past."));
});

test("the preview's file test page", () => {
  const env = { pathname: () => "/filetest", pushState: nothing, replaceState: nothing, onPopState: () => nothing };
  check("file test", h(PreviewApp, { env }));
});

test("every explanation shown is short, marks its technical words and shows few of them at once", () => {
  assert.ok(bubbles.length > 200, `the pages above gave ${bubbles.length} explanations`);
  const shown = [...bubbles, ...AREAS.map(([where, text]: readonly [string, Text]) =>
    ({ where, words: plain(text), outside: bare(text), marks: [...refsOf(text)] }))];
  const wrong = new Map<string, string>();
  for (const { where, words, outside, marks } of shown) {
    // what the server reports of itself is as long as it is
    const mine = (all: string): string => all.split("\n").filter((line) => !/^(Failing|Warning): /.test(line)).join("\n");
    const own = mine(words);
    if (own.length > MAX_TEXT) wrong.set(`${words} length`, `${where}: ${own.length} characters, at most ${MAX_TEXT}: ${words}`);
    const most = mostShown(marks);
    if (most.count > MAX_KEYWORDS_SHOWN) wrong.set(`${words} count`, `${where}: ${most.count} marked words along ${most.path}: ${words}`);
    const missed = unmarked(mine(outside), marks);
    if (missed.length > 0) wrong.set(`${words} bare`, `${where}: mark ${missed.join()} with kw(), or say it otherwise: ${words}`);
  }
  const used = new Set(shown.flatMap(({ marks }) => marks));
  for (const id of used) {
    for (const next of [...refsOf(GLOSSARY[id].purpose), ...refsOf(GLOSSARY[id].how)]) used.add(next);
  }
  for (const id of Object.keys(GLOSSARY) as KeywordId[]) {
    if (!used.has(id)) wrong.set(id, `${id}: no text marks this word: mark it or drop the entry`);
  }
  assert.deepEqual([...wrong.values()], []);
});
