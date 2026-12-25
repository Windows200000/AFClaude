// The hours in which AFClaude may start work (design F4), as plain data: per weekday one window of whole
// session windows (D-148, D-030), or none. Mirrors actions.window_set and schedule.check_overlap; 6c swaps the
// preview's data for the API's.

export const DAYS = ["mon", "tue", "wed", "thu", "fri", "sat", "sun"] as const;
export type Day = typeof DAYS[number];

export const DAY_NAMES: Readonly<Record<Day, string>> = {
  mon: "Monday", tue: "Tuesday", wed: "Wednesday", thu: "Thursday", fri: "Friday", sat: "Saturday", sun: "Sunday",
};
export const shortDay = (day: Day): string => DAY_NAMES[day].slice(0, 3);

export const SESSION_MINUTES = 300;
/** The most session windows that fit into one day. */
export const MAX_SESSIONS = 4;
export const STEP = 30;
export const DAY_MINUTES = 1440;
const WEEK_MINUTES = 7 * DAY_MINUTES;

/** A day's row runs from 08:00 to 16:00 of the next day, so midnight is in its middle (D-583). Its times are
 * minutes after the midnight the day begins with: 26 × 60 is 02:00 of the next day, still this day's row. */
export const SCALE_FROM = 8 * 60;
export const SCALE_TO = DAY_MINUTES + 16 * 60;
/** The latest start at which `n` session windows still end within the row. */
export const lastStart = (n: number): number => SCALE_TO - n * SESSION_MINUTES;

export interface DayHours {
  /** Minutes after the row's midnight, on the half hour, from SCALE_FROM to lastStart(n). */
  readonly start: number;
  /** Whole session windows. */
  readonly n: number;
}

export type Week = Readonly<Record<Day, DayHours | null>>;

/** Times of one weekday, in minutes after its midnight; the end may run into the next day. */
export type Span = readonly [number, number];

export const DEFAULT_HOURS: DayHours = { start: 23 * 60, n: 2 };
export const everyDay = (hours: DayHours | null): Week =>
  Object.fromEntries(DAYS.map((day) => [day, hours])) as unknown as Week;
export const DEFAULT_WEEK: Week = everyDay(DEFAULT_HOURS);

export const clock = (minutes: number): string => {
  const m = ((minutes % DAY_MINUTES) + DAY_MINUTES) % DAY_MINUTES;
  return `${String(Math.floor(m / 60)).padStart(2, "0")}:${String(m % 60).padStart(2, "0")}`;
};

export const endOf = (hours: DayHours): number => hours.start + hours.n * SESSION_MINUTES;

export const sameHours = (a: DayHours | null, b: DayHours | null): boolean =>
  a === null || b === null ? a === b : a.start === b.start && a.n === b.n;

/** "23:00 to 09:00"; "02:00 (next day) to 07:00" for one that begins after its row's midnight. */
export const span = (hours: DayHours): string =>
  `${clock(hours.start)}${hours.start >= DAY_MINUTES ? " (next day)" : ""} to ${clock(endOf(hours))}`;

export const nextDay = (day: Day, by = 1): Day => DAYS[(DAYS.indexOf(day) + by + 7) % 7]!;

/** When each session window of a day begins. */
export const sessionStarts = (hours: DayHours): readonly number[] =>
  Array.from({ length: hours.n }, (_, k) => hours.start + k * SESSION_MINUTES);

export type Scope = "day" | "same" | "week";

/** The days a change of `day` reaches: itself, all with the same hours (D-034), or all. */
export function daysFor(week: Week, day: Day, scope: Scope): readonly Day[] {
  if (scope === "day") return [day];
  if (scope === "week") return DAYS;
  return DAYS.filter((other) => sameHours(week[other], week[day]));
}

const overlap = (a: Span, b: Span): number => {
  let total = 0;
  // the week wraps around: Sunday night runs into Monday
  for (const shift of [-WEEK_MINUTES, 0, WEEK_MINUTES]) {
    total += Math.max(0, Math.min(a[1], b[1] + shift) - Math.max(a[0], b[0] + shift));
  }
  return total;
};

const inWeek = (day: Day, [from, to]: Span): Span => {
  const base = DAYS.indexOf(day) * DAY_MINUTES;
  return [base + from, base + to];
};

/** Two days whose windows would run into each other, or null. */
export function clash(week: Week): readonly [Day, Day] | null {
  for (const day of DAYS) {
    const hours = week[day];
    if (hours === null) continue;
    for (const other of DAYS) {
      const next = week[other];
      if (other === day || next === null) continue;
      // named in the order they happen: the other one begins while this one still runs
      if (overlap(inWeek(day, [hours.start, endOf(hours)]), inWeek(other, [next.start, next.start + 1])) > 0) {
        return [day, other];
      }
    }
  }
  return null;
}

export type Changed = { readonly week: Week } | { readonly clash: readonly [Day, Day] };

export function change(week: Week, days: readonly Day[], hours: DayHours | null): Changed {
  const next = { ...week, ...Object.fromEntries(days.map((day) => [day, hours])) } as Week;
  const found = clash(next);
  return found === null ? { week: next } : { clash: found };
}

export type Usual = Readonly<Record<Day, readonly Span[]>>;

/** How long, in minutes, each day's window lies in hours in which its owner usually uses Claude. */
export function busyOverlap(week: Week, usual: Usual, day: Day): number {
  const hours = week[day];
  if (hours === null) return 0;
  const window = inWeek(day, [hours.start, endOf(hours)]);
  return DAYS.reduce((sum, other) => sum
    + usual[other].reduce((part, busy) => part + overlap(window, inWeek(other, busy)), 0), 0);
}

/** 22 or 22³⁰: minutes only when they aren't :00, small and raised (design S6). */
export const short = (minutes: number): string => {
  const [hour, minute] = clock(minutes).split(":") as [string, string];
  return minute === "00" ? hour : `${hour}${[...minute].map((digit) => "⁰¹²³⁴⁵⁶⁷⁸⁹"[Number(digit)]).join("")}`;
};

/** The part of a stretch that is on a row's scale. */
const onScale = (from: number, to: number): readonly Span[] => {
  const [a, b] = [Math.max(from, SCALE_FROM), Math.min(to, SCALE_TO)];
  return b > a ? [[a, b]] : [];
};

export interface Shadow {
  /** The row the hours were set in. */
  readonly day: Day;
  /** The part of each of its session windows that is on this row's scale. */
  readonly pieces: readonly Span[];
}

/** The hours of other rows that fall into a row's scale (D-582): 08:00 to 16:00 is on two rows, and Sunday
 * and Monday are neighbours too. */
export function shadowsOn(week: Week, row: Day): readonly Shadow[] {
  return DAYS.flatMap((day) => {
    const hours = week[day];
    if (day === row || hours === null) return [];
    const offset = (DAYS.indexOf(day) - DAYS.indexOf(row)) * DAY_MINUTES;
    const pieces = [-WEEK_MINUTES, 0, WEEK_MINUTES].flatMap((shift) => sessionStarts(hours).flatMap((start) =>
      onScale(start + offset + shift, start + offset + shift + SESSION_MINUTES)));
    return pieces.length === 0 ? [] : [{ day, pieces }];
  });
}

/** The owner's usual hours on a row's scale: the day's own, and those of the next morning. */
export function usualOn(usual: Usual, row: Day): readonly Span[] {
  return [-1, 0, 1].flatMap((by) => usual[nextDay(row, by)].flatMap(([from, to]) =>
    onScale(from + by * DAY_MINUTES, to + by * DAY_MINUTES)));
}

/** How far a drag from `from` towards `to` gets before two days would run into each other (D-582): half hour
 * by half hour, or session by session, and no further. */
export function stopped(week: Week, days: readonly Day[], from: DayHours, to: DayHours):
  { readonly hours: DayHours; readonly by: readonly [Day, Day] | null } {
  const moves = from.start !== to.start;
  const step = moves ? STEP * Math.sign(to.start - from.start) : Math.sign(to.n - from.n);
  let hours = from;
  while (!sameHours(hours, to)) {
    const next = moves ? { start: hours.start + step, n: hours.n } : { start: hours.start, n: hours.n + step };
    const result = change(week, days, next);
    if ("clash" in result) return { hours, by: result.clash };
    hours = next;
  }
  return { hours, by: null };
}

/** Where each day's pieces stand in its row, as shares of it, for the Settings board's small bars. */
export const bars = (week: Week): readonly (readonly { readonly from: number; readonly to: number }[])[] =>
  DAYS.map((day) => {
    const hours = week[day];
    const share = (minutes: number): number => (minutes - SCALE_FROM) / (SCALE_TO - SCALE_FROM);
    return hours === null ? [] : sessionStarts(hours)
      .map((start) => ({ from: share(start), to: share(start + SESSION_MINUTES) - 0.01 }));
  });

/** A choice the page advises against (D-479): from an hour of it on. */
export const UNADVISED_MINUTES = 60;

/** The weekday and the minute of the day of an instant, in a zone. */
export function wallClock(at: string, timeZone: string): { readonly day: Day; readonly minute: number } {
  const parts = Object.fromEntries(new Intl.DateTimeFormat("en-GB", { timeZone, weekday: "short", hour: "2-digit",
    minute: "2-digit", hourCycle: "h23" }).formatToParts(new Date(at)).map((part) => [part.type, part.value]));
  return { day: (parts["weekday"] ?? "Mon").toLowerCase().slice(0, 3) as Day,
    minute: Number(parts["hour"]) * 60 + Number(parts["minute"]) };
}

export interface Start {
  /** The row the session window was set in, which may be the day before the one it starts on. */
  readonly row: Day;
  /** Days from today. */
  readonly in: number;
  readonly day: Day;
  readonly minute: number;
  /** The end of that session window. */
  readonly until: number;
}

/** The next session window start after `at`, at which AFClaude looks whether to work (D-202); null when
 * every day is off. */
export function nextStart(week: Week, at: string, timeZone: string): Start | null {
  const now = wallClock(at, timeZone);
  const here = DAYS.indexOf(now.day) * DAY_MINUTES + now.minute;
  let best: { ahead: number; start: number; row: Day } | null = null;
  for (const day of DAYS) {
    const hours = week[day];
    if (hours === null) continue;
    for (const minute of sessionStarts(hours)) {
      const start = inWeek(day, [minute, minute])[0];
      const ahead = ((start - here - 1 + 2 * WEEK_MINUTES) % WEEK_MINUTES) + 1;
      if (best === null || ahead < best.ahead) best = { ahead, start, row: day };
    }
  }
  if (best === null) return null;
  const minute = best.start % DAY_MINUTES;
  const days = Math.floor((now.minute + best.ahead) / DAY_MINUTES);
  return { row: best.row, in: days, day: nextDay(now.day, days), minute, until: minute + SESSION_MINUTES };
}

/** "today", "tomorrow" or the weekday. */
export const dayWord = (start: Start): string =>
  start.in === 0 ? "today" : start.in === 1 ? "tomorrow" : DAY_NAMES[start.day];

const NUMBERS = ["no", "one", "two", "three", "four"];

/** "Monday", "Mon, Tue", "Every day"; today is "Tonight" or "Today". */
export function who(days: readonly Day[], today: Day, hours: DayHours | null): string {
  if (days.length === 7) return "Every day";
  if (days.length > 1) return days.map(shortDay).join(", ");
  const day = days[0]!;
  return day !== today ? DAY_NAMES[day]
    : hours !== null && hours.start >= 17 * 60 && hours.start < DAY_MINUTES + SCALE_FROM ? "Tonight" : "Today";
}

export interface Sentence {
  readonly text: string;
  /** Not recommended (D-479): the sentence says why. */
  readonly warn: boolean;
}

/** What the chosen days' hours mean, in one sentence that changes with the finger. */
export function sentence(week: Week, usual: Usual | null, days: readonly Day[], day: Day, today: Day): Sentence {
  if (DAYS.every((other) => week[other] === null)) {
    return { text: "AFClaude only works when you press Run.", warn: false };
  }
  const hours = week[day];
  const name = who(days, today, hours);
  if (hours === null) return { text: `${name}: off. AFClaude doesn't start by itself then.`, warn: false };
  const end = endOf(hours);
  const late = hours.start < DAY_MINUTES ? ""
    : days.length > 1 ? " the next day" : ` on ${DAY_NAMES[nextDay(day)]}`;
  const words = `${name} from ${short(hours.start)}${late}, ${NUMBERS[hours.n]} session${hours.n === 1 ? "" : "s"}`;
  if (usual === null) return { text: `${words}, until ${short(end)}.`, warn: false };
  const busy = days.filter((other) => busyOverlap(week, usual, other) >= UNADVISED_MINUTES);
  if (busy.length > 0) {
    return { warn: true, text: `${words}, until ${short(end)}. Not advised: you usually use Claude then${
      days.length > 1 ? ` (${busy.map(shortDay).join(", ")})` : ""}, so it waits for you and you share the limits.` };
  }
  const morning = usual[nextDay(day)][0];
  const before = end > DAY_MINUTES && morning !== undefined && end - DAY_MINUTES <= morning[0] + UNADVISED_MINUTES;
  return { warn: false, text: `${words}, ${before ? "done before you usually start" : `until ${short(end)}, clear of your usual hours`}.` };
}

export interface Suggestion {
  readonly days: readonly Day[];
  readonly hours: DayHours;
  /** Minutes later (negative: earlier) than now. */
  readonly by: number;
}

/** A small move that takes a window out of the owner's usual hours (D-035), the worst one first; null: none. */
export function suggestion(week: Week, usual: Usual): Suggestion | null {
  const busy = (of: Week, day: Day): number => busyOverlap(of, usual, day);
  const worst = DAYS.filter((day) => busy(week, day) >= UNADVISED_MINUTES)
    .sort((a, b) => busy(week, b) - busy(week, a));
  for (const day of worst) {
    const hours = week[day]!;
    const days = daysFor(week, day, "same").filter((other) => busy(week, other) >= UNADVISED_MINUTES);
    for (let step = 1; step <= 8; step++) {
      for (const by of [-step * STEP, step * STEP]) {
        const start = hours.start + by;
        if (start < SCALE_FROM || start > lastStart(hours.n)) continue;
        const moved = { start, n: hours.n };
        const result = change(week, days, moved);
        if ("week" in result && days.every((other) => busy(result.week, other) < UNADVISED_MINUTES)) {
          return { days, hours: moved, by };
        }
      }
    }
  }
  return null;
}
