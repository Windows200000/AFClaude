// Hours (docs/phase6c_plan.md §4.9, §5 S10): views/hours.ts over `hours`. Reading only: every press that would
// write says that it isn't built (phase 7a). The week is in the run hours' own zone (D-446), which the page
// names ("Times in"). The next seven nights and the weekly reset come with the response; the frozen view
// doesn't draw them (D-630).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { HoursResponse } from "../api/types.gen.ts";
import { LoadState } from "../views/loadState.ts";
import { Hours, type HoursActions, type HoursData } from "../views/hours.ts";
import { DAY_NAMES, DAYS, everyDay, type Day, type Usual, type Week } from "../views/hoursModel.ts";
import { useLoaded } from "./load.ts";
import { UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const UNREAD: Readonly<Record<HoursResponse["unread"][number], string>> = {
  usage: "What your usage says now (the last hours, the weekly reset) could not be read.",
  threshold: "The figures behind the share kept for you could not be read.",
  usual: "Your usual hours could not be read.",
};
export const offPage = (item: HoursResponse["off_page"][number]): string =>
  `Also set, but this page can't draw it: ${DAY_NAMES[item.day]} from ${item.start}, ${item.n} session${
    item.n === 1 ? "" : "s"}.`;
export const otherLength = (hours: number): string =>
  `A session is set to ${hours} hours here; this page draws 5, so it leaves the run hours out.`;

const COUNT = ["no", "one", "two", "three", "four", "five", "six", "seven", "eight", "nine"];
const WHY: Readonly<Record<NonNullable<HoursResponse["past"][number]["why"]>, string>> = {
  week_room: "your week had no room for a full session",
  week_full: "your week was already full",
  session: "the session limit was nearly used up",
  you: "you were using Claude",
  usage: "your usage could not be read",
  paused: "it was paused",
};

/** What a day's last night did, in one sentence. */
export function pastWords(night: HoursResponse["past"][number]): string {
  const last = `Last ${DAY_NAMES[night.day]}`;
  if (!night.started) return `${last}: did not start${night.why === null ? "" : `, ${WHY[night.why]}`}.`;
  if (night.steps === null) return `${last}: worked.`;
  const done = night.steps === 0 ? "no step finished"
    : `${COUNT[night.steps] ?? night.steps} step${night.steps === 1 ? "" : "s"}${
      night.projects.length === 0 ? "" : ` of ${night.projects.join(", ")}`} done`;
  return `${last}: worked, ${done}.`;
}

export function figureWords(figures: HoursResponse["figures"]): { readonly session: string; readonly miss: string } {
  const session = figures.full_session_pct === null ? "What a full session costs is not known."
    : `A full session has cost about ${Math.round(figures.full_session_pct)}% of your week lately.`;
  const error = figures.error;
  if (error === null || error.status === "unavailable") {
    return { session, miss: "How far off the forecast is has not been measured." };
  }
  if (error.status === "failed" || error.status === "stale") {
    return { session, miss: "How far off the forecast is has not been measured lately." };
  }
  if (error.status === "insufficient_data" || error.rmse === null) {
    return { session, miss: "There is not enough data yet to say how far off the forecast is." };
  }
  return { session, miss: `The forecast has typically been off by ${Math.round(error.rmse)}% of a week${
    error.status === "preliminary" ? ", from few past weeks so far" : ""}.` };
}

const usualOf = (usual: HoursResponse["usual"]): Usual | null => usual === null ? null
  : Object.fromEntries(DAYS.map((day) => [day, usual[day].map((span) => [span.begin, span.end] as const)])) as
    unknown as Usual;

export function hoursData(read: HoursResponse, now: string, problem: string | null): HoursData {
  const week = { ...everyDay(null), ...read.week } as Week;
  return { now, timeZone: read.zone, week, usual: usualOf(read.usual), paused: read.paused,
    usageModel: read.usage_model, kept: read.kept, lastHours: read.last_hours,
    figures: { kept: read.figures.kept, lastHours: read.figures.last_hours, ...figureWords(read.figures) },
    past: Object.fromEntries(read.past.map((night) => [night.day, pastWords(night)])) as
      Partial<Record<Day, string>>, problem, done: null };
}

/** The lines above the page: what could not be read or drawn. */
export function lines(read: HoursResponse): readonly string[] {
  return [...read.unread.map((part) => UNREAD[part]),
    ...(read.session_hours === 5 || read.off_page.length === 0 ? [] : [otherLength(read.session_hours)]),
    ...read.off_page.map(offPage)];
}

function View(props: { readonly ctx: ScreenContext; readonly read: HoursResponse }) {
  const { ctx, read } = props;
  const [problem, setProblem] = useState<string | null>(null);
  const no = (): void => setProblem(UNBUILT);
  const actions: HoursActions = { set: no, keep: no, zone: no, undo: no, dismiss: () => setProblem(null) };
  return h(Fragment, null, [
    ...lines(read).map((line) => h("p", { key: line, className: "unbuilt", role: "status" }, line)),
    h(Hours, { key: "hours", data: hoursData(read, new Date(ctx.live.now()).toISOString(), problem), actions }),
  ]);
}

function HoursScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => ctx.client.api.hours(null), { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { ctx, read: loaded.value }));
  // the view draws no loading or failed state of its own
  return h(Fragment, null, h("div", { className: "hours" },
    h(LoadState, { load: loaded.load, what: "Your hours", onRetry: reload })));
}

export const screen: Screen | null = HoursScreen;
