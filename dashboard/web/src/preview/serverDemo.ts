// The Server page over made-up data. Names, folders and versions are invented.
import { Fragment, h } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { CheckName, CheckStatus, HealthFacts, Job } from "../views/healthModel.ts";
import { ServerPage, type ServerActions, type ServerData } from "../views/server.ts";
import { type GuardState, type HostPart, type PartState } from "../views/hostPartModel.ts";
import { MOVE_STEPS, type Copy, type Move, type Tier } from "../views/serverModel.ts";
import { ComputerGuide, GUIDE_PATH } from "../views/computerGuide.ts";
import { ComputerRows } from "../views/people.ts";
import type { PeopleProject } from "../views/peopleModel.ts";
import type { LinkProps } from "../views/projects.ts";
import { StepUpDialog } from "../views/stepUp.ts";
import { DEMO_CODE, usePeopleDemo } from "./peopleDemo.ts";
import type { StepUpView } from "../auth/stepup.ts";

export const SERVER_STATES = [
  { id: "normal", label: "all fine" },
  { id: "alone", label: "no other computer" },
  { id: "one", label: "one problem" },
  { id: "several", label: "several problems" },
  { id: "failing", label: "copies failing" },
  { id: "stopped", label: "background work not running" },
  { id: "recheck", label: "check again fails" },
  { id: "nocopy", label: "no copy yet" },
  { id: "copying", label: "copy running" },
  { id: "making", label: "move file being made" },
  { id: "ready", label: "move file ready" },
  { id: "moved", label: "moved away (locked)" },
  { id: "part-ready", label: "server part: update ready" },
  { id: "part-installing", label: "server part: installing" },
  { id: "part-failed", label: "server part: update failed" },
  { id: "part-old", label: "server part: too old" },
  { id: "part-newer", label: "server part: newer" },
  { id: "part-silent", label: "server part: no answer" },
  { id: "part-cannot", label: "server part: can't install here" },
  { id: "part-coolify", label: "server part: Coolify" },
  { id: "part-kubernetes", label: "server part: Kubernetes" },
  { id: "part-available", label: "server part: update, Kubernetes" },
  { id: "guard-idle", label: "memory: waits for a session" },
  { id: "guard-down", label: "memory: not running" },
  { id: "guard-old", label: "memory: needs the update" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
] as const;
export type ServerDemoState = typeof SERVER_STATES[number]["id"];

const MINUTE = 60_000;
const GB = 1e9;
const CHECK_NAMES: readonly CheckName[] = ["claude", "logged_in", "tmux", "bridge", "kit", "mcp", "disk",
  "claude_version", "usage", "clock", "working_root", "claude_config", "memory"];
/** name, minutes since it ran, minutes until the next (null: only when needed) */
const JOBS: readonly (readonly [string, number, number | null])[] = [
  ["window_start", 310, 530], ["dispatcher", 4, 6], ["watch", 1, 1], ["sampler", 9, 6], ["stall_scan", 1, 2],
  ["phone_push", 95, null], ["backup", 400, 1040], ["wal_check", 1, 1], ["host_check", 25, 35],
  ["quickview", 2, 1], ["prune_logs", 400, 1040],
];

export function healthFacts(state: ServerDemoState, now: string, timeZone: string): HealthFacts {
  const at = (minutes: number): string => new Date(Date.parse(now) + minutes * MINUTE).toISOString();
  const stopped = state === "stopped";
  const failing = state === "failing";
  const bad: Partial<Record<CheckName, CheckStatus>> = state === "one" ? { disk: "fail" }
    : state === "several" ? { logged_in: "fail", usage: "skip", disk: "warn" } : {};
  const jobs: Job[] = JOBS.map(([name, since, next]) => ({ name,
    lastAt: at(stopped ? -since - 140 : -since), nextAt: next === null ? null : at(next),
    fails: failing && name === "backup" ? 2 : 0 }));
  const free = state === "one" ? 0.3 * GB : state === "several" ? 3.4 * GB : 14 * GB;
  return {
    now, timeZone,
    checkedAt: at(stopped ? -165 : -25),
    checks: CHECK_NAMES.map((name) => ({ name, status: bad[name] ?? "ok" })),
    disks: [{ place: "data", freeBytes: free }, { place: "projects", freeBytes: free === 14 * GB ? 62 * GB : free }],
    diskWarnBytes: 5 * GB,
    diskFailBytes: GB,
    heartbeatAt: stopped ? at(-140) : at(-0.2),
    jobs,
    backup: state === "nocopy" ? { at: null, verifiedAt: null, bytes: 0, kept: 0 }
      : { at: at(failing ? -1840 : -420), verifiedAt: at(failing ? -1839 : -419), bytes: 62e6, kept: 14 },
    backupProblem: failing ? { since: at(-400), failures: 2, cause: "other" } : null,
    walProblem: failing ? { since: at(-420), failures: 5 } : null,
    walCheckedAt: at(stopped ? -140 : -1),
    databaseBytes: 112e6,
  };
}

const UPDATE_LINE = "cd /srv/example/afclaude && docker/install_host_bridge.sh --renew 19 9c2a71e4";

/** The part on the server and its memory protection in each state the page can show. */
export function hostSample(state: ServerDemoState, now: string): HostPart {
  const ago = (seconds: number): string => new Date(Date.parse(now) - seconds * 1000).toISOString();
  const on: GuardState = { state: "on", lastAt: ago(3), limitGb: 12 };
  const part: PartState = state === "part-coolify" || state === "part-available"
    ? { state: "available", environment: state === "part-coolify" ? "coolify" : "kubernetes", version: 19, installed: 18,
      ...(state === "part-coolify" ? { command: UPDATE_LINE } : {}) }
    : state === "part-ready" || state === "guard-old"
    ? { state: "ready", version: 19, installed: state === "guard-old" ? 15 : 18 }
    : state === "part-installing" ? { state: "installing", since: ago(90) }
    : state === "part-failed" ? { state: "failed", at: ago(600), reason: "not enough free disk space", installed: 18 }
    : state === "part-old" ? { state: "old" }
    : state === "part-newer" ? { state: "newer", command: "cd /srv/example/afclaude && python3 tools/deploy.py" }
    : state === "part-silent" ? { state: "silent", reason: "connection refused", lastAt: ago(2700) }
    : state === "part-cannot" ? { state: "cannot", reason: "The server has no copy of AFClaude's code",
      command: UPDATE_LINE }
    : state === "part-kubernetes" ? { state: "unmanaged" }
    : { state: "current", version: 19 };
  const guard: GuardState = state === "guard-idle" ? { state: "idle" }
    : state === "guard-down" ? { state: "down", reason: "Its watcher stopped unexpectedly" }
    : state === "guard-old" ? { state: "needsUpdate" }
    : state === "part-kubernetes" || state === "part-available" ? { state: "unmanaged" } : on;
  const platform = state === "part-coolify" ? "coolify"
    : state === "part-kubernetes" || state === "part-available" ? "kubernetes" : "docker";
  return { platform, part, guard };
}

export function serverSample(state: ServerDemoState, now: string, timeZone: string): ServerData {
  if (state === "loading" || state === "failed") return { load: state };
  const ago = (hours: number): string => new Date(Date.parse(now) - hours * 3_600_000).toISOString();
  const copy = (hours: number, tier: Tier): Copy => ({ id: `copy-${hours}`, at: ago(hours), tier, bytes: 62e6 });
  const failing = state === "failing";
  const copies = state === "nocopy" ? [] : [copy(failing ? 31 : 7, "daily"), copy(52, "manual"), copy(103, "daily"),
    copy(10 * 24, "weekly"), copy(17 * 24, "weekly"), copy(28 * 24, "weekly")];
  const move: Move = state === "making" ? { phase: "making", step: 2 }
    : state === "ready" ? { phase: "ready", bytes: 1.3 * GB, login: true, history: true } : { phase: "none" };
  return {
    load: "ok",
    host: hostSample(state, now),
    facts: healthFacts(state, now, timeZone),
    checking: false,
    checkFailed: false,
    name: "example-server",
    version: "1.4.2",
    projectsFolder: "/srv/example/projects",
    dataFolder: "/srv/example/data",
    copies,
    copying: state === "copying",
    historyFrom: state === "nocopy" ? null : ago(7 * 24),
    gaps: failing ? [{ from: ago(30), to: now }] : state === "several" ? [{ from: ago(70), to: ago(52) }] : [],
    move,
    movedAt: state === "ready" ? ago(0.1) : state === "moved" ? ago(50) : null,
    repositories: ["garden-planner", "recipe-box"],
    claudeVersion: "2.1.0",
  };
}

const LOST: readonly string[] = ["4 messages of yours and AFClaude's 3 replies", "2 decisions",
  "Changes to 5 tasks", "1 safety copy made by hand"];

const CONFIRM: StepUpView = { passkey: true, pairs: [], pair: 0, provider: null, unsupported: false, busy: false,
  asking: false, error: null };

/** How long each made-up job takes; also the preview's check, so that its running state can be seen. */
export const STEP_MS = 1500;

export function ServerDemo(props: { readonly state: ServerDemoState; readonly now: string;
  readonly timeZone: string; readonly projects: readonly PeopleProject[]; readonly path: string;
  readonly link: (to: string) => LinkProps; readonly go: (to: string) => void }) {
  // the computers and what can be done with one are People's made-up data (D-574 moved the list here)
  const people = usePeopleDemo(props.state === "alone" ? "alone" : "normal", props.now, props.projects);
  const computers = people.data.load === "ok" ? people.data.computers : [];
  const sample = (state: ServerDemoState): ServerData => serverSample(state, props.now, props.timeZone);
  const [data, setData] = useState<ServerData>(() => sample(props.state));
  const [confirm, setConfirm] = useState<((yes: boolean) => void) | null>(null);
  const [said, setSaid] = useState(false);
  // the dialog the app would show before any write
  const stepUp = (): Promise<boolean> => new Promise((done) => setConfirm(() => done));
  const answer = (yes: boolean): void => {
    confirm?.(yes);
    setConfirm(null);
  };
  const change = (next: (old: Extract<ServerData, { load: "ok" }>) => ServerData): void =>
    setData((old) => old.load === "ok" ? next(old) : old);
  const moving = data.load === "ok" && data.move.phase === "making" ? data.move.step : null;
  const copying = data.load === "ok" && data.copying;
  const checking = data.load === "ok" && data.checking;
  const installing = data.load === "ok" && data.host.part.state === "installing";
  // a state chosen in "Show" stays as it is; only what was pressed goes on
  const [started, setStarted] = useState({ copy: false, move: false, install: false });
  useEffect(() => {
    if (!installing || !started.install) return undefined;
    const timer = setTimeout(() => change((old) => ({ ...old, host: hostSample("normal", props.now) })), 2 * STEP_MS);
    return () => clearTimeout(timer);
  }, [installing, started.install]);
  useEffect(() => {
    if (!checking) return undefined;
    const timer = setTimeout(() => change((old) => props.state === "recheck"
      ? { ...old, checking: false, checkFailed: true }
      : { ...old, checking: false, facts: { ...old.facts, checkedAt: old.facts.now } }), STEP_MS);
    return () => clearTimeout(timer);
  }, [checking]);
  useEffect(() => {
    if (!copying || !started.copy) return undefined;
    const timer = setTimeout(() => change((old) => ({ ...old, copying: false,
      gaps: old.gaps.map((gap) => ({ ...gap, to: gap.to === props.now ? new Date(Date.parse(props.now) - MINUTE).toISOString() : gap.to })),
      facts: { ...old.facts, backupProblem: null, walProblem: null,
        backup: { at: props.now, verifiedAt: props.now, bytes: 62e6, kept: old.facts.backup.kept + 1 } },
      copies: [{ id: `new-${old.copies.length}`, at: props.now, tier: "manual", bytes: 62e6 }, ...old.copies],
      historyFrom: old.historyFrom ?? new Date(Date.parse(props.now) - MINUTE).toISOString() })), 2 * STEP_MS);
    return () => clearTimeout(timer);
  }, [copying, started.copy]);
  useEffect(() => {
    if (moving === null || !started.move) return undefined;
    const timer = setTimeout(() => change((old) => old.move.phase !== "making" ? old
      : moving + 1 < MOVE_STEPS.length ? { ...old, move: { phase: "making", step: moving + 1 } }
      : { ...old, move: { phase: "ready", bytes: 1.3 * GB, login: chosen.login, history: chosen.history },
        movedAt: props.now }), STEP_MS);
    return () => clearTimeout(timer);
  }, [moving, started.move]);
  const [chosen, setChosen] = useState({ login: true, history: true });
  const actions: ServerActions = {
    check: () => change((old) => ({ ...old, checking: true, checkFailed: false })),
    copyNow: () => void stepUp().then((yes) => {
      if (!yes) return;
      setStarted((old) => ({ ...old, copy: true }));
      change((old) => ({ ...old, copying: true }));
    }),
    install: () => void stepUp().then((yes) => {
      if (!yes) return;
      setStarted((old) => ({ ...old, install: true }));
      change((old) => ({ ...old, host: { ...old.host, part: { state: "installing", since: props.now } } }));
    }),
    look: async () => LOST,
    rollback: () => stepUp(),
    makeMove: ({ login, history }) => void stepUp().then((yes) => {
      if (!yes) return;
      setChosen({ login, history });
      setStarted((old) => ({ ...old, move: true }));
      change((old) => ({ ...old, move: { phase: "making", step: 0 } }));
    }),
    download: () => void stepUp().then(setSaid),
    reload: () => setData(sample("normal")),
    guide: () => props.go(GUIDE_PATH),
  };
  if (props.path === GUIDE_PATH) {
    const job = people.data.load === "ok" ? people.data.job : null;
    return h(Fragment, null, [
      h(ComputerGuide, { address: "https://afclaude.example.com", manages: true, back: props.link("/host"),
        code: job !== null && job.change.kind === "addComputer" && job.secret !== undefined ? DEMO_CODE : null,
        said: null, onCode: () => people.actions.act({ kind: "addComputer" }) }),
      people.dialog,
    ]);
  }
  return h(Fragment, null, [
    h(ServerPage, { data: data.load === "ok" ? { ...data, computers: computers.map((one) => (
      { id: one.id, name: one.name, lastSeen: one.lastUsed ?? null })) } : data, actions,
    computerRows: h(ComputerRows, { data: people.data, actions: people.actions,
      clock: { now: props.now, timeZone: props.timeZone } }) }),
    people.dialog,
    said ? h("p", { className: "sv-muted", role: "status" }, "The preview has no file to download.") : null,
    confirm === null ? null : h(StepUpDialog, { view: CONFIRM, name: "alex", actions: {
      passkey: () => answer(true), choosePair: () => {}, factors: () => answer(true), provider: () => answer(true),
      fullPage: () => answer(true), cancel: () => answer(false) } }),
  ]);
}
