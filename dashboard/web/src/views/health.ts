// The Health page (under Settings): within a second whether AFClaude itself is all right, and if not, what
// is wrong and what to do (D-164, D-350, D-366, D-436). Problems first; the checks are folded while fine.
import { Fragment, h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatFull } from "../format.ts";
import { kw, say, type Text } from "../glossary.ts";
import { statusClass, type StatusLevel } from "../theme.ts";
import { ago, note } from "./explain.ts";
import { CHECK_WORDS, DISK_WORDS, FAILS_LIMIT, groupState, parts, problems, running, seen, sizeWords, until,
  whole, type Group, type HealthFacts, type Problem } from "./healthModel.ts";
import type { Role } from "./types.ts";

export type HealthData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | { readonly load: "ok"; readonly facts: HealthFacts; readonly checking: boolean;
    /** The last "Check again" did not finish. */
    readonly checkFailed: boolean };

export interface HealthActions {
  check(): void;
  reload(): void;
}

function Press(props: { readonly label: string; readonly tip: Text; readonly disabled?: boolean;
  readonly name?: string; readonly className?: string; readonly onClick: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: props.className ?? "button button--quiet",
      disabled: props.disabled === true,
      ...(props.name === undefined ? {} : { "aria-label": props.name }),
      onClick: props.onClick,
    }, props.label),
  });
}

/** The command that fixes it, to read or to copy. A refused clipboard says so (D-476). */
function Command(props: { readonly command: string }) {
  const [copied, setCopied] = useState<boolean | null>(null);
  const copy = async (): Promise<void> => {
    try {
      await navigator.clipboard.writeText(props.command);
      setCopied(true);
    } catch {
      setCopied(false);
    }
  };
  return h("div", { className: "hl-command" }, [
    note("code", "The command that fixes it. Type it on the server, or copy it.", {}, props.command),
    h(Press, { label: copied === true ? "Copied" : "Copy", className: "link-button", name: `Copy ${props.command}`,
      tip: "Puts the command on your clipboard, to paste on the server.", onClick: () => void copy() }),
    copied === false ? note("span", "The browser did not let the page copy.", { role: "alert" },
      "Not copied: select the command and copy it yourself.") : null,
  ]);
}

const LEVEL_WORDS: Readonly<Record<Problem["level"], string>> = { error: "Broken", warn: "Look at this" };

function ProblemRow(props: { readonly problem: Problem }) {
  const { problem } = props;
  return h("li", { className: `hl-problem hl-problem--${problem.level}`, "data-problem": problem.id }, [
    h("h3", { className: "hl-title" }, [
      note("span", "How bad it is.", { className: `hl-level ${statusClass(problem.level)}` },
        `${LEVEL_WORDS[problem.level]}: `),
      note("span", "What is wrong.", {}, problem.title),
    ]),
    note("p", "What this means for you.", { className: "hl-means" }, problem.means),
    note("p", "What you can do about it.", {}, problem.todo),
    problem.command === undefined ? null : h(Command, { command: problem.command }),
  ]);
}

/** One checked thing: its name, and how it stands in words; colour only on top of the words. */
function Row(props: { readonly name: string; readonly tip: Text; readonly value: string;
  readonly level?: StatusLevel | undefined; readonly more?: string | undefined }) {
  return h("li", { className: "hl-row" }, note("div", props.tip, { className: "hl-line" }, [
    h("span", { className: "hl-name" }, props.name),
    h("span", { className: `hl-value${props.level === undefined ? "" : ` ${statusClass(props.level)}`}` },
      props.value),
    props.more === undefined ? null : h("span", { className: "hl-more" }, props.more),
  ]));
}

function GroupFold(props: { readonly group: Group; readonly label: string; readonly tip: Text;
  readonly found: readonly Problem[]; readonly children: ComponentChildren }) {
  const state = groupState(props.group, props.found);
  return h("details", { className: "hl-group", "data-group": props.group, open: state.level !== "ok" }, [
    h("summary", null, h(Tooltip, { text: props.tip, children: h(Fragment, null, [
      h("span", { className: "hl-group-name" }, props.label),
      h("span", { className: `hl-value ${statusClass(state.level)}` }, state.words),
    ]) })),
    props.children,
  ]);
}

function Server(props: { readonly facts: HealthFacts }) {
  const { facts } = props;
  return h("ul", { className: "hl-list" }, facts.checks.map((check) => {
    const words = CHECK_WORDS[check.name];
    const level: StatusLevel | undefined = check.status === "fail" ? "error" : check.status === "warn" ? "warn"
      : undefined;
    const value = check.status === "ok" ? "fine" : check.status === "skip" ? "not checked"
      : check.status === "fail" ? "not working" : "look at this";
    const disks = check.name !== "disk" ? undefined
      : facts.disks.map((disk) => `${DISK_WORDS[disk.place]} ${sizeWords(disk.freeBytes)} free`).join(" · ");
    const tip = check.name !== "disk" ? words.what
      : `${words.what} You are warned below ${sizeWords(facts.diskWarnBytes)} free; below ${
        sizeWords(facts.diskFailBytes)} it counts as broken.`;
    return h(Row, { key: check.name, name: words.name, tip, value, level, more: disks });
  }));
}

function Work(props: { readonly facts: HealthFacts }) {
  const { facts } = props;
  const alive = running(facts);
  return h("ul", { className: "hl-list" }, [
    h(Row, { name: "Background work", value: alive ? "running" : "not running",
      level: alive ? undefined : "error", more: `last sign of life ${ago(facts.heartbeatAt, facts.now)}`,
      tip: say`Does everything while you are away, such as each ${kw("run", "run")}. It reports every few seconds.` }),
    ...parts(facts).map((part) => h(Row, { key: part.id, name: part.name,
      value: part.lastAt === null ? "not yet run" : `ran ${ago(part.lastAt, facts.now)}`,
      level: part.fails >= FAILS_LIMIT ? "warn" : undefined,
      more: [part.nextAt === null ? "when needed" : alive ? `next ${until(part.nextAt, facts.now)}` : "waiting",
        ...(part.fails === 0 ? [] : [`failed ${part.fails} time${part.fails === 1 ? "" : "s"} in a row`])].join(" · "),
      tip: `${part.what}${part.lastAt === null ? "" : ` Last on ${formatFull(part.lastAt, facts.timeZone)}.`}` })),
  ]);
}

function Backups(props: { readonly facts: HealthFacts }) {
  const { facts } = props;
  const { backup } = facts;
  return h("ul", { className: "hl-list" }, [
    h(Row, { name: "Last daily copy",
      value: backup.at === null ? "none yet" : ago(backup.at, facts.now),
      level: facts.backupProblem === null ? undefined : "error",
      more: facts.backupProblem !== null ? "newer ones failed"
        : backup.at === null ? undefined : `${sizeWords(backup.bytes)} · ${backup.kept} kept`,
      tip: say`A ${kw("backup", "safety copy")} of everything AFClaude knows, made once a day.` }),
    backup.at === null ? null : h(Row, { name: "Verified",
      value: backup.verifiedAt === null ? "not verified" : "read back and complete",
      level: backup.verifiedAt === null ? "warn" : undefined,
      tip: "After making it, AFClaude reads the copy back, so you don't find out too late that it is useless." }),
    h(Row, { name: "Continuous copy", value: facts.walProblem === null ? "working" : "failing",
      level: facts.walProblem === null ? undefined : "error",
      more: facts.walCheckedAt === null ? undefined : `checked ${ago(facts.walCheckedAt, facts.now)}`,
      tip: "Keeps every change since the daily copy, so little is lost. You are told only after several failures in a row." }),
  ]);
}

function Body(props: { readonly data: Extract<HealthData, { load: "ok" }>; readonly actions: HealthActions;
  readonly role: Role }) {
  const { data, actions, role } = props;
  const { facts } = data;
  const found = seen(problems(facts), role);
  const state = whole(found);
  const owner = role === "owner";
  return h(Fragment, null, [
    h("div", { className: "hl-head" }, [
      h("h2", { className: `hl-whole ${statusClass(state.level)}`, role: "status" },
        note("span", "Whether AFClaude itself is all right. Problems are listed right below.", {}, [
          h("span", { className: "hl-mark", "aria-hidden": "true" },
            state.level === "ok" ? "✓" : state.level === "warn" ? "!" : "✕"),
          state.words,
        ])),
      note("p", `The server was last checked on ${formatFull(facts.checkedAt, facts.timeZone)}.`,
        { className: "hl-when" }, `checked ${ago(facts.checkedAt, facts.now)}`),
      !owner ? null : h(Press, { label: data.checking ? "Checking…" : "Check again", disabled: data.checking,
        tip: say`Runs the ${kw("hostChecks", "server checks")} now, for right after you fixed something.`,
        onClick: actions.check }),
    ]),
    data.checkFailed ? h("div", { className: "hl-failed", role: "alert" },
      note("span", "The new check gave no answer, so this page still shows the older one.", {},
        "The check did not finish. What you see is from before. Try again in a moment.")) : null,
    found.length === 0 ? null : h("ul", { className: "hl-problems", "aria-label": "Problems" },
      found.map((problem) => h(ProblemRow, { key: problem.id, problem }))),
    !owner ? null : h("div", { className: "hl-groups" }, [
      h(GroupFold, { group: "server", label: "This server", found,
        tip: "Whether the machine AFClaude works on has all it needs. Press to open.",
        children: h(Server, { facts }) }),
      h(GroupFold, { group: "work", label: "Background work", found,
        tip: "Whether AFClaude does its own jobs, and when each last ran. Press to open.",
        children: h(Work, { facts }) }),
      h(GroupFold, { group: "backups", label: "Safety copies", found,
        tip: say`Whether your data can be brought back from a ${kw("backup", "safety copy")}. Press to open.`,
        children: h(Backups, { facts }) }),
      h(GroupFold, { group: "database", label: "Database", found,
        tip: "Where AFClaude keeps your projects, messages and decisions. Press to open.",
        children: h("ul", { className: "hl-list" }, h(Row, { name: "Size", value: sizeWords(facts.databaseBytes),
          tip: "How much room your projects, messages and decisions take." })) }),
    ]),
  ]);
}

export function HealthPage(props: { readonly data: HealthData; readonly actions: HealthActions;
  readonly role: Role }) {
  const { data, actions } = props;
  return h("div", { className: "health" }, data.load === "loading"
    ? note("p", "The answer of the server is on its way.", { className: "hl-when", role: "status" }, "Checking…")
    : data.load === "failed" ? h("div", { className: "hl-failed", role: "alert" }, [
      note("p", "So that no old or made-up state passes for the real one, nothing is shown.", {},
        "The health of AFClaude could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", tip: "Asks the server once more.", onClick: actions.reload }),
    ])
    : h(Body, { data, actions, role: props.role }));
}
