// The postbox at the top right (D-634): what other users decided or answered, until this reader swipes each
// entry away. The list opens where its button stands. What an entry's reader may see is the server's matter;
// here it only shows and puts away.
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { Icon } from "../components/icons.ts";
import { Tooltip } from "../components/tooltip.ts";
import { LONG_PRESS_MS } from "../components/tipControl.ts";
import { formatAge, formatFull } from "../format.ts";
import { kw, say } from "../glossary.ts";
import { putAway } from "../leave.ts";
import { motionLevel } from "../motion.ts";
import { href } from "../router.ts";
import { Words } from "./decisionEntry.ts";
import { keyOf } from "./decisionModel.ts";
import { note } from "./explain.ts";
import { ProjectTag, themed, type Clock } from "./parts.ts";
import type { LinkProps } from "./projects.ts";
import type { PostEntry } from "./types.ts";

export interface PostboxProps {
  /** Newest first. */
  readonly entries: readonly PostEntry[];
  readonly projects: readonly { readonly id: string; readonly name: string; readonly color: string;
    readonly highlighted?: boolean }[];
  readonly clock: Clock;
  readonly link: (path: string) => LinkProps;
  /** Swiped away, for this reader alone. */
  readonly onDismiss: (id: string) => void;
  /** Said where "Nothing new" would stand: still reading, or something failed (D-235). */
  readonly line?: string;
}

/** A pointer that moved less than this is still a press. */
export const SWIPE_PX = 10;
/** So far across its own width, or so fast, an entry goes; else it springs back. */
const GONE_SHARE = 0.35;
const FLICK_PX = 40;
const FLICK_PX_MS = 0.5;

/** What a pointer that is down has turned out to be. "other": the page's scroll, a text selection or the
 * hint's gesture, and it stays that until lifted. */
export function gesture(dx: number, dy: number, heldMs: number, pointer: string): "wait" | "swipe" | "other" {
  if (Math.hypot(dx, dy) < SWIPE_PX) return "wait";
  // a finger held still before it moves selects text or reads a hint (D-463)
  if (pointer !== "mouse" && heldMs >= LONG_PRESS_MS) return "other";
  return Math.abs(dx) > Math.abs(dy) * 1.5 ? "swipe" : "other";
}

export function goes(dx: number, width: number, ms: number): boolean {
  const far = Math.abs(dx);
  return far > width * GONE_SHARE || (far > FLICK_PX && far / Math.max(ms, 1) > FLICK_PX_MS);
}

const DID: Readonly<Record<PostEntry["what"], string>> = {
  decided: "added a decision",
  changed: "changed a decision",
  undone: "took back a change to a decision",
  answered: "answered a question",
};

/** Where an entry leads: the decision's project on Decisions; an answered question is on Home. */
export const entryPath = (entry: PostEntry): string =>
  entry.what === "answered" ? href("inbox") : `${href("decisions")}/${keyOf(entry.project)}`;

const labelOf = (entry: PostEntry): string => `Entry from ${entry.who}`;

interface Swipe {
  readonly pointer: number;
  readonly type: string;
  readonly x: number;
  readonly y: number;
  readonly at: number;
  what: "wait" | "swipe" | "other";
}

/** The click a drag ends in is not one: eaten before anything on the page hears it. */
function eatClick(): void {
  const eat = (event: Event): void => {
    event.preventDefault();
    event.stopPropagation();
  };
  window.addEventListener("click", eat, true);
  setTimeout(() => window.removeEventListener("click", eat, true), 0);
}

function selecting(element: Element): boolean {
  const selection = window.getSelection?.();
  return selection !== null && selection !== undefined && !selection.isCollapsed
    && selection.containsNode(element, true);
}

function Entry(props: { readonly entry: PostEntry; readonly postbox: PostboxProps; readonly onOpen: () => void;
  readonly onKeyDismiss: (id: string) => void }) {
  const { entry, postbox } = props;
  const { link, clock } = postbox;
  const swipe = useRef<Swipe | null>(null);
  const item = useRef<HTMLLIElement | null>(null);
  const project = postbox.projects.find((item) => item.id === entry.project) ?? null;

  const leave = (element: HTMLElement, way: number): void => {
    // only a real browser has anything to paint
    if (typeof getComputedStyle === "function") {
      const box = element.getBoundingClientRect();
      const style = getComputedStyle(element);
      putAway(element, { label: labelOf(entry), slide: way * box.width,
        // in its project's colour (D-452); the paint comes from the side it left and drains on ahead of it
        ink: style.getPropertyValue("--edge").trim() || style.getPropertyValue("--accent").trim(),
        from: { left: way > 0 ? box.left : box.left + box.width, top: box.top + box.height / 2,
          width: 0, height: 0 } });
    }
    postbox.onDismiss(entry.id);
  };
  const settle = (element: HTMLElement): void => {
    element.style.transition = motionLevel() === "off" ? "" : "transform 0.18s ease-out";
    element.style.transform = "";
    element.removeAttribute("data-swiping");
  };
  const down = (event: PointerEvent): void => {
    if (event.button > 0 || !event.isPrimary) return;
    swipe.current = { pointer: event.pointerId, type: event.pointerType, x: event.clientX, y: event.clientY,
      at: event.timeStamp, what: "wait" };
  };
  const move = (event: PointerEvent): void => {
    const now = swipe.current;
    if (now === null || now.pointer !== event.pointerId) return;
    const element = event.currentTarget as HTMLElement;
    const dx = event.clientX - now.x;
    if (now.what === "wait") {
      // a mouse that only passes over is not down
      if (now.type === "mouse" && event.buttons === 0) {
        swipe.current = null;
        return;
      }
      now.what = gesture(dx, event.clientY - now.y, event.timeStamp - now.at, now.type);
      // an open hint follows the finger from thing to thing (D-520), and selected text stays selected
      if (now.what === "swipe" && now.type !== "mouse"
        && (document.querySelector('[data-tooltip-open="true"]') !== null || selecting(element))) now.what = "other";
      if (now.what !== "swipe") return;
      element.setPointerCapture?.(event.pointerId);
      window.getSelection?.()?.removeAllRanges();
      element.setAttribute("data-swiping", "");
      element.style.transition = "";
    }
    if (now.what !== "swipe") return;
    event.preventDefault();
    element.style.transform = `translateX(${dx}px)`;
  };
  const up = (event: PointerEvent): void => {
    const now = swipe.current;
    if (now === null || now.pointer !== event.pointerId) return;
    swipe.current = null;
    if (now.what !== "swipe") return;
    const element = event.currentTarget as HTMLElement;
    const dx = event.clientX - now.x;
    eatClick();
    if (goes(dx, element.getBoundingClientRect().width, event.timeStamp - now.at)) leave(element, Math.sign(dx));
    else settle(element);
  };
  const cancel = (event: PointerEvent): void => {
    if (swipe.current?.pointer !== event.pointerId) return;
    swipe.current = null;
    settle(event.currentTarget as HTMLElement);
  };
  const byKey = (): void => {
    if (item.current === null) return;
    props.onKeyDismiss(entry.id);
    leave(item.current, 1);
  };
  const opens = link(entryPath(entry));

  return h("li", { ...themed("postbox-entry", project), ref: item, "data-part": "", "data-post": entry.id,
    onPointerDown: down, onPointerMove: move, onPointerUp: up, onPointerCancel: cancel,
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key !== "Delete") return;
      event.preventDefault();
      byKey();
    } }, [
    h(Tooltip, {
      text: say`${entry.who} ${DID[entry.what]}. Press to go to it. Swipe it aside, or press Delete, once you have seen it: that is for you alone.`,
      control: true,
      className: "postbox-open",
      children: h("a", { className: "postbox-link", draggable: false, "aria-keyshortcuts": "Delete",
        href: opens.href, onClick: (event: MouseEvent) => {
          opens.onClick(event);
          if (event.defaultPrevented) props.onOpen();
        } }, [
        h("span", { className: "postbox-head" }, [
          h("strong", null, entry.who),
          h("span", null, DID[entry.what]),
          h("span", { className: "spacer" }),
          h("time", { className: "age", dateTime: entry.at, title: formatFull(entry.at, clock.timeZone) },
            formatAge(entry.at, clock.now)),
        ]),
        project === null ? h("span", themed("tag tag--project", null), "All projects")
          : h(ProjectTag, { project }),
        h("span", { className: "postbox-title" }, entry.title),
        entry.change === undefined ? null : h(Words, { text: entry.change.before, next: entry.change.after }),
        entry.answer === undefined ? null : h("span", { className: "postbox-answer" }, entry.answer),
      ]),
    }),
    // for a screen reader and the keyboard, which can't swipe; shows while it has the focus
    h(Tooltip, {
      text: "Puts this entry away, for you alone. The decision or answer itself stays.",
      control: true,
      className: "postbox-put-wrap",
      children: h("button", { type: "button", className: "link-button postbox-put",
        "aria-label": `Dismiss: ${entry.title}`,
        onClick: byKey }, "Dismiss"),
    }),
  ]);
}

export function Postbox(props: { readonly postbox: PostboxProps | undefined }) {
  const { postbox } = props;
  const entries = postbox?.entries ?? [];
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  const id = useId();
  /** After an entry went by a key: the place whose entry takes the focus. */
  const next = useRef<number | null>(null);
  /** The postbox's own button: the first one in here. */
  const button = (): HTMLElement | undefined => root.current?.querySelectorAll<HTMLElement>("button")[0];

  useEffect(() => {
    if (!open) return undefined;
    const outside = (event: Event): void => {
      if (!root.current?.contains(event.target as Node)) setOpen(false);
    };
    document.addEventListener("pointerdown", outside, true);
    return () => document.removeEventListener("pointerdown", outside, true);
  }, [open]);
  useLayoutEffect(() => {
    const at = next.current;
    if (at === null) return;
    next.current = null;
    // not those of an entry on its way out
    const links = [...root.current?.querySelectorAll<HTMLElement>("a") ?? []]
      .filter((link) => link.closest?.("[data-leaving]") === undefined || link.closest("[data-leaving]") === null);
    (links[Math.min(at, links.length - 1)] ?? button())?.focus();
  }, [entries.length]);

  const count = entries.length;
  return h("div", { ref: root, className: "postbox", onKeyDown: (event: KeyboardEvent) => {
    if (event.key !== "Escape" || !open) return;
    setOpen(false);
    button()?.focus();
  } }, [
    h(Tooltip, {
      text: say`So you see what others did: ${kw("decision", "decisions")} they added or changed and questions they answered. ${
        postbox === undefined ? "Not built yet." : postbox.line ?? (count === 0 ? "Nothing new." : `${count} new.`)}`,
      control: true,
      className: "inbox-link",
      children: h("button", { type: "button", className: "icon-button flow postbox-button",
        "aria-expanded": open ? "true" : "false", "aria-controls": open ? id : undefined,
        "aria-label": `Postbox: ${count} new from others`, onClick: () => setOpen(!open) }, [
        h(Icon, { name: "inbox" }),
        count > 0 ? h("span", { className: "badge" }, String(count)) : null,
      ]),
    }),
    !open ? null : note("div", "What others decided or answered since you last put things away here.",
      { id, className: "postbox-panel", role: "region", "aria-label": "New from others" },
      postbox === undefined ? h("p", { className: "empty" }, "This isn't built yet.")
        : [postbox.line === undefined ? null : h("p", { key: "line", className: "empty", role: "status" },
          postbox.line),
          count === 0 ? (postbox.line === undefined ? h("p", { key: "none", className: "empty" },
            "Nothing new from others.") : null)
            : h("ul", { key: "list", className: "postbox-list" }, entries.map((entry, at) => h(Entry, {
              key: entry.id, entry, postbox, onOpen: () => setOpen(false),
              onKeyDismiss: () => { next.current = at; },
            })))]),
  ]);
}
