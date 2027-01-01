// The Hours page (docs/dashboard_design/16_pages.md, D-030, D-034, D-539, D-582, D-583): the week as one field, a
// row per day from 08:00 to 16:00 of the next, midnight in the middle, with one solid piece per session, its
// times written in it, the owner's usual hours hatched over it and the other rows' sessions as light shadows.
// Pieces are dragged, by finger or mouse or arrow keys, or their start is typed; the number at a row's end is
// that day's count of sessions. Which days follow is chosen below, and one sentence says what the hours mean.
// Every change can be taken back.
import { h, type ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { zones } from "./auth.ts";
import { UNADVISED } from "./generalModel.ts";
import { visible } from "./visibility.ts";
import {
  change, clock, DAY_MINUTES, DAY_NAMES, DAYS, daysFor, DEFAULT_WEEK, everyDay, lastStart, MAX_SESSIONS, nextDay,
  nextStart, sameHours, SCALE_FROM, SCALE_TO, sentence, SESSION_MINUTES, sessionStarts, shadowsOn, short, shortDay,
  span, STEP, stopped, suggestion, usualOn, wallClock, type Day, type DayHours, type Scope, type Usual, type Week,
} from "./hoursModel.ts";

/** "Automatic" or the reader's own number. */
export type Amount = "auto" | number;

export interface HoursData {
  readonly now: string;
  readonly timeZone: string;
  readonly week: Week;
  /** When the owner usually uses Claude, by weekday and hour; null: not known yet. */
  readonly usual: Usual | null;
  readonly paused: boolean;
  /** How the week is judged (the setting usage_model): the simple rule keeps no share for the owner (D-538). */
  readonly usageModel: string;
  /** Percent of the week kept for the owner, and the hours before the week's reset that are filled anyway. */
  readonly kept: Amount;
  readonly lastHours: Amount;
  /** What Automatic comes to now (null: not known), and the figures it comes from (D-141). */
  readonly figures: { readonly kept: number | null; readonly lastHours: number | null; readonly session: string;
    readonly miss: string };
  /** What happened on a day's last night, in one sentence. */
  readonly past: Partial<Readonly<Record<Day, string>>>;
  /** A change that could not be saved, in plain words with a next step; it stays until dismissed. */
  readonly problem: string | null;
  /** The last thing saved, which can be taken back (D-075). */
  readonly done: string | null;
}

export interface HoursActions {
  set(week: Week, what: string): void;
  keep(key: "kept" | "lastHours", value: Amount): void;
  zone(timeZone: string): void;
  undo(): void;
  dismiss(): void;
}

/** A pointer that moves less than this is a press, not a drag. */
const DRAG_PX = 6;
const DEFAULT_START = DEFAULT_WEEK.mon!.start;
const LENGTH = SCALE_TO - SCALE_FROM;
const at = (minutes: number): string => `${((minutes - SCALE_FROM) / LENGTH) * 100}%`;
const wide = (minutes: number): string => `${(minutes / LENGTH) * 100}%`;
/** The hours written over the field: its ends, and every sixth hour in between. */
const MARKS: readonly number[] = [8, 12, 18, 24, 30, 36, 40].map((hour) => hour * 60);

const hintUp = (): boolean => [...document.querySelectorAll(".tooltip-bubble")]
  .some((bubble) => bubble.getBoundingClientRect().width > 0);

const sessions = (n: number): string => `${n} session${n === 1 ? "" : "s"}`;
const clamp = (value: number, from: number, to: number): number => Math.min(to, Math.max(from, value));

function Button(props: { readonly label: ComponentChildren; readonly tip: Text; readonly className?: string;
  readonly on?: boolean; readonly disabled?: boolean; readonly name?: string; readonly onClick: () => void; readonly spot?: string }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: `${props.className ?? "button button--quiet"}${props.on === undefined ? "" : " flow"}`,
      disabled: props.disabled === true,
      ...(props.on === undefined ? {} : { "aria-pressed": props.on ? "true" : "false" }),
      ...(props.name === undefined ? {} : { "aria-label": props.name }),
      "data-spot": props.spot,
      onClick: props.onClick,
    }, props.label),
  });
}

interface Drag {
  readonly day: Day;
  readonly kind: "move" | "end";
  readonly x: number;
  /** The width of the line in pixels. */
  readonly width: number;
  readonly from: DayHours;
  readonly to: DayHours;
  readonly moved: boolean;
  /** The two days that would run into each other further on: the drag has stopped there. */
  readonly blocked?: readonly [Day, Day] | null;
}

/** A day's hours kept within its row: sessions that would end past it start earlier instead. */
export const fitted = (start: number, n: number): DayHours => ({ start: clamp(start, SCALE_FROM, lastStart(n)), n });

/** The hours a drag of `dx` pixels leads to, snapped to half hours or whole sessions, within the row. */
export function dragged(drag: Pick<Drag, "kind" | "width" | "from">, dx: number): DayHours {
  const minutes = (dx / drag.width) * LENGTH;
  if (drag.kind === "end") {
    const n = Math.round((drag.from.n * SESSION_MINUTES + minutes) / SESSION_MINUTES);
    const room = Math.floor((SCALE_TO - drag.from.start) / SESSION_MINUTES);
    return { start: drag.from.start, n: clamp(n, 1, Math.min(MAX_SESSIONS, room)) };
  }
  return fitted(Math.round((drag.from.start + minutes) / STEP) * STEP, drag.from.n);
}

/** What an arrow key does to a day's pieces: left and right half an hour, up and down a session. */
export function keyed(hours: DayHours, key: string): DayHours | null | undefined {
  if (key === "ArrowLeft") return fitted(hours.start - STEP, hours.n);
  if (key === "ArrowRight") return fitted(hours.start + STEP, hours.n);
  if (key === "ArrowUp") return fitted(hours.start, Math.min(MAX_SESSIONS, hours.n + 1));
  if (key === "ArrowDown") return { ...hours, n: Math.max(1, hours.n - 1) };
  if (key === "Delete" || key === "Backspace") return null;
  return undefined;
}

/** A typed clock time as a start on the row, to the nearest half hour: from 16:00 on it can only mean that day,
 * before 08:00 only the next; in between it is either, and `next` says which. */
export function typedStart(value: string, next: boolean): number | null {
  const match = /^(\d\d):(\d\d)/.exec(value);
  if (match === null) return null;
  const minutes = (Math.round((Number(match[1]) * 60 + Number(match[2])) / STEP) * STEP) % DAY_MINUTES;
  if (minutes < SCALE_FROM) return minutes + DAY_MINUTES;
  return next && minutes < SCALE_TO - DAY_MINUTES ? minutes + DAY_MINUTES : minutes;
}

const busyWords = (usual: Usual | null, day: Day): string => usual === null ? ""
  : usual[day].length === 0 ? ` You usually don't use Claude on ${DAY_NAMES[day]}s.`
    : ` Striped: you usually use Claude ${usual[day].map(([from, to]) => `${short(from)} to ${short(to)}`).join(" and ")}.`;

interface RowProps {
  readonly day: Day;
  readonly hours: DayHours | null;
  readonly data: HoursData;
  /** The week as drawn, with what a finger holds: the shadows move along. */
  readonly week: Week;
  readonly chosen: boolean;
  readonly reached: boolean;
  readonly tonight: boolean;
  readonly drag: Drag | null;
  readonly onSelect: () => void;
  readonly onDrag: (drag: Drag | null) => void;
  readonly onDrop: (hours: DayHours | null) => void;
  readonly onCount: () => void;
  /** A shadow pressed: to the row its hours were set in. */
  readonly onGoTo: (day: Day) => void;
}

function Row(props: RowProps) {
  const { day, data, drag, hours } = props;
  const line = useRef<HTMLDivElement | null>(null);
  const grab = (kind: Drag["kind"]) => (event: PointerEvent): void => {
    if (hours === null || event.button > 0 || line.current === null) return;
    // a mouse would select text on its way; a finger's long hold stays the phone's
    if (event.pointerType === "mouse") event.preventDefault();
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    props.onSelect();
    props.onDrag({ day, kind, x: event.clientX, width: line.current.getBoundingClientRect().width,
      from: hours, to: hours, moved: false });
  };
  const move = (event: PointerEvent): void => {
    if (drag === null || drag.day !== day) return;
    const dx = event.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) < DRAG_PX) return;
    // a finger that holds a hint up is sliding the hint, not the hours (D-520)
    if (!drag.moved && event.pointerType === "touch" && hintUp()) {
      props.onDrag(null);
      return;
    }
    props.onDrag({ ...drag, moved: true, to: dragged(drag, dx) });
  };
  const drop = (): void => {
    if (drag === null || drag.day !== day) return;
    props.onDrag(null);
    if (drag.moved && !sameHours(drag.from, drag.to)) props.onDrop(drag.to);
  };
  const pointers = { onPointerMove: move, onPointerUp: drop, onPointerCancel: () => props.onDrag(null) };
  const hatch = data.usual === null ? [] : usualOn(data.usual, day);
  return h("li", { className: ["hr-row", props.reached ? "hr-row--reached" : "", props.tonight ? "hr-row--tonight" : "",
    drag !== null && drag.moved ? "hr-row--dragging" : ""].filter((name) => name !== "").join(" ") }, [
    h(Button, { label: shortDay(day), className: "hr-day", spot: DAY_NAMES[day], on: props.chosen,
      name: `${DAY_NAMES[day]}${props.chosen ? ", chosen" : ""}`,
      tip: `${props.tonight ? "Today. " : ""}Chooses ${DAY_NAMES[day]} for the buttons below.${busyWords(data.usual, day)}`,
      onClick: props.onSelect }),
    h("div", { className: "hr-line", ref: line }, [
      ...MARKS.slice(1, -1).filter((minute) => minute !== DAY_MINUTES).map((minute) =>
        h("span", { key: `t${minute}`, "aria-hidden": "true", className: "hr-tick", style: { "--at": at(minute) } })),
      ...shadowsOn(props.week, day).map((shadow) => {
        const from = Math.min(...shadow.pieces.map(([begin]) => begin));
        const length = Math.max(...shadow.pieces.map(([, end]) => end)) - from;
        const whose = DAY_NAMES[shadow.day];
        return h("div", { key: `s${shadow.day}`, className: "hr-shadow",
          style: { "--at": at(from), "--len": wide(length) } },
        h(Tooltip, {
          text: `So you see what is taken: a shadow of ${whose}'s hours, ${span(props.week[shadow.day]!)}. Press to go to ${whose}; only there can they be moved.`,
          control: true,
          children: h("button", { type: "button", className: "hr-shade",
            "aria-label": `${whose}'s hours, shown on ${DAY_NAMES[day]}. Press to go to ${whose}.`,
            onClick: () => props.onGoTo(shadow.day) },
          shadow.pieces.map(([begin, end]) => h("span", { key: begin, style: {
            "--at": `${((begin - from) / length) * 100}%`, "--len": `${((end - begin) / length) * 100}%` } }))),
        }));
      }),
      hours === null ? h("span", { key: "off", className: "hr-off" }, "off")
        : h("div", { key: "block", className: "hr-block",
          style: { "--at": at(hours.start), "--len": wide(hours.n * SESSION_MINUTES) } }, [
          h(Tooltip, {
            text: say`When AFClaude may work on ${DAY_NAMES[day]}: each piece is one ${kw("session", "session")} of 5 hours. Drag to move it, or use the arrow keys: left and right move, up and down add or take one.`,
            control: true,
            className: "hr-grab",
            children: h("button", {
              type: "button",
              className: "hr-segments",
              role: "slider",
              "aria-label": `Hours on ${DAY_NAMES[day]}`,
              "data-hours": day,
              "aria-valuemin": SCALE_FROM,
              "aria-valuemax": lastStart(hours.n),
              "aria-valuenow": hours.start,
              "aria-valuetext": `${span(hours)}, ${sessions(hours.n)}`,
              onPointerDown: grab("move"),
              ...pointers,
              onClick: props.onSelect,
              onKeyDown: (event: KeyboardEvent) => {
                const next = keyed(hours, event.key);
                if (next === undefined) return;
                event.preventDefault();
                props.onSelect();
                if (!sameHours(next, hours)) props.onDrop(next);
              },
            }, sessionStarts(hours).map((start, k) => h("span", { key: k, className: "hr-segment" },
              h("span", { className: "hr-times" }, [h("b", null, short(start)),
                h("span", { className: "hr-to" }, short(start + SESSION_MINUTES))])))),
          }),
          h(Tooltip, {
            text: say`Drag to add or take a ${kw("session", "session")}.`,
            control: true,
            className: "hr-end-wrap",
            children: h("button", { type: "button", className: "hr-end", tabIndex: -1,
              "aria-label": `Length on ${DAY_NAMES[day]}`, onPointerDown: grab("end"), ...pointers,
              onClick: props.onSelect }),
          }),
        ]),
      h("span", { key: "midnight", className: "hr-tick hr-tick--midnight", "aria-hidden": "true",
        style: { "--at": at(DAY_MINUTES) } }),
      ...hatch.map(([from, to]) => h("span", { key: `b${from}`, className: "hr-busy", "aria-hidden": "true",
        style: { "--at": at(from), "--len": wide(to - from) } })),
    ]),
    h(Button, { label: String(hours?.n ?? 0), className: "hr-count", spot: DAY_NAMES[day],
      name: `${DAY_NAMES[day]}: ${hours === null ? "off" : sessions(hours.n)}. Press to change.`,
      tip: say`How often AFClaude works on ${DAY_NAMES[day]}, 5 hours each time. A press adds one; after ${String(MAX_SESSIONS)} the day is off.`,
      onClick: props.onCount }),
  ]);
}

/** "Kept for you" and the last hours: Automatic or the reader's number, the figures behind it one opening away. */
function Choice(props: { readonly name: string; readonly unit: string; readonly value: Amount; readonly auto: number | null;
  readonly min: number; readonly max: number; readonly tip: Text; readonly figures: string;
  readonly warn: string | null; readonly onChange: (value: Amount) => void }) {
  const { value, auto } = props;
  const number = value === "auto" ? auto ?? props.min : value;
  const automatic = auto === null ? "not known" : `${auto} ${props.unit}`;
  const step = (by: number): void => props.onChange(clamp(number + by, props.min, props.max));
  return h("section", { className: "hr-amount", "aria-label": props.name }, [
    h("h2", null, note("span", props.tip, {}, props.name)),
    h("div", { className: "hr-amount-row" }, [
      h("div", { className: "hr-seg", role: "group", "data-one": true, "aria-label": props.name }, [
        h(Button, { key: "auto", label: "Automatic", className: "chip", on: value === "auto",
          tip: `AFClaude works it out. Now: ${automatic}.`, onClick: () => props.onChange("auto") }),
        h(Button, { key: "own", label: "My number", className: "chip", on: value !== "auto",
          tip: "You set it, and it stays.", onClick: () => props.onChange(number) }),
      ]),
      value === "auto" ? note("strong", "What AFClaude worked out itself. It follows how you use Claude.", { className: "hr-value" }, automatic)
        : h("div", { className: "hr-stepper" }, [
          h(Button, { label: "−", name: `${props.name}: less`, disabled: number <= props.min, tip: "One less.",
            onClick: () => step(-1) }),
          note("strong", "The value you set. It stays until you change it.", { className: "hr-value" }, `${number} ${props.unit}`),
          h(Button, { label: "+", name: `${props.name}: more`, disabled: number >= props.max, tip: "One more.",
            onClick: () => step(1) }),
        ]),
    ]),
    props.warn === null ? null : h("p", { className: "hr-warn", role: "status" }, `Not advised: ${props.warn}`),
    h("details", { className: "hr-figures" }, [
      h("summary", null, "What it comes from"),
      h("p", null, props.figures),
    ]),
  ]);
}

/** Back to the default (D-075): first what it would change, then it is done, and can be undone. */
function Reset(props: { readonly data: HoursData; readonly actions: HoursActions }) {
  const [asked, setAsked] = useState(false);
  const changed = DAYS.filter((day) => !sameHours(props.data.week[day], DEFAULT_WEEK[day]));
  if (changed.length === 0) return null;
  if (!asked) {
    return h("div", { className: "hr-reset" }, h(Button, { label: "Back to every night 23 to 09",
      tip: "The default hours. It first says which days would change.", onClick: () => setAsked(true) }));
  }
  return h("div", { key: "confirm", className: "hr-reset", "data-part": "", role: "group", "aria-label": "Confirm the reset" }, [
    h("p", { className: "hr-warn" }, `This changes ${changed.map(shortDay).join(", ")} to 23 to 09.`),
    h(Button, { label: "Reset", className: "button", tip: "Sets every day to the default hours.", onClick: () => {
      setAsked(false);
      props.actions.set(everyDay(DEFAULT_WEEK.mon), "Back to the default.");
    } }),
    h(Button, { label: "Cancel", tip: "Changes nothing.", onClick: () => setAsked(false) }),
  ]);
}

export function Hours(props: { readonly data: HoursData; readonly actions: HoursActions }) {
  const { data, actions } = props;
  // before 08:00 it is still the row of the day before
  const wall = wallClock(data.now, data.timeZone);
  const today = wall.minute < SCALE_FROM ? nextDay(wall.day, -1) : wall.day;
  const upcoming = nextStart(data.week, data.now, data.timeZone);
  const tonight = upcoming !== null && (upcoming.row === today || upcoming.row === nextDay(today, -1))
    ? upcoming.row : null;
  const [day, setDay] = useState<Day>(today);
  const [scope, setScope] = useState<Scope>("same");
  const [drag, setDrag] = useState<Drag | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  /** Where a day that was switched off began, so that it comes back there. */
  const starts = useRef<Partial<Record<Day, number>>>({});
  const startOf = (of: Day): number => data.week[of]?.start ?? starts.current[of] ?? DEFAULT_START;

  const save = (week: Week, days: readonly Day[], hours: DayHours | null): void => {
    for (const other of days) {
      const was = data.week[other];
      if (was !== null) starts.current[other] = was.start;
    }
    setRefused(null);
    const name = days.length === 7 ? "Every day" : days.map(shortDay).join(", ");
    actions.set(week, hours === null ? `${name}: off.` : `${name}: ${span(hours)}.`);
  };
  const clashWords = ([first, second]: readonly [Day, Day]): string =>
    `${DAY_NAMES[first]}'s hours would run into ${DAY_NAMES[second]}'s`;
  const applyTo = (from: Day, hours: DayHours | null): void => {
    const days = daysFor(data.week, from, scope);
    const result = change(data.week, days, hours);
    if ("clash" in result) {
      setRefused(`Nothing changed: ${clashWords(result.clash)}. Make one shorter or start it at another time.`);
      return;
    }
    save(result.week, days, hours);
  };
  // one more session; past the most there is room for, the day is off
  const count = (from: Day): void => {
    setDay(from);
    const n = (data.week[from]?.n ?? 0) + 1;
    const days = daysFor(data.week, from, scope);
    const hours = n > MAX_SESSIONS ? null : fitted(startOf(from), n);
    const result = change(data.week, days, hours);
    if (!("clash" in result)) {
      save(result.week, days, hours);
    } else if (data.week[from] !== null) {
      save((change(data.week, days, null) as { week: Week }).week, days, null);
    } else {
      setRefused(`Nothing changed: ${clashWords(result.clash)}.`);
    }
  };

  // while pieces are dragged, every day that will change shows it
  const moving = drag !== null && drag.moved ? drag : null;
  const following = daysFor(data.week, moving?.day ?? day, scope);
  const shown: Week = moving === null ? data.week
    : { ...data.week, ...Object.fromEntries(following.map((other) => [other, moving.to])) };
  // what the finger asks for, held where another day's hours begin
  const hold = (next: Drag | null): void => {
    if (next === null || !next.moved) {
      setDrag(next);
      return;
    }
    const { hours: to, by } = stopped(data.week, daysFor(data.week, next.day, scope), next.from, next.to);
    setDrag({ ...next, to, blocked: by });
  };
  const said = moving !== null && moving.blocked
    ? { warn: true, text: `Stops here: ${clashWords(moving.blocked)}.` }
    : sentence(shown, data.usual, following, moving?.day ?? day, today);
  const better = data.usual === null || moving !== null ? null : suggestion(data.week, data.usual);
  const hours = data.week[day];
  const same = daysFor(data.week, day, "same").length;
  const scoped: Scope = scope === "same" && same === 1 ? "day" : scope === "same" && same === 7 ? "week" : scope;
  const shift = (by: number): void => {
    if (hours !== null) applyTo(day, fitted(hours.start + by, hours.n));
  };
  const resize = (by: number): void => {
    const n = (hours?.n ?? 0) + by;
    applyTo(day, n === 0 ? null : fitted(startOf(day), n));
  };
  const late = hours !== null && hours.start >= DAY_MINUTES;
  // a time between 08:00 and 16:00 is on the row twice
  const either = hours !== null && hours.start % DAY_MINUTES >= SCALE_FROM
    && hours.start % DAY_MINUTES < SCALE_TO - DAY_MINUTES;
  const type = (value: string, next: boolean): void => {
    const start = typedStart(value, next);
    if (start === null || hours === null || start === hours.start) return;
    if (start > lastStart(hours.n)) {
      setRefused(`Nothing changed: with ${sessions(hours.n)} the latest start is ${clock(lastStart(hours.n))}${
        lastStart(hours.n) >= DAY_MINUTES ? " the next day" : ""}.`);
      return;
    }
    applyTo(day, { start, n: hours.n });
  };
  const problem = refused ?? data.problem;
  const lastOff = UNADVISED.find((rule) => rule.key === "last_mile_hours")!;

  return h("div", { className: "hours" }, [
    data.paused ? h("p", { className: "hr-warn" }, "AFClaude is paused: nothing new starts until you switch it on.") : null,
    h("div", { className: moving === null ? "hr-field" : "hr-field hr-field--dragging" }, [
      h("div", { className: "hr-axis", "aria-hidden": "true" }, h("span", { className: "hr-axis-line" }, [
        h("span", { key: "own", className: "hr-axis-own" }, "that day"),
        h("span", { key: "next", className: "hr-axis-next" }, "next day"),
        ...MARKS.map((minute) => h("span", { key: minute, style: { "--at": at(minute) },
          className: minute === DAY_MINUTES ? "hr-axis-midnight" : "hr-axis-hour" }, String((minute / 60) % 24))),
      ])),
      h("ul", { className: "hr-rows", "aria-label": "Your week" }, DAYS.map((other) => h(Row, {
        key: other, day: other, hours: shown[other], data, week: shown, chosen: other === day,
        reached: following.includes(other), tonight: other === tonight, drag,
        onSelect: () => setDay(other),
        onDrag: hold,
        onGoTo: (to) => {
          setDay(to);
          document.querySelector<HTMLElement>(`[data-hours="${to}"]`)?.focus();
        },
        onDrop: (next) => applyTo(other, next),
        onCount: () => count(other),
      }))),
    ]),
    h("p", { className: said.warn ? "hr-say hr-say--warn" : "hr-say", "aria-live": "polite" }, said.text),
    // its room is kept: nothing below moves when a change is saved
    h("div", { className: "hr-status" }, problem !== null
      ? h("div", { className: "hr-problem", role: "alert", "data-part": "" }, [
        h("span", {}, problem),
        h(Button, { label: "Dismiss", className: "link-button", tip: "Puts this notice away.", onClick: () => {
          setRefused(null);
          actions.dismiss();
        } }),
      ])
      : data.done === null ? null : h("div", { className: "hr-done", role: "status" }, [
        note("span", say`What you just saved, in force now: ${data.done}`, {}, "Saved."),
        h(Button, { label: "Undo", className: "link-button", tip: "Takes it back: the hours are as before.",
          onClick: actions.undo }),
      ])),
    h("div", { className: "hr-seg hr-scope", role: "group", "data-one": true, "aria-label": "Which days change" }, [
      h(Button, { key: "day", label: "This day", className: "chip", on: scoped === "day",
        tip: `Changes ${DAY_NAMES[day]} alone. It then has hours of its own.`, onClick: () => setScope("day") }),
      h(Button, { key: "same", label: "Same days", className: "chip", on: scoped === "same", disabled: same === 1,
        tip: same === 1 ? `No other day has the same hours as ${DAY_NAMES[day]}.`
          : "Changes all the days that have these same hours, together.", onClick: () => setScope("same") }),
      h(Button, { key: "week", label: "All week", className: "chip", on: scoped === "week",
        tip: "Whatever you change now, all seven days get it.", onClick: () => setScope("week") }),
    ]),
    h("div", { className: "hr-moves", role: "group", "aria-label": `Hours on ${DAY_NAMES[day]}` }, [
      h(Button, { label: "Earlier", disabled: hours === null || hours.start === SCALE_FROM,
        tip: "Moves the start half an hour earlier.", onClick: () => shift(-STEP) }),
      h(Button, { label: "Later", disabled: hours === null || hours.start === lastStart(hours.n),
        tip: "Moves the start half an hour later.", onClick: () => shift(STEP) }),
      h(Button, { label: "− session", disabled: hours === null, tip: say`One ${kw("session", "session")} fewer; with none the day is off.`,
        onClick: () => resize(-1) }),
      h(Button, { label: "+ session", disabled: hours?.n === MAX_SESSIONS, tip: say`One ${kw("session", "session")} more: 5 hours longer.`,
        onClick: () => resize(1) }),
    ]),
    hours === null ? null : h("div", { className: "hr-typed" }, [
      note("label", "The start of the day chosen above, typed. It goes to the nearest half hour.",
        { className: "hr-time" }, [
          "Starts at",
          h("input", { type: "time", step: STEP * 60, value: clock(hours.start),
            onChange: (event: Event) => type((event.target as HTMLInputElement).value, late) }),
        ]),
      !either ? null : h("div", { className: "hr-seg", role: "group", "data-one": true, "aria-label": "On which day" }, [
        h(Button, { key: "own", label: shortDay(day), className: "chip", spot: "that day", on: !late,
          tip: `Starts on ${DAY_NAMES[day]} itself.`, onClick: () => type(clock(hours.start), false) }),
        h(Button, { key: "next", label: shortDay(nextDay(day)), className: "chip", spot: "next day", on: late,
          tip: `Starts on ${DAY_NAMES[nextDay(day)]}, still as part of ${DAY_NAMES[day]}'s hours.`,
          onClick: () => type(clock(hours.start), true) }),
      ]),
    ]),
    better === null ? null : h(Button, { className: "hr-better", spot: "better",
      label: `Start ${better.days.map(shortDay).join(", ")} at ${short(better.hours.start)} instead: clear of your usual hours`,
      tip: say`You are usually active in these hours, and you share the same limits. Moves the start ${String(Math.abs(better.by))} minutes ${better.by < 0 ? "earlier" : "later"}; it can be undone.`,
      onClick: () => {
        const result = change(data.week, better.days, better.hours);
        if ("week" in result) save(result.week, better.days, better.hours);
      } }),
    data.past[day] === undefined ? null : h("p", { className: "hr-past" }, data.past[day]),
    !visible("reserve_threshold", { usage_model: data.usageModel }) ? null
      : h(Choice, { key: "kept", name: "Kept for you", unit: "%", value: data.kept, auto: data.figures.kept, min: 1, max: 50,
      tip: "How much of your weekly limit AFClaude leaves you: work starts only if this much is expected to stay free.",
      figures: `Automatic keeps room for one more full session. ${data.figures.session} ${data.figures.miss}`,
      warn: null, onChange: (value) => actions.keep("kept", value) }),
    h(Choice, { key: "last", name: "Last hours before the weekly usage reset", unit: "h", value: data.lastHours,
      auto: data.figures.lastHours, min: 0, max: 168,
      tip: "So nothing is lost: this long before your weekly usage reset, AFClaude fills what is left, also outside your hours. 0 is off.",
      figures: `Automatic takes what it needs to use up the rest, at most two sessions. ${data.figures.session}`,
      warn: data.lastHours !== "auto" && lastOff.test(data.lastHours, {}) ? lastOff.why : null,
      onChange: (value) => actions.keep("lastHours", value) }),
    h("section", { className: "hr-zone" }, [
      note("label", "The zone your hours are meant in. Changing it keeps the clock times, so work moves with it.",
        { className: "hr-time" }, [
          "Times in",
          h("select", { onChange: (event: Event) => {
          const select = event.target as HTMLSelectElement;
          const chosen = select.value;
          // it shows what is saved: a change that isn't taken must not stay on screen
          select.value = data.timeZone;
          actions.zone(chosen);
        } },
            zones(data.timeZone).map((zone) =>
              h("option", { key: zone, value: zone, selected: zone === data.timeZone }, zone))),
        ]),
    ]),
    h(Reset, { data, actions }),
  ]);
}
