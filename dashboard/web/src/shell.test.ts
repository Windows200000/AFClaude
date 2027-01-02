import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { ROUTES, type NavigationEnv } from "./router.ts";
import { BARE_PAGES, mayOpen, PLACEHOLDER_STATE, SETTINGS_PAGES, Shell, VIEW_LABELS } from "./shell.ts";
import type { Role } from "./views/types.ts";
import { LONG_PRESS_MS, LongPress, tabStops, Tooltip } from "./components/tooltip.ts";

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

/** The tiles of the board, by where they lead. */
const tiles = (html: string): string[] => [...html.matchAll(/<a class="door [^"]*" href="([^"]*)"/g)].map((match) => match[1]!);

test("the menu holds the main pages, the others are tiles on the Settings board", () => {
  const home = shell("/");
  assert.deepEqual(links(home, "Pages").map(([path]) => path),
    ["/", "/queue", "/priority", "/chats", "/decisions", "/settings"]);
  assert.deepEqual(links(home, "Settings pages"), []);
  assert.ok(!home.includes(">More<"));
  // every route is reachable from the menu or the board
  const board = shell("/settings");
  assert.deepEqual(links(board, "Settings pages"), []);
  const reachable = [...links(board, "Pages").map(([path]) => path), ...tiles(board)];
  for (const route of APP_ROUTES) assert.ok(reachable.includes(route.path), `no link to ${route.name}`);
});

test("a page behind the board marks Settings and itself, and has the way back", () => {
  for (const route of ROUTES.filter((entry) => SETTINGS_PAGES.includes(entry.name))) {
    const html = shell(route.path);
    assert.deepEqual(links(html, "Pages").filter(([, current]) => current !== null),
      [["/settings", "true"]], route.name);
    assert.deepEqual(links(html, "Settings pages").filter(([, current]) => current !== null),
      [[route.path, "page"]], route.name);
    assert.ok(html.includes("‹ Settings"));
    assert.ok(html.includes(`>${VIEW_LABELS[route.name]}<`));
  }
});

test("nobody but an owner gets the pages about the whole install, in the menu, on the board or by address (D-298, D-299)", () => {
  const owners = ["/window", "/host", "/settings/sign-in", "/settings/config"];
  const noRoles = ["/people"];
  const viewerNot = ["/prompts"];
  for (const [role, hidden] of [
    ["manager", owners],
    ["editor", [...owners, ...noRoles]],
    ["viewer", [...owners, ...noRoles, ...viewerNot]],
  ] as const) {
    const main = links(shell("/", role), "Pages").map(([path]) => path);
    assert.deepEqual(main, ["/", "/queue", "/priority", "/chats", "/decisions", "/settings"], role);
    const on = tiles(shell("/settings", role));
    for (const route of APP_ROUTES) {
      const isHidden = hidden.some((path) => path === route.path);
      assert.equal(!main.includes(route.path) && !on.includes(route.path), isHidden, `${role}: ${route.name}`);
      const page = shell(route.path, role);
      assert.equal(page.includes("No such page."), isHidden, `${role}: ${route.path}`);
      assert.equal(page.includes(`data-view="${route.name}"`), !isHidden, `${role}: ${route.path}`);
    }
  }
});

test("on Chats only the owner gets the stopped ones; everyone the running ones (D-299)", () => {
  for (const role of ["owner", "manager", "viewer"] as const) {
    const html = render(h(Shell, { env: fakeEnv("/chats"), state: { ...PLACEHOLDER_STATE, role },
      stalled: h("p", null, "the stopped"), driven: h("p", null, "the running") }));
    assert.equal(html.includes("the stopped"), role === "owner", role);
    assert.ok(html.includes("the running"), role);
  }
});

test("while the role isn't known, nothing of the owner's is offered and its address says so", () => {
  assert.equal(PLACEHOLDER_STATE.role, null);
  assert.deepEqual(ROUTES.filter((route) => !mayOpen(null, route.name)).map((route) => route.name).sort(),
    ["general", "host", "people", "prompts", "signin", "window"]);
  const html = shell("/window", null);
  assert.ok(html.includes("Not loaded yet.") && !html.includes("No such page."));
});

test("without data the top bar shows no value, no switch and no count", () => {
  const html = render(h(Shell, { env: fakeEnv("/") }));
  assert.equal(PLACEHOLDER_STATE.ready, false);
  for (const text of ['class="pill', 'class="badge"']) {
    assert.ok(!html.includes(text), `must not show: ${text}`);
  }
});

test("without a role: an empty Home with the two facts, Home and Settings, no postbox (D-622)", () => {
  const at = (path: string): string => render(h(Shell, { env: fakeEnv(path), noRole: true }));
  const home = at("/");
  assert.ok(home.includes("You&#39;re signed in. An owner has to give you access.")
    || home.includes("You're signed in. An owner has to give you access."));
  for (const text of [">Projects<", ">Chats<", ">Priority<", ">Decisions<", "postbox", 'class="pill', "<textarea"]) {
    assert.ok(!home.includes(text), `must not show: ${text}`);
  }
  assert.ok(home.includes(">Settings<") && home.includes('aria-label="Dark mode"'));
  const settings = at("/settings");
  assert.ok(settings.includes("door--account") && !settings.includes("door--general")
    && !settings.includes("door--audit") && !settings.includes("door--colors"));
  assert.ok(at("/queue").includes("No such page.") && at("/audit").includes("No such page."));
});

test("an unknown path renders the not_found view, not a crash", () => {
  const html = render(h(Shell, { env: fakeEnv("/nope") }));
  assert.ok(html.includes("No such page."));
});

test("a known path renders its view placeholder", () => {
  const html = shell("/chats");
  assert.ok(html.includes('data-view="chats"'));
  assert.ok(html.includes("ready yet."));
});

test("a tooltip's text belongs to what takes the focus: the button itself, or the wrapper", () => {
  const button = render(h(Tooltip, { text: "Explains it. At length.", control: true, children: h("button", null, "Go") }));
  const id = /<span id="([^"]+)" class="tooltip-bubble"/.exec(button)?.[1];
  assert.ok(id !== undefined && button.includes(`<button aria-describedby="${id}">`), button);
  assert.equal(button.match(/aria-describedby/g)?.length, 1);
  const text = render(h(Tooltip, { text: "Explains it. At length.", children: "x" }));
  const own = /<span id="([^"]+)" class="tooltip-bubble"/.exec(text)?.[1];
  assert.ok(own !== undefined && /^<span[^>]*aria-describedby="([^"]+)"/.exec(text)?.[1] === own, text);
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
    const html = render(h(Tooltip, { text: "Section. At length.", as: "div", content: true,
      children: h(Tooltip, { text: "Text. At length.", as: "p", content: true, children: "words" }) }));
    assert.equal((html.match(/aria-describedby/g) ?? []).length, 1);
  });
