import assert from "node:assert/strict";
import { test } from "node:test";
import { COVERED, installLeave, LEAVE_MS, popupLeft, pressedBox, spotByButton } from "./leave.ts";
import { setMotion } from "./motion.ts";

interface Made { readonly on: Fake; readonly frames: Record<string, unknown>[]; readonly options: { duration: number };
  cancelled: boolean; onfinish: (() => void) | null; cancel(): void }
const made: Made[] = [];

/** Just what leave.ts asks of an element: a column of boxes, each as tall as `tall` or as what is in it. */
class Fake {
  readonly children: Fake[] = [];
  parentElement: Fake | null = null;
  readonly attributes = new Map<string, string>();
  readonly style: Record<string, string> = {};
  textContent = "";
  className = "";
  scrolledTo = 0;
  readonly localName: string;
  readonly tall: number;
  constructor(localName: string, tall = 0) { this.localName = localName; this.tall = tall; }
  get isConnected(): boolean { return this === body || (this.parentElement?.isConnected ?? false); }
  get nextElementSibling(): Fake | null { return null; }
  get height(): number {
    return this.tall || this.children.filter((child) => child.style.position !== "absolute")
      .reduce((sum, child) => sum + child.height, 0);
  }
  get top(): number {
    const parent = this.parentElement;
    if (parent === null) return 0;
    let top = parent.top;
    for (const other of parent.children) {
      if (other === this) break;
      if (other.style.position !== "absolute") top += other.height;
    }
    return top;
  }
  getBoundingClientRect() {
    const placed = this.style.position === "absolute";
    return { left: placed ? parseFloat(this.style.left!) : 0, top: placed ? parseFloat(this.style.top!) : this.top,
      width: 300, height: this.height };
  }
  append(...others: Fake[]): void {
    for (const other of others) {
      other.remove();
      other.parentElement = this;
      this.children.push(other);
    }
  }
  remove(): void {
    const siblings = this.parentElement?.children;
    siblings?.splice(siblings.indexOf(this), 1);
    this.parentElement = null;
  }
  cloneNode(): Fake { return new Fake(this.localName); }
  setAttribute(name: string, value: string): void { this.attributes.set(name, value); }
  getAttribute(name: string): string | null { return this.attributes.get(name) ?? null; }
  removeAttribute(name: string): void { this.attributes.delete(name); }
  hasAttribute(name: string): boolean { return this.attributes.has(name); }
  matches(selector: string): boolean {
    return selector.split(", ").some((one) => one.startsWith("[")
      ? this.hasAttribute(one.slice(1, -1)) : one.startsWith(this.localName));
  }
  closest(selector: string): Fake | null { return this.matches(selector) ? this : this.parentElement?.closest(selector) ?? null; }
  contains(other: Fake | null): boolean { return other !== null && (other === this || this.contains(other.parentElement)); }
  private all(): Fake[] { return this.children.flatMap((child) => [child, ...child.all()]); }
  querySelectorAll(selector: string): Fake[] { return this.all().filter((one) => one.matches(selector)); }
  querySelector(selector: string): Fake | null { return this.querySelectorAll(selector)[0] ?? null; }
  focus(): void { page.activeElement = this; }
  animate(frames: Made["frames"], options: Made["options"]): Made {
    const animation: Made = { on: this, frames, options, cancelled: false, onfinish: null,
      cancel() { this.cancelled = true; } };
    made.push(animation);
    return animation;
  }
}

const body = new Fake("body");
const handlers = new Map<string, (event: unknown) => void>();
let records: (list: unknown[]) => void = () => {};
const page = { body, activeElement: body as Fake | null, createElement: (name: string) => new Fake(name),
  querySelector: (_selector: string): Fake | null => null, addEventListener: (name: string, handler: (event: unknown) => void) => { handlers.set(name, handler); } };

Object.assign(globalThis, { Element: Fake, document: page, window: { scrollY: 0 },
  getComputedStyle: () => ({ position: "static", backgroundColor: "rgb(1, 2, 3)", color: "rgb(9, 9, 9)",
    borderRadius: "8px", getPropertyValue: () => "" }),
  MutationObserver: class { constructor(tell: (list: unknown[]) => void) { records = tell; }
    observe(): void {} disconnect(): void {} } });

/** A list of `count` cards, each with its button, and what follows the list. */
function cards(count: number) {
  for (const child of [...body.children]) child.remove();
  made.length = 0;
  page.activeElement = body;
  setMotion("vivid");
  installLeave();
  const list = new Fake("section");
  const after = new Fake("p", 20);
  body.append(list, after);
  const found = [...Array(count).keys()].map((at) => {
    const card = new Fake("article");
    card.setAttribute("data-part", "");
    const text = new Fake("p", 60);
    const button = new Fake("button", 40);
    button.textContent = `Dismiss ${at}`;
    card.append(text, button);
    list.append(card);
    return { card, button };
  });
  return { list, after, found };
}

const click = (target: Fake): void => handlers.get("click")!({ target });
function take(element: Fake): void {
  const target = element.parentElement!;
  element.remove();
  records([{ target, removedNodes: [element] }]);
}
const of = (element: Fake) => made.filter((one) => one.on === element);
const paints = () => made.filter((one) => one.on.className === "leave-paint");

test("the paint comes from the edge of the part that is nearest to the button", () => {
  const box = { left: 0, top: 0, width: 300, height: 200 };
  const at = (left: number, top: number) => spotByButton(box, { left, top, width: 40, height: 20 });
  assert.deepEqual(at(100, 170), { x: 0.4, y: 1 });
  assert.equal(at(0, 90).x, 0);
  assert.equal(at(260, 90).x, 1);
  assert.equal(at(130, 0).y, 0);
});

test("a part that goes is filled and drained while what is below comes up, in one movement", () => {
  const { list, after, found } = cards(2);
  const [first, second] = found;
  click(first!.button);
  take(first!.card);
  assert.equal(first!.card.parentElement, list);
  assert.equal(first!.card.getAttribute("data-part"), null);
  assert.equal(first!.card.getAttribute("inert"), "");
  assert.equal(first!.card.style.position, "absolute");
  assert.equal(paints().length, 1);
  assert.equal(paints()[0]!.on.style.background, "rgb(1, 2, 3)");
  assert.equal(paints()[0]!.options.duration, LEAVE_MS);
  for (const moved of [second!.card, after]) {
    const [one] = of(moved);
    assert.equal(one!.options.duration, LEAVE_MS);
    assert.deepEqual(one!.frames.map((frame) => frame.translate), ["0 100px", "0 100px", "0 0"]);
    assert.equal(one!.frames[1]!.offset, COVERED);
  }
  assert.equal(page.activeElement, second!.card);
  paints()[0]!.onfinish!();
  assert.deepEqual(list.children, [second!.card]);
});

test("the next thing is only a box to write in: the focus goes past it, no keyboard opens (D-673)", () => {
  const { list, found } = cards(1);
  const box = new Fake("textarea", 40);
  list.append(box);
  click(found[0]!.button);
  take(found[0]!.card);
  assert.notEqual(page.activeElement, box);
});

test("a second one put away while the first still leaves: both leave, the earlier movement gives way", () => {
  const { list, after, found } = cards(3);
  const [first, second, third] = found;
  click(first!.button);
  take(first!.card);
  click(second!.button);
  take(second!.card);
  assert.equal(paints().length, 2);
  assert.equal(of(third!.card).length, 2);
  assert.equal(of(third!.card)[0]!.cancelled, true);
  // the first, still leaving, is not moved
  assert.equal(of(first!.card).some((one) => "translate" in one.frames[0]!), false);
  assert.equal(of(after).at(-1)!.frames[0]!.translate, "0 100px");
  for (const one of paints()) one.onfinish!();
  assert.deepEqual(list.children, [third!.card]);
});

test("a re-render in the middle does not end it; a part that stays just stays", () => {
  const { list, found } = cards(2);
  const [first, second] = found;
  click(first!.button);
  records([{ target: list, removedNodes: [] }]);
  assert.equal(made.length, 0);
  take(first!.card);
  list.append(new Fake("article", 100));
  records([{ target: list, removedNodes: [] }]);
  assert.equal(paints().length, 1);
  assert.equal(first!.card.parentElement, list);
  click(second!.button);
  records([{ target: list, removedNodes: [] }]);
  assert.equal(second!.card.parentElement, list);
});

test("gone with its section: it is shown inside a hollow copy of it", () => {
  const { list, found } = cards(1);
  click(found[0]!.button);
  take(list);
  const hollow = body.children.find((child) => child.localName === "section")!;
  assert.equal(hollow.style.display, "contents");
  assert.equal(hollow.getAttribute("aria-hidden"), "true");
  assert.deepEqual(hollow.children, [found[0]!.card]);
  paints()[0]!.onfinish!();
  assert.equal(hollow.parentElement, null);
});

test("animations off: gone at once, the focus still goes on; minimal: the part fades, no paint", () => {
  let { found } = cards(2);
  setMotion("off");
  click(found[0]!.button);
  take(found[0]!.card);
  assert.equal(made.length, 0);
  assert.equal(page.activeElement, found[1]!.card);
  ({ found } = cards(2));
  setMotion("minimal");
  click(found[0]!.button);
  take(found[0]!.card);
  assert.equal(paints().length, 0);
  const fade = of(found[0]!.card)[0]!;
  assert.deepEqual(fade.frames.map((frame) => frame["opacity"]), [1, 0]);
  assert.ok(fade.options.duration < 300);
});

test("after another button elsewhere, a later going is not put down to the press", () => {
  const { found } = cards(1);
  const other = new Fake("button", 40);
  body.append(other);
  click(found[0]!.button);
  click(other);
  take(found[0]!.card);
  assert.equal(made.length, 0);
});

/** A part with a form's button in it, and a popup in it with its own: "Next", then "Yes, move". */
function steps() {
  const { found } = cards(1);
  const section = found[0]!.card;
  const next = found[0]!.button;
  const popup = new Fake("dialog");
  popup.setAttribute("data-part", "");
  const yes = new Fake("button", 40);
  popup.append(new Fake("p", 60), yes);
  section.append(popup);
  return { section, next, popup, yes };
}

test("a press that takes away a popup and the part behind it paints once, over the popup (D-671)", () => {
  const { section, next, popup, yes } = steps();
  click(next);
  click(yes);
  take(section);
  assert.equal(paints().length, 1);
  assert.equal(popup.getAttribute("data-leaving"), "");
  assert.equal(made.some((one) => "translate" in one.frames[0]!), false);
  assert.equal(popupLeft(), true);
  assert.equal(pressedBox(), null);
  // the ghost going is not another going of the part
  for (const one of paints()) one.onfinish!();
  records([{ target: body, removedNodes: [] }]);
  assert.equal(made.filter((one) => one.on.className === "leave-paint").length, 1);
});

test("a part that goes behind an open popup is just gone (D-671)", () => {
  const { found } = cards(1);
  const popup = new Fake("dialog");
  body.append(popup);
  const before = page.querySelector;
  page.querySelector = () => popup;
  click(found[0]!.button);
  take(found[0]!.card);
  page.querySelector = before;
  assert.equal(made.length, 0);
});

test("an earlier press on a part no longer speaks for it after a later one (D-671)", () => {
  const { found } = cards(1);
  const again = new Fake("button", 40);
  found[0]!.card.append(again);
  click(found[0]!.button);
  click(again);
  take(found[0]!.card);
  for (const one of paints()) one.onfinish!();
  records([{ target: body, removedNodes: [] }]);
  assert.equal(made.filter((one) => one.on.className === "leave-paint").length, 1);
});
