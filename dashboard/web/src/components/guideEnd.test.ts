// However the guide ends, the "?" is told; its Skip ends it. Set-up's has none.
import assert from "node:assert/strict";
import { test } from "node:test";
import { endGuide, guiding, onGuideEnd, startGuide, startSetupGuide } from "./guide.ts";

interface Fake {
  textContent: string;
  className: string;
  readonly made: Fake[];
  readonly on: Record<string, () => void>;
}

test("behind \"?\" Skip ends it, set-up's has none; every end lets the \"?\" go", (t) => {
  const made: Fake[] = [];
  const element = () => {
    const one: Record<string, unknown> = { textContent: "", className: "", made: [], on: {}, style: { setProperty: () => {} },
      setAttribute: () => {}, remove: () => {}, contains: () => false, closest: () => null, querySelector: () => null,
      querySelectorAll: () => [], childNodes: [], children: [], parentElement: null, matches: () => false, isConnected: true,
      getBoundingClientRect: () => ({ left: 0, top: 300, width: 100, height: 40, bottom: 340 }) };
    one["contains"] = (other: unknown) => other === one;
    one["append"] = (...children: Fake[]) => (one["made"] as Fake[]).push(...children);
    one["addEventListener"] = (type: string, listener: () => void) => {
      (one["on"] as Record<string, () => void>)[type] = listener;
    };
    made.push(one as unknown as Fake);
    return one;
  };
  const parts = [element(), element()];
  Object.assign(globalThis, { requestAnimationFrame: () => 0, window: { innerHeight: 800, addEventListener: () => {} },
    document: { createElement: element, body: { append: () => {} }, addEventListener: () => {},
      querySelector: () => null, querySelectorAll: (which: string) => which === ".tooltip" ? parts : [] },
    getComputedStyle: () => new Proxy({ getPropertyValue: () => "" } as Record<string, unknown>,
      { get: (target, name) => name in target ? target[name as string] : "" }) });
  t.after(() => {
    endGuide();
    Object.assign(globalThis, { document: undefined, window: undefined, requestAnimationFrame: undefined });
  });
  let let_go = 0;
  onGuideEnd(() => { let_go += 1; });
  const from = element() as unknown as HTMLElement;
  const skip = () => made.filter((one) => one.className === "guide-skip").at(-1)!;

  // set-up's has no Skip (D-624)
  let done = 0;
  startSetupGuide(from, () => { done += 1; });
  assert.equal(skip(), undefined);
  endGuide();
  assert.deepEqual([done, let_go, guiding()], [0, 1, false]);

  startGuide(from, false);
  skip().on["click"]!();
  assert.deepEqual([let_go, guiding()], [2, false]);

  startGuide(from, false);
  endGuide();
  assert.equal(let_go, 3);
});
