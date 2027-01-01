import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { ApiResult, Client } from "../api/client.ts";
import type { HomeResponse, MessageOut, NoticeOut, PastOut, QuestionOut } from "../api/types.gen.ts";
import { Home } from "../views/home.ts";
import type { Role } from "../views/types.ts";
import { actionsFor, homeData, OVERVIEW_UNBUILT, readCurrent, readPast, screen, type Current } from "./home.ts";

const AT = "2027-01-01T10:00:00.000Z";
const NOW = "2027-01-01T12:00:00.000Z";
const SENT: MessageOut = { mine: true, text: "Which bed first?", at: AT, failed: false, noted: false, sorting: false,
  suggestions: [], held_until: null, by: "The owner", pictures: [] };
const HOME: HomeResponse = { paused: { since: AT, reason: "Something broke.", by_error: true }, runner: "problem",
  problems: [{ kind: "login", since: AT, text: "Paste this:\n```\nclaude auth login\n```" }], unread: [],
  projects: [{ id: 3, name: "Garden planner", color: "#19838f", highlighted: false, current: true, can_write: false }] };
const QUESTION: QuestionOut = { id: 7, project: 3, proposal: false, text: "Which colour?", blocking: true, at: AT,
  options: [{ key: "A", text: "Red" }], pictures: [{ id: 2, label: "A", width: 4, height: 5 }] };
const NOTICE: NoticeOut = { id: 9, project: 3, title: "The bed is dug", text: "All done.", at: AT, pictures: [],
  replies: [SENT] };
const PAST: PastOut = { id: "n1", project: 3, text: "The folder was full", outcome: "Put away", at: AT, more: "Made room.",
  replies: [] };
const CURRENT: Current = { home: HOME, questions: [QUESTION, { ...QUESTION, id: 5, proposal: true, project: null,
  options: [], pictures: [] }], notices: [NOTICE], unread: [],
  threads: new Map([[3, [{ id: 4, needs_you: true, quiet: false, messages: [{ ...SENT, text: "Sow the north bed" }] }]]]) };

const data = (role: Role) => homeData({ load: "ok", value: CURRENT }, [PAST], role, "UTC", NOW);
const page = (role: Role) => render(h(Home, { data: data(role), actions: actionsFor(() => undefined, () => undefined) }));

test("connected", () => assert.ok(screen !== null));

test("the reads become the page's data, and what isn't built has no made-up values", () => {
  const got = data("viewer");
  assert.deepEqual([got.questions[0]?.id, got.questions[0]?.pictures?.[0]?.src, got.proposals[0]?.project],
    ["7", "/api/v1/pictures/2", ""]);
  assert.deepEqual([got.notices[0]?.replies[0]?.from, got.projects[0]?.threads[0]?.id, got.past[0]?.more?.text],
    ["other", "4", "Made room."]);
  assert.deepEqual([got.owner, got.phases, got.lineup, got.lastRun, got.usage.session, got.holding.kind,
    got.overviewUnbuilt], [null, null, [], null, null, "unknown", OVERVIEW_UNBUILT]);
});

test("someone who may only read sees questions, conversations and notices, without a box", () => {
  const html = page("viewer");
  for (const shown of ["Which colour?", "Sow the north bed", "The bed is dug", "Claude is signed out",
    "claude auth login", "Something broke.", "The folder was full"]) assert.ok(html.includes(shown), shown);
  assert.doesNotMatch(html, /<textarea|>Reply<|>Answer</);
  assert.match(html, />Dismiss</);          // their own copy of the notice
});

test("loading and a failed read are the page's own states", () => {
  const loading = homeData({ load: "loading" }, [], "owner", "UTC", NOW);
  const failed = homeData({ load: "failed", code: "unavailable" }, [], "owner", "UTC", NOW);
  assert.deepEqual([loading.load, failed.load, failed.questions], ["loading", "unreachable", []]);
});

test("every press that would write says it isn't built, with what was typed", () => {
  const said: string[] = [];
  const actions = actionsFor((words) => said.push(words), () => undefined);
  actions.answer("7", "Red");
  actions.dismissNotice("9");
  assert.match(said[0]!, /isn't built yet.*“Red”/);
  assert.match(said[1]!, /isn't built yet/);
});

function api(refuse?: "project_threads" | "past"): { readonly api: Client["api"]; readonly asked: string[] } {
  const asked: string[] = [];
  const answer = (name: string, value: unknown) => async (_body: null, params?: Record<string, unknown>) => {
    asked.push(`${name} ${JSON.stringify(params ?? {})}`);
    return (name === refuse ? { ok: false, code: "unavailable" } : { ok: true, value }) as ApiResult<never>;
  };
  return { asked, api: {
    home: answer("home", HOME), home_questions: answer("home_questions", { items: [QUESTION], next_before: null }),
    home_notices: answer("home_notices", { items: [NOTICE], next_before: null }),
    project_threads: answer("project_threads", { threads: [], next_before: null, unread: ["holds"] }),
    past: answer("past", { items: [PAST], next_before: null }),
  } as unknown as Client["api"] };
}

test("a read takes every project's conversations, and one refusal fails it", async () => {
  const fine = api();
  const got = await readCurrent(fine.api);
  assert.ok(got.ok);
  assert.deepEqual([got.value.unread, [...got.value.threads.keys()]], [["holds"], [3]]);
  assert.ok(fine.asked.includes('project_threads {"project":3,"before":null}'));
  assert.equal((await readCurrent(api("project_threads").api)).ok, false);
  assert.equal((await readPast(api("past").api)).ok, false);
});
