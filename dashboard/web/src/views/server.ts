// The Server page (under Settings, the owner's alone): whether AFClaude is all right, as the page's largest
// colour area; the part installed on the server itself; going back to an earlier moment on the bar of copies; and moving to another server (design
// 16_pages.md "Server", §11). Going back and moving happen on the server itself: the page shows the steps to
// do there and never does them.
import { Fragment, h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Warning } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull } from "../format.ts";
import { kw, say, type Text } from "../glossary.ts";
import { ago, note } from "./explain.ts";
import { Button, Check, Form, Input, MAX_PASSWORD_INPUT, MIN_PASSWORD, Submit } from "./forms.ts";
import { CHECK_WORDS, DISK_WORDS, FAILS_LIMIT, parts, problems, running, sizeWords, type HealthFacts,
  type Problem } from "./healthModel.ts";
import { guardLine, partLine, type Line } from "./hostPartModel.ts";
import { barOf, copyAt, momentAt, momentWords, MOVE_STEPS, passwordProblem, positionOf, restoreCommand,
  rollbackCommand, spanWords, stepFrom, UNLOCK_COMMAND, type Bar, type MoveChoices,
  type ServerState } from "./serverModel.ts";
import { Block, BlockButton, Chip, StepMarks, type Step } from "./shapes.ts";

export type ServerData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | ({ readonly load: "ok" } & ServerState);

/** Every write asks for a fresh check that it is you first (step-up, design §09); the app shows that dialog. */
export interface ServerActions {
  check(): void;
  copyNow(): void;
  /** Installs the server part's new version now (also after a failure). */
  install(): void;
  /** What going back to `at` would undo, in plain lines. Changes nothing. */
  look(at: string): Promise<readonly string[]>;
  /** true: confirmed as you; the steps for the server may be shown. */
  rollback(at: string): Promise<boolean>;
  makeMove(choices: MoveChoices): void;
  download(): void;
  /** The short set-up guide for another computer (D-574). */
  guide?(): void;
  reload(): void;
}

/** The command that fixes it, to read or to copy. A refused clipboard says so (D-476). */
function Command(props: { readonly command: string; readonly tip?: Text }) {
  const [copied, setCopied] = useState<boolean | null>(null);
  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(props.command);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return h("div", { className: "sv-command" }, [
    note("code", props.tip ?? "The command for the server. Type it there, or copy it.", {}, props.command),
    h(Tooltip, { text: "Puts the command on your clipboard, to paste on the server.", control: true,
      children: h("button", { type: "button", className: "sv-copy", "aria-label": `Copy ${props.command}`,
        onClick: () => void copy() }, copied === true ? "Copied" : "Copy") }),
    copied === false ? note("span", "The browser did not let the page copy.", { role: "alert" },
      "Not copied: select the command and copy it yourself.") : null,
  ]);
}

// ---- the verdict -------------------------------------------------------------

/** What stands against "All fine": a moved server first, then what the checks found. */
function troubles(data: ServerState): readonly Problem[] {
  const found = problems(data.facts);
  if (data.movedAt === null) return found;
  return [{ id: "moved", level: "error", title: "Locked: AFClaude moved away",
    means: `It moved ${ago(data.movedAt, data.facts.now)}, so nothing runs here.`,
    todo: "Only if the new server is not running, an owner can unlock this one, on the server.",
    command: UNLOCK_COMMAND }, ...found];
}

interface Checked {
  readonly id: string;
  readonly name: string;
  readonly what: string;
  readonly state: "ok" | "warn" | "error" | "skip";
  readonly fix?: Problem;
}

/** Everything that is looked at, the failing ones first. */
export function checked(facts: HealthFacts, found: readonly Problem[]): readonly Checked[] {
  const fix = (id: string): Problem | undefined => found.find((problem) => problem.id === id);
  const row = (id: string, name: string, what: string, skip = false): Checked => {
    const problem = fix(id);
    return { id, name, what, state: problem?.level ?? (skip ? "skip" : "ok"), ...(problem === undefined ? {} : { fix: problem }) };
  };
  const disks = facts.disks.map((disk) => `${DISK_WORDS[disk.place]} ${sizeWords(disk.freeBytes)} free`).join(", ");
  const all = [
    ...(fix("moved") === undefined ? [] : [row("moved", "This server", "Whether AFClaude still works here.")]),
    ...facts.checks.map((check) => row(check.name, CHECK_WORDS[check.name].name,
      check.name === "disk" ? `${CHECK_WORDS.disk.what} ${disks}.` : CHECK_WORDS[check.name].what,
      check.status === "skip" || facts.checksOld === true)),
    row("stopped", "Background work", running(facts)
      ? "Does everything while you are away. It reports every few seconds." : "Does everything while you are away."),
    // a part named like a check is that check: one row for the two
    ...parts(facts).filter((part) => part.id !== "copies" && part.id !== "server"
      && !facts.checks.some((check) => CHECK_WORDS[check.name].name === part.name)).map((part) => {
      const last = part.lastAt === null ? "Not yet run." : `Last ran ${ago(part.lastAt, facts.now)}.`;
      const fails = part.fails > 0 && part.fails < FAILS_LIMIT ? ` Failed ${part.fails} times in a row, which usually passes.` : "";
      return row(`part-${part.id}`, part.name, `${part.what} ${last}${fails}`);
    }),
    row("backup", "Daily copy", facts.backup.at === null ? "A copy of everything, made once a day. There is none yet."
      : `A copy of everything, made once a day. The last good one: ${ago(facts.backup.at, facts.now)}.`,
    facts.backup.at === null),
    row("continuous", "Continuous copy", "Keeps every change since the daily copy, so little is lost."),
  ];
  const place = { error: 0, warn: 1, ok: 2, skip: 3 } as const;
  return [...all].sort((a, b) => place[a.state] - place[b.state]);
}

const STATE_WORDS = { ok: "fine", warn: "look at this", error: "not working", skip: "not checked" } as const;
const TONES = { error: "error", warn: "wait" } as const;

/** What has nothing wrong: every problem is already said above, with what to do, and only there. */
function Checks(props: { readonly facts: HealthFacts; readonly found: readonly Problem[] }) {
  const rest = checked(props.facts, props.found).filter((one) => one.fix === undefined);
  return h("ul", { className: "sv-checks", "aria-label": props.found.length === 0 ? "Checks" : "The other checks" },
    rest.map((one) => h("li", { key: one.id, className: `sv-check sv-check--${one.state}` },
      note("span", `${one.what} Now: ${STATE_WORDS[one.state]}.`, {},
        `${one.state === "skip" ? "–" : "✓"} ${one.name}`))));
}

function Verdict(props: { readonly data: ServerState; readonly actions: ServerActions }) {
  const { data, actions } = props;
  const { facts } = data;
  const [open, setOpen] = useState(false);
  const found = troubles(data);
  const toggle = (): void => setOpen(!open);
  const again = h(BlockButton, { label: data.checking ? "Checking…" : "Check again", spot: "check", disabled: data.checking,
    tip: "Runs the server checks now, for right after you fixed something.",
    onPress: actions.check });
  const tip = `Whether AFClaude is all right. Checked ${facts.checkedAt === null ? "never"
    : ago(facts.checkedAt, facts.now)}. Press for every check.`;
  return h("div", { className: "sv-verdicts" }, [
    data.checkFailed ? note("p", "The new check gave no answer, so this page still shows the older one.",
      { className: "sv-alert", role: "alert" }, "The check did not finish. What you see is from before.") : null,
    found.length === 0 ? h(Block, { key: "fine", project: null, tone: "ok", size: "large", className: "sv-verdict sv-verdict--fine",
      name: "All fine", tip, onOpen: toggle, open,
      ...(facts.checkedAt === null ? {} : { num: `checked ${formatAge(facts.checkedAt, facts.now)} ago` }) })
    : found.map((problem, at) => h(Block, { key: problem.id, project: null, tone: TONES[problem.level],
      size: "large", className: "sv-verdict", name: problem.title, tip, onOpen: toggle, open,
      line: `${problem.means} ${problem.todo}`,
      // one button for them all, on the first
      ...(at === 0 && problem.id !== "moved" ? { buttons: again } : {}),
      children: problem.command === undefined ? undefined : h(Command, { command: problem.command }) })),
    open ? h(Checks, { key: "checks", facts, found }) : null,
  ]);
}

// ---- the part on the server ---------------------------------------------------

const PRESS_TIPS = {
  "Install now": say`Installs the new version right away instead of waiting for a quiet moment. Running ${kw("session", "sessions")} keep working. It asks that it is you first.`,
  "Try again": "Tries the update once more, for when the cause is put right. It asks that it is you first.",
} as const;

function HostLine(props: { readonly name: string; readonly tip: Text; readonly line: Line;
  readonly onPress: () => void }) {
  const { line } = props;
  return h("li", { className: "sv-hostline" }, [
    // one hint for the name and its state (D-458)
    note("div", props.tip, { key: "head", className: "sv-hosthead" }, [
      h("h3", { key: "name" }, props.name),
      h(Chip, { key: "state", tone: line.tone, children: line.word }),
    ]),
    h("p", { key: "text" }, line.text),
    line.command === undefined ? null : h(Command, { key: "command", command: line.command }),
    line.press === undefined ? null : h("div", { key: "press", className: "sv-buttons" },
      h(Button, { text: line.press, quiet: false, tip: PRESS_TIPS[line.press], onClick: props.onPress })),
  ]);
}

function OnServer(props: { readonly data: ServerState; readonly actions: ServerActions }) {
  const { data, actions } = props;
  const { facts, host } = data;
  return h("section", { className: "sv-part" }, [
    note("h2", say`AFClaude's small part installed on your server itself: it starts the Claude ${kw("session", "sessions")} and watches their memory. It is updated along with AFClaude.`, {}, "Part on the server"),
    h("ul", { className: "sv-host" }, [
      h(HostLine, { key: "part", name: "Version", line: partLine(host, facts), onPress: actions.install,
        tip: say`So you know whether the part on the server matches this AFClaude. If it falls too far behind, no new ${kw("session", "sessions")} start.` }),
      h(HostLine, { key: "guard", name: "Memory protection", line: guardLine(host, facts), onPress: actions.install,
        tip: "So that a command of Claude's that eats all the memory is stopped before the server freezes." }),
    ]),
  ]);
}

// ---- go back in time ---------------------------------------------------------

const percent = (share: number): string => `${Math.round(share * 10000) / 100}%`;

function Track(props: { readonly data: ServerState; readonly bar: Bar | null; readonly at: number;
  readonly moved: boolean; readonly onMove: (at: number) => void }) {
  const { data, bar, at, moved, onMove } = props;
  const span = (name: string, from: number, to: number) => h("span", { key: `${name}${from}`, className: name,
    style: { left: percent(from), width: percent(Math.max(0, to - from)) } });
  if (bar === null) {
    return h("div", { className: "sv-bar" }, h("div", { className: "sv-track sv-track--empty" }));
  }
  const place = positionOf(bar, at);
  const words = momentWords(at, data.facts.timeZone);
  const key = (event: KeyboardEvent): void => {
    const steps: Readonly<Record<string, readonly [-1 | 1, number]>> = { ArrowLeft: [-1, 1], ArrowDown: [-1, 1],
      ArrowRight: [1, 1], ArrowUp: [1, 1], PageDown: [-1, 12], PageUp: [1, 12] };
    const step = steps[event.key];
    if (step !== undefined) onMove(stepFrom(bar, at, step[0], step[1]));
    else if (event.key === "Home") onMove(momentAt(bar, 0));
    else if (event.key === "End") onMove(bar.now);
    else return;
    event.preventDefault();
  };
  return h("div", { className: "sv-bar" }, [
    h("div", { key: "track", className: "sv-track", "aria-hidden": "true" }, [
      ...bar.older.map((copy) => h("i", { key: copy.id, className: "sv-single",
        style: { left: percent(positionOf(bar, Date.parse(copy.at))) } })),
      h("span", { key: "history", className: "sv-history", style: { left: percent(bar.split), width: percent(1 - bar.split) } }, [
        // every new copy is new paint from the right end: keyed, so it runs in once
        data.copies.filter((copy) => copy.tier === "manual" && bar.now - Date.parse(copy.at) < 60_000)
          .map((copy) => h("span", { key: copy.id, className: "sv-fresh" })),
      ]),
      ...bar.gaps.map((gap) => span("sv-gap", positionOf(bar, gap.from), positionOf(bar, gap.to))),
      moved ? span("sv-lost-span", place, 1) : null,
    ]),
    h(Tooltip, { key: "knob", control: true, className: "sv-knob",
      text: "Drag to the moment to go back to, or use the arrow keys. Moving it changes nothing by itself.",
      children: h("input", { type: "range", min: 0, max: 1000, step: 1, value: String(Math.round(place * 1000)),
        "aria-label": "Moment to go back to",
        "aria-valuetext": moved ? `${words.day}, ${words.hour}:${words.minutes}` : "now",
        onInput: (event: Event) => onMove(momentAt(bar, Number((event.target as HTMLInputElement).value) / 1000)),
        onKeyDown: key }) }),
    h("div", { key: "scale", className: "sv-scale", "aria-hidden": "true" }, [
      h("span", { className: "sv-scale-old" }, bar.split > 0 ? spanWords(bar.now - bar.oldest) : ""),
      h("span", { className: "sv-scale-from", style: { left: percent(bar.split) } }, spanWords(bar.now - bar.from)),
      h("span", { className: "sv-scale-now" }, "now"),
    ]),
  ]);
}

interface Looked {
  readonly at: number;
  readonly lines: readonly string[];
}

function Steps(props: { readonly looked: Looked; readonly copy: string | null; readonly timeZone: string }) {
  const { looked, copy } = props;
  const at = new Date(looked.at).toISOString();
  return h("div", { className: "sv-opened" }, [
    h("h3", null, "Lost since then"),
    h("ul", { className: "sv-lost" }, looked.lines.map((line) => h("li", { key: line }, line))),
    note("p", "Chats that ran and code already sent stay as they are.", { className: "sv-muted" },
      "Only AFClaude's own records go back. It starts paused."),
    note("h3", "The dashboard can't replace the data it is running on.", {}, "Now do this on the server"),
    h("ol", { className: "sv-todo" }, copy === null ? [
      h("li", { key: "stop" }, "Stop AFClaude's services, so nothing writes meanwhile."),
      h("li", { key: "try" }, ["See what it would do:",
        h(Command, { command: rollbackCommand(at, true), tip: "Shows what the real step would do, without doing it." })]),
      h("li", { key: "go" }, ["Go back:",
        h(Command, { command: rollbackCommand(at, false),
          tip: "Goes back to the moment. The data of now is kept, so this can be undone." })]),
      h("li", { key: "start" }, "Start the services and look around."),
    ] : [
      h("li", { key: "stop" }, "Stop AFClaude's services, so nothing writes meanwhile."),
      h("li", { key: "go" }, ["Bring the copy into an empty folder:",
        h(Command, { command: restoreCommand(copy), tip: "Unpacks that copy beside today's data, which stays." })]),
      h("li", { key: "start" }, "Point AFClaude at that folder, start the services and look around."),
    ]),
  ]);
}

function Back(props: { readonly data: ServerState; readonly actions: ServerActions }) {
  const { data, actions } = props;
  const { facts } = data;
  const [chosen, setChosen] = useState<number | null>(null);
  const [looked, setLooked] = useState<Looked | null>(null);
  const [warning, setWarning] = useState(false);
  const now = Date.parse(facts.now);
  const bar = barOf(data.copies, data.historyFrom, data.gaps, facts.now);
  const away = data.movedAt !== null || data.move.phase !== "none";
  const at = chosen ?? now;
  const moved = bar !== null && at < now;
  const words = momentWords(at, facts.timeZone, now);
  const move = (next: number): void => {
    setChosen(next >= now ? null : next);
    setLooked(null);
  };
  const go = async (): Promise<void> => {
    const moment = new Date(at).toISOString();
    if (await actions.rollback(moment)) setLooked({ at, lines: await actions.look(moment) });
  };
  if (away) return null;
  return h("section", { className: "sv-part" }, [
    h("h2", null, "Go back in time"),
    data.historyNote === undefined ? null : note("p", "So nobody counts on a moment that may not be there.",
      { className: "sv-alert", role: "status" }, data.historyNote),
    bar === null ? (data.historyNote !== undefined ? null
      : note("p", "Until there is a copy, a mistake can't be undone.", { className: "sv-moment" }, "No copy yet"))
    : note("p", "The moment the knob below is on, in your time zone.", { className: "sv-moment", "aria-live": "polite" }, [
      h("strong", null, [`${words.day}, ${words.hour}`, h("sup", null, words.minutes)]),
      h("span", null, moved ? ago(new Date(at).toISOString(), facts.now) : "now"),
    ]),
    h(Track, { data, bar, at, moved, onMove: move }),
    h("div", { className: "sv-buttons" }, [
      h(Button, { text: data.copying ? "Copying…" : "Make a copy now", spot: "copy", busy: data.copying,
        tip: "Makes a safety copy right away, besides the daily one. It asks that it is you first.",
        onClick: actions.copyNow }),
      h("span", { className: moved ? "sv-go" : "sv-go sv-go--rest" }, h(Button, { text: "Go back to here", quiet: false,
        busy: !moved, tip: "Warns you first, then checks it is you and shows what would be lost and the steps to do on the server.",
        onClick: () => setWarning(true) })),
    ]),
    !warning ? null : h(Warning, { title: "Go back in time?", onClose: () => setWarning(false),
      keep: { label: "Keep as it is", tip: "Closes this and changes nothing." },
      go: [{ label: "Yes, go back", tip: "Checks it is you, then shows what would be lost and the steps to do on the server.",
        onPress: () => { void go(); } }],
      children: [
        h("p", { className: "danger-lead" }, ["Everything AFClaude has recorded after ",
          h("strong", null, `${words.day}, ${words.hour}:${words.minutes}`), " is taken out of its records."]),
        h("p", null, "Chats that ran and code already sent stay as they are, so the records no longer match them."),
      ] }),
    looked === null || bar === null ? null
      : h(Steps, { looked, copy: copyAt(bar, looked.at)?.id ?? null, timeZone: facts.timeZone }),
  ]);
}

// ---- this server -------------------------------------------------------------

function Tiles(props: { readonly data: ServerState }) {
  const { data } = props;
  const { facts } = data;
  const [open, setOpen] = useState(false);
  const disk = facts.disks.find((one) => one.place === "data")?.freeBytes;
  const size = (bytes: number | null | undefined): string => bytes === null || bytes === undefined ? "not known" : sizeWords(bytes);
  const copied = data.copies.reduce((sum, copy) => sum + copy.bytes, 0);
  // no state colour here: what is wrong is said once, by the verdict
  const tile = (caption: string, value: string, tip: Text) => note("div", tip, { className: "tile sv-tile" }, [
    h("span", { className: "tile-caption" }, caption), h("span", { className: "tile-value" }, value)]);
  return h("div", { className: "sv-server" }, [
    h("div", { className: "sv-tiles" }, [
      tile("Free", size(disk), `So the server doesn't run full: the room left where AFClaude's data is. The copies take ${sizeWords(copied)}.`),
      tile("Last copy", facts.backup.at === null ? "none" : formatAge(facts.backup.at, facts.now),
        facts.backup.at === null ? "No daily copy has been made yet." : `So your data can come back: the last good daily copy, ${
          formatFull(facts.backup.at, facts.timeZone)}. ${facts.backup.kept} are kept; you set how many in Config.`),
      h(Tooltip, { text: "So you know what is running here. Press for this server's name and folders.", control: true,
        className: "sv-tile-wrap", children: h("button", { type: "button", className: "tile sv-tile", "data-spot": "version", "aria-expanded": open ? "true" : "false",
          onClick: () => setOpen(!open) }, [h("span", { className: "tile-caption" }, "AFClaude"),
          h("span", { className: "tile-value" }, data.version)]) }),
    ]),
    open ? h("dl", { className: "sv-facts" }, ([["Name", data.name], ["Projects", data.projectsFolder],
      ["Data", data.dataFolder], ["Database", size(facts.databaseBytes)]] as const).map(([name, value]) =>
      h(Fragment, { key: name }, [h("dt", null, name), h("dd", null, value)]))) : null,
  ]);
}

// ---- other computers ----------------------------------------------------------

/** The computers that may use AFClaude besides this server (D-574): what can be set up, and the list if any. */
function Computers(props: { readonly data: ServerState; readonly actions: ServerActions;
  readonly rows?: ComponentChildren }) {
  const { data, actions } = props;
  const computers = data.computers ?? [];
  return h("section", { className: "sv-part" }, [
    h("h2", null, "Computers"),
    note("p", "Each computer has its own key and rights, so one can be shut out without touching the others.",
      { className: "sv-muted" }, "Claude Code on another computer of yours can use this AFClaude: add tasks and see what "
        + "waits for you. It can do nothing until an owner gives it rights, and with the right to edit, what it writes "
        + "reaches a Claude that runs commands without asking."),
    // `rows`: the list where each computer can be managed; without it, names and last visits
    props.rows ?? (computers.length === 0 ? null : h("dl", { className: "sv-facts" }, computers.map((computer) =>
      h(Fragment, { key: computer.id }, [h("dt", null, computer.name),
        note("dd", "When this computer last reached AFClaude.", {}, computer.lastSeen === null ? "not seen yet"
          : `last seen ${ago(computer.lastSeen, data.facts.now)}`)])))),
    h("div", { className: "sv-buttons" }, h(Button, { text: "How to set one up",
      tip: "Opens the short guide for connecting another computer.", onClick: () => actions.guide?.() })),
  ]);
}

// ---- moving ------------------------------------------------------------------

const MOVE_PARTS = ["What goes along", "Password", "Making the file", "On the new server"] as const;

function marks(at: number): readonly Step[] {
  return MOVE_PARTS.map((name, index) => ({ name, state: index < at ? "done" : index === at ? "doing" : "open" }));
}

const HISTORY_CHOICES = [
  { history: true, text: "Take history along", tip: "The new server can also go back to moments before the move. The file is much bigger." },
  { history: false, text: "Leave it here", tip: "The file is small. The new server can only go back to moments after the move." },
] as const;

function Guide(props: { readonly data: ServerState; readonly login: boolean }) {
  const { data } = props;
  const steps: readonly (readonly [string, Text])[] = [
    [`Install Docker, tmux, Claude Code ${data.claudeVersion} or newer, SSH and AFClaude's bridge.`, ""],
    [`Start AFClaude ${data.version} or newer at the same web address, with a new, empty data folder.`,
      say`${kw("passkey", "Passkeys")} belong to the address: at another one you set them up again.`],
    ["Run setup, choose to restore from a file, give it this file and its password.", ""],
    ["Choose the folder for projects.", "It may be another one than here."],
    ...(props.login ? [] : [["Sign Claude in.", "The sign-in was left out of the file."] as const]),
    [`Fetch your projects again: ${data.repositories.join(", ")}.`, "Their code is not in the file."],
    ["Check what setup reports, then switch AFClaude on.", "It starts paused, so you can look first."],
  ];
  return h("ol", { className: "sv-todo" }, steps.map(([text, tip]) => h("li", { key: text }, note("span", tip, {}, text))));
}

function MoveSteps(props: { readonly data: ServerState; readonly actions: ServerActions }) {
  const { data, actions } = props;
  const { move, movedAt, facts } = data;
  const [step, setStep] = useState<0 | 1 | null>(null);
  const [login, setLogin] = useState(true);
  const [history, setHistory] = useState(true);
  const [problem, setProblem] = useState<string | null>(null);
  const [choices, setChoices] = useState<MoveChoices | null>(null);
  const head = (at: number) => h("div", { className: "sv-steps-head" }, [
    h("h3", null, `${at + 1} of ${MOVE_PARTS.length}: ${MOVE_PARTS[at]}`),
    h(StepMarks, { steps: marks(at) }),
  ]);
  if (move.phase === "making") {
    return h("section", { className: "sv-part", role: "status" }, [
      h("h2", null, "Move to another server"), head(2),
      note("p", "It takes a few minutes. You can leave this page.", {},
        `${MOVE_STEPS[move.step]}… (${move.step + 1} of ${MOVE_STEPS.length})`),
    ]);
  }
  if (move.phase === "ready" || movedAt !== null) {
    return h("section", { className: "sv-part" }, [
      h("h2", null, "Move to another server"), head(3),
      move.phase !== "ready" ? null : h(Fragment, null, [
        note("p", "The file holds everything; this server is now locked.", {},
          `The move file is ready: ${sizeWords(move.bytes)}, ${move.login ? "with" : "without"} the Claude sign-in, ${
            move.history ? "with" : "without"} the history.`),
        h("div", { className: "sv-buttons" }, h(Button, { text: "Download the file", quiet: false,
          tip: "Saves it to your device. It asks that it is you first.", onClick: actions.download })),
      ]),
      h(Guide, { data, login: move.phase === "ready" ? move.login : true }),
    ]);
  }
  if (step === null) {
    return h("div", { className: "sv-buttons" }, h(Button, { text: "Move to another server", busy: data.copying,
      tip: data.copying ? "Waits while a copy is being made: one such job runs at a time."
        : "Makes one file for the new server, step by step. Nothing happens until you confirm.",
      onClick: () => setStep(0) }));
  }
  return h("section", { key: "steps", className: "sv-part", "data-part": "" }, [
    h("h2", null, "Move to another server"), head(step),
    step === 0 ? h(Fragment, null, [
      h("div", { className: "sv-buttons" }, h(Check, { name: "login", label: "Claude sign-in goes along", initial: login,
        onChange: setLogin,
        tip: "Puts your Claude account sign-in in the file, so the new server can work at once." })),
      login ? note("p", "Using it on both servers signs one out.", { className: "sv-alert" },
        "Whoever has the file and its password can use your Claude account.")
        : note("p", "The sign-in stays out of the file.", {}, "You will sign in to Claude again on the new server."),
      h("div", { className: "sv-buttons", role: "group", "aria-label": "History", "data-one": "true" },
        HISTORY_CHOICES.map((choice) => h(Tooltip, { key: choice.text, text: choice.tip, control: true,
          children: h("button", { type: "button", className: "option flow", "aria-pressed": history === choice.history ? "true" : "false",
            onClick: () => setHistory(choice.history) }, choice.text) }))),
      h("div", { className: "sv-buttons" }, [
        h(Button, { text: "Next", quiet: false, tip: "Goes on to the password. Nothing happens yet.", onClick: () => setStep(1) }),
        h(Button, { text: "Not now", tip: "Closes this; nothing changes.", onClick: () => setStep(null) }),
      ]),
    ]) : h(Form, {
      label: "Make the move file",
      onSend: (read) => {
        const password = read("password");
        const wrong = passwordProblem(password, read("again"), MIN_PASSWORD);
        setProblem(wrong);
        if (wrong === null) setChoices({ login, history, password });
      },
      children: [
        h(Input, { key: "p", label: "Password for the file", name: "password", type: "password", autocomplete: "new-password",
          minlength: MIN_PASSWORD, maxlength: MAX_PASSWORD_INPUT, hint: `At least ${MIN_PASSWORD} characters`,
          tip: "Locks the file. You type it again on the new server; it can't be recovered if you forget it." }),
        h(Input, { key: "again", label: "The same password again", name: "again", type: "password",
          autocomplete: "new-password", maxlength: MAX_PASSWORD_INPUT, tip: "Catches a typing mistake before it locks you out." }),
        problem === null ? null : note("p", "Nothing was started.", { key: "no", className: "form-error", role: "alert" }, problem),
        h("div", { key: "go", className: "sv-buttons" }, [
          h(Submit, { text: "Make the move file", busy: data.copying,
            tip: "Asks once more, checks it is you, then pauses AFClaude and locks this server." }),
          h(Button, { text: "Back", tip: "To what goes along. Nothing happens.", onClick: () => setStep(0) }),
        ]),
      ],
    }),
    choices === null ? null : h(Warning, { title: "Move AFClaude away?", onClose: () => setChoices(null),
      keep: { label: "Keep it here", tip: "Closes this; nothing changes." },
      go: [{ label: "Yes, move", tip: "Checks it is you, then starts making the file.", onPress: () => {
        setStep(null);
        actions.makeMove(choices);
      } }],
      children: [
        h("p", { className: "danger-lead" }, "This server stops working for good once the file is made."),
        note("p", "So two servers never work on the same projects with one Claude account.", {},
          "Only an owner can unlock it, with a command on the server."),
      ] }),
  ]);
}

export function ServerPage(props: { readonly data: ServerData; readonly actions: ServerActions;
  readonly computerRows?: ComponentChildren }) {
  const { data, actions } = props;
  if (data.load === "loading") {
    return h("div", { className: "server" }, h("p", { className: "sv-muted", role: "status" }, "Checking…"));
  }
  if (data.load === "failed") {
    return h("div", { className: "server" }, h(Block, { project: null, tone: "error", size: "large", className: "sv-verdict",
      name: "This page could not be loaded", line: "Is the server up?",
      tip: "So that no old state passes for how things are now, nothing is shown.",
      buttons: h(BlockButton, { label: "Try again", tip: "Asks the server once more.", onPress: actions.reload }) }));
  }
  return h("div", { className: "server" }, [
    h(Verdict, { data, actions }),
    h(OnServer, { data, actions }),
    h(Back, { data, actions }),
    h(Tiles, { data }),
    data.computers === undefined ? null : h(Computers, { data, actions,
      ...(props.computerRows === undefined ? {} : { rows: props.computerRows }) }),
    h(MoveSteps, { data, actions }),
  ]);
}
