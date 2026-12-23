// The dashboard's number style (D-230): a day word plus the hour, minutes only when they are not
// :00 (shown as a small superscript by the view), and compact durations (3w, 3d, 2h) with no
// countdowns. Pure functions of an instant, "now" and a time zone, so every view and test can
// pin them.

export interface When {
  /** "today", "tomorrow", "yesterday", a weekday ("Tue") within a week, else "3 Jan". */
  readonly day: string;
  /** Two-digit hour, 00-23. */
  readonly hour: string;
  /** Two-digit minutes, or null on the hour (D-230: they are not shown then). */
  readonly minutes: string | null;
}

const HOUR_MS = 3_600_000;
const DAY_MS = 24 * HOUR_MS;

function partsIn(date: Date, timeZone: string): Readonly<Record<string, string>> {
  const format = new Intl.DateTimeFormat("en-GB", {
    timeZone, year: "numeric", month: "2-digit", day: "2-digit", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  });
  return Object.fromEntries(format.formatToParts(date).map((part) => [part.type, part.value]));
}

/** The calendar day of `date` in `timeZone`, as a day count (so DST never shifts a difference). */
function dayNumber(date: Date, timeZone: string): number {
  const p = partsIn(date, timeZone);
  return Math.round(Date.UTC(Number(p["year"]), Number(p["month"]) - 1, Number(p["day"])) / DAY_MS);
}

export function formatWhen(iso: string, now: string, timeZone: string): When {
  const at = new Date(iso);
  const p = partsIn(at, timeZone);
  const diff = dayNumber(at, timeZone) - dayNumber(new Date(now), timeZone);
  let day: string;
  if (diff === 0) day = "today";
  else if (diff === 1) day = "tomorrow";
  else if (diff === -1) day = "yesterday";
  else if (Math.abs(diff) < 7) day = new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short" }).format(at);
  else day = new Intl.DateTimeFormat("en-GB", { timeZone, day: "numeric", month: "short" }).format(at);
  const minutes = p["minute"] ?? "00";
  return { day, hour: p["hour"] ?? "00", minutes: minutes === "00" ? null : minutes };
}

/** The same instant in full, for tooltips: "Wednesday 23 December, 23:00". */
export function formatFull(iso: string, timeZone: string): string {
  return new Intl.DateTimeFormat("en-GB", {
    timeZone, weekday: "long", day: "numeric", month: "long", hour: "2-digit", minute: "2-digit", hourCycle: "h23",
  }).format(new Date(iso));
}

/** A span as one compact unit (D-230): <1h, 5h, 3d, 3w. */
export function formatDuration(ms: number): string {
  if (ms < HOUR_MS) return "<1h";
  if (ms < DAY_MS) return `${Math.round(ms / HOUR_MS)}h`;
  if (ms < 14 * DAY_MS) return `${Math.round(ms / DAY_MS)}d`;
  return `${Math.round(ms / (7 * DAY_MS))}w`;
}

/** How long ago something happened: "now", "12m", "3h", "2d". */
export function formatAge(iso: string, now: string): string {
  const ms = new Date(now).getTime() - new Date(iso).getTime();
  if (ms < 60_000) return "now";
  if (ms < HOUR_MS) return `${Math.floor(ms / 60_000)}m`;
  if (ms < DAY_MS) return `${Math.floor(ms / HOUR_MS)}h`;
  return `${Math.floor(ms / DAY_MS)}d`;
}

/** A stage's estimate: always marked as estimated ("~3d"), "?" when nothing is known. */
export function formatEta(ms: number | null): string {
  if (ms === null) return "?";
  return ms < HOUR_MS ? "<1h" : `~${formatDuration(ms)}`;
}
