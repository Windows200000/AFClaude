import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { ROUTES, type NavigationEnv } from "./router.ts";
import { PLACEHOLDER_STATE, Shell, VIEW_LABELS } from "./shell.ts";
import { isVerboseTooltips, setVerboseTooltips, Tooltip } from "./components/tooltip.ts";

function fakeEnv(path = "/"): NavigationEnv {
  return {
    pathname: () => path,
    pushState: () => {},
    replaceState: () => {},
    onPopState: () => () => {},
  };
}

test("the shell renders one nav link per page, by its plain name", () => {
  const html = render(h(Shell, { env: fakeEnv("/") }));
  for (const route of ROUTES) {
    assert.ok(html.includes(`>${VIEW_LABELS[route.name]}<`), `missing nav link for ${route.name}`);
  }
});

test("without data the top bar shows no value, no switch and no count", () => {
  const html = render(h(Shell, { env: fakeEnv("/") }));
  assert.equal(PLACEHOLDER_STATE.ready, false);
  for (const text of ["Tonight", "Week end", 'class="pill', 'class="badge"']) {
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
