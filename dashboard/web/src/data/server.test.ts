import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { DoubtOut, ServerResponse } from "../api/types.gen.ts";
import { FIXTURES } from "../preview/fixtures.ts";
import { render } from "preact-render-to-string";
import { problems } from "../views/healthModel.ts";
import { ServerPage, type ServerActions } from "../views/server.ts";
import { GUIDE_PATH } from "../views/computerGuide.ts";
import { doubtOf, NOT_BUILT, screen, serverState } from "./server.ts";
import type { ScreenContext } from "./screen.ts";

const ACTIONS: ServerActions = { check: () => {}, copyNow: () => {}, look: async () => [], rollback: async () => false,
  makeMove: () => {}, download: () => {}, reload: () => {} };
const page = (read: ServerResponse): string =>
  render(h(ServerPage, { data: { load: "ok", ...serverState(read, "UTC") }, actions: ACTIONS }));
const doubt = (kind: DoubtOut["kind"], since: string | null = null): DoubtOut => ({ kind, since });

test("connected", () => assert.ok(screen !== null));

test("with everything read and well the verdict is All fine, with the computers and their last visit", () => {
  const html = page(FIXTURES.server);
  assert.ok(html.includes("All fine"));
  assert.ok(html.includes("laptop"));
  assert.ok(html.includes("last seen 3 hours ago"));
  assert.equal(serverState(FIXTURES.server, "UTC").name, NOT_BUILT);
});

test("no computer: the text and the button stay, only the list is left out (D-574)", () => {
  const html = page({ ...FIXTURES.server, computers: [] });
  assert.ok(html.includes("How to set one up"));
  assert.ok(!html.includes("last seen"));
});

test("any part that is old, never run or unreadable stands against All fine and says since when", () => {
  const kinds: DoubtOut["kind"][] = ["checks_never", "checks_old", "checks_skipped", "backup_none", "backup_old",
    "continuous_unchecked", "history_unread", "history_unknown", "disk_unknown"];
  for (const kind of kinds) {
    const read = { ...FIXTURES.server, doubts: [doubt(kind, "2027-01-01T06:00:00Z")] };
    assert.ok(!page(read).includes("All fine"), kind);
    assert.equal(problems(serverState(read, "UTC").facts).length, 1, kind);
  }
  assert.match(doubtOf(doubt("checks_old", "2027-01-01T06:00:00Z"), FIXTURES.server.now).means, /6 hours ago/);
});

test("old checks don't stay ticked, and unknown sizes are never zero", () => {
  const html = page({ ...FIXTURES.server, disks: [], database_bytes: null, doubts: [doubt("disk_unknown")] });
  assert.ok(html.includes("not known"));
  assert.ok(!html.includes("1 MB"));
  assert.equal(serverState({ ...FIXTURES.server, doubts: [doubt("checks_old")] }, "UTC").facts.checksOld, true);
});

test("a history that can't be told is said, not shown as no copy; a gap until now ends now", () => {
  const html = page({ ...FIXTURES.server, history_from: null, doubts: [doubt("history_unknown")] });
  assert.ok(html.includes("The history is not known"));
  assert.ok(!html.includes("No copy yet"));
  const state = serverState({ ...FIXTURES.server, gaps: [{ start: "2027-01-01T10:00:00Z", end: null }] }, "UTC");
  assert.deepEqual(state.gaps, [{ from: "2027-01-01T10:00:00Z", to: FIXTURES.server.now }]);
});

test("the background work that never reported is not running", () => {
  assert.equal(problems(serverState({ ...FIXTURES.server, heartbeat_at: null }, "UTC").facts)[0]!.id, "stopped");
});

test("the guide's address shows the steps with this dashboard's own command, and reads nothing", () => {
  const ctx = { path: GUIDE_PATH, link: (to: string) => ({ href: to, onClick: () => {} }) } as unknown as ScreenContext;
  const html = render(h(screen!, { ctx }));
  assert.equal((html.match(/<li/g) ?? []).length, 6);
  for (const shown of ["Set up a computer", "Get a code", "python3 afclaude.py machine register ", "claude mcp list",
    "isn&#39;t built yet", "href=\"/host\""]) {
    assert.ok(html.includes(shown) || html.includes(shown.replace("&#39;", "'")), shown);
  }
});
