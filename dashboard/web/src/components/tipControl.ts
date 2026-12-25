// Who is explained, and when: one set of listeners for the whole page (no handler per element) decides which
// tooltip is open. A resting mouse, a held finger that may slide on to the next thing, a shake that puts the
// explanation away (D-230, D-458). No DOM of its own: the page tells it what was hit.

export const LONG_PRESS_MS = 450;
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
/** A shake: this many changes of direction, each swing at least this long, within this time. */
export const SHAKE_TURNS = 3;
export const SHAKE_SWING = 24;
export const SHAKE_MS = 500;

/** One axis: where the current swing got to and when it turned. */
class Swing {
  private readonly from: number;
  private far: number;
  private way = 0;
  private turns: number[] = [];

  constructor(at: number) {
    this.from = at;
    this.far = at;
  }

  /** Whether this position completes a shake. */
  add(at: number, time: number): boolean {
    if (this.way === 0) {
      if (Math.abs(at - this.from) >= SHAKE_SWING) {
        this.way = Math.sign(at - this.from);
        this.far = at;
      }
      return false;
    }
    if ((at - this.far) * this.way > 0) {
      this.far = at;
    } else if ((this.far - at) * this.way >= SHAKE_SWING) {
      this.way = -this.way;
      this.far = at;
      this.turns = [...this.turns.filter((turn) => time - turn < SHAKE_MS), time];
      return this.turns.length >= SHAKE_TURNS;
    }
    return false;
  }
}

export class ShakeDetector {
  private axes: readonly Swing[] = [];

  reset(): void {
    this.axes = [];
  }

  add(x: number, y: number, time: number): boolean {
    if (this.axes.length === 0) this.axes = [new Swing(x), new Swing(y)];
    // both axes are fed, whichever answers
    const shaken = [this.axes[0]!.add(x, time), this.axes[1]!.add(y, time)].some(Boolean);
    if (shaken) this.reset();
    return shaken;
  }
}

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

  down(x: number, y: number, pointer: string): void {
    this.reset();
    if (pointer === "mouse") return;
    this.x = x;
    this.y = y;
    this.timer = setTimeout(() => {
      this.timer = null;
      this.fired = true;
      this.onLong();
    }, LONG_PRESS_MS);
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
export type ClosedBy = "plain" | "pop" | "moved";

export interface Point {
  readonly x: number;
  readonly y: number;
}

export interface TipHandle {
  /** A button or link. */
  readonly control: boolean;
  /** What is read and not pressed. */
  readonly content: boolean;
  /** Takes a tab stop. */
  readonly focusable: boolean;
  /** Whether the node is this one's element or inside it. */
  contains(node: unknown): boolean;
  /** Whether the node is in its bubble. */
  inBubble(node: unknown): boolean;
  show(by: OpenedBy, at: Point | null): void;
  hide(why: ClosedBy): void;
  /** The finger is moving while it is up. */
  stir(): void;
  /** Some text is selected: the bubble keeps off it and off the browser's own menu. */
  dodge(): void;
}

export interface PagePointer {
  readonly target: unknown;
  readonly pointerType: string;
  readonly clientX: number;
  readonly clientY: number;
}

export interface Page {
  /** The innermost explanation the node is in. */
  anchorOf(node: unknown): TipHandle | null;
  /** What is under a point of the window: a finger's events stay with where it went down. */
  hit(x: number, y: number): unknown;
  /** What is selected on the page, null when nothing is. */
  selection(): Selected | null;
  now(): number;
}

/** A selection as it was: `key` tells two apart, `restore` brings this one back. */
export interface Selected {
  readonly key: string;
  restore(): void;
}

interface Stoppable {
  preventDefault(): void;
  stopPropagation(): void;
}

export class TipController {
  private readonly page: Page;
  private readonly press: LongPress;
  private readonly shake = new ShakeDetector();
  private open: TipHandle | null = null;
  private openedBy: OpenedBy = "mouse";
  private closedAt = -Infinity;
  /** The mouse: what it is over, the wait before that is explained, a button held down. */
  private over: TipHandle | null = null;
  private timer: ReturnType<typeof setTimeout> | null = null;
  private button = false;
  private movedAt = 0;
  private muted: { readonly on: TipHandle | null; readonly until: number } | null = null;
  /** The finger: what it went down on, where it is, where the last look under it was. */
  private pressed: TipHandle | null = null;
  private at: Point = { x: 0, y: 0 };
  private start: Point = { x: 0, y: 0 };
  private probed: Point = { x: 0, y: 0 };
  private touching = false;
  /** The selection when the finger went down, and how it was at each move of a held one. */
  private before: string | null = null;
  private seen: { readonly time: number; readonly selected: Selected | null }[] = [];
  private kept: Selected | null = null;
  /** The browser took the pointer over (to select); the touch's own events may still come. */
  private taken = false;

  constructor(page: Page) {
    this.page = page;
    this.press = new LongPress(() => {
      this.shake.reset();
      this.seen = [{ time: this.page.now(), selected: this.page.selection() }];
      if (this.pressed !== null) this.show(this.pressed, "touch", this.at);
    });
  }

  get current(): TipHandle | null {
    return this.open;
  }

  /** A held finger owns the page: it neither scrolls nor presses. Not once the hold has selected text: that
   * gesture is the browser's, and nothing of it is prevented. */
  get owns(): boolean {
    if (!this.touching || !this.press.held) return false;
    const selected = this.page.selection();
    return selected === null || selected.key === this.before;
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

  /** Its element is gone. */
  forget(handle: TipHandle): void {
    if (this.open === handle) this.open = null;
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

  /** A shake drags a selection along: what was selected when it began comes back. A slow change before it is
   * the person's own. */
  private keepSelection(): void {
    const since = this.page.now() - SHAKE_MS;
    let from = 0;
    for (let index = 0; index < this.seen.length; index += 1) if (this.seen[index]!.time <= since) from = index;
    const held = this.seen.slice(from).find((entry) => entry.selected !== null)?.selected ?? null;
    if (held === null) return;
    this.kept = held;
    this.restore();
  }

  private restore(): void {
    if (this.kept !== null && this.page.selection()?.key !== this.kept.key) this.kept.restore();
  }

  selectionChanged(): void {
    if (this.touching && this.press.held) this.note();
    if (this.openedBy === "touch" && this.page.selection() !== null) this.open?.dodge();
  }

  private note(): void {
    this.seen.push({ time: this.page.now(), selected: this.page.selection() });
    if (this.seen.length > 60) this.seen.shift();
  }

  private shaken(): void {
    this.muted = { on: this.open, until: this.page.now() + QUIET_MS };
    this.close("pop");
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

  private point(handle: TipHandle | null, at: Point): void {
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
      if (this.openedBy === "mouse") this.close("pop");
    } else if (this.button) {
      return;
    } else if (!handle.content) {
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
      if (this.page.selection() === null) this.show(handle, "mouse", at);
    }, warm ? WARM_REST_MS : REST_MS);
  }

  pointerOver(event: PagePointer): void {
    if (event.pointerType !== "mouse") return;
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
      // one that rested after a shake is new again
      if (this.muted !== null && time >= this.muted.until && time - this.movedAt >= REST_MS) this.muted = null;
      this.movedAt = time;
      if (this.open !== null && this.shake.add(x, y, time)) this.shaken();
      else this.point(this.page.anchorOf(event.target), { x, y });
      return;
    }
    this.at = { x, y };
    if (!this.press.held) {
      this.press.move(x, y);
      return;
    }
    if (!this.touching) return;
    if (this.open !== null && this.shake.add(x, y, time)) {
      this.keepSelection();
      this.shaken();
      return;
    }
    this.note();
    if (Math.hypot(x - this.probed.x, y - this.probed.y) < 4) return;
    this.probed = { x, y };
    this.open?.stir();
    const under = this.page.anchorOf(this.page.hit(x, y));
    if (under !== null && !this.quiet(under)) this.show(under, "touch", this.at);
  }

  pointerDown(event: PagePointer): void {
    this.press.reset();
    this.muted = null;
    this.calm();
    const { clientX: x, clientY: y, target } = event;
    const handle = this.page.anchorOf(target);
    if (event.pointerType === "mouse") {
      this.button = true;
      // selecting with the mouse
      if (handle?.content === true || this.open?.contains(target) === false) this.close();
      return;
    }
    this.shake.reset();
    this.kept = null;
    this.taken = false;
    this.before = this.page.selection()?.key ?? null;
    this.start = this.at = this.probed = { x, y };
    this.pressed = null;
    // a tap on a bubble closes it (click), nothing underneath
    if (this.open?.inBubble(target) === true) return;
    if (this.open?.contains(target) === false) this.close();
    // in a text box a held finger pastes and selects: that stays the browser's
    if (handle === null || (target as { localName?: string }).localName === "textarea") return;
    this.pressed = handle;
    this.touching = true;
    this.press.down(x, y, event.pointerType);
  }

  pointerUp(event: PagePointer): void {
    if (event.pointerType === "mouse") {
      this.button = false;
      return;
    }
    this.lift();
  }

  /** The finger is gone: what it held up goes with it. Also asked at the touch's end, which comes where the
   * browser took the pointer over; `why` "plain": the browser took the whole touch, so it goes quietly. */
  lift(why: ClosedBy = "pop"): void {
    if (!this.touching) return;
    this.touching = false;
    this.taken = false;
    this.press.end();
    this.restore();
    if (this.press.held && this.openedBy === "touch") this.close(why);
  }

  /** The browser took the pointer over: to scroll, before the long press, or to select after it. */
  pointerCancel(): void {
    this.button = false;
    if (this.press.held) {
      this.taken = true;
      return;
    }
    this.lift();
    this.press.reset();
  }

  /** A touch's own move: followed only once the pointer is gone. */
  touchMove(x: number, y: number): void {
    if (this.taken) this.pointerMove({ target: null, pointerType: "touch", clientX: x, clientY: y });
  }

  /** `hover`: the device has a pointer that can rest; `verbose`: the "?" switch. */
  click(event: Stoppable & { readonly target: unknown }, hover: boolean, verbose: boolean): void {
    const stop = (): void => {
      event.preventDefault();
      event.stopPropagation();
    };
    if (this.press.takeClick()) {
      stop();
      return;
    }
    const handle = this.page.anchorOf(event.target);
    if (handle === null) return;
    if (handle.content) {
      if (!hover) this.close();
    } else if (hover) {
      if (handle.control) this.close();
    } else if (!handle.control) {
      if (this.open === handle) this.close();
      else this.show(handle, "tap", this.at);
    } else if (verbose && this.open !== handle) {
      stop();
      this.show(handle, "tap", this.at);
    } else {
      this.close();
    }
  }

  focusIn(target: unknown, visible: boolean, hover: boolean): void {
    const handle = this.page.anchorOf(target);
    if (handle === null) return;
    const tag = (target as { tagName?: string }).tagName ?? "";
    // a text takes the keyboard's explanation only where it has the tab stop, or for a field inside it
    if (handle.content && !handle.focusable && !["INPUT", "SELECT", "TEXTAREA"].includes(tag)) {
      this.close();
      return;
    }
    // keyboard focus only. A tapped text box counts as ":focus-visible" too, so there the tap decides.
    if (visible && (hover || tag !== "TEXTAREA")) this.show(handle, "keys", null);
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

  /** The browser's own menu for a held link or button would cover the explanation; a text's is wanted: it is
   * how it is copied. */
  contextMenu(event: Stoppable): void {
    if (this.press.active && this.pressed?.content === false) event.preventDefault();
  }
}
