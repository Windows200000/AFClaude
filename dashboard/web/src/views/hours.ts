// The Hours page (design F4): the week as one timeline per day, each window made of whole session windows
// with their boundaries visible (D-030). A block is dragged by finger or mouse, moved with the arrow keys,
// or set exactly with the buttons below. Every change can be taken back.
import { h, type ComponentChildren } from "preact";
import { useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { kw, say, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { zones } from "./auth.ts";
import {
  busyOverlap, change, clock, DAY_NAMES, DAYS, daysFor, DEFAULT_WEEK, dayWord, endOf, everyDay, MAX_SESSIONS,
  nextDay, nextStart, sameHours, SESSION_MINUTES, sessionStarts, shortDay, span, STEP, UNADVISED_MINUTES,
  wallClock, type Day, type DayHours, type Scope, type Usual, type Week,
} from "./hoursModel.ts";

export interface HoursData {
  readonly now: string;
  readonly timeZone: string;
  readonly week: Week;
  /** When the owner usually uses Claude, by weekday and hour; null: not known yet. */
  readonly usual: Usual | null;
  readonly paused: boolean;
  /** A change that could not be saved, in plain words with a next step; it stays until dismissed. */
  readonly problem: string | null;
  /** The last thing saved, which can be taken back (D-075). */
  readonly done: string | null;
}

export interface HoursActions {
  set(week: Week, what: string): void;
  zone(timeZone: string): void;
  undo(): void;
  dismiss(): void;
}

/** The hours one day's line shows: from its midnight far enough into the next day for the longest window. */
export const AXIS = 44 * 60;
const TICKS = [0, 6, 12, 18, 24, 30, 36, 42];
/** A pointer that moves less than this is a press, not a drag. */
const DRAG_PX = 6;

const percent = (minutes: number): string => `${(minutes / AXIS) * 100}%`;
const sessions = (n: number): string => `${n} session${n === 1 ? "" : "s"}`;
const hoursOf = (n: number): string => `${(n * SESSION_MINUTES) / 60} h`;

function Choice(props: { readonly on: boolean; readonly label: ComponentChildren; readonly tip: Text;
  readonly className?: string; readonly name?: string; readonly onPress: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: `chip flow ${props.className ?? ""}`.trim(),
      "aria-pressed": props.on ? "true" : "false",
      ...(props.name === undefined ? {} : { "aria-label": props.name }),
      onClick: props.onPress,
    }, props.label),
  });
}

function Button(props: { readonly label: string; readonly tip: Text; readonly quiet?: boolean;
  readonly link?: boolean; readonly disabled?: boolean; readonly name?: string; readonly onClick: () => void }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: props.link === true ? "link-button" : props.quiet === true ? "button button--quiet" : "button",
      disabled: props.disabled === true,
      ...(props.name === undefined ? {} : { "aria-label": props.name }),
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
}

/** The hours a drag of `dx` pixels leads to, snapped to half hours or whole sessions. */
export function dragged(drag: Pick<Drag, "kind" | "width" | "from">, dx: number): DayHours {
  const minutes = (dx / drag.width) * AXIS;
  if (drag.kind === "end") {
    const n = Math.round((drag.from.n * SESSION_MINUTES + minutes) / SESSION_MINUTES);
    return { start: drag.from.start, n: Math.min(MAX_SESSIONS, Math.max(1, n)) };
  }
  const start = Math.round((drag.from.start + minutes) / STEP) * STEP;
  return { start: Math.min(24 * 60 - STEP, Math.max(0, start)), n: drag.from.n };
}

/** What an arrow key does to a day's block: left and right half an hour, up and down a session. */
export function keyed(hours: DayHours, key: string): DayHours | null | undefined {
  if (key === "ArrowLeft") return { ...hours, start: Math.max(0, hours.start - STEP) };
  if (key === "ArrowRight") return { ...hours, start: Math.min(24 * 60 - STEP, hours.start + STEP) };
  if (key === "ArrowUp") return { ...hours, n: Math.min(MAX_SESSIONS, hours.n + 1) };
  if (key === "ArrowDown") return { ...hours, n: Math.max(1, hours.n - 1) };
  if (key === "Delete" || key === "Backspace") return null;
  return undefined;
}

const busyTip = (usual: Usual, day: Day): string => usual[day].length === 0
  ? `On ${DAY_NAMES[day]}s you usually don't use Claude.`
  : `Hatched: when you usually use Claude on a ${DAY_NAMES[day]}, ${
    usual[day].map(([from, to]) => `${clock(from)} to ${clock(to)}`).join(" and ")}.`;

function Row(props: { readonly day: Day; readonly hours: DayHours | null; readonly data: HoursData;
  readonly selected: boolean; readonly reached: boolean; readonly drag: Drag | null;
  readonly onSelect: () => void; readonly onDrag: (drag: Drag | null) => void;
  readonly onDrop: (hours: DayHours | null) => void }) {
  const { day, data, drag } = props;
  const hours = props.hours;
  const line = useRef<HTMLDivElement | null>(null);
  const grab = (kind: Drag["kind"]) => (event: PointerEvent): void => {
    if (hours === null || event.button > 0 || line.current === null) return;
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    props.onSelect();
    props.onDrag({ day, kind, x: event.clientX, width: line.current.getBoundingClientRect().width,
      from: hours, to: hours, moved: false });
  };
  const move = (event: PointerEvent): void => {
    if (drag === null || drag.day !== day) return;
    const dx = event.clientX - drag.x;
    if (!drag.moved && Math.abs(dx) < DRAG_PX) return;
    props.onDrag({ ...drag, moved: true, to: dragged(drag, dx) });
  };
  const drop = (): void => {
    if (drag === null || drag.day !== day) return;
    props.onDrag(null);
    if (drag.moved && !sameHours(drag.from, drag.to)) props.onDrop(drag.to);
  };
  const pointers = { onPointerMove: move, onPointerUp: drop, onPointerCancel: () => props.onDrag(null) };
  const words = hours === null ? "off" : `${clock(hours.start)} – ${clock(endOf(hours))}`;
  return h("li", { className: `hr-row${props.reached ? " hr-row--reached" : ""}${
    drag !== null && drag.moved ? " hr-row--dragging" : ""}` }, [
    h("div", { className: "hr-head" }, [
      h(Choice, { on: props.reached, label: shortDay(day), className: "hr-day",
        name: `${DAY_NAMES[day]}, ${hours === null ? "off" : span(hours)}${props.selected ? ", chosen" : ""}`,
        tip: `Chooses ${DAY_NAMES[day]} to change below. Filled days change along with it.`,
        onPress: props.onSelect }),
      note("span", hours === null ? `On ${DAY_NAMES[day]} AFClaude does not start by itself.`
        : `From ${DAY_NAMES[day]} ${clock(hours.start)} for ${hoursOf(hours.n)}, until ${clock(endOf(hours))}${
          endOf(hours) >= 24 * 60 ? ` on ${DAY_NAMES[nextDay(day)]}` : ""}.`, { className: "hr-words" },
      hours === null ? "off" : [words, h("span", { className: "hr-count" }, ` · ${sessions(hours.n)}`)]),
    ]),
    h("div", { className: "hr-line", ref: line }, [
      ...TICKS.map((hour) => h("span", { key: hour, className: hour === 24 ? "hr-tick hr-tick--midnight" : "hr-tick",
        "aria-hidden": "true", style: { "--at": percent(hour * 60) } })),
      data.usual === null ? null : h(Tooltip, { text: busyTip(data.usual, day), content: true, className: "hr-usual",
        children: data.usual[day].map(([from, to]) => h("span", { key: from, className: "hr-busy",
          "aria-hidden": "true", style: { "--at": percent(from), "--len": percent(to - from) } })) }),
      hours === null ? null : h("div", { className: "hr-block",
        style: { "--at": percent(hours.start), "--len": percent(hours.n * SESSION_MINUTES) } }, [
        h(Tooltip, {
          text: say`When AFClaude may work on ${DAY_NAMES[day]}: each piece is one ${kw("session", "session")} of 5 hours. Drag to move, or use the arrow keys: left and right move it, up and down add or take a piece.`,
          control: true,
          className: "hr-grab",
          children: h("button", {
            type: "button",
            className: "hr-segments",
            role: "slider",
            "aria-label": `Hours on ${DAY_NAMES[day]}`,
            "aria-valuemin": 0,
            "aria-valuemax": 24 * 60 - STEP,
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
          }, sessionStarts(hours).map((start) => h("span", { key: start, className: "hr-segment" }))),
        }),
        h(Tooltip, {
          text: "Drag to make the hours longer or shorter, by whole pieces of 5 hours.",
          control: true,
          className: "hr-end-wrap",
          children: h("button", { type: "button", className: "hr-end", tabIndex: -1,
            "aria-label": `Length on ${DAY_NAMES[day]}`, onPointerDown: grab("end"), ...pointers,
            onClick: props.onSelect }),
        }),
      ]),
    ]),
  ]);
}

/** Above the week: when AFClaude next looks, and what it then does (D-166, D-201, D-477). */
function Next(props: { readonly data: HoursData }) {
  const { data } = props;
  const next = nextStart(data.week, data.now, data.timeZone);
  const title = data.paused ? "Paused" : next === null ? "No hours set"
    : `Holding until ${dayWord(next)} ${clock(next.minute)}`;
  const then = data.paused ? "Nothing new starts until you switch AFClaude on again."
    : next === null ? "Every day is off, so nothing starts in the week. Only the last hours before your week resets are still used."
    : `Then it checks that a full session fits your week. If so, work starts later in that session, early enough to fill it by ${clock(next.until)}.`;
  return h("div", { className: "hr-next" }, [
    h("h2", null, note("span", say`When AFClaude next looks at your usage: ${kw("nextRun", "holding until")}.`, {}, title)),
    note("p", say`It starts only inside your hours, at the start of a ${kw("session", "session")} if your ${kw("week", "week")} has room. A ${kw("run", "run")} still going then carries straight on.`,
      {}, then),
  ]);
}

/** A choice that isn't recommended says so and why, at the field (D-479). */
function Unadvised(props: { readonly data: HoursData; readonly days: readonly Day[] }) {
  const { data } = props;
  if (data.usual === null) return null;
  const usual = data.usual;
  const busy = DAYS.filter((day) => props.days.includes(day)
    && busyOverlap(data.week, usual, day) >= UNADVISED_MINUTES);
  if (busy.length === 0) return null;
  return note("p", "AFClaude gives way to you: while you are active it waits, until you have been quiet for an hour.",
    { className: "hr-warn", role: "status" },
    `Not advised: you usually use Claude in these hours (${busy.map(shortDay).join(", ")}). Work then starts late or not at all, and you share the same limits.`);
}

function Editor(props: { readonly data: HoursData; readonly day: Day; readonly scope: Scope;
  readonly onScope: (scope: Scope) => void; readonly apply: (hours: DayHours | null) => void;
  /** What became of the last change, and its way back: beside the day's name, so nothing moves. */
  readonly status: ComponentChildren }) {
  const { data, day, apply } = props;
  const hours = data.week[day];
  const same = daysFor(data.week, day, "same");
  // "alike" without a day alike is this day alone, and shows as that
  const scope: Scope = props.scope === "same" && same.length === 1 ? "day"
    : props.scope === "same" && same.length === 7 ? "week" : props.scope;
  const days = daysFor(data.week, day, scope);
  const step = (by: number): void => {
    if (hours === null) return;
    apply({ ...hours, start: Math.min(24 * 60 - STEP, Math.max(0, hours.start + by)) });
  };
  return h("section", { className: "hr-editor", "aria-label": `Hours on ${DAY_NAMES[day]}` }, [
    h("div", { className: "hr-title" }, [
      h("h2", null, note("span", "The day chosen in the week above.", {}, DAY_NAMES[day])),
      props.status,
    ]),
    h("div", { className: "chips", role: "group", "aria-label": "Which days change" }, [
      h(Choice, { key: "day", on: scope === "day", label: `Only ${shortDay(day)}`,
        tip: `Changes ${DAY_NAMES[day]} alone. It then has hours of its own.`, onPress: () => props.onScope("day") }),
      h(Choice, { key: "week", on: scope === "week",
        label: "Every day", tip: "Gives all seven days the same hours.", onPress: () => props.onScope("week") }),
      // last: it comes and goes with the day chosen, and nothing may move under a finger for it
      same.length > 1 && same.length < 7 ? h(Choice, { key: "same", on: scope === "same",
        label: `${same.map(shortDay).join(", ")} alike`,
        tip: "Changes all the days that have these same hours, together.", onPress: () => props.onScope("same") })
        : null,
    ]),
    h("div", { className: "chips", role: "group", "data-one": true, "aria-label": "Length" }, [
      h(Choice, { key: 0, on: hours === null, label: "Off",
        tip: "No hours: AFClaude does not start by itself on this day.", onPress: () => apply(null) }),
      ...Array.from({ length: MAX_SESSIONS }, (_, k) => k + 1).map((n) => h(Choice, {
        key: n, on: hours?.n === n, label: `${n} × 5 h`,
        tip: say`Lets AFClaude work for ${hoursOf(n)}: ${sessions(n)} of ${kw("session", "session")} length, one after the other.`,
        onPress: () => apply({ start: hours?.start ?? 23 * 60, n }),
      })),
    ]),
    hours === null ? null : h("div", { className: "hr-start" }, [
      h(Button, { label: "−30 min", quiet: true, name: "Start half an hour earlier", disabled: hours.start === 0,
        tip: "Moves the start half an hour earlier.", onClick: () => step(-STEP) }),
      note("label", "When the hours begin. The end follows from the length.", { className: "hr-time" }, [
        "Starts",
        h("select", { onChange: (event: Event) =>
          apply({ ...hours, start: Number((event.target as HTMLSelectElement).value) }) },
        Array.from({ length: 48 }, (_, k) => k * STEP).map((minute) =>
          h("option", { key: minute, value: String(minute), selected: minute === hours.start }, clock(minute)))),
      ]),
      h(Button, { label: "+30 min", quiet: true, name: "Start half an hour later",
        disabled: hours.start === 24 * 60 - STEP, tip: "Moves the start half an hour later.",
        onClick: () => step(STEP) }),
    ]),
    hours === null ? null : note("p",
      say`Each ${kw("session", "session")} begins fresh, so AFClaude looks at your usage at each of these times.`,
      { className: "hr-sum" },
      `Ends ${clock(endOf(hours))}${endOf(hours) >= 24 * 60 ? ` on ${DAY_NAMES[nextDay(day)]}` : ""}. Looks at ${
        sessionStarts(hours).map(clock).join(", ")}.`),
    h(Unadvised, { data, days }),
  ]);
}

/** Back to the default (D-075): first what it would change, then it is done, and can be undone. */
function Reset(props: { readonly data: HoursData; readonly actions: HoursActions }) {
  const [asked, setAsked] = useState(false);
  const changed = DAYS.filter((day) => !sameHours(props.data.week[day], DEFAULT_WEEK[day]));
  return h("section", { className: "hr-reset" }, [
    note("p", "The default: ten hours at night, every day. It suits work done while you sleep.", {},
      "Default: every day 23:00 to 09:00."),
    !asked ? h(Button, { label: "Back to the default", quiet: true, disabled: changed.length === 0,
      tip: changed.length === 0 ? "Your hours are the default ones already."
        : "Shows what would change, before anything does.", onClick: () => setAsked(true) })
      : h("div", { className: "hr-confirm", role: "group", "aria-label": "Confirm the reset" }, [
        note("p", "What the reset changes. It can be undone.", { className: "hr-warn" },
          `This changes ${changed.map(shortDay).join(", ")} to 23:00 – 09:00.`),
        h("div", { className: "actions" }, [
          h(Button, { label: "Reset", tip: "Sets every day to the default hours.", onClick: () => {
            setAsked(false);
            props.actions.set(everyDay(DEFAULT_WEEK.mon), "Back to the default.");
          } }),
          h(Button, { label: "Cancel", quiet: true, tip: "Changes nothing.", onClick: () => setAsked(false) }),
        ]),
      ]),
  ]);
}

export function Hours(props: { readonly data: HoursData; readonly actions: HoursActions }) {
  const { data, actions } = props;
  const [day, setDay] = useState<Day>(() => wallClock(data.now, data.timeZone).day);
  const [scope, setScope] = useState<Scope>("same");
  const [drag, setDrag] = useState<Drag | null>(null);
  const [refused, setRefused] = useState<string | null>(null);
  // a chosen "alike" that no longer has company is that one day
  const applyTo = (from: Day, hours: DayHours | null): void => {
    const days = daysFor(data.week, from, scope);
    const result = change(data.week, days, hours);
    if ("clash" in result) {
      const [first, second] = result.clash;
      setRefused(`Nothing changed: ${DAY_NAMES[first]}'s hours would run into ${DAY_NAMES[second]}'s. Make one shorter or start it at another time.`);
      return;
    }
    setRefused(null);
    const who = days.length === 7 ? "Every day" : days.map(shortDay).join(", ");
    actions.set(result.week, hours === null ? `${who}: off.` : `${who}: ${span(hours)}.`);
  };
  const reached = daysFor(data.week, day, scope);
  // while a block is dragged, every day that will change shows it
  const shown = (other: Day): DayHours | null => drag !== null && drag.moved
    && daysFor(data.week, drag.day, scope).includes(other) ? drag.to : data.week[other];
  const problem = refused ?? data.problem;
  const status = problem !== null
    ? h("div", { className: "hr-problem", role: "alert" }, [
      note("span", "Why your change is not in force, and what to do.", {}, problem),
      h(Button, { label: "Dismiss", link: true, tip: "Puts this notice away.", onClick: () => {
        setRefused(null);
        actions.dismiss();
      } }),
    ])
    : data.done === null ? null : h("div", { className: "hr-done", role: "status" }, [
      note("span", say`What you just saved, in force now: ${data.done}`, {}, "Saved."),
      h(Button, { label: "Undo", link: true, tip: "Takes it back: the hours are as before.", onClick: actions.undo }),
    ]);
  return h("div", { className: "hours" }, [
    h(Next, { data }),
    h("div", { className: "hr-week" }, [
      h("div", { className: "hr-axis", "aria-hidden": "true" }, TICKS.map((hour) => h("span", {
        key: hour, style: { "--at": percent(hour * 60) } }, String(hour % 24)))),
      h("ul", { className: "hr-rows", "aria-label": "Your week" }, DAYS.map((other) => h(Row, {
        key: other, day: other, hours: shown(other), data, selected: other === day,
        reached: reached.includes(other), drag,
        onSelect: () => setDay(other),
        onDrag: setDrag,
        onDrop: (hours) => applyTo(other, hours),
      }))),
      note("p", "How to read the lines. Each starts at that day's midnight and runs on into the next day.",
        { className: "hr-legend" }, [
          h("span", { className: "hr-key hr-key--work", "aria-hidden": "true" }), "may work ",
          data.usual === null ? null : [h("span", { key: "k", className: "hr-key hr-key--busy", "aria-hidden": "true" }),
            "you usually use Claude"],
        ]),
    ]),
    h(Editor, { data, day, scope, onScope: setScope, apply: (hours) => applyTo(day, hours), status }),
    note("p", say`So nothing is left unused: what is left of your ${kw("week", "week")} is lost at its ${kw("reset", "reset")}.`, { className: "hr-exception" },
      "One exception: in the last hours before your week resets, AFClaude also works outside these hours."),
    h("section", { className: "hr-zone" }, [
      note("label", "The zone your hours are meant in. Changing it keeps the clock times, so work moves with it.",
        { className: "hr-time" }, [
          "Times in",
          h("select", { onChange: (event: Event) => actions.zone((event.target as HTMLSelectElement).value) },
            zones(data.timeZone).map((zone) =>
              h("option", { key: zone, value: zone, selected: zone === data.timeZone }, zone))),
        ]),
    ]),
    h(Reset, { data, actions }),
  ]);
}
