import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { ROUTES, type NavigationEnv } from "./router.ts";
import { PLACEHOLDER_STATE, SETTINGS_PAGES, Shell, VIEW_LABELS } from "./shell.ts";
import { isVerboseTooltips, setVerboseTooltips, Tooltip } from "./components/tooltip.ts";

function fakeEnv(path = "/"): NavigationEnv {
  return {
    pathname: () => path,
    pushState: () => {},
    replaceState: () => {},
    onPopState: () => () => {},
  };
}

/** The links of one navigation, as [path, whether it is marked]. */
function links(html: string, label: string): [string, string | null][] {
  const nav = new RegExp(`<nav[^>]*aria-label="${label}"[^>]*>(.*?)</nav>`).exec(html)?.[1] ?? "";
  return [...nav.matchAll(/<a ([^>]*)>/g)].map((match) => [
    /href="([^"]*)"/.exec(match[1] ?? "")?.[1] ?? "",
    /aria-current="([^"]*)"/.exec(match[1] ?? "")?.[1] ?? null,
  ]);
}

test("the menu holds the main pages, the others sit under Settings", () => {
  const home = render(h(Shell, { env: fakeEnv("/") }));
  assert.deepEqual(links(home, "Pages").map(([path]) => path),
    ["/", "/queue", "/stalled", "/decisions", "/docs", "/settings"]);
  assert.deepEqual(links(home, "Settings pages"), []);
  assert.ok(!home.includes(">More<"));
  // every route is reachable from one of the two
  const settings = render(h(Shell, { env: fakeEnv("/settings") }));
  const reachable = [...links(settings, "Pages"), ...links(settings, "Settings pages")].map(([path]) => path);
  for (const route of ROUTES) {
    assert.ok(reachable.includes(route.path), `no link to ${route.name}`);
  }
});

test("a page under Settings marks Settings and itself", () => {
  for (const route of ROUTES.filter((entry) => SETTINGS_PAGES.includes(entry.name))) {
    const html = render(h(Shell, { env: fakeEnv(route.path) }));
    assert.deepEqual(links(html, "Pages").filter(([, current]) => current !== null),
      [["/settings", route.name === "settings" ? "page" : "true"]], route.name);
    assert.deepEqual(links(html, "Settings pages").filter(([, current]) => current !== null),
      [[route.path, "page"]], route.name);
    assert.ok(html.includes("<h1>Settings</h1>"));
    if (route.name !== "settings") assert.ok(html.includes(`>${VIEW_LABELS[route.name]}<`));
  }
});

test("without data the top bar shows no value, no switch and no count", () => {
  const html = render(h(Shell, { env: fakeEnv("/") }));
  assert.equal(PLACEHOLDER_STATE.ready, false);
  for (const text of ['class="pill', 'class="badge"']) {
    assert.ok(!html.includes(text), `must not show: ${text}`);
  }
});

test("an unknown path renders the not_found view, not a crash", () => {
  const html = render(h(Shell, { env: fakeEnv("/nope") }));
  assert.ok(html.includes("No such page."));
});

test("a known path renders its view placeholder", () => {
  const html = render(h(Shell, { env: fakeEnv("/stalled") }));
  assert.ok(html.includes('data-view="stalled"'));
  assert.ok(html.includes("ready yet."));
});

test("the tooltip renders its short text by default and swaps to verbose when toggled", () => {
  setVerboseTooltips(false);
  const short = render(h(Tooltip, { short: "short text", verbose: "much longer explanation", children: "x" }));
  assert.ok(short.includes("short text"));
  assert.ok(!short.includes("much longer explanation"));

  setVerboseTooltips(true);
  assert.equal(isVerboseTooltips(), true);
  const verbose = render(h(Tooltip, { short: "short text", verbose: "much longer explanation", children: "x" }));
  assert.ok(verbose.includes("much longer explanation"));
  setVerboseTooltips(false);   // leave global state as found for later tests in this process
});

test("a tooltip with no verbose text keeps the short one even when the toggle is on", () => {
  setVerboseTooltips(true);
  const html = render(h(Tooltip, { short: "only text", children: "x" }));
  assert.ok(html.includes("only text"));
  setVerboseTooltips(false);
});
