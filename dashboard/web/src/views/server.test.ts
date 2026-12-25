import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { SERVER_STATES, serverSample, type ServerDemoState } from "../preview/serverDemo.ts";
import { ServerPage } from "./server.ts";
import { fromWallClock, inHistory, newestCopies, passwordProblem, rollbackCommand, wallClock } from "./serverModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const nothing = (): void => {};
const drawn = (state: ServerDemoState): string => render(h(ServerPage, { data: serverSample(state, NOW),
  actions: { copyNow: nothing, look: async () => [], rollback: async () => true, makeMove: nothing, download: nothing,
    reload: nothing },
  links: { health: { href: "/status" }, general: { href: "/settings" } }, clock: { now: NOW, timeZone: "UTC" } }));

test("a chosen wall-clock time is the same moment in the reader's zone, over a clock change too", () => {
  for (const at of ["2026-03-10T12:05:00.000Z", "2026-07-01T23:30:00.000Z", "2026-03-29T03:00:00.000Z"]) {
    assert.equal(fromWallClock(wallClock(at, "Europe/Berlin"), "Europe/Berlin"), at);
  }
  assert.equal(wallClock("2026-03-10T12:05:00.000Z", "Europe/Berlin"), "2026-03-10T13:05");
  assert.equal(fromWallClock("", "UTC"), null);
});

test("only a passed moment within the history can be gone back to", () => {
  const from = "2026-03-03T12:00:00.000Z";
  assert.ok(inHistory("2026-03-09T00:00:00.000Z", from, NOW));
  for (const at of ["2026-03-01T00:00:00.000Z", "2026-03-11T00:00:00.000Z", null]) assert.ok(!inHistory(at, from, NOW));
  assert.ok(!inHistory(NOW, null, NOW));
});

test("the move password is typed twice and long enough; the command carries the moment", () => {
  assert.match(passwordProblem("short", "short", 12)!, /at least 12/);
  assert.match(passwordProblem("long enough one", "long enough two", 12)!, /differ/);
  assert.equal(passwordProblem("long enough one", "long enough one", 12), null);
  assert.equal(rollbackCommand(NOW, true), 'python3 backup.py rollback --at "2026-03-10T12:00:00Z" --dry-run');
});

test("the newest few copies show, the rest is folded", () => {
  const data = serverSample("normal", NOW);
  assert.ok(data.load === "ok");
  const { shown, rest } = newestCopies(data.copies);
  assert.equal(shown.length, 3);
  assert.equal(rest.length, data.copies.length - 3);
  assert.ok(drawn("normal").includes("Older copies (4)"));
});

test("each state says what it is, and a locked server offers no write", () => {
  for (const { id } of SERVER_STATES) assert.ok(drawn(id).length > 50, id);
  assert.ok(drawn("normal").includes("Last good copy") && !drawn("normal").includes("Open Health"));
  assert.ok(drawn("copying").includes("Copying…"));
  assert.ok(drawn("failing").includes("The last copy failed") && drawn("failing").includes("Try again"));
  assert.ok(drawn("nocopy").includes("No safety copy yet") && drawn("nocopy").includes("No history yet"));
  assert.ok(drawn("full").includes("Open Health"));
  assert.ok(drawn("making").includes("Locking this server (now)"));
  assert.ok(drawn("ready").includes("Download the file") && drawn("ready").includes("On the new server"));
  const moved = drawn("moved");
  assert.ok(moved.includes("unfence") && !moved.includes("Make a copy now") && !moved.includes("Make a move file")
    && !moved.includes("Choose a moment"));
  assert.ok(drawn("failed").includes("Try again"));
});

test("the sign-in goes along unless unticked, and says what that means", () => {
  const html = drawn("normal");
  assert.ok(html.includes("Whoever has the file") && /aria-pressed="true"[^>]*>Include the Claude sign-in/.test(html));
});
