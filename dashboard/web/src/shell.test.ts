import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { ROUTES, type NavigationEnv } from "./router.ts";
import { BARE_PAGES, mayOpen, PLACEHOLDER_STATE, SETTINGS_PAGES, Shell, VIEW_LABELS } from "./shell.ts";
import type { Role } from "./views/types.ts";
import { isVerboseTooltips, LONG_PRESS_MS, LongPress, setVerboseTooltips, tabStops, Tooltip } from "./components/tooltip.ts";

const APP_ROUTES = ROUTES.filter((route) => !BARE_PAGES.includes(route.name));

test("sign-in and setup are shown without the frame", () => {
  for (const name of BARE_PAGES) {
    const html = shell(`/${name}`, null);
    assert.ok(html.includes(`data-view="${name}"`), name);
    assert.ok(!html.includes("<nav") && !html.includes("topbar"), name);
  }
  assert.deepEqual(ROUTES.filter((route) => !APP_ROUTES.includes(route)).map((route) => route.path),
    ["/login", "/setup"]);
});

function fakeEnv(path = "/"): NavigationEnv {
  return {
    pathname: () => path,
    pushState: () => {},
    replaceState: () => {},
    onPopState: () => () => {},
  };
}

/** The frame at `path` for a reader with this role (null = not known yet). */
const shell = (path: string, role: Role | null = "owner"): string =>
  render(h(Shell, { env: fakeEnv(path), state: { ...PLACEHOLDER_STATE, role } }));

/** The links of one navigation, as [path, whether it is marked]. */
function links(html: string, label: string): [string, string | null][] {
  const nav = new RegExp(`<nav[^>]*aria-label="${label}"[^>]*>(.*?)</nav>`).exec(html)?.[1] ?? "";
  return [...nav.matchAll(/<a ([^>]*)>/g)].map((match) => [
    /href="([^"]*)"/.exec(match[1] ?? "")?.[1] ?? "",
    /aria-current="([^"]*)"/.exec(match[1] ?? "")?.[1] ?? null,
  ]);
}

test("the menu holds the main pages, the others sit under Settings", () => {
  const home = shell("/");
  assert.deepEqual(links(home, "Pages").map(([path]) => path),
    ["/", "/queue", "/stalled", "/decisions", "/docs", "/settings"]);
  assert.deepEqual(links(home, "Settings pages"), []);
  assert.ok(!home.includes(">More<"));
  // every route is reachable from one of the two
  const settings = shell("/settings");
  const reachable = [...links(settings, "Pages"), ...links(settings, "Settings pages")].map(([path]) => path);
  for (const route of APP_ROUTES) {
    assert.ok(reachable.includes(route.path), `no link to ${route.name}`);
  }
});

test("a page under Settings marks Settings and itself", () => {
  for (const route of ROUTES.filter((entry) => SETTINGS_PAGES.includes(entry.name))) {
    const html = shell(route.path);
    assert.deepEqual(links(html, "Pages").filter(([, current]) => current !== null),
      [["/settings", route.name === "settings" ? "page" : "true"]], route.name);
    assert.deepEqual(links(html, "Settings pages").filter(([, current]) => current !== null),
      [[route.path, "page"]], route.name);
    assert.ok(html.includes("<h1>Settings</h1>"));
    if (route.name !== "settings") assert.ok(html.includes(`>${VIEW_LABELS[route.name]}<`));
  }
});

test("nobody but an owner gets the pages about the whole install, in the menu or by address (D-298, D-299)", () => {
  const owners = ["/stalled", "/window", "/status", "/host"];
  for (const [role, hidden, first] of [
    ["manager", owners, "/settings"],
    ["editor", [...owners, "/settings"], "/account"],
    ["viewer", [...owners, "/settings"], "/account"],
  ] as const) {
    const main = links(shell("/", role), "Pages").map(([path]) => path);
    assert.deepEqual(main, ["/", "/queue", "/decisions", "/docs", first], role);
    const under = links(shell(first, role), "Settings pages").map(([path]) => path);
    assert.ok(under.includes(first), role);
    for (const route of APP_ROUTES) {
      const isHidden = hidden.some((path) => path === route.path);
      assert.equal(!main.includes(route.path) && !under.includes(route.path), isHidden, `${role}: ${route.name}`);
      const page = shell(route.path, role);
      assert.equal(page.includes("No such page."), isHidden, `${role}: ${route.path}`);
      assert.equal(page.includes(`data-view="${route.name}"`), !isHidden, `${role}: ${route.path}`);
    }
  }
});

test("while the role isn't known, nothing of the owner's is offered and its address says so", () => {
  assert.equal(PLACEHOLDER_STATE.role, null);
  assert.deepEqual(ROUTES.filter((route) => !mayOpen(null, route.name)).map((route) => route.name).sort(),
    ["host", "settings", "stalled", "status", "window"]);
  const html = shell("/stalled", null);
  assert.ok(html.includes("Not loaded yet.") && !html.includes("No such page."));
  assert.ok(!links(html, "Pages").some(([path]) => path === "/stalled"));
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
  const html = shell("/stalled");
  assert.ok(html.includes('data-view="stalled"'));
  assert.ok(html.includes("ready yet."));
});

test("a tooltip's text belongs to what takes the focus: the button itself, or the wrapper", () => {
  const button = render(h(Tooltip, { short: "Explains it.", verbose: "At length.", control: true, children: h("button", null, "Go") }));
  const id = /<span id="([^"]+)" class="tooltip-bubble"/.exec(button)?.[1];
  assert.ok(id !== undefined && button.includes(`<button aria-describedby="${id}">`), button);
  assert.equal(button.match(/aria-describedby/g)?.length, 1);
  const text = render(h(Tooltip, { short: "Explains it.", verbose: "At length.", children: "x" }));
  const own = /<span id="([^"]+)" class="tooltip-bubble"/.exec(text)?.[1];
  assert.ok(own !== undefined && /^<span[^>]*aria-describedby="([^"]+)"/.exec(text)?.[1] === own, text);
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

test("a finger held still opens a tooltip and takes its click; a moved one and a mouse don't (D-458)", (t) => {
  t.mock.timers.enable({ apis: ["setTimeout"] });
  let opened = 0;
  const press = new LongPress(() => { opened += 1; });
  press.down(10, 10, "touch");
  t.mock.timers.tick(LONG_PRESS_MS - 1);
  assert.equal(opened, 0);
  press.move(14, 12);
  t.mock.timers.tick(1);
  assert.equal(opened, 1);
  press.end();
  assert.equal(press.takeClick(), true);
  assert.equal(press.takeClick(), false);
  // a short tap, a scroll (moved or taken over by the browser) and a mouse
  press.down(10, 10, "touch");
  press.end();
  press.down(10, 10, "touch");
  press.move(10, 40);
  press.down(10, 10, "pen");
  press.reset();
  press.down(10, 10, "mouse");
  t.mock.timers.tick(LONG_PRESS_MS * 2);
  assert.equal(opened, 1);
  assert.equal(press.takeClick(), false);
});

test("Tab stops once per section, on the one last stood on; plain text inside an explanation adds no description",
  () => {
    const stops = ["a1", "a2", "b1", "b2"];
    assert.deepEqual([...tabStops(stops, (stop) => stop[0], (stop) => stop === "b2")], ["a1", "b2"]);
    const html = render(h(Tooltip, { short: "Section.", verbose: "At length.", as: "div", content: true,
      children: h(Tooltip, { short: "Text.", verbose: "At length.", as: "p", content: true, children: "words" }) }));
    assert.equal((html.match(/aria-describedby/g) ?? []).length, 1);
  });
