import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { ChatsResponse, FinishedResponse } from "../api/types.gen.ts";
import { ChatsPage } from "../views/chats.ts";
import { chatsData, ownProjects, pageRole, readChats, screen } from "./chats.ts";

const SESSION: ChatsResponse["sessions"][number] = { id: "s1", name: "Garden task-manager",
  claude_name: "afc-garden-task-manager", kind: "manager",
  project: { id: 3, name: "Garden", color: "#19838f", highlighted: false }, state: "unknown",
  started_at: "2027-01-01T01:00:00Z", last_at: "2027-01-01T02:00:00Z", url: null, handoff: null };
const CHATS: ChatsResponse = { paused: false, unread: ["running"], sessions: [SESSION], owner: { more_stopped: 0,
  rules: [], stopped: [{ id: "c", title: "Sort the shelf", folder: "~/notes", stopped_at: "2027-01-01T02:00:00Z",
    reset_at: null, remote: false, decision: null, now: false }] } };
const clock = { now: "2027-01-01T03:00:00Z", timeZone: "UTC" };

test("the page is connected", () => assert.ok(screen !== null));

test("the stops, and the running and finished chats, are read into the view", () => {
  const data = chatsData({ chats: CHATS, finished: [{ ...SESSION, id: "s0", state: "done" }] }, null);
  assert.deepEqual([data.stopped[0]?.resetAt, data.sessions.map((s) => s.id), data.sessions[0]?.claudeName],
    ["2027-01-01T02:00:00Z", ["s1", "s0"], "afc-garden-task-manager"]);
  const html = render(h(ChatsPage, { data, role: "owner", projects: [], clock, actions: {} as never }));
  assert.match(html, /Sort the shelf/);
  assert.match(html, /state unknown/);
});

test("who got no owner's part is no owner, and sees the chats the server sent", () => {
  const chats = { ...CHATS, owner: null };
  assert.deepEqual([pageRole(chats, "manager"), pageRole(chats, "owner"), pageRole(CHATS, "viewer")],
    ["manager", "viewer", "owner"]);
  const data = chatsData({ chats, finished: [] }, null);
  assert.deepEqual([data.stopped, ownProjects(data.sessions)], [[], ["3"]]);
  assert.match(render(h(ChatsPage, { data, role: "viewer", projects: ownProjects(data.sessions), clock,
    actions: {} as never })), /Garden/);
});

test("every page of the finished ones is read, and a refusal is the answer", async () => {
  const pages: FinishedResponse[] = [{ sessions: [SESSION], next_before: 7 }, { sessions: [], next_before: null }];
  const asked: unknown[] = [];
  const api = { chats: async () => ({ ok: true, value: CHATS }),
    chats_finished: async (_body: null, params: { before: number | null }) => {
      asked.push(params.before);
      return { ok: true, value: pages[asked.length - 1]! };
    } };
  const read = await readChats(api as never);
  assert.deepEqual([read.ok && read.value.finished.length, asked], [1, [null, 7]]);
  const refused = { ok: false, code: "unavailable" };
  assert.equal(await readChats({ ...api, chats: async () => refused } as never), refused);
});
