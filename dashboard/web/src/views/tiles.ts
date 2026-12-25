// The usage and context tiles (D-426): one value per tile, the state told by colour, everything
// else in the tooltip (D-230, D-249). No charts beyond the two usage lines (D-297). Everyone sees
// the two usage lines and "Holding until"; the other tiles and the figures behind them are the
// owner's (D-298, `HomeData.owner`).
import { h, type ComponentChildren } from "preact";
import { Tooltip } from "../components/tooltip.ts";
import { join, kw, say, type Text } from "../glossary.ts";
import { formatAge, formatDuration, formatFull } from "../format.ts";
import { statusClass, type StatusLevel } from "../theme.ts";
import { WhenText, type Clock } from "./parts.ts";
import type { CacheStatus, ContextStatus, HomeData, HostIssue, HostStatus, Meter, OwnerStatus } from "./types.ts";

const MINUTE_MS = 60_000;
/** The prompt cache is about to run out. */
const CACHE_SOON_MIN = 10;
/** Share of the session a re-read may cost before it is amber, then red. Provisional: the next usage
 * review sets the final limits. */
const REREAD_WARN = 2.5;
const REREAD_ERROR = 4;
/** The host checks run hourly; older results no longer say how the server is now. */
const HOST_STALE_MS = 150 * MINUTE_MS;
/** Usage is read every few minutes; an older reading no longer says what is used now. */
const USAGE_STALE_MS = 30 * MINUTE_MS;

/** Whole minutes the prompt cache still holds; 0 once it has run out. */
export function cacheMinutes(cache: CacheStatus, now: string): number {
  return Math.max(0, Math.ceil((new Date(cache.expiresAt).getTime() - new Date(now).getTime()) / MINUTE_MS));
}

export function rereadLevel(percent: number): StatusLevel {
  if (percent >= REREAD_ERROR) return "error";
  return percent >= REREAD_WARN ? "warn" : "ok";
}

/** Red at the threshold, amber from 5/6 of it (125k of 150k). Whole numbers, so the edge is exact. */
export function contextLevel(context: ContextStatus): StatusLevel {
  if (context.tokens >= context.threshold) return "error";
  return context.tokens * 6 >= context.threshold * 5 ? "warn" : "ok";
}

const kTokens = (tokens: number): string => `${Math.round(tokens / 1000)}k`;
const percentText = (value: number): string => `${value.toFixed(1)}%`;
const isOlder = (at: string, now: string, limitMs: number): boolean =>
  new Date(now).getTime() - new Date(at).getTime() > limitMs;
const lines = (...parts: readonly (Text | null)[]): Text => join(parts, "\n");

interface TileProps {
  /** Left out where the value says it all. */
  readonly caption?: string;
  readonly value: ComponentChildren;
  /** Colours the value; amber and red also edge the tile, unless `quiet`. */
  readonly level?: StatusLevel;
  readonly quiet?: boolean;
  readonly extra?: ComponentChildren;
  /** What it is for, then how it is now. */
  readonly tip: Text;
  readonly className?: string;
}

function Tile(props: TileProps) {
  const { level } = props;
  const edged = props.quiet !== true && (level === "warn" || level === "error");
  return h(Tooltip, {
    text: props.tip,
    className: ["tile", edged ? `tile--${level}` : "", props.className ?? ""].filter((name) => name !== "").join(" "),
    children: [
      props.caption === undefined ? null : h("span", { className: "tile-caption" }, props.caption),
      h("span", { className: level === undefined ? "tile-value" : `tile-value ${statusClass(level)}` }, props.value),
      props.extra ?? null,
    ],
  });
}

/** A usage bar as an SVG rectangle: the CSP allows no style attribute to set a width. */
function UsageTile(props: { readonly caption: string; readonly meter: Meter | null; readonly clock: Clock;
  readonly level: StatusLevel | undefined; readonly readAt: string | null; readonly tip: Text }) {
  const { meter, clock, level, readAt } = props;
  const percent = meter === null ? 0 : Math.max(0, Math.min(100, meter.percent));
  let note: ComponentChildren;
  if (meter === null) note = "no reading";
  else if (readAt !== null && isOlder(readAt, clock.now, USAGE_STALE_MS)) {
    note = h("span", { className: "note-old" }, `read ${formatAge(readAt, clock.now)} ago`);
  } else note = meter.resetsAt === null ? "not started" : ["resets ", h(WhenText, { at: meter.resetsAt, clock })];
  const barClass = level === undefined ? "bar" : `bar bar--${level}`;
  return h(Tile, {
    caption: props.caption,
    value: meter === null ? "?" : `${Math.round(meter.percent)}%`,
    ...(level === undefined ? {} : { level }),
    className: "tile--usage",
    tip: props.tip,
    extra: [
      h("svg", { className: barClass, viewBox: "0 0 100 6", preserveAspectRatio: "none", "aria-hidden": "true" },
        h("rect", { x: "0", y: "0", width: String(percent), height: "6" })),
      h("span", { className: "tile-note" }, note),
    ],
  });
}

/** Amber from 80% (D-436), red at the limit. */
function meterLevel(meter: Meter | null): StatusLevel | undefined {
  if (meter === null || meter.percent < 80) return undefined;
  return meter.percent >= 98 ? "error" : "warn";
}

function Usage(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { data, clock } = props;
  const { usage, owner } = data;
  const read = usage.readAt === null ? "Not read yet." : `Read ${formatAge(usage.readAt, clock.now)} ago.`;
  const resets = (meter: Meter | null, kind: "session" | "week"): Text | null => {
    if (meter === null) return null;
    if (meter.resetsAt === null) return "It starts with the next use.";
    return kind === "week" ? `Weekly usage reset: ${formatFull(meter.resetsAt, clock.timeZone)}.`
      : say`${kw("session", "Session")} end reset: ${formatFull(meter.resetsAt, clock.timeZone)}.`;
  };
  const fill = owner?.fill ?? null;
  const forecast = owner?.forecast ?? null;
  const overWeek = forecast !== null && forecast.weekEnd > forecast.threshold;
  return [
    h(UsageTile, {
      caption: "Session",
      meter: usage.session,
      clock,
      readAt: usage.readAt,
      level: meterLevel(usage.session),
      tip: lines(
        "So you see what is left now. At 100% all work waits.",
        resets(usage.session, "session"),
        fill === null || fill.toFullMs === null || fill.lastRun === null ? null
          : `A fill takes ${formatDuration(fill.toFullMs)}; last one ${fill.lastRun.from}% to ${fill.lastRun.to}%.`,
        fill === null || fill.topUpAt === null ? null
          : `One more go from ${formatFull(fill.topUpAt, clock.timeZone)}.`,
        read,
      ),
    }),
    h(UsageTile, {
      caption: "Week",
      meter: usage.week,
      clock,
      readAt: usage.readAt,
      level: meterLevel(usage.week) ?? (overWeek ? "warn" : undefined),
      tip: lines(
        `Your weekly limit, shared with AFClaude${data.owner === null ? " by the owner" : ""}. Unused is lost.`,
        resets(usage.week, "week"),
        // the forecast is the owner's: anyone else reads only what the bar itself says
        forecast === null ? null : say`AFClaude holds back above ${forecast.threshold}%, to leave you one full ${
          kw("session", "session")}.`,
        forecast === null ? read : `Expected at the end: ~${forecast.weekEnd}%. ${read}`,
      ),
    }),
  ];
}

function Holding(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { data, clock } = props;
  const { holding, paused } = data;
  const expected = data.owner?.expectedStart ?? null;
  let value: ComponentChildren;
  let level: StatusLevel | undefined;
  let tip: Text;
  if (holding.kind === "now") {
    value = "Running";
    level = "ok";
    tip = say`Work is getting done for you: a ${kw("run", "run")} is on.`;
  } else if (holding.kind === "paused") {
    value = "Paused";
    level = "warn";
    // since when and why sit here: the page repeats them only when AFClaude stopped itself
    tip = lines(
      "Nothing new starts while paused, so your usage stays yours.",
      paused === null ? null : `${paused.reason}, since ${formatFull(paused.since, clock.timeZone)}.`,
      data.role === "owner" ? "It stays so until you resume." : "It stays so until it is resumed.",
    );
  } else if (holding.kind === "unknown") {
    value = "?";
    tip = "When work goes on by itself could not be worked out.";
  } else {
    value = h(WhenText, { at: holding.at, clock });
    tip = lines(
      "When work goes on by itself, without using what you need.",
      say`Next start: ${formatFull(holding.at, clock.timeZone)}, if a full ${kw("session", "session")} still fits your weekly limit.`,
      expected === null ? null : `With your usual use: ${formatFull(expected, clock.timeZone)}.`,
    );
  }
  const until = holding.kind === "until" || holding.kind === "unknown";
  return h(Tile, {
    // with no time to show, the one word stands alone in the middle
    ...(until ? { caption: "Holding until" } : {}),
    value,
    ...(level === undefined ? {} : { level }),
    className: until ? "tile--wide" : "tile--wide tile--word",
    tip,
  });
}

function Context(props: { readonly context: ContextStatus | null }) {
  const { context } = props;
  return h(Tile, {
    caption: "Context",
    value: context === null ? "?" : `${context.estimated ? "~" : ""}${kTokens(context.tokens)}`,
    ...(context === null ? {} : { level: contextLevel(context) }),
    tip: context === null ? "How heavy the task-manager's chat has become could not be read." : lines(
      say`So messages stay cheap: the ${kw("context", "context")} of the project's main chat.`,
      `${kTokens(context.tokens)} of ${kTokens(context.threshold)}; then the chat is cleared and goes on from its notes.`,
      `Clearing saves usage above about ${kTokens(context.breakEven)}.`,
    ),
  });
}

function Cache(props: { readonly cache: CacheStatus | null; readonly clock: Clock }) {
  const { cache, clock } = props;
  const left = cache === null ? 0 : cacheMinutes(cache, clock.now);
  let level: StatusLevel | undefined;
  if (cache !== null) level = left === 0 ? "info" : left <= CACHE_SOON_MIN ? "warn" : "ok";
  return h(Tile, {
    caption: "Cache",
    value: cache === null ? "?" : left === 0 ? "cold" : `${left}m`,
    ...(level === undefined ? {} : { level }),
    tip: cache === null ? "Whether the next message is cheap could not be read." : lines(
      say`While warm, a message costs little extra: the ${kw("cache", "cache")}.`,
      left === 0 ? `Cold since ${formatFull(cache.expiresAt, clock.timeZone)}.`
        : `Warm until ${formatFull(cache.expiresAt, clock.timeZone)}.`,
    ),
  });
}

/** What a message costs extra once the cache is cold (D-237). Edged when that is now. */
function Reread(props: { readonly owner: OwnerStatus; readonly clock: Clock }) {
  const { cache, context } = props.owner;
  const cold = cache !== null && cacheMinutes(cache, props.clock.now) === 0;
  return h(Tile, {
    caption: cold ? "Next message" : "Cost after a long break",
    value: cache === null ? "?" : percentText(cache.rereadSession),
    ...(cache === null ? {} : { level: rereadLevel(cache.rereadSession) }),
    quiet: !cold,
    className: "tile--long",
    tip: cache === null ? "What a message costs once the chat is cold could not be read." : lines(
      say`So a break brings no surprise: what the first message ${cold ? "now takes" : "then takes"} extra, as the ${
        kw("cache", "cache")} is cold.`,
      `Once, and about ${cache.rereadWeek.toFixed(2)}% of the week.`,
    ),
  });
}

/** About two lines of names: a hint has to leave the magnifier its room (D-572). */
const NAMES_ROOM = 60;

/** The checks' names, at least one, and how many more there are: none is left out unsaid (D-584). */
function named(issues: readonly HostIssue[]): string {
  const out: string[] = [];
  let length = 0;
  for (const { name } of issues) {
    if (out.length > 0 && length + name.length > NAMES_ROOM) break;
    out.push(name);
    length += name.length + 2;
  }
  const more = issues.length - out.length;
  return `${out.join(", ")}${more === 0 ? "" : ` and ${more} more`}`;
}

function HostChecks(props: { readonly host: HostStatus | null; readonly clock: Clock }) {
  const { host, clock } = props;
  const what = "Warns you early if AFClaude's server is in trouble: the server checks.";
  if (host === null) {
    return h(Tile, { caption: "Server checks", value: "?", tip: lines(what, "No result yet.") });
  }
  const failed = host.issues.filter((issue) => issue.level === "fail");
  const warned = host.issues.filter((issue) => issue.level === "warn");
  const stale = isOlder(host.ranAt, clock.now, HOST_STALE_MS);
  const level: StatusLevel = failed.length > 0 ? "error" : warned.length > 0 || stale ? "warn" : "ok";
  // failures and warnings keep their own colour; "✓" only when there is neither and the result is fresh
  const counts = [
    failed.length === 0 ? null : h("span", { className: "status-error" }, String(failed.length)),
    warned.length === 0 ? null : h("span", { className: "status-warn" }, String(warned.length)),
  ].filter((count) => count !== null);
  return h(Tile, {
    caption: "Server checks",
    value: counts.length > 0 ? h("span", { className: "tile-counts" }, counts) : stale ? "old" : "✓",
    level,
    tip: lines(
      what,
      `${host.total} run ${formatAge(host.ranAt, clock.now)} ago.`,
      host.issues.length === 0 ? "All fine." : null,
      failed.length === 0 ? null : `${failed.length} failing: ${named(failed)}.`,
      warned.length === 0 ? null : `${warned.length} ${warned.length === 1 ? "warning" : "warnings"}: ${named(warned)}.`,
      host.issues.length === 0 ? null : "The Server page says how to fix each.",
    ),
  });
}

/** AFClaude's share of this week's usage as a ring, the rest the owner's. D-297 allows no charts beyond
 * the two usage lines; this one is the owner's exception, so the figures stay in the tooltip and label. */
function Donut(props: { readonly share: number }) {
  const { share } = props;
  // a small gap between the two parts, none when one of them is the whole ring
  const gap = share > 0 && share < 100 ? 2 : 0;
  const arc = (name: string, from: number, size: number) => size === 0 ? null : h("circle", {
    className: name,
    cx: "18",
    cy: "18",
    r: "14",
    pathLength: "100",
    "stroke-dasharray": `${Math.max(size - gap, 0.5)} ${100 - Math.max(size - gap, 0.5)}`,
    "stroke-dashoffset": String(-from),
    transform: "rotate(-90 18 18)",
  });
  return h("svg", { className: "donut", viewBox: "0 0 36 36", role: "img",
    "aria-label": `AFClaude ${share}%, you ${100 - share}%` },
  [arc("donut-afclaude", 0, share), arc("donut-you", share, 100 - share)]);
}

function Split(props: { readonly owner: OwnerStatus }) {
  const { split } = props.owner;
  const total = split === null ? 0 : split.afclaudePoints + split.ownPoints;
  // nothing used yet: there is no share to show
  const share = split === null || total === 0 ? null : Math.round((split.afclaudePoints / total) * 100);
  return h(Tile, {
    caption: "AFClaude / you",
    value: share === null ? "–" : h(Donut, { share }),
    tip: lines(
      "Shows who used your weekly limit, so you see that AFClaude stays out of your way.",
      split === null ? "Not enough readings yet."
        : share === null ? null : `AFClaude ${share}%, you ${100 - share}% so far.`,
      split === null ? null : "Its work and design chats count as its own, all else as yours, other devices included.",
    ),
  });
}

function Review(props: { readonly owner: OwnerStatus; readonly clock: Clock }) {
  const { review } = props.owner;
  const { clock } = props;
  const left = review === null ? 0 : new Date(review.at).getTime() - new Date(clock.now).getTime();
  return h(Tile, {
    caption: "Usage review",
    value: review === null ? "–" : left <= 0 ? "due" : formatDuration(left),
    tip: lines(
      say`Helps AFClaude learn how you use Claude, so it never gets in your way: the ${kw("review", "usage review")}.`,
      review === null ? "None planned." : `${review.label}: ${formatFull(review.at, clock.timeZone)}.`,
    ),
  });
}

export function UsageTiles(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { data, clock } = props;
  const { owner } = data;
  return h("section", { className: "tiles", "aria-label": "Usage" }, [
    h(Usage, { data, clock }),
    h(Holding, { data, clock }),
    ...(owner === null ? [] : [
      h(Context, { context: owner.context }),
      h(Cache, { cache: owner.cache, clock }),
      h(Reread, { owner, clock }),
      h(HostChecks, { host: owner.host, clock }),
      h(Split, { owner }),
      h(Review, { owner, clock }),
    ]),
  ]);
}
