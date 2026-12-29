// The shapes every page is built from (docs/dashboard_design/16_pages.md, "The shapes", D-512): a project's
// Block, its StepMarks, the status Chip, the PageHead and the grid the blocks stand in. Styles: styles.css,
// section "shapes".
//
//   h(PageHead, { title: "Projects", tip: "...", action: { label: "New", tip: "...", link } })
//   h(Blocks, { kind: "stack" }, projects.map((p) =>
//     h(Block, { key: p.id, project: p, name: p.name, tip: "...", link, num: "2/5", steps })))
//
// A Block is solid in the project's colour (no project: the app's; `tone`: a status colour). `look`:
// "drained" (paused: edge only) or "unchosen" (12% of the colour). The paint fills and drains by itself when
// `look` changes; give `Blocks` `choice` when opening one drains the others, so the paint flows across.
// The whole block is its `link` (or `onOpen`); what is in `buttons` / `beside` lies above it and needs its
// own tooltip (BlockButton has one). `tip` says what the thing is and how it stands (D-466).
// `marked`: leave undefined where nothing can be highlighted; else true or false (D-503).
import { createContext, h, type ComponentChildren } from "preact";
import { useContext } from "preact/hooks";
import { MARKED_HOST, Splatter } from "../components/marked.ts";
import { Tooltip } from "../components/tooltip.ts";
import type { Text } from "../glossary.ts";
import { motionLevel, MS } from "../motion.ts";
import { note } from "./explain.ts";
import { themed } from "./parts.ts";

export interface LinkTo {
  readonly href: string;
  readonly onClick: (event: MouseEvent) => void;
  /** Leads to another site: opens in a new tab. */
  readonly external?: boolean;
}

const NEW_TAB = { target: "_blank", rel: "noopener noreferrer" } as const;

export type StepState = "done" | "finishing" | "doing" | "blocked" | "open";
export interface Step {
  readonly state: StepState;
  /** Named under the bar in a large block on a wide screen. */
  readonly name?: string;
  /** Its subtasks, and how many are done: how far one being worked on is painted (D-638). */
  readonly parts?: { readonly done: number; readonly total: number };
}

export type Tone = "wait" | "error" | "ok" | "warn";
export type Look = "full" | "drained" | "unchosen";

const STEP_WORDS: Readonly<Record<StepState, string>> = {
  done: "done", finishing: "nearly done", doing: "being worked on", blocked: "stuck", open: "not started",
};

const partsWords = ({ state, parts }: Step): string =>
  state !== "doing" || parts === undefined || parts.total === 0 ? "" : ` (${parts.done} of ${parts.total} done)`;

/** The paint in a step being worked on: without a subtask done only a blot, which claims no progress. */
function paint({ parts }: Step) {
  const share = parts === undefined || parts.total === 0 ? 0 : parts.done / parts.total;
  return h("b", { className: share === 0 ? "step-paint step-paint--blot" : "step-paint",
    style: `--share:${Math.round(share * 1000) / 10}%` });
}

/** One bar per step in the colour of its status, never by colour alone: full = done (green) or nearly done
 * (blue), painted as far as its subtasks are done (at least a blot) = being worked on, barred = stuck,
 * edge = not started. `after` stands behind the bars: the
 * count and what comes next. */
export function StepMarks(props: { readonly steps: readonly Step[]; readonly after?: ComponentChildren;
  /** What the pieces are called; a project's are its phases. */
  readonly unit?: string }) {
  const done = props.steps.filter((step) => step.state === "done" || step.state === "finishing").length;
  const label = `${done} of ${props.steps.length} ${props.unit ?? "steps"} done: ${props.steps.map((step, at) =>
    `${step.name ?? `step ${at + 1}`} ${STEP_WORDS[step.state]}${partsWords(step)}`).join(", ")}`;
  return h("span", { className: "steps-row" }, [
    h("span", { key: "bars", className: "steps", role: "img", "aria-label": label },
      props.steps.map((step, at) => h("span", { key: at, className: "step" }, [
        h("i", { className: `step-bar step-bar--${step.state}` }, step.state !== "doing" ? null : paint(step)),
        step.name === undefined ? null : h("span", { className: "step-name" }, step.name),
      ]))),
    props.after === undefined ? null : h("span", { key: "after", className: "steps-after" }, props.after),
  ]);
}

/** The one state that matters now: a solid patch of its status colour with its word. */
export function Chip(props: { readonly tone: Tone | "plain"; readonly tip?: Text;
  readonly children: ComponentChildren }) {
  const attrs = { className: `chip chip--${props.tone}` };
  return props.tip === undefined ? h("span", attrs, props.children)
    : note("span", props.tip, attrs, props.children);
}

/** A button inside a block, in the block's own ink. `on` given: it stays filled while on. */
export function BlockButton(props: { readonly label: string; readonly tip: Text;
  readonly onPress: (event: MouseEvent) => void; readonly on?: boolean; readonly disabled?: boolean;
  /** For a one-off one that leads to a lasting state (Run): whether that state holds. It stays filled with it. */
  readonly lasting?: boolean;
  /** For one that opens something: whether that is open. */
  readonly open?: boolean;
  /** For its paint (flow.ts): a fixed name where the label changes with its state, or the side it comes from. */
  readonly spot?: string; readonly side?: "left" }) {
  return h(Tooltip, { text: props.tip, control: true, children: h("button", {
    type: "button",
    className: props.on === undefined && props.lasting === undefined ? "block-button" : "block-button flow",
    ...(props.lasting === undefined ? {} : { "data-on": props.lasting ? "true" : "false" }),
    ...(props.on === undefined ? {} : { "aria-pressed": props.on ? "true" : "false" }),
    ...(props.open === undefined ? {} : { "aria-expanded": props.open ? "true" : "false" }),
    disabled: props.disabled === true,
    "data-spot": props.spot,
    "data-side": props.side,
    onClick: props.onPress,
  }, props.label) });
}

export interface BlockProps {
  readonly project: { readonly id: string; readonly color: string } | null;
  readonly name: string;
  readonly tip: Text;
  readonly link?: LinkTo;
  /** Instead of a link: the block opens in place; `open` says whether it is. */
  readonly onOpen?: (event: MouseEvent) => void;
  readonly open?: boolean;
  /** A block of no project among projects' ones: its cover pours nothing either. */
  readonly bare?: boolean;
  readonly look?: Look;
  readonly tone?: Tone;
  readonly size?: "plain" | "large";
  readonly marked?: boolean;
  /** The one number, at the right. */
  readonly num?: ComponentChildren;
  /** Beside the number: a Chip, or a word such as "Paused". */
  readonly status?: ComponentChildren;
  /** One line under the name. */
  readonly line?: ComponentChildren;
  readonly steps?: readonly Step[];
  /** Behind the step marks: how many are done, what comes next. */
  readonly stepsAfter?: ComponentChildren;
  /** The bottom row: something at its left, the buttons at its right. */
  readonly foot?: ComponentChildren;
  readonly buttons?: ComponentChildren;
  /** A button in the name's row. */
  readonly beside?: ComponentChildren;
  readonly children?: ComponentChildren;
  readonly className?: string;
}

export function Block(props: BlockProps) {
  const look = props.look ?? "full";
  const marked = props.marked === true;
  const classes = ["block", `block--${look}`, props.size === "large" ? "block--large" : "",
    props.tone === undefined ? "" : `block--${props.tone}`, props.marked === undefined ? "" : MARKED_HOST,
    marked ? "block--marked" : "", "tip-project", props.className ?? ""].filter((name) => name !== "").join(" ");
  const link = props.link;
  const press = props.onOpen ?? (link === undefined ? undefined : (event: MouseEvent) => {
    const block = (event.currentTarget as Element).closest(".block");
    link.onClick(event);
    // only when the page itself goes there, not into a new tab
    if (link.external !== true && event.defaultPrevented && block !== null) openOut(block);
  });
  // one fill (D-674): a project's colour is all that moves, its cover pours nothing over it. The settings'
  // blocks keep theirs (D-617)
  const coverClass = props.project !== null || props.bare === true ? "block-link block-link--bare" : "block-link";
  const cover = press === undefined ? null : h(Tooltip, { text: props.tip, control: true, className: "block-cover",
    children: link !== undefined && props.onOpen === undefined
      ? h("a", { className: coverClass, "aria-label": props.name, href: link.href, onClick: press,
        ...(link.external === true ? NEW_TAB : {}) })
      : h("button", { type: "button", className: coverClass, "aria-label": props.name,
        ...(props.open === undefined ? {} : { "aria-expanded": props.open ? "true" : "false" }), onClick: press }) });
  const attrs = themed(classes, props.tone === undefined ? props.project : null);
  return note("div", props.tip, attrs, [
    // the colour is a layer of its own, so that flow.ts pours it and drains it when the look changes
    h("span", { key: "paint", className: "block-paint flow", "data-on": look === "full" ? "true" : "false",
      "data-spot": props.project?.id ?? props.name, "aria-hidden": "true" }),
    props.marked === undefined ? null
      : h(Splatter, { key: "mark", on: marked, seed: `block ${props.project?.id ?? props.name}` }),
    cover,
    h("span", { key: "head", className: "block-head" }, [
      h("span", { className: "block-name", ...(cover === null ? {} : { "aria-hidden": "true" }) }, props.name),
      props.beside === undefined ? null : h("span", { className: "block-num" }, props.num),
      props.beside === undefined ? null : h("span", { className: "block-space" }),
      props.status === undefined ? null : h("span", { className: "block-status" }, props.status),
      props.beside !== undefined || props.num === undefined ? null
        : h("span", { className: "block-num" }, props.num),
      props.beside === undefined ? null : h("span", { className: "block-buttons" }, props.beside),
    ]),
    props.line === undefined ? null : h("span", { key: "line", className: "block-line" }, props.line),
    props.steps === undefined || props.steps.length === 0 ? null
      : h(StepMarks, { key: "steps", steps: props.steps, after: props.stepsAfter, unit: "phases" }),
    props.foot === undefined && props.buttons === undefined ? null : h("span", { key: "foot", className: "block-foot" }, [
      h("span", { className: "block-foot-text" }, props.foot),
      h("span", { className: "block-buttons" }, props.buttons),
    ]),
    props.children,
  ]);
}

/** The blocks of a list, 10px apart. "stack": one a row, two on a wide screen (a large one spans them).
 * "pairs": two abreast, three on a wide screen (repeating projects). "column": always one a row.
 * `choice`: opening one drains the others, the paint flowing across. */
export function Blocks(props: { readonly kind: "stack" | "pairs" | "column"; readonly choice?: boolean;
  readonly className?: string; readonly children?: ComponentChildren }) {
  return h("div", { className: `blocks blocks--${props.kind}${props.className === undefined ? "" : ` ${props.className}`}`,
    ...(props.choice === true ? { "data-one": "true" } : {}) }, props.children);
}

/** Set by the shell on the pages under Settings: their heading gets "‹ Settings" before it. */
export const SettingsBack = createContext<LinkTo | null>(null);

export interface HeadAction {
  readonly label: string;
  readonly tip: Text;
  readonly onPress?: (event: MouseEvent) => void;
  readonly link?: LinkTo;
  /** Whether what it opens below is open; left out by a button that opens nothing there. */
  readonly open?: boolean;
}

/** A page's heading, its New button beside it (D-507). Draw it on any page: it replaces the shell's plain one.
 * `fallback` is the shell's own. */
export function PageHead(props: { readonly title: string; readonly tip?: Text; readonly action?: HeadAction;
  readonly fallback?: boolean; readonly children?: ComponentChildren }) {
  const back = useContext(SettingsBack);
  const { action } = props;
  return h("div", { className: ["page-head", props.fallback === true ? "page-head--default" : "",
    action === undefined && props.children === undefined ? "page-head--bare" : ""].filter((name) => name !== "")
    .join(" ") }, [
    back === null ? null : h(Tooltip, { text: "Back to all the settings.", control: true, className: "page-back",
      children: h("a", { href: back.href, onClick: back.onClick }, "‹ Settings") }),
    // a plain heading says itself (D-514): a tooltip only where there is something to tell
    h("h1", null, props.tip === undefined ? props.title : h(Tooltip, { text: props.tip, children: props.title })),
    action === undefined ? null : h(Tooltip, { text: action.tip, control: true, children: action.link === undefined
      ? h("button", { type: "button", className: "head-button", onClick: action.onPress,
        ...(action.open === undefined ? {} : { "aria-expanded": action.open ? "true" : "false" }) }, action.label)
      : h("a", { className: "head-button", href: action.link.href, onClick: action.link.onClick,
        ...(action.link.external === true ? NEW_TAB : {}) }, action.label) }),
    props.children,
  ]);
}

/** A page opens out of the block or tile that was pressed (M6): call it with that element right after the
 * move was asked for. The new page is uncovered from the element's box, its colour fading off. Only vivid;
 * the other levels have the page's ordinary arrival. */
export function openOut(from: Element): void {
  if (typeof requestAnimationFrame !== "function" || typeof getComputedStyle !== "function"
    || motionLevel() !== "vivid") return;
  const box = from.getBoundingClientRect();
  // a block's colour is its first layer's liquid; a tile's its own ground
  const paint = from.classList?.contains("block") === true ? from.firstElementChild : null;
  const color = getComputedStyle(paint ?? from, paint === null ? null : "::before").backgroundColor;
  requestAnimationFrame(() => {
    const page = document.querySelector("main.view");
    if (page === null || typeof page.animate !== "function") return;
    const to = page.getBoundingClientRect();
    const inset = [box.top - to.top, to.right - box.right, to.bottom - box.bottom, box.left - to.left]
      .map((side) => `${Math.max(0, Math.round(side))}px`).join(" ");
    page.animate([
      { clipPath: `inset(${inset} round 12px)`, backgroundColor: color },
      { clipPath: "inset(0px 0px 0px 0px round 0px)", backgroundColor: "transparent" },
    ], { duration: MS.pop, easing: "cubic-bezier(0.2, 0.8, 0.25, 1)" });
  });
}
