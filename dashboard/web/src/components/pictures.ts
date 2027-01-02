// Pictures that come with a question, a notice or a reply (D-428): small ones in the text, with their room
// held before they load, and one large view over the whole page. There: arrows or a swipe to the next one,
// pinch or double tap to look closer; Escape, the back gesture or the cross closes it.
import { h, render, type ComponentChild } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import { motionLevel } from "../motion.ts";
import { note } from "../views/explain.ts";
import type { Option, Picture } from "../views/types.ts";
import { Tooltip } from "./tooltip.ts";

/** How a picture is called: a single letter with the word before it, a caption as it is. */
export const pictureName = (picture: Picture): string =>
  // none: a sent file, called by what it shows (its name)
  picture.label === "" ? picture.alt : picture.label.length <= 2 ? `Picture ${picture.label}` : picture.label;

export const REMOVED = "removed 30 days after it was closed";

/** The picture each option goes with: the one labelled with the option's letter. */
export function pairs(options: readonly Option[], pictures: readonly Picture[]): ReadonlyMap<string, Picture> {
  const found = new Map<string, Picture>();
  for (const option of options) {
    const picture = pictures.find((item) => item.label.toLowerCase() === option.key.toLowerCase());
    if (picture !== undefined) found.set(option.key, picture);
  }
  return found;
}

// ---- the large view's numbers ------------------------------------------------

export interface View {
  readonly scale: number;
  readonly x: number;
  readonly y: number;
}

export const FITTED: View = { scale: 1, x: 0, y: 0 };
export const CLOSEST = 5;
/** A way this far to the side goes to the next picture. */
export const SWIPE = 48;

/** +1 for the next picture, -1 for the one before, 0 for a way too short or more up than sideways. */
export function swipeStep(dx: number, dy: number): number {
  if (Math.abs(dx) < SWIPE || Math.abs(dx) < Math.abs(dy)) return 0;
  return dx < 0 ? 1 : -1;
}

/** Closer or further by `factor` around the point (px, py), counted from the middle, which stays under the
 * fingers; never further than fitted, and never moved out of the frame. */
export function zoom(view: View, factor: number, px: number, py: number, width: number, height: number): View {
  const scale = Math.max(1, Math.min(CLOSEST, view.scale * factor));
  const by = scale / view.scale;
  return held({ scale, x: px - (px - view.x) * by, y: py - (py - view.y) * by }, width, height);
}

/** Kept in reach: moved at most as far as it sticks out. */
export function held(view: View, width: number, height: number): View {
  const most = (size: number): number => size * (view.scale - 1) / 2;
  const clamp = (value: number, limit: number): number => Math.max(-limit, Math.min(limit, value)) + 0;
  return { scale: view.scale, x: clamp(view.x, most(width)), y: clamp(view.y, most(height)) };
}

// ---- the large view ------------------------------------------------------------

const BACK = "afclaudePicture";

/** The back gesture closes a large view: an entry of its own in the history, taken out again when it closes
 * otherwise. */
export function useBackCloses(onClose: () => void): void {
  useEffect(() => {
    if (typeof history === "undefined" || typeof window === "undefined") return undefined;
    history.pushState({ [BACK]: true }, "");
    const back = (): void => onClose();
    window.addEventListener("popstate", back);
    return () => {
      window.removeEventListener("popstate", back);
      if ((history.state as Record<string, unknown> | null)?.[BACK] === true) history.back();
    };
  }, []);
}

/** What opens large comes out of the small one (M6). */
export function growFrom(large: Element, small: DOMRect | null): void {
  const element = large as HTMLElement;
  if (small === null || motionLevel() === "off" || typeof element.animate !== "function") return;
  const to = element.getBoundingClientRect();
  const shrunk = motionLevel() === "vivid" && to.width > 0
    ? `translate(${small.left + small.width / 2 - to.left - to.width / 2}px, ${
      small.top + small.height / 2 - to.top - to.height / 2}px) scale(${small.width / to.width})`
    : "none";
  element.animate([{ transform: shrunk, opacity: 0.2 }, { transform: "none", opacity: 1 }],
    { duration: 260, easing: "cubic-bezier(0.2, 0.8, 0.2, 1)" });
}

interface Finger {
  x: number;
  y: number;
}

function Viewer(props: { readonly pictures: readonly Picture[]; readonly first: number;
  readonly from: DOMRect | null; readonly onClose: () => void }) {
  const { pictures } = props;
  const [at, setAt] = useState(props.first);
  const [way, setWay] = useState(0);
  const dialog = useRef<HTMLDialogElement | null>(null);
  const image = useRef<HTMLImageElement | null>(null);
  const view = useRef<View>(FITTED);
  const fingers = useRef(new Map<number, Finger>());
  const travel = useRef({ x: 0, y: 0, moved: false, two: false, tap: 0 });
  const count = pictures.length;
  const picture = pictures[Math.min(at, count - 1)]!;

  const paint = (next: View, drag = 0): void => {
    view.current = next;
    image.current?.style?.setProperty("transform",
      `translate(${next.x + drag}px, ${next.y}px) scale(${next.scale})`);
  };
  const go = (step: number): void => {
    if (count < 2) return paint(FITTED);
    paint(FITTED);
    setWay(step);
    setAt((now) => (now + step + count) % count);
  };

  useLayoutEffect(() => {
    const box = dialog.current;
    if (box !== null && !box.open) box.showModal();
    if (image.current !== null) growFrom(image.current, props.from);
    return () => box?.close();
  }, []);

  useBackCloses(props.onClose);

  const centred = (event: { clientX: number; clientY: number }): readonly [number, number, number, number] => {
    const stage = image.current!.parentElement!.getBoundingClientRect();
    return [event.clientX - stage.left - stage.width / 2, event.clientY - stage.top - stage.height / 2,
      image.current!.offsetWidth, image.current!.offsetHeight];
  };
  const toggle = (event: { clientX: number; clientY: number }): void => {
    const [x, y, width, height] = centred(event);
    paint(view.current.scale > 1 ? FITTED : zoom(FITTED, 2.5, x, y, width, height));
  };

  const down = (event: PointerEvent): void => {
    (event.currentTarget as Element).setPointerCapture?.(event.pointerId);
    fingers.current.set(event.pointerId, { x: event.clientX, y: event.clientY });
    if (fingers.current.size === 1) travel.current = { ...travel.current, x: 0, y: 0, moved: false, two: false };
    else travel.current.two = true;
  };
  const move = (event: PointerEvent): void => {
    const finger = fingers.current.get(event.pointerId);
    if (finger === undefined || image.current === null) return;
    const before = [...fingers.current.values()].map((each) => ({ ...each }));
    const [dx, dy] = [event.clientX - finger.x, event.clientY - finger.y];
    finger.x = event.clientX;
    finger.y = event.clientY;
    const now = [...fingers.current.values()];
    const way = travel.current;
    way.x += dx;
    way.y += dy;
    if (Math.hypot(way.x, way.y) > 8) way.moved = true;
    const { offsetWidth: width, offsetHeight: height } = image.current;
    if (now.length === 2) {
      const apart = (two: readonly Finger[]): number => Math.hypot(two[0]!.x - two[1]!.x, two[0]!.y - two[1]!.y);
      const [x, y] = centred({ clientX: (now[0]!.x + now[1]!.x) / 2, clientY: (now[0]!.y + now[1]!.y) / 2 });
      const next = zoom(view.current, apart(now) / Math.max(1, apart(before)), x, y, width, height);
      paint(held({ ...next, x: next.x + dx / 2, y: next.y + dy / 2 }, width, height));
    } else if (view.current.scale > 1) {
      paint(held({ ...view.current, x: view.current.x + dx, y: view.current.y + dy }, width, height));
    } else if (!way.two && count > 1) {
      paint(view.current, way.x);
    }
  };
  const up = (event: PointerEvent): void => {
    if (!fingers.current.delete(event.pointerId) || fingers.current.size > 0) return;
    const way = travel.current;
    if (view.current.scale > 1 && way.moved) return;
    if (!way.moved && !way.two) {
      if (event.pointerType !== "mouse" && event.timeStamp - way.tap < 300) toggle(event);
      way.tap = event.timeStamp;
      return;
    }
    const step = way.two || event.type === "pointercancel" ? 0 : swipeStep(way.x, way.y);
    if (step !== 0) go(step);
    else if (view.current.scale === 1) paint(FITTED);
  };

  const arrow = (step: number, text: string, sign: string) => h(Tooltip, {
    text,
    control: true,
    className: step < 0 ? "viewer-arrow viewer-arrow--back" : "viewer-arrow viewer-arrow--on",
    children: h("button", { type: "button", className: "viewer-button",
      "aria-label": step < 0 ? "Previous picture" : "Next picture", onClick: () => go(step) }, sign),
  });

  return h("dialog", {
    ref: dialog,
    className: "viewer",
    "aria-label": pictureName(picture),
    onCancel: (event: Event) => {
      event.preventDefault();
      props.onClose();
    },
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key === "ArrowRight") go(1);
      else if (event.key === "ArrowLeft") go(-1);
    },
  }, [
    h("div", {
      className: "viewer-stage",
      onPointerDown: down,
      onPointerMove: move,
      onPointerUp: up,
      onPointerCancel: up,
      onDblClick: (event: MouseEvent) => toggle(event),
      onWheel: (event: WheelEvent) => {
        event.preventDefault();
        const [x, y, width, height] = centred(event);
        paint(zoom(view.current, Math.exp(-event.deltaY / 300), x, y, width, height));
      },
    }, h("img", {
      // a new element for each, so it comes in from the side it was asked for from
      key: at,
      ref: image,
      className: way === 0 ? "viewer-picture" : `viewer-picture viewer-picture--${way > 0 ? "next" : "back"}`,
      src: picture.src,
      alt: picture.alt,
      width: picture.width || undefined,
      height: picture.height || undefined,
      draggable: false,
    })),
    h("p", { className: "viewer-caption", "aria-live": "polite" },
      count > 1 ? `${pictureName(picture)} \u00b7 ${at + 1} of ${count}` : pictureName(picture)),
    count > 1 ? arrow(-1, "Shows the picture before this one, as a swipe to the right does.", "\u2039") : null,
    count > 1 ? arrow(1, "Shows the next picture, as a swipe to the left does.", "\u203a") : null,
    h(Tooltip, {
      text: "Back to the page. Escape and the back gesture do the same.",
      control: true,
      className: "viewer-close",
      children: h("button", { type: "button", className: "viewer-button", "aria-label": "Close",
        onClick: props.onClose }, "\u00d7"),
    }),
  ]);
}

/** A large view stands at the end of the page, not inside its card: pointing into it must not explain the
 * card behind it. Returns what closes it. */
export function openOver(view: (close: () => void) => ComponentChild): () => void {
  const host = document.createElement("div");
  document.body.appendChild(host);
  let open = true;
  const close = (): void => {
    if (!open) return;
    open = false;
    render(null, host);
    host.remove();
  };
  render(view(close), host);
  return close;
}

/** The small pictures of one question, notice or reply: `thumb` gives each, and a press opens the large view
 * of them all. It closes with them. */
export function useViewer(pictures: readonly Picture[], onBroken?: (src: string) => void) {
  const shut = useRef<(() => void) | null>(null);
  useEffect(() => () => shut.current?.(), []);
  const there = pictures.filter((picture) => picture.src !== null);
  const thumb = (picture: Picture) => {
    if (picture.src === null) {
      return note("span", picture.removed ?? "Pictures are kept for a while after their question or message is closed, then removed.",
        { key: picture.label || picture.src!, className: "picture picture--removed" },
        `${pictureName(picture)} was ${picture.removed === undefined ? REMOVED : "removed"}.`);
    }
    return h(Tooltip, {
      key: picture.label || picture.src!,
      text: `Opens it large: ${picture.alt}`,
      control: true,
      className: "picture-tip",
      children: h("button", {
        type: "button",
        className: "picture",
        "aria-label": `${pictureName(picture)}, open large: ${picture.alt}`,
        onClick: (event: MouseEvent) => {
          const button = event.currentTarget as Element;
          shut.current?.();
          const from = button.getBoundingClientRect?.() ?? null;
          const first = there.indexOf(picture);
          shut.current = openOver((close) => h(Viewer, { pictures: there, first, from, onClose: close }));
        },
      }, [
        // the button says what it shows
        // 0: a sent file, whose size isn't known before it is read; its room is a square (styles.css)
        h("img", { src: picture.src, alt: "", "aria-hidden": "true", width: picture.width || undefined,
          height: picture.height || undefined, onError: () => onBroken?.(picture.src!) }),
        picture.label === "" ? null : h("span", { className: "picture-label", "aria-hidden": "true" }, picture.label),
      ]),
    });
  };
  return thumb;
}

export function Pictures(props: { readonly pictures: readonly Picture[] }) {
  return h("div", { className: "pictures" }, props.pictures.map(useViewer(props.pictures)));
}
