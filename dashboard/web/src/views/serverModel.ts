// The Server page's data (F10, F13, design §11): the server AFClaude runs on and how it stands, the safety
// copies, going back to an earlier moment and moving to another server.
import type { HealthFacts } from "./healthModel.ts";
import type { HostPart } from "./hostPartModel.ts";

export type Tier = "daily" | "weekly" | "manual";

export interface Copy {
  readonly id: string;
  readonly at: string;
  readonly tier: Tier;
  readonly bytes: number;
}

export interface MoveChoices {
  /** The Claude sign-in goes into the file (D-174). */
  readonly login: boolean;
  /** The undo history goes along (D-375). */
  readonly history: boolean;
  /** Typed twice, at least 12 characters (D-381). */
  readonly password: string;
}

export const MOVE_STEPS = [
  "Pausing AFClaude", "Waiting for running chats to save", "Locking this server",
  "Copying everything", "Checking the file",
] as const;

export type Move =
  | { readonly phase: "none" }
  | { readonly phase: "making"; /** Index into MOVE_STEPS. */ readonly step: number }
  | { readonly phase: "ready"; readonly bytes: number; readonly login: boolean; readonly history: boolean };

/** A time nothing was copied (the copies failed), so it can't be gone back to. */
export interface Gap {
  readonly from: string;
  readonly to: string;
}

export interface ServerState {
  readonly facts: HealthFacts;
  readonly host: HostPart;
  /** The checks are running again. */
  readonly checking: boolean;
  /** The last "Check again" did not finish. */
  readonly checkFailed: boolean;
  readonly name: string;
  readonly version: string;
  readonly projectsFolder: string;
  readonly dataFolder: string;
  readonly copies: readonly Copy[];
  /** A copy is being made right now. */
  readonly copying: boolean;
  /** The earliest moment one can go back to (db_wal_retention_days); null: there is no history yet. */
  readonly historyFrom: string | null;
  readonly gaps: readonly Gap[];
  readonly move: Move;
  /** Set once AFClaude has moved away: this server is locked (D-379). */
  readonly movedAt: string | null;
  /** The new server fetches these again. */
  readonly repositories: readonly string[];
  readonly claudeVersion: string;
  /** What can't be told about the moments one can go back to. */
  readonly historyNote?: string;
  /** Other computers with access (D-574); left out: the page has no part for them. */
  readonly computers?: readonly Computer[];
}

export interface Computer {
  readonly id: string;
  readonly name: string;
  readonly lastSeen: string | null;
}

// ---- the bar of copies -------------------------------------------------------
// Positions run from 0 (the oldest copy) to 1 (now). The kept history, where every moment can be gone back
// to, has the right part; the single copies older than it have the left, where the knob rests on a copy.

/** How much of the bar the older copies get, where there are any. */
const OLDER_SHARE = 0.35;
/** One press of an arrow key inside the history. */
export const KEY_STEP_MS = 30 * 60_000;

export interface Bar {
  readonly oldest: number;
  readonly from: number;
  readonly now: number;
  readonly split: number;
  /** The single copies older than the history, oldest first. */
  readonly older: readonly Copy[];
  readonly gaps: readonly { readonly from: number; readonly to: number }[];
}

/** null: there is nothing to go back to. */
export function barOf(copies: readonly Copy[], historyFrom: string | null, gaps: readonly Gap[],
  now: string): Bar | null {
  if (historyFrom === null) return null;
  const from = Date.parse(historyFrom);
  const older = copies.filter((copy) => Date.parse(copy.at) < from).sort((a, b) => Date.parse(a.at) - Date.parse(b.at));
  const first = older[0];
  return { from, now: Date.parse(now), older, split: first === undefined ? 0 : OLDER_SHARE,
    oldest: first === undefined ? from : Date.parse(first.at),
    gaps: gaps.map((gap) => ({ from: Date.parse(gap.from), to: Date.parse(gap.to) })) };
}

export function positionOf(bar: Bar, at: number): number {
  if (at >= bar.from) return bar.split + (1 - bar.split) * Math.min(1, (at - bar.from) / Math.max(1, bar.now - bar.from));
  return bar.split * Math.max(0, (at - bar.oldest) / Math.max(1, bar.from - bar.oldest));
}

/** Out of a gap, to its nearer usable end. */
function usable(bar: Bar, at: number): number {
  const gap = bar.gaps.find((one) => at > one.from && at < one.to);
  if (gap === undefined) return at;
  return gap.to >= bar.now || at - gap.from <= gap.to - at ? gap.from : gap.to;
}

/** The moment at a place of the bar, to the minute. */
export function momentAt(bar: Bar, position: number): number {
  if (position >= 1) return bar.now;
  if (position >= bar.split || bar.older.length === 0) {
    const share = Math.max(0, position - bar.split) / (1 - bar.split);
    return usable(bar, Math.floor((bar.from + share * (bar.now - bar.from)) / 60_000) * 60_000);
  }
  const places = [...bar.older.map((copy) => Date.parse(copy.at)), bar.from];
  const far = (at: number): number => Math.abs(positionOf(bar, at) - position);
  return places.reduce((best, at) => far(at) < far(best) ? at : best);
}

/** One step earlier (-1) or later (1) from a moment: half an hour in the history, a copy before it. */
export function stepFrom(bar: Bar, at: number, way: -1 | 1, times = 1): number {
  let now = at;
  for (let i = 0; i < times; i++) {
    const copies = bar.older.map((copy) => Date.parse(copy.at));
    if (way === -1 && now <= bar.from) now = [...copies].reverse().find((copy) => copy < now) ?? now;
    else if (way === 1 && now < bar.from) now = copies.find((copy) => copy > now) ?? bar.from;
    else {
      const next = Math.min(bar.now, Math.max(bar.from, now + way * KEY_STEP_MS));
      const gap = bar.gaps.find((one) => next > one.from && next < one.to);
      now = gap === undefined ? next : way === 1 ? Math.min(bar.now, gap.to) : gap.from;
    }
  }
  return now;
}

/** The copy the moment is, when it is older than the history: that one is restored as a whole. */
export const copyAt = (bar: Bar, at: number): Copy | null =>
  at >= bar.from ? null : bar.older.find((copy) => Date.parse(copy.at) === at) ?? null;

/** "4 weeks", "7 days", "5 hours". */
export function spanWords(ms: number): string {
  const hours = Math.max(1, Math.round(ms / 3_600_000));
  const [count, unit] = hours < 48 ? [hours, "hour"] : hours < 14 * 24 ? [Math.round(hours / 24), "day"]
    : [Math.round(hours / 168), "week"];
  return `${count} ${unit}${count === 1 ? "" : "s"}`;
}

/** "Tuesday 16" (with the month when it is not the one of `now`), and the clock's two parts. */
export function momentWords(at: number, timeZone: string, now = at): { day: string; hour: string; minutes: string } {
  const read = (moment: number) => Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "long",
    day: "numeric", month: "short", hour: "2-digit", minute: "2-digit", hourCycle: "h23" })
    .formatToParts(new Date(moment)).map((part) => [part.type, part.value]));
  const parts = read(at);
  const month = parts["month"] === read(now)["month"] ? "" : ` ${parts["month"]}`;
  return { day: `${parts["weekday"]} ${parts["day"]}${month}`, hour: parts["hour"]!, minutes: parts["minute"]! };
}

/** Why the password can't be used, or null. */
export function passwordProblem(password: string, again: string, least: number): string | null {
  if (password.length < least) return `Use at least ${least} characters.`;
  if (password !== again) return "The two passwords differ. Type them again.";
  return null;
}

/** The commands run on the server itself, with AFClaude's services stopped (design §11.1, §11.4). */
export const rollbackCommand = (at: string, dryRun: boolean): string =>
  `python3 backup.py rollback --at "${at.replace(/\.\d{3}Z$/, "Z")}"${dryRun ? " --dry-run" : ""}`;
export const restoreCommand = (copy: string): string => `python3 backup.py restore ${copy} --into restored-data`;
export const UNLOCK_COMMAND = "python3 backup.py unfence --new-server-not-running";
