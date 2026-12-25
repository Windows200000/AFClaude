// A screen rendered into the fake DOM, to be filled in and pressed. Only tests import it.
import assert from "node:assert/strict";
import { render, type VNode } from "preact";
import { fakeDom, settle, type FakeElement } from "./dom.ts";
import type { NavigationEnv } from "../router.ts";

export function browser(start: string): { readonly env: NavigationEnv; path: () => string } {
  let path = start;
  return {
    env: {
      pathname: () => path,
      pushState: (next) => { path = next; },
      replaceState: (next) => { path = next; },
      onPopState: () => () => {},
    },
    path: () => path,
  };
}

// a page that reads again every minute (data/load.ts) must not keep a finished test running
const interval = globalThis.setInterval;
globalThis.setInterval = ((run: () => void, ms?: number) => {
  const timer = interval(run, ms);
  timer.unref();
  return timer;
}) as typeof globalThis.setInterval;

export function mount(node: unknown) {
  const dom = fakeDom();
  render(node as VNode, dom.container);
  const find = (tag: string, test: (element: FakeElement) => boolean): FakeElement => {
    const found = dom.root.querySelectorAll(tag).find(test);
    assert.ok(found !== undefined, `no such ${tag}: ${dom.root.textContent}`);
    return found;
  };
  const field = (name: string): FakeElement => find("input", (input) => input.name === name);
  return {
    ...dom,
    field,
    text: (): string => dom.root.textContent,
    button: (text: string): FakeElement => find("button", (button) => button.textContent === text),
    /** A block that opens in place, by its name (views/shapes.ts). */
    block: (name: string): FakeElement => find("button", (button) => button.getAttribute("aria-label") === name),
    alert: (): FakeElement | undefined =>
      dom.root.all().find((element) => element.getAttribute("role") === "alert"),
    /** Fills the named fields of the form that has the first of them, and sends it. */
    async send(values: Record<string, string>): Promise<void> {
      for (const [name, value] of Object.entries(values)) field(name).value = value;
      const first = Object.keys(values)[0] ?? "";
      find("form", (form) => form.all().includes(field(first))).dispatch("submit");
      await settle();
    },
    async press(element: FakeElement): Promise<void> {
      element.dispatch("click");
      await settle();
    },
    /** Waits for an answer of the made-up server to be drawn. */
    async until(shown: () => boolean): Promise<void> {
      for (let tries = 0; !shown(); tries += 1) {
        assert.ok(tries < 200, `never shown: ${dom.root.textContent}`);
        await settle();
      }
    },
    async redraw(next: unknown): Promise<void> {
      render(next as VNode, dom.container);
      await settle();
    },
  };
}
