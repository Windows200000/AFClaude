// The Server page over made-up data. Names, folders and versions are invented.
import { Fragment, h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { ServerPage, type ServerActions, type ServerData, type ServerLinks } from "../views/server.ts";
import { MOVE_STEPS, type Copy, type Move, type Tier } from "../views/serverModel.ts";
import { StepUpDialog } from "../views/stepUp.ts";
import type { StepUpView } from "../auth/stepup.ts";

export const SERVER_STATES = [
  { id: "normal", label: "all good" },
  { id: "copying", label: "copy running" },
  { id: "failing", label: "last copy failed" },
  { id: "nocopy", label: "no copy yet" },
  { id: "full", label: "almost no free space" },
  { id: "making", label: "move file being made" },
  { id: "ready", label: "move file ready" },
  { id: "moved", label: "moved away (locked)" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
] as const;
export type ServerDemoState = typeof SERVER_STATES[number]["id"];

const GB = 1e9;

export function serverSample(state: ServerDemoState, now: string): ServerData {
  if (state === "loading" || state === "failed") return { load: state };
  const ago = (hours: number): string => new Date(Date.parse(now) - hours * 3_600_000).toISOString();
  const copy = (hours: number, tier: Tier): Copy => ({ id: `copy-${hours}`, at: ago(hours), tier, bytes: 62e6 });
  const failing = state === "failing" || state === "full";
  const copies = state === "nocopy" ? [] : [copy(failing ? 31 : 7, "daily"), copy(52, "manual"), copy(55, "daily"),
    copy(79, "daily"), copy(103, "weekly"), copy(127, "daily"), copy(271, "weekly")];
  const move: Move = state === "making" ? { phase: "making", step: 2 }
    : state === "ready" ? { phase: "ready", bytes: 1.3 * GB, login: true, history: true } : { phase: "none" };
  return {
    load: "ok",
    server: { name: "example-server", version: "1.4.2", projectsFolder: "/srv/example/projects",
      dataFolder: "/srv/example/data", freeBytes: state === "full" ? 0.3 * GB : 14 * GB,
      copiesBytes: copies.length * 62e6, problems: state === "full" ? ["The disk is almost full."] : [] },
    copies,
    copying: state === "copying",
    failed: failing ? { at: ago(7), full: state === "full" } : null,
    historyFrom: state === "nocopy" ? null : ago(7 * 24),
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

/** How long each made-up job takes. */
const STEP_MS = 1500;

export function ServerDemo(props: { readonly state: ServerDemoState; readonly now: string; readonly timeZone: string;
  readonly links: ServerLinks }) {
  const [data, setData] = useState<ServerData>(() => serverSample(props.state, props.now));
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
  // a state chosen in "Show" stays as it is; only what was pressed goes on
  const [started, setStarted] = useState({ copy: false, move: false });
  useEffect(() => {
    if (!copying || !started.copy) return undefined;
    const timer = setTimeout(() => change((old) => ({ ...old, copying: false, failed: null,
      copies: [{ id: "new", at: props.now, tier: "manual", bytes: 62e6 }, ...old.copies] })), 2 * STEP_MS);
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
    copyNow: () => void stepUp().then((yes) => {
      if (!yes) return;
      setStarted((old) => ({ ...old, copy: true }));
      change((old) => ({ ...old, copying: true }));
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
    reload: () => setData(serverSample("normal", props.now)),
  };
  return h(Fragment, null, [
    h(ServerPage, { data, actions, links: props.links, clock: { now: props.now, timeZone: props.timeZone } }),
    said ? h("p", { className: "sv-muted", role: "status" }, "The preview has no file to download.") : null,
    confirm === null ? null : h(StepUpDialog, { view: CONFIRM, name: "alex", actions: {
      passkey: () => answer(true), choosePair: () => {}, factors: () => answer(true), provider: () => answer(true),
      fullPage: () => answer(true), cancel: () => answer(false) } }),
  ]);
}
