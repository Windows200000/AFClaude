import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { DoubtOut, ServerResponse } from "../api/types.gen.ts";
import { FIXTURES } from "../preview/fixtures.ts";
import { render } from "preact-render-to-string";
import { problems } from "../views/healthModel.ts";
import { ServerPage, type ServerActions } from "../views/server.ts";
import { ComputerGuide, GUIDE_PATH } from "../views/computerGuide.ts";
import type { Client } from "../api/client.ts";
import { askRenew, doubtOf, NOT_ASKED, NOT_BUILT, screen, serverState } from "./server.ts";
import type { ScreenContext } from "./screen.ts";

const ACTIONS: ServerActions = { check: () => {}, copyNow: () => {}, install: () => {}, look: async () => [], rollback: async () => false,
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

test("the guide's address shows one button and what happens then, and reads nothing", () => {
  const ctx = { path: GUIDE_PATH, link: (to: string) => ({ href: to, onClick: () => {} }) } as unknown as ScreenContext;
  const html = render(h(screen!, { ctx }));
  assert.ok(!html.includes("<li") && !html.includes("connect.py"), "no steps, and no line before there is a code");
  for (const shown of ["Set up a computer", "Get a code", "paste it in a terminal", "Connected", "built yet",
    "href=\"/host\""]) assert.ok(html.includes(shown), shown);
});

test("with a code the guide is one line to copy that holds it (D-730)", () => {
  const html = render(h(ComputerGuide, { address: "https://afc.example.test", code: "ABCDE-FGHJK", said: null,
    manages: true, onCode: () => {}, back: { href: "/host", onClick: () => {} } }));
  assert.ok(html.includes("curl -fsSL https://afc.example.test/connect.py | python3 - https://afc.example.test "
    + "ABCDE-FGHJK"));
  assert.equal((html.match(/<code/g) ?? []).length, 1);
  assert.ok(html.includes("Works once, for 15 minutes."));
});

const onServer = (part: Partial<ServerResponse["host"]["part"]>, more: Partial<ServerResponse["host"]> = {},
    checks: ServerResponse["checks"] = []): ServerResponse => ({ ...FIXTURES.server, checks,
  host: { ...FIXTURES.server.host, ...more, part: { ...FIXTURES.server.host.part, ...part } } });

test("the part on the server is drawn from what the server says, with the button only where it may press", () => {
  assert.ok(page(FIXTURES.server).includes("Claude&#39;s commands can use up to 12 GB together.")
    || page(FIXTURES.server).includes("Claude's commands can use up to 12 GB together."));
  assert.match(page(onServer({ state: "ready", installed: 18, press: true })), />Install now</);
  const coolify = page(onServer({ state: "available", installed: 18, environment: "coolify",
    command: "cd /srv/example && x" }, { platform: "coolify" }));
  assert.ok(coolify.includes("Update available") && coolify.includes("in Coolify") && coolify.includes("cd /srv/example"));
  assert.ok(!coolify.includes(">Install now<"));
  const kube = page(onServer({ state: "available", installed: 18, environment: "kubernetes" }, { platform: "kubernetes" }));
  assert.ok(kube.includes("It has to be updated in Kubernetes") && !kube.includes(">Install now<"));
  const failed = page(onServer({ state: "failed", installed: 18, reason: "no room", press: true }));
  assert.ok(failed.includes("no room. Version 18 is still running."));
  assert.match(failed, />Try again</);
  const asked = page(onServer({ state: "ready", installed: 18, press: true }, { asked: true }));
  assert.ok(asked.includes("Asked for") && !asked.includes(">Install now<"));
  assert.ok(page(onServer({ state: "ready", installed: 18 }, { said: "not now: a sprint is open" }))
    .includes("not now: a sprint is open."));
  assert.ok(page(onServer({ state: "unknown", installed: null })).includes("Not known"));
});

test("the cards of the helpers and the memory protection agree with the section", () => {
  const failed = page(onServer({ state: "failed", installed: 18, reason: "x" }, {},
    [{ name: "kit", status: "warn" }]));
  assert.ok(failed.includes("The update on the server failed") && !failed.includes("All fine"));
  const kube = page(onServer({ state: "unmanaged" }, { platform: "kubernetes" }, [{ name: "memory", status: "warn" }]));
  assert.ok(kube.includes("The memory protection is not managed here"));
});

test("a press confirms who it is once, then says a refusal in the server's words", async () => {
  const answers = [{ ok: false, code: "step_up_required" }, { ok: false, code: "conflict", message: "not now: busy" }];
  const client = { api: { server_renew: async () => answers.shift() } } as unknown as Client;
  let asked = 0;
  const said = await askRenew(client, async () => {
    asked += 1;
    return true;
  }, new AbortController().signal, () => {});
  assert.deepEqual([asked, said, answers.length], [1, "not now: busy", 0]);
  const off = { api: { server_renew: async () => ({ ok: false, code: "step_up_required" }) } } as unknown as Client;
  assert.equal(await askRenew(off, async () => false, new AbortController().signal, () => {}), null);
  const down = { api: { server_renew: async () => ({ ok: false, code: "unavailable", message: "x" }) } } as unknown as Client;
  assert.equal(await askRenew(down, undefined, new AbortController().signal, () => {}), NOT_ASKED);
});
