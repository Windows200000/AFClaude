import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { ApiResult, Client } from "../api/client.ts";
import type { HomeResponse, MessageOut, NoticeOut, PastOut, QuestionOut } from "../api/types.gen.ts";
import { Home } from "../views/home.ts";
import type { Role } from "../views/types.ts";
import { actionsFor, homeData, readCurrent, readPast, screen, type Current, noticeSeen } from "./home.ts";

const AT = "2027-01-01T10:00:00.000Z";
const NOW = "2027-01-01T12:00:00.000Z";
const SENT: MessageOut = { mine: true, text: "Which bed first?", at: AT, failed: false, noted: false, sorting: false,
  suggestions: [], held_until: null, by: "The owner", pictures: [] };
const HOME: HomeResponse = { paused: { since: AT, reason: "Something broke.", by_error: true }, runner: "problem",
  problems: [{ kind: "login", since: AT, text: "Paste this:\n```\nclaude auth login\n```" }], unread: [],
  projects: [{ id: 3, name: "Garden planner", color: "#19838f", highlighted: false, current: true, can_write: false }],
  usage: { session: { percent: 42, resets_at: AT }, week: { percent: 61, resets_at: null }, read_at: AT },
  holding: { kind: "until", at: "2027-01-01T22:00:00Z" }, owner: null,
  plan: { project: 3, steps: [{ id: "p3-6", name: "Dig the beds", state: "doing", eta_ms: 86_400_000,
    subtasks: [{ id: "11", title: "North bed", state: "done" }] }] },
  lineup: [{ project: 3, stage: "Sow", eta_ms: null }],
  last_run: { started_at: AT, ended_at: NOW, projects: [{ project: 3, done: ["The fence stands"], stuck: "Which seeds?" }] } };
const OWNER: NonNullable<HomeResponse["owner"]> = {
  fill: { to_full_ms: 7_200_000, last_run: { at: AT, start_pct: 3, end_pct: 96 }, top_up_at: null },
  forecast: { week_end: 78, threshold: 94 }, expected_start: "2027-01-02T03:00:00Z",
  context: { tokens: 80_000, estimated: false, threshold: 150_000, amber: 125_000, break_even: 140_000 },
  no_chat: false,
  cache: { expires_at: AT, reread_session: 2.1, reread_week: 0.2, reread_amber: 1.9, reread_red: 2.3,
    fresh_session: 0.7, fresh_week: 0.11, fresh_estimated: false, fresh_amber: null, fresh_red: null,
    fresh_clears: 0 },
  host: { ran_at: AT, total: 18, issues: [{ level: "warn", name: "disk", detail: "Little room left", fix: null }] },
  split: { afclaude_points: 23, own_points: 38 }, review: { at: "2027-02-01T09:00:00Z", label: "Monthly usage review" } };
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
  assert.equal(got.owner, null);
});

test("usage, the next start, the plan, the lineup and the last run are the server's", () => {
  const got = data("viewer");
  assert.deepEqual([got.usage.session, got.usage.week?.resetsAt, got.usage.readAt, got.holding],
    [{ percent: 42, resetsAt: AT }, null, AT, { kind: "until", at: "2027-01-01T22:00:00Z" }]);
  assert.deepEqual([got.phases?.project, got.phases?.steps[0]?.etaMs, got.phases?.steps[0]?.subtasks[0]?.title,
    got.lineup, got.lastRun?.projects[0]],
  ["3", 86_400_000, "North bed", [{ project: "3", stage: "Sow", etaMs: null }],
    { project: "3", done: ["The fence stands"], stuck: "Which seeds?" }]);
  const html = page("viewer");
  for (const shown of ["42%", "61%", "Dig the beds", "Sow", "Last run", "Holding until"]) {
    assert.ok(html.includes(shown), shown);
  }
  assert.doesNotMatch(html, /Server checks|Cost after clear|AFClaude \/ you/);
});

test("an owner's tiles are the server's, and a part that could not be read is named", () => {
  const home: HomeResponse = { ...HOME, owner: { ...OWNER, review: null }, unread: ["review", "usage"] };
  const got = homeData({ load: "ok", value: { ...CURRENT, home } }, [], "owner", "UTC", NOW);
  assert.deepEqual([got.owner?.fill?.lastRun, got.owner?.forecast, got.owner?.cache?.rereadAmber,
    got.owner?.split, got.owner?.review, got.owner?.unread],
  [{ at: AT, from: 3, to: 96 }, { weekEnd: 78, threshold: 94 }, 1.9, { afclaudePoints: 23, ownPoints: 38 }, null,
    ["review"]]);
  const html = render(h(Home, { data: got, actions: actionsFor(() => undefined, () => undefined) }));
  for (const shown of ["Server checks", "Next message", "AFClaude / you", "80k"]) assert.ok(html.includes(shown), shown);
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

test("a notice is put away as far as its card showed it", () => {
  const notice = { ...NOTICE, at: "2027-03-17T10:00:00.000Z", replies: [] };
  assert.equal(noticeSeen(notice), notice.at);
  const later = { ...NOTICE.replies[0]!, at: "2027-03-17T11:00:00.000Z" };
  assert.equal(noticeSeen({ ...notice, replies: [later] }), later.at);
});
