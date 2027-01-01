// The real app with every page's adapter replaced: each address shows its page's screen, mounted when opened;
// a page without one says it isn't ready. The preview's demo data is in none of this.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { App } from "../app.ts";
import { PLACEHOLDER_STATE } from "../shell.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { SCREENS, type Page, type Screens } from "./index.ts";
import type { Screen, ScreenContext } from "./screen.ts";

const ADDRESSES: Readonly<Record<Page, string>> = {
  home: "/", projects: "/queue", priority: "/priority", chats: "/chats", decisions: "/decisions",
  settings: "/settings/config", hours: "/window", colors: "/settings/colours", people: "/people",
  prompts: "/prompts", audit: "/audit", server: "/host", signin: "/settings/sign-in",
};

async function open(start: string, screens: Screens) {
  const at = browser(start);
  const page = mount(h(App, { env: at.env, client: new FakeServer().client(), screens }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  await page.until(() => !page.text().includes("Enter your code"));
  return { page, path: at.path };
}

function fake(seen: string[]): Screens {
  const named = (name: string): Screen => ({ ctx }: { readonly ctx: ScreenContext }) => {
    seen.push(`${name} ${ctx.path} ${ctx.role}`);
    return h("div", null, [`screen of ${name}`, h("a", ctx.link(`${ctx.path}/7`), "one")]);
  };
  return {
    pages: Object.fromEntries(Object.keys(ADDRESSES).map((page) => [page, named(page)])) as Screens["pages"],
    board: ({ pages }) => h("div", null, `board of ${pages.length} tiles`),
    shell: (ctx) => ({ ...PLACEHOLDER_STATE, ready: true, role: ctx.role, canPause: false, backupFailing: "41d" }),
    postbox: null,
  };
}

// which page is connected is each adapter's own test; this file holds for any of them
const NONE: Screens = {
  pages: Object.fromEntries(Object.keys(ADDRESSES).map((page) => [page, null])) as Screens["pages"],
  board: null,
  shell: null,
  postbox: null,
};

test("every page has a place in the app", () => {
  assert.deepEqual(Object.keys(SCREENS.pages).sort(), Object.keys(ADDRESSES).sort());
});

test("each address shows its page's screen, the top bar its adapter's state", async () => {
  for (const [name, address] of Object.entries(ADDRESSES)) {
    const seen: string[] = [];
    const { page } = await open(address, fake(seen));
    await page.until(() => page.text().includes(`screen of ${name}`));
    assert.deepEqual([...new Set(seen)], [`${name} ${address} owner`]);      // no other page was mounted
    assert.ok(page.text().includes("No new safety copy for 41d"));
  }
});

test("a link inside a page moves the address and the page hears it", async () => {
  const seen: string[] = [];
  const { page, path } = await open("/queue", fake(seen));
  await page.until(() => page.text().includes("screen of projects"));
  await page.press(page.root.querySelectorAll("a").find((a) => a.textContent === "one")!);
  await page.until(() => path() === "/queue/7" && seen.includes("projects /queue/7 owner"));
});

test("the Settings board is drawn by its adapter", async () => {
  const { page } = await open("/settings", fake([]));
  await page.until(() => page.text().includes("board of 9 tiles"));
});

test("a page without an adapter says so, with nothing made up", async () => {
  for (const address of Object.values(ADDRESSES)) {
    const { page } = await open(address, NONE);
    await page.until(() => page.text().includes("This page isn't ready yet."));
  }
});
