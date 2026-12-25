// The Health page over made-up data: "Check again" takes a moment here and changes nothing but the time.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import { HealthPage, type HealthData } from "../views/health.ts";
import type { CheckName, CheckStatus, HealthFacts, Job } from "../views/healthModel.ts";
import type { Role } from "../views/types.ts";

export const HEALTH_STATES = [
  { id: "normal", label: "all fine" },
  { id: "warning", label: "disk space low" },
  { id: "broken", label: "signed out, backup failed" },
  { id: "stopped", label: "background work not running" },
  { id: "recheck", label: "check again fails" },
  { id: "loading", label: "loading" },
  { id: "failed", label: "load failed" },
  { id: "editor", label: "as an editor" },
  { id: "viewer", label: "as a viewer" },
] as const;
export type HealthState = typeof HEALTH_STATES[number]["id"];

const MINUTE = 60_000;
const CHECK_NAMES: readonly CheckName[] = ["claude", "logged_in", "tmux", "bridge", "kit", "mcp", "disk",
  "claude_version", "usage", "clock", "working_root", "claude_config"];
/** name, minutes since it ran, minutes until the next (null: only when needed) */
const JOBS: readonly (readonly [string, number, number | null])[] = [
  ["window_start", 310, 530], ["dispatcher", 4, 6], ["watch", 1, 1], ["sampler", 9, 6], ["stall_scan", 1, 2],
  ["phone_push", 95, null], ["backup", 400, 1040], ["wal_check", 1, 1], ["host_check", 25, 35],
  ["quickview", 2, 1], ["prune_logs", 400, 1040],
];

export function healthFacts(state: HealthState, now: string, timeZone: string): HealthFacts {
  const at = (minutes: number): string => new Date(Date.parse(now) + minutes * MINUTE).toISOString();
  const stopped = state === "stopped";
  const broken = state === "broken";
  const bad: Partial<Record<CheckName, CheckStatus>> = state === "warning" ? { disk: "warn" }
    : broken || state === "editor" || state === "viewer" ? { logged_in: "fail", usage: "skip" } : {};
  const jobs: Job[] = JOBS.map(([name, since, next]) => ({ name,
    lastAt: at(stopped ? -since - 140 : -since), nextAt: next === null ? null : at(next),
    fails: broken && name === "backup" ? 2 : 0 }));
  return {
    now, timeZone,
    checkedAt: at(stopped ? -165 : -25),
    checks: CHECK_NAMES.map((name) => ({ name, status: bad[name] ?? "ok" })),
    disks: [{ place: "data", freeBytes: state === "warning" ? 3.4e9 : 41e9 },
      { place: "projects", freeBytes: state === "warning" ? 3.4e9 : 62e9 }],
    diskWarnBytes: 5e9,
    diskFailBytes: 1e9,
    heartbeatAt: stopped ? at(-140) : at(-0.2),
    jobs,
    backup: { at: at(broken ? -1840 : -400), verifiedAt: at(broken ? -1839 : -399), bytes: 48e6, kept: 14 },
    backupProblem: broken ? { since: at(-400), failures: 2, cause: "other" } : null,
    walProblem: null,
    walCheckedAt: at(stopped ? -140 : -1),
    databaseBytes: 112e6,
  };
}

export function healthSample(state: HealthState, now: string, timeZone: string): HealthData {
  if (state === "loading" || state === "failed") return { load: state };
  return { load: "ok", facts: healthFacts(state, now, timeZone), checking: false, checkFailed: false };
}

export function healthRole(state: HealthState): Role {
  return state === "editor" || state === "viewer" ? state : "owner";
}

/** How long the preview's check takes, so that its running state can be seen. */
export const CHECK_MS = 1500;

export function HealthDemo(props: { readonly state: HealthState; readonly now: string; readonly timeZone: string }) {
  const [data, setData] = useState(() => healthSample(props.state, props.now, props.timeZone));
  const checking = data.load === "ok" && data.checking;
  useEffect(() => {
    if (!checking) return undefined;
    const timer = setTimeout(() => setData((current) => current.load !== "ok" ? current
      : props.state === "recheck" ? { ...current, checking: false, checkFailed: true }
      : { ...current, checking: false, facts: { ...current.facts, checkedAt: current.facts.now } }), CHECK_MS);
    return () => clearTimeout(timer);
  }, [checking]);
  return h(HealthPage, { data, role: healthRole(props.state), actions: {
    check: () => setData((current) => current.load !== "ok" ? current
      : { ...current, checking: true, checkFailed: false }),
    reload: () => setData(healthSample("normal", props.now, props.timeZone)),
  } });
}
