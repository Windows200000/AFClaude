import assert from "node:assert/strict";
import { readFile } from "node:fs/promises";
import { afterEach, test } from "node:test";
import { chooseTheme, showTheme, storedTheme, THEME_COLORS, THEME_KEY } from "./theme.ts";

const attributes = new Map<string, string>();

function browser(storage: { getItem(key: string): string | null; setItem(key: string, value: string): void }): void {
  Object.defineProperty(globalThis, "localStorage", { value: storage, configurable: true });
  const meta = (name: string) => ({
    setAttribute: (_attribute: string, value: string) => { attributes.set(name, value); },
  });
  Object.defineProperty(globalThis, "document", { configurable: true, value: {
    documentElement: { setAttribute: (name: string, value: string) => { attributes.set(name, value); } },
    querySelector: (selector: string) => meta(/name="([^"]+)"/.exec(selector)?.[1] ?? selector),
  } });
}

function memory() {
  const kept = new Map<string, string>();
  return { kept, getItem: (key: string) => kept.get(key) ?? null,
    setItem: (key: string, value: string) => { kept.set(key, value); } };
}

afterEach(() => {
  attributes.clear();
  Reflect.deleteProperty(globalThis, "localStorage");
  Reflect.deleteProperty(globalThis, "document");
});

test("dark until the reader switches, and the choice is kept", () => {
  const storage = memory();
  browser(storage);
  assert.equal(storedTheme(), "dark");
  chooseTheme("light");
  assert.equal(attributes.get("data-theme"), "light");
  // the browser's own colours follow the look
  assert.deepEqual([attributes.get("color-scheme"), attributes.get("theme-color")], ["light", THEME_COLORS.light]);
  assert.equal(storage.kept.get(THEME_KEY), "light");
  assert.equal(storedTheme(), "light");
  chooseTheme("dark");
  assert.equal(storedTheme(), "dark");
  storage.kept.set(THEME_KEY, "purple");
  assert.equal(storedTheme(), "dark");
});

test("a browser that refuses storage still shows dark and still switches", () => {
  const refuses = (): never => { throw new Error("SecurityError"); };
  browser({ getItem: refuses, setItem: refuses });
  assert.equal(storedTheme(), "dark");
  showTheme(storedTheme());
  assert.equal(attributes.get("data-theme"), "dark");
  chooseTheme("light");
  assert.equal(attributes.get("data-theme"), "light");
});

test("the browser's colours are the page's own", async () => {
  const css = await readFile(new URL("./styles.css", import.meta.url), "utf8");
  assert.ok(css.indexOf(`--bg: ${THEME_COLORS.dark};`) < css.indexOf(`--bg: ${THEME_COLORS.light};`));
  assert.ok(css.includes(`--bg: ${THEME_COLORS.dark};`) && css.includes(`--bg: ${THEME_COLORS.light};`));
});

test("the look ignores the system's setting and is set before the first paint, with no inline script", async () => {
  const read = (file: string) => readFile(new URL(file, import.meta.url), "utf8");
  assert.ok(!(await read("./styles.css")).includes("prefers-color-scheme"));
  for (const template of ["./index.template.html", "./preview/index.template.html"]) {
    const html = await read(template);
    const boot = html.indexOf('<script src="__THEME_JS__"></script>');
    assert.ok(boot > 0 && boot < html.indexOf('rel="stylesheet"'), template);
    assert.ok([...html.matchAll(/<script([^>]*)>/g)].every(([, attrs]) => attrs?.includes("src=")), template);
    assert.ok(html.includes('<meta name="color-scheme" content="dark" />'), template);
    assert.ok(html.includes(`<meta name="theme-color" content="${THEME_COLORS.dark}" />`), template);
  }
});
