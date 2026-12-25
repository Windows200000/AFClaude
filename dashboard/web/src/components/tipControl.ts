// Who is explained, and when: one set of listeners for the whole page (no handler per element) decides which
// tooltip is open. A resting mouse; a finger that taps and then holds; a slide to the next thing; a shake that
// puts the explanation away (D-230, D-458). The phone's own long press stays the browser's, on everything:
// only from the second touch of a tap-and-hold is anything kept from it. No DOM of its own: the page tells it
// what was hit.
import { Wobble } from "./drop.ts";

/** A touch that lasts this long is the browser's long press, no tap. */
export const LONG_PRESS_MS = 450;
/** Tap, then hold: the finger comes down again this soon after the tap, this near it, and stays this long. */
export const AGAIN_MS = 300;
export const STAY_MS = 70;
const AGAIN_PX = 30;
/** A finger's press of a button (or its focus of a box) runs this long after it lifts, unless it comes down
 * there again to hold. */
export const PRESS_DELAY_MS = 200;
/** What is pressed: a finger's tap on it runs a moment later. */
const CONTROLS = "button, a[href], summary, select, label, [role=button], [role=tab], [role=switch], "
  + "input[type=file], input[type=checkbox], input[type=radio], input[type=submit], input[type=button]";

const FIELDS = "textarea, input:not([type]), input[type=text], input[type=search], input[type=email], "
  + "input[type=password], input[type=number], input[type=url]";
/** A mouse event this soon after a touch is the browser's imitation of it. */
export const IMITATED_MS = 700;

const closest = (node: unknown, selector: string): HTMLElement | null =>
  (node as { closest?: (selector: string) => HTMLElement | null } | null)?.closest?.(selector) ?? null;
/** A finger that moved this far is scrolling, not holding. */
const MOVE_PX = 10;
/** How long the pointer rests on a text before it is explained: passing over it or starting to select must
 * not bring anything up. */
export const REST_MS = 600;
/** For this long after an explanation closed, the next one needs no rest. */
export const WARM_MS = 500;
/** While one is showing, a text only passed on the way to the next thing does not flash up. */
export const WARM_REST_MS = 60;
/** After a shake nothing comes up for this long. */
export const QUIET_MS = 600;

/** A finger or pen held still (D-458): `onLong` after a moment. The click such a press may end in is not one. */
export class LongPress {
  private readonly onLong: () => void;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private fired = false;
  private x = 0;
  private y = 0;

  constructor(onLong: () => void) {
    this.onLong = onLong;
  }

  /** A press is being held, or was held long enough. */
  get active(): boolean {
    return this.timer !== null || this.fired;
  }

  /** Held long enough. */
  get held(): boolean {
    return this.fired;
  }

  down(x: number, y: number, pointer: string, after = LONG_PRESS_MS): void {
    this.reset();
    if (pointer === "mouse") return;
    this.x = x;
    this.y = y;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.fired = true;
      this.onLong();
    }, after);
  }

  move(x: number, y: number): void {
    if (Math.hypot(x - this.x, y - this.y) > MOVE_PX) this.end();
  }

  /** Lifted, or the browser took the touch over to scroll. */
  end(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  reset(): void {
    this.end();
    this.fired = false;
  }

  /** Whether the press before this click was a long one; asked once. */
  takeClick(): boolean {
    const long = this.fired;
    this.fired = false;
    return long;
  }
}

/** "touch": a held finger. "tap": a short one, which leaves it up. */
export type OpenedBy = "mouse" | "touch" | "tap" | "keys";
/** "pop": let go or shaken, it bursts like a bubble. "moved": another one takes over. */
export type ClosedBy = "plain" | "pop" | "burst" | "moved";

export interface Point {
  readonly x: number;
  readonly y: number;
}

export interface TipHandle {
  /** A button or link. */
  readonly control: boolean;
  /** What is read and not pressed. */
  readonly content: boolean;
  /** A part of the page rather than a thing on it (areas.ts): no tap opens it, and a resting mouse only
   * while something is showing. */
  readonly area?: boolean;
  /** Takes a tab stop. */
  readonly focusable: boolean;
  /** Whether the node is this one's element or inside it. */
  contains(node: unknown): boolean;
  /** Whether the node is in its bubble. */
  inBubble(node: unknown): boolean;
  show(by: OpenedBy, at: Point | null): void;
  hide(why: ClosedBy): void;
  /** The pointer moved while it is up: where it is and how shaken. */
  stir(at: Point, energy: number, axis: readonly [number, number]): void;
}

export interface PagePointer {
  readonly target: unknown;
  readonly pointerType: string;
  readonly clientX: number;
  readonly clientY: number;
  /** The places passed since the last event, where the browser gathers them (at a quick shake, most of
   * the way), each with its time on the page's clock. */
  readonly passed?: readonly { readonly x: number; readonly y: number; readonly time: number }[];
}

export interface Page {
  /** The innermost explanation the node is in. */
  anchorOf(node: unknown): TipHandle | null;
  /** What is under a point of the window: a finger's events stay with where it went down. */
  hit(x: number, y: number): unknown;
  /** The guide's say: whether a sliding finger may go to this one, and whether a mouse leaving keeps it. */
  allows?(handle: TipHandle): boolean;
  keeps?(handle: TipHandle): boolean;
  /** Its bubble has marked words to be tapped: letting go leaves it up. */
  stays?(handle: TipHandle): boolean;
  /** Its words must still be read: no shake counts. */
  reading?(handle: TipHandle): boolean;
  /** Whether some text is selected. */
  selecting(): boolean;
  /** While on, nothing can be selected and no menu comes: a finger that tapped and holds. */
  guard(on: boolean): void;
  now(): number;
  /** Safari: only its own focus at the tap opens the keyboard, so a tap on a text box is not held back. */
  readonly focusesItself?: boolean;
}

interface Stoppable {
  preventDefault(): void;
  stopPropagation(): void;
}

export class TipController {
  private readonly page: Page;
  private readonly press: LongPress;
  private readonly shake = new Wobble();
  private open: TipHandle | null = null;
  private openedBy: OpenedBy = "mouse";
  private closedAt = -Infinity;
  /** The mouse: what it is over, the wait before that is explained, a button held down. */
  private over: TipHandle | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private button = false;
  private held: Point = { x: 0, y: 0 };
  private movedAt = 0;
  private muted: { readonly on: TipHandle | null; readonly until: number } | null = null;
  /** The finger: what it went down on, where it is, where the last look under it was. */
  private pressed: TipHandle | null = null;
  private at: Point = { x: 0, y: 0 };
  private start: Point = { x: 0, y: 0 };
  private probed: Point = { x: 0, y: 0 };
  private touching = false;
  /** The finger that just came down, while it could still be a tap, and the last tap. */
  private down: { readonly handle: TipHandle; readonly x: number; readonly y: number; readonly time: number } | null = null;
  private target: unknown = null;
  private tap: { readonly handle: TipHandle; readonly x: number; readonly y: number; readonly time: number } | null = null;
  private guarded = false;
  private second = false;
  private field: HTMLElement | null = null;
  /** A button's press, waiting out the time in which the finger may come back to hold. */
  private pending: { readonly handle: TipHandle; readonly timer: ReturnType<typeof setTimeout>; run(): void;
    drop(): void } | null = null;
  private replaying = false;
  private touchedAt = -Infinity;
  /** The touch that ends now must not press, click or focus. */
  private hushed = false;
  /** The browser took the pointer over; the touch's own events may still come. */
  private taken = false;

  constructor(page: Page) {
    this.page = page;
    this.press = new LongPress(() => {
      this.shake.reset();
      if (this.pressed !== null) this.show(this.pressed, "touch", this.at);
    });
  }

  get current(): TipHandle | null {
    return this.open;
  }

  /** A held finger owns the page: it neither scrolls nor presses. */
  get owns(): boolean {
    return this.touching && this.press.held;
  }

  /** This touch follows a tap at the same place: it is this file's, not the browser's. */
  get again(): boolean {
    return this.second;
  }

  get hush(): boolean {
    return this.hushed || this.owns;
  }

  private imitated(): boolean {
    return this.page.now() - this.touchedAt < IMITATED_MS;
  }

  private free(): void {
    if (this.guarded) this.page.guard(false);
    this.guarded = false;
  }

  private protect(): void {
    this.guarded = true;
    this.page.guard(true);
  }

  /** The waiting press: done now, or not at all. */
  private settle(run: boolean): void {
    const pending = this.pending;
    if (pending === null) return;
    this.pending = null;
    clearTimeout(pending.timer);
    if (run) pending.run();
    else pending.drop();
  }

  show(handle: TipHandle, by: OpenedBy, at: Point | null): void {
    this.openedBy = by;
    if (this.open === handle) return;
    this.open?.hide("moved");
    this.open = handle;
    handle.show(by, at);
  }

  close(why: ClosedBy = "plain"): void {
    this.calm();
    const open = this.open;
    if (open === null) return;
    this.open = null;
    this.closedAt = this.page.now();
    open.hide(why);
  }

  /** Its element is gone: what it holds up goes quietly. */
  forget(handle: TipHandle): void {
    if (this.open === handle) this.close();
    if (this.over === handle) {
      this.calm();
      this.over = null;
    }
    if (this.pressed === handle) this.pressed = null;
  }

  private calm(): void {
    if (this.timer !== null) clearTimeout(this.timer);
    this.timer = null;
  }

  private stir(at: Point): void {
    this.open?.stir(at, this.shake.energy(this.page.now()), this.shake.axis);
  }

  /** Whether the way here bursts it, through every place passed. */
  private shakes(event: PagePointer): boolean {
    if (this.open !== null && this.page.reading?.(this.open) === true) {
      this.shake.reset();
      return false;
    }
    const passed = event.passed?.length ? event.passed
      : [{ x: event.clientX, y: event.clientY, time: this.page.now() }];
    return passed.some((at) => this.shake.add(at.x, at.y, at.time));
  }

  private shaken(): void {
    this.muted = { on: this.open, until: this.page.now() + QUIET_MS };
    this.close("burst");
    this.closedAt = -Infinity;
    this.over = null;
  }

  /** Whether a shaken one is still being kept away. */
  private quiet(handle: TipHandle | null): boolean {
    if (this.muted === null) return false;
    if (this.page.now() < this.muted.until || handle === this.muted.on) return true;
    this.muted = null;
    return false;
  }

  private point(found: TipHandle | null, at: Point): void {
    if (found !== null && this.page.allows?.(found) === false) return;
    const handle = found?.area === true && this.open === null ? null : found;
    if (this.quiet(handle)) {
      this.over = null;
      return;
    }
    if (handle === this.over) {
      // the rest starts over while the pointer is still on its way
      if (handle !== null && this.timer !== null) this.wait(handle, at);
      return;
    }
    this.over = handle;
    this.calm();
    if (handle === null) {
      // the mouse's way of letting go
      if (this.openedBy === "mouse" && !(this.open !== null && this.page.keeps?.(this.open) === true)) {
        this.close("pop");
      }
    } else if (this.button) {
      return;
    } else if (!handle.content && handle.area !== true) {
      this.show(handle, "mouse", at);
    } else if (this.open !== handle) {
      this.wait(handle, at);
    }
  }

  private wait(handle: TipHandle, at: Point): void {
    const warm = this.open !== null || this.page.now() - this.closedAt < WARM_MS;
    this.calm();
    this.timer = setTimeout(() => {
      this.timer = null;
      if (!this.page.selecting()) this.show(handle, "mouse", at);
    }, warm ? WARM_REST_MS : REST_MS);
  }

  pointerOver(event: PagePointer): void {
    if (event.pointerType !== "mouse" || this.imitated()) return;
    this.point(this.page.anchorOf(event.target), { x: event.clientX, y: event.clientY });
  }

  /** The mouse left the window. */
  pointerLeft(): void {
    this.calm();
    this.over = null;
    this.button = false;
    if (this.openedBy === "mouse") this.close("pop");
  }

  pointerMove(event: PagePointer): void {
    const { clientX: x, clientY: y } = event;
    const time = this.page.now();
    if (event.pointerType === "mouse") {
      if (this.imitated()) return;
      // one that rested after a shake is new again
      if (this.muted !== null && time >= this.muted.until && time - this.movedAt >= REST_MS) this.muted = null;
      this.movedAt = time;
      if (this.open !== null && this.shakes(event)) this.shaken();
      else {
        this.stir({ x, y });
        this.point(this.page.anchorOf(event.target), { x, y });
      }
      return;
    }
    this.at = { x, y };
    if (this.down !== null && Math.hypot(x - this.down.x, y - this.down.y) > MOVE_PX) this.down = null;
    if (!this.press.held) {
      this.press.move(x, y);
      // scrolling: nothing to protect any more
      if (this.touching && !this.press.active) this.free();
      return;
    }
    if (!this.touching) return;
    if (this.open !== null && this.shakes(event)) {
      this.shaken();
      return;
    }
    this.stir({ x, y });
    if (Math.hypot(x - this.probed.x, y - this.probed.y) < 4) return;
    this.probed = { x, y };
    const under = this.page.anchorOf(this.page.hit(x, y));
    if (under !== null && !this.quiet(under) && this.page.allows?.(under) !== false) {
      this.show(under, "touch", this.at);
    }
  }

  pointerDown(event: PagePointer): void {
    if (event.pointerType === "mouse" && this.imitated()) return;
    this.press.reset();
    this.muted = null;
    this.calm();
    const { clientX: x, clientY: y, target } = event;
    const handle = this.page.anchorOf(target);
    if (event.pointerType === "mouse") {
      this.button = true;
      this.held = { x, y };
      // selecting with the mouse
      if (handle?.content === true || this.open?.contains(target) === false) this.close();
      return;
    }
    this.shake.reset();
    this.taken = false;
    this.free();
    this.down = null;
    this.second = false;
    this.hushed = false;
    this.touchedAt = this.page.now();
    const tap = this.tap;
    this.tap = null;
    this.start = this.at = this.probed = { x, y };
    this.pressed = null;
    // a tap on a bubble closes it (click), nothing underneath
    if (this.open?.inBubble(target) === true) return;
    if (this.open?.contains(target) === false) this.close();
    const field = closest(target, FIELDS);
    // a box being written in is all the browser's: caret, selecting, pasting
    if (field?.matches(":focus") === true) {
      this.close();
      return;
    }
    // by place and time alone: the first tap may have redrawn what is there
    const again = tap !== null && this.page.now() - tap.time <= AGAIN_MS && Math.hypot(x - tap.x, y - tap.y) <= AGAIN_PX;
    // the finger is back: the first tap was the start of a hold, or the second one presses
    if (again || this.pending?.handle === handle) this.settle(false);
    if (handle === null) return;
    this.field = field ?? closest(target, "select");
    this.target = target;
    this.down = { handle, x, y, time: this.page.now() };
    // a plain hold is the browser's, on everything: only the second touch is kept from it
    if (!again) return;
    this.second = true;
    this.protect();
    // what the tap put up gives way
    this.close();
    this.pressed = handle;
    this.touching = true;
    this.press.down(x, y, event.pointerType, STAY_MS);
  }

  pointerUp(event: PagePointer): void {
    if (event.pointerType === "mouse") {
      this.button = false;
      return;
    }
    const down = this.down;
    this.down = null;
    const tapped = down !== null && this.page.now() - down.time < LONG_PRESS_MS && !this.press.held;
    if (tapped) this.tap = { ...down, time: this.page.now() };
    this.lift();
    if (!tapped) return;
    if (this.field !== null) this.enter(down.handle, this.field);
    // the browser was kept from the second touch, so no click of its own comes: a second tap still presses
    else if (this.second) (this.target as { click?: () => void } | null)?.click?.();
  }

  /** A tap on a box or a list: entered only once it is clear that the finger does not come back to hold. */
  private enter(handle: TipHandle, field: HTMLElement): void {
    const list = field.localName === "select";
    if (list ? !("showPicker" in field) : this.page.focusesItself === true && !this.second) return;
    this.hushed = true;
    const run = (): void => {
      if (list) {
        (field as HTMLSelectElement).showPicker();
        return;
      }
      field.focus();
      const box = field as HTMLTextAreaElement;
      // not every kind of box has a caret to place
      if (typeof box.value === "string" && box.selectionStart !== null) box.setSelectionRange?.(box.value.length, box.value.length);
    };
    this.settle(true);
    this.pending = { handle, run, drop: () => {}, timer: setTimeout(() => this.settle(true), PRESS_DELAY_MS) };
    if (this.second) this.settle(true);
  }

  /** The finger is gone: what it held up goes with it. Also asked at the touch's end, which comes where the
   * browser took the pointer over; `why` "plain": the browser took the whole touch, so it goes quietly. */
  lift(why: ClosedBy = "pop"): void {
    this.free();
    if (!this.touching) return;
    this.touching = false;
    this.taken = false;
    this.press.end();
    if (this.press.held) this.hushed = true;
    if (!this.press.held || this.openedBy !== "touch") return;
    // as after a tap: a tap elsewhere closes it
    if (why === "pop" && this.open !== null && this.page.stays?.(this.open) === true) this.openedBy = "tap";
    else this.close(why);
  }

  /** The browser gave the whole touch up. A tooltip already held stays until the next touch: closing it here
   * would show it for a split second. */
  touchCancel(): void {
    if (this.touching && this.press.held) {
      this.touching = false;
      this.free();
    } else this.lift("plain");
  }

  /** The browser took the pointer over: to scroll, or for its own long press. The touch goes on, and its own
   * events say what the finger does. */
  pointerCancel(): void {
    this.button = false;
    if (this.touching) {
      this.taken = true;
      return;
    }
    this.down = null;
  }

  /** The keyboard came or went: what was up no longer stands where it did. */
  resized(): void {
    this.press.end();
    this.close();
  }

  /** A touch's own move: followed only once the pointer is gone. */
  touchMove(x: number, y: number): void {
    if (this.taken) this.pointerMove({ target: null, pointerType: "touch", clientX: x, clientY: y });
  }

  /** `hover`: the device has a pointer that can rest; `verbose`: the "?" switch. */
  click(event: Stoppable & { readonly target: unknown; readonly pointerType?: string; readonly clientX?: number;
    readonly clientY?: number }, hover: boolean): void {
    if (this.replaying) return;
    const stop = (): void => {
      event.preventDefault();
      event.stopPropagation();
    };
    if (this.press.takeClick()) {
      stop();
      return;
    }
    // words dragged over with the mouse: they are selected, nothing is pressed
    if (event.pointerType === "mouse" && closest(event.target, CONTROLS) !== null && this.page.selecting()
      && Math.hypot((event.clientX ?? 0) - this.held.x, (event.clientY ?? 0) - this.held.y) > MOVE_PX) {
      stop();
      return;
    }
    if (closest(event.target, FIELDS) !== null) {
      this.close();
      return;
    }
    const handle = this.page.anchorOf(event.target);
    if (handle === null) return;
    if (handle.content || handle.area === true) {
      if (!hover) this.close();
    } else if (hover) {
      if (handle.control) this.close();
    } else if (!handle.control) {
      if (this.open === handle) this.close();
      else this.show(handle, "tap", this.at);
    } else this.close();
    const element = closest(event.target, CONTROLS);
    // the mouse, the keyboard and a screen reader press at once; so does a second tap
    if (event.pointerType !== "touch" || this.second || element === null || element.localName === "select") return;
    stop();
    this.settle(true);
    element.setAttribute("data-pressing", "true");
    const run = (): void => {
      element.removeAttribute("data-pressing");
      this.replaying = true;
      try {
        element.click();
      } finally {
        this.replaying = false;
      }
    };
    this.pending = { handle, run, drop: () => element.removeAttribute("data-pressing"),
      timer: setTimeout(() => this.settle(true), PRESS_DELAY_MS) };
  }

  focusIn(target: unknown, visible: boolean, hover: boolean): void {
    const handle = this.page.anchorOf(target);
    if (handle === null || handle.area === true) return;
    const tag = (target as { tagName?: string }).tagName ?? "";
    // a text takes the keyboard's explanation only where it has the tab stop, or for a field inside it
    if (handle.content && !handle.focusable && !["INPUT", "SELECT", "TEXTAREA"].includes(tag)) {
      this.close();
      return;
    }
    // keyboard focus only. A tapped text box counts as ":focus-visible" too, so there the tap decides.
    // a box focused just after a touch was tapped, not walked to
    if (visible && this.page.now() - this.touchedAt >= IMITATED_MS && (hover || tag !== "TEXTAREA")) this.show(handle, "keys", null);
  }

  focusOut(target: unknown): void {
    if (this.open?.contains(target) === true && this.openedBy === "keys") this.close();
  }

  key(key: string): void {
    this.press.reset();
    if (key === "Escape") this.close();
  }

  /** Typing in an explained box: the explanation is out of the way. */
  input(target: unknown): void {
    if (this.open?.contains(target) === true) this.close();
  }

  /** The browser's own menu, selecting and link preview stay away from a tap and hold, and only from that. */
  contextMenu(event: Stoppable): void {
    if (this.guarded) event.preventDefault();
  }
}
