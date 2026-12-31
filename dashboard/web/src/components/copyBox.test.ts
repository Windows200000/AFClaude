// The Copy button (D-680): both ways to the clipboard, and what is said and selected when neither works.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { rich } from "../richText.ts";
import { settle, type FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { COPIED, NOT_COPIED } from "./copyBox.ts";

const CODE = "docker exec -it one claude auth login";

interface Way { readonly secure: boolean; readonly clipboard: "takes" | "refuses"; readonly field: boolean }

async function press(way: Way) {
  const written: string[] = [];
  const fields: string[] = [];
  const selected: unknown[] = [];
  Object.defineProperty(globalThis, "isSecureContext", { value: way.secure, configurable: true });
  Object.defineProperty(globalThis, "navigator", { configurable: true, value: { clipboard: { writeText: (text: string) => {
    if (way.clipboard === "refuses") return Promise.reject(new Error("refused"));
    written.push(text);
    return Promise.resolve();
  } } } });
  const page = mount(h("div", null, rich(`Run:\n\`\`\`\n${CODE}\n\`\`\``)));
  const button = page.button("Copy") as FakeElement & { closest(selector: string): FakeElement };
  const all = page.root.all();
  const box = all.find((element) => (element as unknown as { className?: string }).className === "cp")!;
  const row = all.find((element) => (element as unknown as { className?: string }).className === "cp-row")!;
  const code = all.find((element) => element.localName === "code")!;
  const fakePage = {
    activeElement: null,
    createElement: () => {
      const field = button.ownerDocument.createElement("textarea") as unknown as Record<string, unknown>;
      Object.assign(field, { select: () => {}, setSelectionRange: () => {} });
      return field;
    },
    execCommand: () => {
      fields.push(String((row.all().find((element) => element.localName === "textarea") as unknown as
        { value: string }).value));
      return way.field;
    },
    createRange: () => ({ selectNodeContents: (element: unknown) => { selected.push(element); } }),
    getSelection: () => ({ removeAllRanges: () => {}, addRange: () => {} }),
  };
  Object.defineProperty(button, "closest", { value: (selector: string) => selector === ".cp" ? box : row });
  Object.defineProperty(row, "ownerDocument", { value: fakePage, configurable: true });
  Object.defineProperty(box, "querySelector", { value: () => code });
  Object.defineProperty(code, "ownerDocument", { value: fakePage, configurable: true });
  await page.press(button);
  await settle();
  const said = all.find((element) => element.getAttribute("role") === "status")!.textContent;
  return { written, fields, selected: selected.length, said,
    left: row.all().filter((element) => element.localName === "textarea").length };
}

test("the clipboard gets exactly the text, no line break added", async () => {
  assert.deepEqual(await press({ secure: true, clipboard: "takes", field: false }),
    { written: [CODE], fields: [], selected: 0, said: COPIED, left: 0 });
});

test("a page without the clipboard, or refused it, copies by a hidden field that goes again", async () => {
  for (const way of [{ secure: false, clipboard: "takes", field: true },
    { secure: true, clipboard: "refuses", field: true }] as const) {
    assert.deepEqual(await press(way), { written: [], fields: [CODE], selected: 0, said: COPIED, left: 0 });
  }
});

test("when both ways fail it says so and selects the text", async () => {
  assert.deepEqual(await press({ secure: false, clipboard: "refuses", field: false }),
    { written: [], fields: [CODE], selected: 1, said: NOT_COPIED, left: 0 });
});
