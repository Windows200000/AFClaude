// Just enough of a browser's DOM for Preact to render into and for a test to fill, press and read, so
// that what a screen does is tested and not only what it says. Only tests import it; a real DOM
// library would be one more pinned dependency (D-292).

type Listener = (event: FakeEvent) => void;

interface FakeEvent {
  readonly type: string;
  target: FakeElement;
  currentTarget: FakeElement;
  defaultPrevented: boolean;
  preventDefault(): void;
}

export class FakeNode {
  parentNode: FakeElement | null = null;
  readonly nodeType: number;
  data: string;

  constructor(nodeType: number, data = "") {
    this.nodeType = nodeType;
    this.data = data;
  }

  get nextSibling(): FakeNode | null {
    const siblings = this.parentNode?.childNodes ?? [];
    return siblings[siblings.indexOf(this) + 1] ?? null;
  }

  get textContent(): string {
    return this.data;
  }

  remove(): void {
    const parent = this.parentNode;
    if (parent !== null) parent.childNodes.splice(parent.childNodes.indexOf(this), 1);
    this.parentNode = null;
  }
}

export class FakeElement extends FakeNode {
  readonly childNodes: FakeNode[] = [];
  readonly namespaceURI = "http://www.w3.org/1999/xhtml";
  readonly localName: string;
  readonly ownerDocument: FakeDocument;
  readonly attrs = new Map<string, string>();
  // the properties Preact and the forms set directly; present, so that `name in element` holds
  value = "";
  name = "";
  type = "";
  checked = false;
  tabIndex = -1;
  className = "";
  open = false;
  onsubmit: Listener | null = null;
  onclick: Listener | null = null;
  onchange: Listener | null = null;
  oncancel: Listener | null = null;

  constructor(localName: string, ownerDocument: FakeDocument) {
    super(1);
    this.localName = localName;
    this.ownerDocument = ownerDocument;
  }

  get firstChild(): FakeNode | null {
    return this.childNodes[0] ?? null;
  }

  override get textContent(): string {
    return this.childNodes.map((node) => node.textContent).join("");
  }

  get attributes(): { name: string; value: string }[] {
    return [...this.attrs].map(([name, value]) => ({ name, value }));
  }

  appendChild(node: FakeNode): FakeNode {
    return this.insertBefore(node, null);
  }

  insertBefore(node: FakeNode, before: FakeNode | null): FakeNode {
    node.remove();
    const at = before === null ? this.childNodes.length : this.childNodes.indexOf(before);
    this.childNodes.splice(at, 0, node);
    node.parentNode = this;
    return node;
  }

  replaceChildren(...more: FakeNode[]): void {
    for (const node of [...this.childNodes]) node.remove();
    for (const node of more) this.appendChild(node);
  }

  setAttribute(name: string, value: unknown): void {
    this.attrs.set(name, String(value));
    if (name === "type" || name === "name") this[name] = String(value);
  }

  getAttribute(name: string): string | null {
    return this.attrs.get(name) ?? null;
  }

  removeAttribute(name: string): void {
    this.attrs.delete(name);
  }

  private readonly listeners = new Map<string, Listener>();

  addEventListener(type: string, listener: Listener): void {
    this.listeners.set(type.toLowerCase(), listener);
  }

  removeEventListener(type: string): void {
    this.listeners.delete(type.toLowerCase());
  }

  dispatch(type: string, more: object = {}): void {
    const event: FakeEvent = { ...more, type, target: this, currentTarget: this, defaultPrevented: false,
      preventDefault: () => { event.defaultPrevented = true; } };
    this.listeners.get(type)?.call(this, event);
  }

  focus(): void {
    this.ownerDocument.activeElement = this;
  }

  /** A file input opens nothing here; a test puts its own in place to count. */
  click(): void {}

  /** Where a list hangs is measured in a real browser only. */
  readonly style = { setProperty: (): void => {} };

  getBoundingClientRect(): { top: number; bottom: number } {
    return { top: 0, bottom: 0 };
  }

  contains(other: FakeNode | null): boolean {
    for (let at = other; at !== null; at = at.parentNode) {
      if (at === this) return true;
    }
    return false;
  }

  showModal(): void {
    this.open = true;
  }

  close(): void {
    this.open = false;
  }

  /** Every element below this one, in document order. */
  all(): FakeElement[] {
    return this.childNodes.flatMap((node) => node instanceof FakeElement ? [node, ...node.all()] : []);
  }

  /** Only the selectors the views use: a tag name, or the first text field of a card. */
  querySelectorAll(selector: string): FakeElement[] {
    if (selector === "input:not([readonly]):not([type=checkbox])") {
      return this.all().filter((node) => node.localName === "input" && node.type !== "checkbox"
        && node.attrs.get("readonly") === undefined && !(node as unknown as { readOnly?: boolean }).readOnly);
    }
    // a tooltip's bubble, to place it: a real browser only (there is nothing to measure here)
    if (selector === ":scope > .tooltip-bubble") return [];
    if (!/^[a-z0-9]+$/.test(selector)) throw new Error(`the test DOM doesn't know "${selector}"`);
    return this.all().filter((node) => node.localName === selector);
  }

  querySelector(selector: string): FakeElement | null {
    return this.querySelectorAll(selector)[0] ?? null;
  }
}

export class FakeDocument {
  activeElement: FakeElement | null = null;
  readonly body: FakeElement = this.createElement("body");

  createElement(name: string): FakeElement {
    return new FakeElement(name, this);
  }

  createElementNS(_namespace: string, name: string): FakeElement {
    return new FakeElement(name, this);
  }

  createTextNode(data: string): FakeNode {
    return new FakeNode(3, data);
  }

  private readonly listeners = new Map<string, (event: object) => void>();

  addEventListener(type: string, listener: (event: object) => void): void {
    this.listeners.set(type, listener);
  }

  removeEventListener(type: string): void {
    this.listeners.delete(type);
  }

  /** A key or a press somewhere on the page, for whoever listens on the whole document. */
  dispatch(type: string, event: object): void {
    this.listeners.get(type)?.(event);
  }

  querySelector(): null {
    return null;
  }
}

class FakeFormData {
  private readonly form: FakeElement;

  constructor(form: FakeElement) {
    this.form = form;
  }

  get(name: string): string | null {
    const field = this.form.all().find((node) => node.name === name);
    if (field === undefined || (field.type === "checkbox" && !field.checked)) return null;
    return field.type === "checkbox" ? "on" : field.value;
  }
}

/** Puts the DOM where Preact and the views look for it, and hands out a place to render into. */
export function fakeDom(): { document: FakeDocument; root: FakeElement; container: Element } {
  const document = new FakeDocument();
  Object.assign(globalThis, { document, HTMLElement: FakeElement, HTMLFormElement: FakeElement,
    HTMLInputElement: FakeElement, HTMLSelectElement: FakeElement, HTMLTextAreaElement: FakeElement, FormData: FakeFormData,
    requestAnimationFrame: (run: () => void) => setTimeout(run, 0),
    cancelAnimationFrame: (id: ReturnType<typeof setTimeout>) => clearTimeout(id),
    window: { scrollBy: (): void => {} } });
  const root = document.createElement("div");
  return { document, root, container: root as unknown as Element };
}

/** Lets Preact draw what a press changed. */
export const settle = (): Promise<void> => new Promise((done) => setTimeout(done, 5));
