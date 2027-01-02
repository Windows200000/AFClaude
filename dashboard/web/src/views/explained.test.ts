// What is on screen explains itself (D-458, D-514): walks the rendered pages and fails on a control, number or
// sign that sits in no explanation, and on an explanation that says nothing.
import { Shell } from "../shell.ts";
import { PROMPT_STATES, promptProjects, promptsSample } from "../preview/promptsDemo.ts";
import { PromptsPage } from "./prompts.ts";
import { SERVER_STATES, serverSample } from "../preview/serverDemo.ts";
import { ServerPage, type ServerActions } from "./server.ts";
import { CHATS_STATES, chatsRole, chatsSample, viewerProjects } from "../preview/chatsDemo.ts";
import { ChatsPage } from "./chats.ts";
import { HISTORY_STATES, historyRole, historySample } from "../preview/historyDemo.ts";
import { HistoryPage } from "./history.ts";
import { GENERAL_STATES, GeneralDemo, generalSample } from "../preview/generalDemo.ts";
import { HOURS_STATES, HoursDemo } from "../preview/hoursDemo.ts";
import { decisionSample } from "../preview/recordSamples.ts";
import { Decisions } from "./decisions.ts";
import { FOR_ALL } from "./decisionModel.ts";
import { PlacesSetup } from "./placesSetup.ts";
import { LastRun } from "./lastRun.ts";
import { PRIORITY_STATES, PriorityDemo, prioritySample } from "../preview/priorityDemo.ts";
import { PEOPLE_STATES, peopleSample } from "../preview/peopleDemo.ts";
import { PeoplePage, type PeopleActions } from "./people.ts";
import assert from "node:assert/strict";
import { test } from "node:test";
import { h, type VNode } from "preact";
import render from "preact-render-to-string";
import { PreviewApp } from "../preview/previewApp.ts";
import { sample, SCENARIOS } from "../preview/samples.ts";
import { CHECK_WORDS } from "./healthModel.ts";
import { UsageTiles } from "./tiles.ts";
import { placeholderTip } from "./prompts.ts";
import { VARIABLES } from "./promptVariables.ts";
import { sampleAccount } from "../preview/previewAuth.ts";
import type { StepUpView } from "../auth/stepup.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { bare, bubbleHeight, GLOSSARY, explained, join, kw, MAX_BUBBLE, MAX_KEYWORDS_SHOWN, MAX_TEXT, mostShown, plain, refsOf, unmarked,
  type KeywordId, type Text } from "../glossary.ts";
import { SETTING_TEXTS } from "./generalTexts.ts";
import { shown as shownValue, textsOf } from "./general.ts";
import { GONE } from "./generalModel.ts";
import { LENS_ROOM } from "../components/drop.ts";
import { AREAS } from "../components/areas.ts";
import { Account, AccountLoading, type AccountActions } from "./account.ts";
import { SecondStep, Setup, TimeZonePopup, type SetupState } from "./auth.ts";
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

/** A number or a sign standing for itself: up to two words that begin with a digit, or no letter at all. */
const isSign = (words: string): boolean =>
  words.split(/\s+/).length <= 2 && (/^\W*\d/.test(words) || (!/\p{L}/u.test(words) && /[\p{N}\p{S}%?]/u.test(words)));

/** Controls that need no explanation: a choice in an explained group of which one is chosen, what only opens
 * or folds, the preview's own links and the way back to the list: their label and place say it all. */
const plainControl = (node: Node, group: boolean): boolean => node.tag === "summary"
  || (group && node.tag === "button") || classes(node).includes("preview-link")
  || (node.tag === "a" && node.attributes["href"] !== undefined && /^‹/.test(words(node).trim()));
const words = (node: Node): string =>
  node.children.map((child) => typeof child === "string" ? child : words(child)).join("");

/** What can be pressed and what is a number or a sign needs an explanation; headings, sentences and areas
 * don't (D-514). */
function unexplained(node: Node, inside: Node | null = null, group = false): string[] {
  const own = explains(node) ? node : inside;
  const grouped = group || "data-one" in node.attributes || node.attributes["role"] === "radiogroup";
  const found: string[] = [];
  if (CONTROLS.includes(node.tag) && !plainControl(node, grouped)) {
    // its own explanation, not only that of a whole block around it
    const near = own !== null && all(own).filter((other) => CONTROLS.includes(other.tag)
      && !skipped(other)).length <= 1;
    if (!near && !all(node).some(explains)) found.push(`${node.tag}.${node.attributes["class"] ?? ""}`);
  }
  for (const child of node.children) {
    if (typeof child === "string") {
      // a value under its name, a unit after its number, a colour's code and what a control says are read with what they belong to
      if (own === null && !CONTROLS.includes(node.tag) && node.tag !== "code" && node.tag !== "dd" && !classes(node).includes("gs-unit")
        && child.trim() !== "" && isSign(child.trim())) found.push(`sign "${child.trim()}" in ${node.tag}`);
    } else if (!skipped(child)) found.push(...unexplained(child, own, grouped));
  }
  return found;
}

/** Explanations that say nothing: they name the kind of thing or say where one is. */
const EMPTY: readonly RegExp[] = [
  /^(this|the) (page|part|screen)\b/i, /\ba part of (this|the) (page|screen)\b/i, /^the page you are on/i,
  /^(a|the) (heading|title|date|button|label|number|list|line|text)\.?$/i, /^show the screen\b/i, /^chooses [“"]/i,
  /^what this (screen|text|page) is for/i, /^what (is wrong|you can do about it|this means)/i,
  /^how (bad it is|it stands)/i, /^press to show or hide/i, /\bis (on its|on their) way\.$/i,
  /^this step is (done|running|to come)\.$/i,
];
const plainly = (text: string): string => text.toLowerCase().replace(/[^\p{L}\p{N}]+/gu, " ").trim();
/** Whether an explanation says nothing: of an empty kind, or only the label it belongs to. */
const saysNothing = (text: string, label: string): boolean =>
  EMPTY.some((pattern) => pattern.test(text)) || (label !== "" && plainly(text) === plainly(label));

/** Every explanation the pages below showed: its words and the marked ones among them. */
const bubbles: { readonly where: string; readonly words: string; readonly outside: string; readonly label: string;
  readonly marks: KeywordId[] }[] = [];
/** The explanations under a bubble's text are the glossary's, checked there. */
const added = (node: Node): boolean => (node.attributes["class"] ?? "").startsWith("kw-more");
const wordsOf = (node: Node, marked = true): string => node.children.map((child) => typeof child === "string" ? child
  : added(child) ? ""
  : marked || child.attributes["data-kw"] === undefined ? wordsOf(child, marked) : " ").join("");
const unescaped = (words: string): string => words.replace(/&quot;/g, "\"").replace(/&lt;/g, "<").replace(/&amp;/g, "&");
const collect = (where: string, root: Node): void => {
  const hosts = all(root).filter((found) => found.children.some((child) =>
    typeof child !== "string" && child.attributes["role"] === "tooltip"));
  for (const host of hosts) {
    const node = host.children.find((child): child is Node =>
      typeof child !== "string" && child.attributes["role"] === "tooltip")!;
    const label = unescaped(host.children.map((child) => typeof child === "string" ? child
      : child === node ? "" : wordsOf(child)).join(""));
    const words = unescaped(wordsOf(node));
    const outside = unescaped(wordsOf(node, false));
    const under = new Set(node.children.flatMap((child) => typeof child !== "string" && added(child) ? all(child) : []));
    const marks = all(node).flatMap((found) => found.attributes["data-kw"] === undefined || under.has(found) ? []
      : [found.attributes["data-kw"] as KeywordId]);
    bubbles.push({ where, words, outside, label, marks });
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
  assert.deepEqual(unexplained(parse('<div><h2>Hi</h2><p>A plain sentence.</p><span>42%</span><button>Go</button></div>')),
    ['sign "42%" in span', "button."]);
  assert.deepEqual(unexplained(parse('<div class="tooltip--content"><button>a</button><button>b</button></div>')),
    ["button.", "button."], "a block's explanation is not a button's");
});

test("the check sees an explanation that says nothing", () => {
  for (const [text, label] of [["This page.", ""], ["A part of this page.", ""], ["A heading.", "Goals"],
    ["The date.", "Today"], ["Sign out", "Sign out"], ["Chooses “Pro”.", "Pro"]] as const) {
    assert.ok(saysNothing(text, label), text);
  }
  assert.ok(!saysNothing("Runs the checks on this page now.", "Check again"));
});

test("every page of the preview explains what has to be", () => {
  for (const scenario of SCENARIOS.map((item) => item.id)) {
    for (const path of ["/", "/login", "/setup", "/account", "/settings", "/decisions", "/docs", "/window", "/status", "/chats", "/queue", "/queue/garden",
      "/queue/recipes", "/queue/photos", "/queue/blog", "/queue/self", "/queue/new", "/priority", "/nope"]) {
      const env = { pathname: () => path, pushState: nothing, replaceState: nothing, onPopState: () => nothing };
      check(`${scenario} ${path}`, h(PreviewApp, { env, scenario }));
    }
  }
});

test("the page of someone without a role explains itself", () => {
  for (const path of ["/", "/settings"]) {
    const env = { pathname: () => path, pushState: nothing, replaceState: nothing, onPopState: () => nothing };
    check(`no role ${path}`, h(Shell, { env, noRole: true }));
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

test("the Chats page explains everything in each of its states", () => {
  const { now, projects } = sample("typical");
  const actions = { decide: nothing, runNow: nothing, addRule: nothing, removeRule: nothing, restoreRule: nothing,
    dismiss: nothing, reload: nothing };
  for (const { id } of CHATS_STATES) {
    check(`chats ${id}`, h(ChatsPage, { data: chatsSample(id, now, projects), actions,
      clock: { now, timeZone: "Europe/Berlin" }, role: chatsRole(id), projects: viewerProjects(projects) }));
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
    check(`server ${id}`, h(ServerPage, { data: serverSample(id, now, "Europe/Berlin"), actions: actions<ServerActions>() }));
  }
});

test("General, Hours, the decisions, set-up's places and the last run explain everything", () => {
  const { now, timeZone, projects } = sample("typical");
  for (const { id } of GENERAL_STATES) check(`general ${id}`, h(GeneralDemo, { state: id, mayEdit: true, paused: false,
    onPaused: nothing } as unknown as Parameters<typeof GeneralDemo>[0]));
  for (const { id } of HOURS_STATES) check(`hours ${id}`, h(HoursDemo, { state: id, now, timeZone, paused: false,
    onPaused: nothing } as unknown as Parameters<typeof HoursDemo>[0]));
  const data = decisionSample("normal");
  for (const decision of data.decisions) {
    check(`decision ${decision.id}`, h(Decisions, { data, actions: actions<Parameters<typeof Decisions>[0]["actions"]>(),
      start: decision.project ?? FOR_ALL, startAt: decision.id }));
  }
  check("places at set-up", h(PlacesSetup, { onDone: nothing }));
  check("last run", h(LastRun, { data: sample("typical") }));
  // the most the server checks' hint can say: many failing and many warning, by their real names
  const bad = sample("problem");
  const issues = (["fail", "warn"] as const).flatMap((level) => Object.values(CHECK_WORDS)
    .map(({ name }) => ({ level, name, detail: "d", fix: "f" })));
  check("server checks, many failing", h(UsageTiles, { clock: { now: bad.now, timeZone: bad.timeZone },
    data: { ...bad, owner: { ...bad.owner!, host: { ...bad.owner!.host!, issues } } } }));
});

/** One thing has one name (the second is the one to use). */
const RETIRED: readonly (readonly [RegExp, string])[] = [[/\bstalled\b/i, "stopped chat"], [/\bback-?ups?\b/i, "safety copy"],
  [/\bhealth (page|checks?)\b/i, "Server page, server checks"], [/\bsteps? of (its|the) plan\b/i, "phases"],
  [/\bsteps? before it\b/i, "phases"], [/\bmark(s|ed)? (off|is marked)\b|\b(is|are) marked\b|\btakes? the mark/i, "highlight"],
  [/\byour ranking\b/i, "your priority order"]];

test("one thing has one name in every explanation, setting and word", () => {
  const texts = [...bubbles.map((bubble) => `${bubble.label} ${bubble.words}`),
    ...Object.values(SETTING_TEXTS).map((meta) => `${meta.name}. ${plain(meta.about)}`),
    ...Object.values(GLOSSARY).map((entry) => `${entry.name}. ${plain(entry.purpose)} ${plain(entry.how)}`)]
    // a made-up project's name is its own
    .map((text) => text.replace(/Photo backup check|backup\.py|“backup”|^ ?backup Shows/g, ""));
  assert.deepEqual(RETIRED.flatMap(([pattern, instead]) => texts.filter((text) => pattern.test(text))
    .map((text) => `say ${instead}: ${text}`)), []);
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
  check("time zone", h(TimeZonePopup, { browser: "UTC", current: "Europe/Berlin", movesRunHours: true,
    onSave: nothing, onKeep: nothing }));
  check("loading account", h(AccountLoading, { problem: null, busy: true, onRetry: nothing, onSignOut: nothing }));
  const data = sampleAccount("owner", sample("typical").now, "Europe/Berlin");
  for (const more of [{}, { app: { step: "adding", app } }, { app: { step: "done" } },
    { codes: { step: "saving", codes: ["AAAA"], set_id: "a" } }, { passkeys: [], canPasskey: false },
    { sessions: [], devices: [], synced: { warning: "It can be copied." } }] as const) {
    for (const open of ["password", "app", "codes", "passkeys", "devices"] as const) {
      check(`account ${open} ${Object.keys(more).join()}`, h(Account, { data: { ...data, ...more },
        actions: actions<AccountActions>(), open }));
    }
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
  assert.equal(says([{ ...you, sorting: true }]), "Your message, on its way. AFClaude decides: answered now, or read with the next run.");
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
  // every setting's hint, as its row shows it, with each state's value and default (its category need not be open)
  const rows = GENERAL_STATES.flatMap(({ id }) => generalSample(id, false).filter((setting) => !GONE.has(setting.key))
    .map((setting): readonly [string, Text] => [`setting ${id} ${setting.key}`, join([textsOf(setting.key).about,
      `Now: ${shownValue(setting)}.${setting.default === null || setting.default === "unset" ? ""
        : ` Default: ${shownValue(setting, setting.default)}.`}`])]));
  assert.equal(new Set(rows.map(([where]) => where.split(" ")[2])).size, Object.keys(SETTING_TEXTS).length);
  // every placeholder's hint (D-615), also the ones the preview's texts don't use
  const holes = Object.entries(VARIABLES).flatMap(([name, variable]) => [variable, ...Object.values(variable.in ?? {})]
    .map((one): readonly [string, Text] => [`placeholder ${name}`, placeholderTip(one, variable.example !== undefined)]));
  const shown = [...bubbles, ...[...AREAS, ...rows, ...holes].map(([where, text]: readonly [string, Text]) =>
    ({ where, words: plain(text), outside: bare(text), label: "", marks: [...refsOf(text)] }))];
  const wrong = new Map<string, string>();
  for (const { where, words, outside, label, marks } of shown) {
    if (saysNothing(words, label)) wrong.set(`${words} empty`, `${where}: says nothing about "${label}": ${words}`);
    const own = words;
    if (own.length > MAX_TEXT) wrong.set(`${words} length`, `${where}: ${own.length} characters, at most ${MAX_TEXT}: ${words}`);
    const whole = own.length + explained(marks.map((id) => kw(id, ""))).reduce((sum, id) => sum + GLOSSARY[id].name.length + 2
        + plain(join([GLOSSARY[id].purpose, GLOSSARY[id].how])).length, 0);
    if (marks.length > 0 && whole > MAX_BUBBLE) wrong.set(`${words} bubble`, `${where}: ${whole} characters with explanations, at most ${MAX_BUBBLE}: ${words}`);
    const high = bubbleHeight(own, explained(marks.map((id) => kw(id, ""))));
    if (high > LENS_ROOM) wrong.set(`${words} height`, `${where}: about ${high} px high on a phone, at most ${LENS_ROOM}: the magnifier would have no room: ${words}`);
    const most = mostShown(marks);
    if (most.count > MAX_KEYWORDS_SHOWN) wrong.set(`${words} count`, `${where}: ${most.count} marked words along ${most.path}: ${words}`);
    const missed = unmarked(outside.replace(/“[^”]*”/g, ""), marks);
    if (missed.length > 0) wrong.set(`${words} bare`, `${where}: mark ${missed.join()} with kw(), or say it otherwise: ${words}`);
  }
  // a setting's text is shown once its group is opened
  const used = new Set([...shown.flatMap(({ marks }) => marks),
    ...Object.values(SETTING_TEXTS).flatMap((meta) => refsOf(meta.about))]);
  for (const id of used) {
    for (const next of [...refsOf(GLOSSARY[id].purpose), ...refsOf(GLOSSARY[id].how)]) used.add(next);
  }
  for (const id of Object.keys(GLOSSARY) as KeywordId[]) {
    if (!used.has(id)) wrong.set(id, `${id}: no text marks this word: mark it or drop the entry`);
  }
  assert.deepEqual([...wrong.values()], []);
});
