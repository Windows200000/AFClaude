// The Server page's data (F10, F13, design §11): the server AFClaude runs on, the safety copies, going back
// to an earlier moment and moving to another server. The checks themselves live on the Health page.

export type Tier = "daily" | "weekly" | "manual";

export interface Copy {
  readonly id: string;
  readonly at: string;
  readonly tier: Tier;
  readonly bytes: number;
}

export interface Server {
  readonly name: string;
  readonly version: string;
  readonly projectsFolder: string;
  readonly dataFolder: string;
  readonly freeBytes: number;
  readonly copiesBytes: number;
  /** What fails on this server, in plain words; the Health page says more. */
  readonly problems: readonly string[];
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

export interface ServerState {
  readonly server: Server;
  readonly copies: readonly Copy[];
  /** A copy is being made right now. */
  readonly copying: boolean;
  /** Set while the latest attempt failed; `full`: the disk had no room. */
  readonly failed: { readonly at: string; readonly full: boolean } | null;
  /** The earliest moment one can go back to (db_wal_retention_days); null: there is no history yet. */
  readonly historyFrom: string | null;
  readonly move: Move;
  /** Set once AFClaude has moved away: this server is locked (D-379). */
  readonly movedAt: string | null;
  /** The new server fetches these again. */
  readonly repositories: readonly string[];
  readonly claudeVersion: string;
}

/** How many copies show before the rest is folded away. */
export const NEWEST_SHOWN = 3;

export const TIER_WORDS: Readonly<Record<Tier, string>> = { daily: "Daily", weekly: "Weekly", manual: "By hand" };

export function newestCopies(copies: readonly Copy[]): { shown: Copy[]; rest: Copy[] } {
  const sorted = [...copies].sort((a, b) => Date.parse(b.at) - Date.parse(a.at));
  return { shown: sorted.slice(0, NEWEST_SHOWN), rest: sorted.slice(NEWEST_SHOWN) };
}

/** Why the password can't be used, or null. */
export function passwordProblem(password: string, again: string, least: number): string | null {
  if (password.length < least) return `Use at least ${least} characters.`;
  if (password !== again) return "The two passwords differ. Type them again.";
  return null;
}

/** "2026-03-10T14:05": the wall-clock time a time zone shows, as a date and time field takes it. */
export function wallClock(at: string, timeZone: string): string {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone, year: "numeric", month: "2-digit",
    day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(at))
    .map((part) => [part.type, part.value]));
  return `${parts["year"]}-${parts["month"]}-${parts["day"]}T${parts["hour"]}:${parts["minute"]}`;
}

/** The other way round; null for no time. An hour a clock change skips reads as the one after it. */
export function fromWallClock(value: string, timeZone: string): string | null {
  if (!/^\d{4}-\d\d-\d\dT\d\d:\d\d$/.test(value)) return null;
  const asUtc = Date.parse(`${value}:00Z`);
  if (Number.isNaN(asUtc)) return null;
  const offset = (at: number): number => Date.parse(`${wallClock(new Date(at).toISOString(), timeZone)}:00Z`) - at;
  return new Date(asUtc - offset(asUtc - offset(asUtc))).toISOString();
}

/** A moment can be gone back to when the history reaches it and it has passed. */
export function inHistory(at: string | null, from: string | null, now: string): boolean {
  return at !== null && from !== null && Date.parse(at) >= Date.parse(from) && Date.parse(at) <= Date.parse(now);
}

/** The commands run on the server itself, with AFClaude's services stopped (design §11.1, §11.4). */
export const rollbackCommand = (at: string, dryRun: boolean): string =>
  `python3 backup.py rollback --at "${at.replace(/\.\d{3}Z$/, "Z")}"${dryRun ? " --dry-run" : ""}`;
export const UNLOCK_COMMAND = "python3 backup.py unfence --new-server-not-running";
