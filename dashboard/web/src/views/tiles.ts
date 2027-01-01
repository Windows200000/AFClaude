// The usage and context tiles (D-426): one value per tile, each an area of paint whose colour tells the
// state (D-672; purple where there is none), everything else in the tooltip (D-230, D-249). No charts beyond the two usage lines (D-297). Everyone sees
// the two usage lines and "Holding until"; the other tiles and the figures behind them are the
// owner's (D-298, `HomeData.owner`).
import { plain } from "../richText.ts";
import { h, type ComponentChildren } from "preact";
import { useLayoutEffect, useRef } from "preact/hooks";
import { seeded } from "../components/marked.ts";
import { Tooltip } from "../components/tooltip.ts";
import { join, kw, say, type Text } from "../glossary.ts";
import { formatAge, formatDuration, formatFull } from "../format.ts";
import type { StatusLevel } from "../theme.ts";
import { WhenText, type Clock } from "./parts.ts";
import type { CacheStatus, HomeData, HostIssue, HostStatus, Meter, OwnerStatus, ProjectChat } from "./types.ts";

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

export function rereadLevel(percent: number, warn = REREAD_WARN, error = REREAD_ERROR): StatusLevel {
  if (percent >= error) return "error";
  return percent >= warn ? "warn" : "ok";
}

/** Against the limits the server takes from the project's usual cost; undefined without them. */
export function freshLevel(percent: number, warn: number | null = null, error: number | null = null): StatusLevel | undefined {
  if (warn === null || error === null) return undefined;
  if (percent >= error) return "error";
  return percent >= warn ? "warn" : "ok";
}

/** Red at the chat's own clearing point, amber from where the server says (D-618). */
export function contextLevel(context: { readonly tokens: number; readonly threshold: number;
  readonly amber: number | null }): StatusLevel {
  if (context.tokens >= context.threshold) return "error";
  return context.amber !== null && context.tokens >= context.amber ? "warn" : "ok";
}

const NO_CHAT = "There is no task-manager chat yet, so there is nothing to measure.";
/** What the colour of a cost after a clear says, in words. */
const freshWords = (level: StatusLevel | undefined): string | null => level === "warn" ? "That is more than usual here."
  : level === "error" ? "That is far more than usual here." : null;
const NO_USUAL = "No colour yet: it takes three clears to know what is usual here.";

const kTokens = (tokens: number): string => `${Math.round(tokens / 1000)}k`;
const percentText = (value: number): string => `${value.toFixed(1)}%`;
const isOlder = (at: string, now: string, limitMs: number): boolean =>
  new Date(now).getTime() - new Date(at).getTime() > limitMs;
const lines = (...parts: readonly (Text | null)[]): Text => join(parts, "\n");

/** A status colour, purple for what has no state, grey for what could not be read. */
type PaintColour = StatusLevel | "purple" | "neutral";

/** How far the edge of the paint wanders inward, and how far apart it may turn, in px. */
const WANDER = 3.5;
const TURN = 30;

/** The outline of the paint in a `w` by `h` tile: a rounded rectangle, every corner its own, whose edge
 * wanders a little inward. The same for the same name and size. */
export function paintOutline(w: number, h: number, name: string): string {
  const random = seeded(name);
  const [a, b, c, d] = [0, 1, 2, 3].map(() => Math.min(11 + random() * 10, h / 2, w / 2)) as [number, number, number, number];
  const points: [number, number][] = [];
  const put = (x: number, y: number, inX: number, inY: number): void => {
    const by = random() * WANDER;
    points.push([x + inX * by, y + inY * by]);
  };
  const side = (x1: number, y1: number, x2: number, y2: number, inX: number, inY: number): void => {
    const parts = Math.max(1, Math.round(Math.hypot(x2 - x1, y2 - y1) / TURN));
    for (let at = 0; at <= parts; at += 1) put(x1 + (x2 - x1) * at / parts, y1 + (y2 - y1) * at / parts, inX, inY);
  };
  // the middle of a corner's arc lies this share of its radius in from both sides
  const bend = 1 - Math.SQRT1_2;
  side(a, 0, w - b, 0, 0, 1);
  put(w - b * bend, b * bend, -0.7, 0.7);
  side(w, b, w, h - c, -1, 0);
  put(w - c * bend, h - c * bend, -0.7, -0.7);
  side(w - c, h, d, h, 0, -1);
  put(d * bend, h - d * bend, 0.7, -0.7);
  side(0, h - d, 0, a, 1, 0);
  put(a * bend, a * bend, 0.7, 0.7);
  // one smooth line through all of them (Catmull-Rom as curves)
  const at = (index: number): [number, number] => points[(index + points.length) % points.length]!;
  const fixed = (value: number): string => value.toFixed(1);
  const curves = points.map((_, index) => {
    const [before, from, to, after] = [at(index - 1), at(index), at(index + 1), at(index + 2)];
    return `C${fixed(from[0] + (to[0] - before[0]) / 6)} ${fixed(from[1] + (to[1] - before[1]) / 6)} ${
      fixed(to[0] - (after[0] - from[0]) / 6)} ${fixed(to[1] - (after[1] - from[1]) / 6)} ${fixed(to[0])} ${fixed(to[1])}`;
  });
  return `M${fixed(at(0)[0])} ${fixed(at(0)[1])}${curves.join("")}Z`;
}

/** The paint a tile is: drawn to the tile's size before it shows, and again when that changes. */
function TilePaint(props: { readonly name: string }) {
  const ref = useRef<SVGSVGElement | null>(null);
  useLayoutEffect(() => {
    const svg = ref.current;
    const path = svg?.firstElementChild;
    const box = svg?.parentElement;
    if (!path || !box) return undefined;
    const draw = (): void => path.setAttribute("d", paintOutline(box.offsetWidth, box.offsetHeight, props.name));
    draw();
    if (typeof ResizeObserver !== "function") return undefined;
    const watch = new ResizeObserver(draw);
    watch.observe(box);
    return () => watch.disconnect();
  }, [props.name]);
  return h("svg", { ref, className: "tile-paint", "aria-hidden": "true" }, h("path", null));
}

interface TileProps {
  /** What it is, the same however its caption reads: its paint's own shape. */
  readonly name: string;
  /** Left out where the value says it all. */
  readonly caption?: string;
  readonly value: ComponentChildren;
  readonly paint: PaintColour;
  readonly extra?: ComponentChildren;
  /** What it is for, then how it is now. */
  readonly tip: Text;
  readonly className?: string;
}

function Tile(props: TileProps) {
  return h(Tooltip, {
    text: props.tip,
    className: ["tile", `tile--${props.paint}`, props.className ?? ""].filter((name) => name !== "").join(" "),
    children: [
      h(TilePaint, { name: props.name }),
      props.caption === undefined ? null : h("span", { className: "tile-caption" }, props.caption),
      h("span", { className: "tile-value" }, props.value),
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
    name: props.caption,
    caption: props.caption,
    value: meter === null ? "?" : `${Math.round(meter.percent)}%`,
    paint: level ?? (meter === null ? "neutral" : "ok"),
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
      paused === null ? null : `${plain(paused.reason)}, since ${formatFull(paused.since, clock.timeZone)}.`,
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
    name: "holding",
    // with no time to show, the one word stands alone in the middle
    ...(until ? { caption: "Holding until" } : {}),
    value,
    paint: level ?? "purple",
    className: until ? "tile--wide" : "tile--wide tile--word",
    tip,
  });
}

function Context(props: { readonly owner: OwnerStatus }) {
  const { context, noChat } = props.owner;
  return h(Tile, {
    name: "context",
    caption: "Context",
    value: context === null ? noChat ? "none" : "?"
      : `${context.estimated ? "~" : ""}${kTokens(context.tokens)}`,
    paint: context === null ? "neutral" : contextLevel(context),
    tip: context === null ? noChat ? NO_CHAT : "How heavy the task-manager's chat has become could not be read." : lines(
      say`So messages stay cheap: the ${kw("context", "context")} of the project's main chat.`,
      `${kTokens(context.tokens)} of ${kTokens(context.threshold)}; then the chat is cleared and goes on from its notes.`,
      `Clearing saves usage above about ${kTokens(context.breakEven)}.`,
    ),
  });
}

function Cache(props: { readonly cache: CacheStatus | null; readonly noChat: boolean; readonly clock: Clock }) {
  const { cache, noChat, clock } = props;
  const left = cache === null ? 0 : cacheMinutes(cache, clock.now);
  let level: StatusLevel | undefined;
  if (cache !== null) level = left === 0 ? "info" : left <= CACHE_SOON_MIN ? "warn" : "ok";
  return h(Tile, {
    name: "cache",
    caption: "Cache",
    value: cache === null ? noChat ? "none" : "?" : left === 0 ? "cold" : `${left}m`,
    paint: level ?? "neutral",
    tip: cache === null ? noChat ? NO_CHAT : "Whether the next message is cheap could not be read." : lines(
      say`While warm, a message costs little extra: the ${kw("cache", "cache")}.`,
      left === 0 ? `Cold since ${formatFull(cache.expiresAt, clock.timeZone)}.`
        : `Warm until ${formatFull(cache.expiresAt, clock.timeZone)}.`,
    ),
  });
}

/** While the chat is warm, what its first message after a clear costs (D-700); once it is cold, what
 * the next message costs extra (D-237). */
function Reread(props: { readonly owner: OwnerStatus; readonly clock: Clock }) {
  const { cache } = props.owner;
  if (cache === null || cacheMinutes(cache, props.clock.now) > 0) return h(Fresh, { cache, noChat: props.owner.noChat === true });
  return h(Tile, {
    name: "reread",
    caption: "Next message",
    value: percentText(cache.rereadSession),
    paint: rereadLevel(cache.rereadSession, cache.rereadAmber, cache.rereadRed),
    className: "tile--long",
    tip: lines(
      say`So a break brings no surprise: what the first message now takes extra, as the ${kw("cache", "cache")} is cold.`,
      `Once, and about ${cache.rereadWeek.toFixed(2)}% of the week.`,
    ),
  });
}

function Fresh(props: { readonly cache: CacheStatus | null; readonly noChat: boolean }) {
  const { cache, noChat } = props;
  // a guess from the cost model is not this project's own cost: no colour
  const level = cache === null || cache.freshEstimated ? undefined
    : freshLevel(cache.freshSession, cache.freshAmber, cache.freshRed);
  return h(Tile, {
    name: "reread",
    caption: "Cost after clear",
    value: cache === null ? noChat ? "none" : "?" : `${cache.freshEstimated ? "~" : ""}${percentText(cache.freshSession)}`,
    paint: level ?? "neutral",
    className: "tile--long",
    tip: cache === null ? noChat ? NO_CHAT : "What a cleared chat costs to start could not be read." : lines(
      "So you know what a clear costs: the first message of the emptied chat.",
      freshWords(level),
      `About ${cache.freshWeek.toFixed(2)}% of the week.`,
      cache.freshEstimated ? "A guess until the first clear." : cache.freshAmber === undefined ? NO_USUAL : null,
    ),
  });
}

/** One project's own three values on its page (D-603, D-608, D-618), as Home's small tiles. */
export function ProjectTiles(props: { readonly chat: ProjectChat }) {
  const { chat } = props;
  const failed = chat.state !== "ok";
  const why = chat.state === "error" ? "Working it out from the project's chat failed, so there is nothing to trust."
    : "There is no current reading of this project's chat.";
  const paint: PaintColour = chat.state === "error" ? "error" : "neutral";
  const { context, threshold, amber, freshSession } = chat;
  const level = freshSession === null ? undefined : freshLevel(freshSession, chat.freshAmber, chat.freshRed);
  return h("section", { className: "tiles", "aria-label": "Its chat" }, [
    h(Tile, {
      name: "context",
      caption: "Context",
      value: failed ? "?" : context === null ? "–" : kTokens(context),
      paint: failed ? paint : context === null || threshold === null ? "neutral"
        : contextLevel({ tokens: context, threshold, amber }),
      tip: lines(
        say`So messages stay cheap: the ${kw("context", "context")} of this project's main chat.`,
        failed ? why : context === null ? "Nothing is measured since its last clear." : null,
      ),
    }),
    h(Tile, {
      name: "point",
      caption: "Clears at",
      value: failed ? "?" : threshold === null ? "–" : kTokens(threshold),
      paint: failed ? paint : "purple",
      tip: lines(
        "So long chats don't get costly: at this size the chat is cleared and goes on from its notes.",
        failed ? why : threshold === null ? "It is set with the first message after the last clear."
          : "It is this project's own, from what its chat starts with.",
      ),
    }),
    h(Tile, {
      name: "reread",
      caption: "Cost after clear",
      value: failed ? "?" : freshSession === null ? "none yet" : percentText(freshSession),
      paint: failed ? paint : level ?? "neutral",
      className: "tile--long",
      tip: lines(
        say`So you know what a clear costs: the first message of the emptied chat, in percent of a ${kw("session", "session")}.`,
        failed ? why : freshSession === null ? "This project's chat was not cleared yet."
          : chat.freshAmber === null ? NO_USUAL : freshWords(level),
      ),
    }),
  ]);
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
    return h(Tile, { name: "checks", caption: "Server checks", value: "?", paint: "neutral", tip: lines(what, "No result yet.") });
  }
  const failed = host.issues.filter((issue) => issue.level === "fail");
  const warned = host.issues.filter((issue) => issue.level === "warn");
  const stale = isOlder(host.ranAt, clock.now, HOST_STALE_MS);
  const level: StatusLevel = failed.length > 0 ? "error" : warned.length > 0 || stale ? "warn" : "ok";
  // each count with its word, as the paint has one colour; "✓" only when there is neither and the result is fresh
  const count = (length: number, word: string) =>
    length === 0 ? null : h("span", null, [String(length), h("small", null, ` ${word}`)]);
  const counts = [count(failed.length, "fail"), count(warned.length, "warn")].filter((one) => one !== null);
  return h(Tile, {
    name: "checks",
    caption: "Server checks",
    value: counts.length > 0 ? h("span", { className: "tile-counts" }, counts) : stale ? "old" : "✓",
    paint: level,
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

/** What a tile with no value shows: "?" when it could not be read, else a dash. */
const unreadMark = (owner: OwnerStatus, part: "split" | "review"): string => owner.unread?.includes(part) ? "?" : "–";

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
    name: "split",
    caption: "AFClaude / you",
    paint: "purple",
    value: share === null ? unreadMark(props.owner, "split") : h(Donut, { share }),
    tip: lines(
      "Shows who used your weekly limit, so you see that AFClaude stays out of your way.",
      split === null ? props.owner.unread?.includes("split") ? "Could not be read." : "Not enough readings yet."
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
    name: "review",
    caption: "Usage review",
    paint: "purple",
    value: review === null ? unreadMark(props.owner, "review") : left <= 0 ? "due" : formatDuration(left),
    tip: lines(
      say`Helps AFClaude learn how you use Claude, so it never gets in your way: the ${kw("review", "usage review")}.`,
      review === null ? props.owner.unread?.includes("review") ? "Could not be read." : "None planned." : `${review.label}: ${formatFull(review.at, clock.timeZone)}.`,
    ),
  });
}

export function UsageTiles(props: { readonly data: HomeData; readonly clock: Clock }) {
  const { data, clock } = props;
  const { owner } = data;
  return h("section", { className: "tiles", "aria-label": "Usage" }, [
    h(Holding, { data, clock }),
    h(Usage, { data, clock }),
    ...(owner === null ? [] : [
      h(Context, { owner }),
      h(Cache, { cache: owner.cache, noChat: owner.noChat === true, clock }),
      h(Reread, { owner, clock }),
      h(HostChecks, { host: owner.host, clock }),
      h(Split, { owner }),
      h(Review, { owner, clock }),
    ]),
  ]);
}
