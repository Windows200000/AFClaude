import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { HEALTH_STATES, healthFacts, healthSample, type HealthState } from "../preview/healthDemo.ts";
import { HealthPage } from "./health.ts";
import { FAILS_LIMIT, parts, problems, seen, sizeWords, until, whole, type HealthFacts } from "./healthModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const facts = (state: HealthState): HealthFacts => healthFacts(state, NOW, "UTC");
const found = (state: HealthState): string[] => problems(facts(state)).map((problem) => problem.id);

test("the whole state is one line, and counts what there is to look at", () => {
  assert.deepEqual(whole(problems(facts("normal"))), { level: "ok", words: "All fine" });
  assert.deepEqual(whole(problems(facts("warning"))), { level: "warn", words: "1 thing to look at" });
  assert.equal(whole(problems(facts("broken"))).words, "Something is broken");
});

test("what stops everything comes first, and only real failures count", () => {
  assert.deepEqual(found("broken"), ["logged_in", "backup"]);
  assert.deepEqual(found("stopped"), ["stopped"]);
  const failing = (fails: number): HealthFacts => ({ ...facts("normal"),
    jobs: [{ name: "sampler", lastAt: NOW, nextAt: NOW, fails }] });
  assert.deepEqual(problems(failing(FAILS_LIMIT - 1)), []);
  assert.deepEqual(problems(failing(FAILS_LIMIT)).map((problem) => problem.id), ["part-usage"]);
});

test("the copies: unverified warns, the continuous one is broken but listed after the daily one", () => {
  const base = facts("normal");
  const unverified = { ...base, backup: { ...base.backup, verifiedAt: null } };
  assert.deepEqual(problems(unverified).map((problem) => problem.level), ["warn"]);
  const both = { ...facts("broken"), walProblem: { since: NOW, failures: 5 } };
  assert.deepEqual(problems(both).map((problem) => problem.id), ["logged_in", "backup", "continuous"]);
});

test("only the owner is told of the copies; everyone that Claude is signed out (D-436)", () => {
  const all = problems(facts("broken"));
  assert.equal(seen(all, "owner").length, 2);
  for (const role of ["manager", "editor", "viewer"] as const) {
    assert.deepEqual(seen(all, role).map((problem) => problem.id), ["logged_in"]);
  }
  const data = healthSample("broken", NOW, "UTC");
  const html = render(h(HealthPage, { data, role: "viewer", actions: { check() {}, reload() {} } }));
  assert.ok(html.includes("Claude is signed out"));
  assert.ok(!/safety copy|Check again|<details/.test(html));
});

test("a part stands for its jobs, and a job without a name is not lost", () => {
  const list = parts({ ...facts("normal"), jobs: [
    { name: "sampler", lastAt: "2026-03-10T10:00:00Z", nextAt: "2026-03-10T14:00:00Z", fails: 0 },
    { name: "usage_review", lastAt: "2026-03-10T11:00:00Z", nextAt: "2026-03-10T13:00:00Z", fails: 2 },
    { name: "brand_new", lastAt: null, nextAt: null, fails: 0 },
  ] });
  assert.deepEqual(list.map((part) => part.id), ["usage", "other"]);
  assert.deepEqual([list[0]!.lastAt, list[0]!.nextAt, list[0]!.fails],
    ["2026-03-10T11:00:00Z", "2026-03-10T13:00:00Z", 2]);
});

test("sizes and times in words", () => {
  assert.deepEqual([48e6, 3.4e9, 41.6e9].map(sizeWords), ["48 MB", "3.4 GB", "42 GB"]);
  assert.deepEqual(["2026-03-10T11:00:00Z", NOW, "2026-03-10T12:01:00Z", "2026-03-10T15:00:00Z",
    "2026-03-12T12:00:00Z"].map((at) => until(at, NOW)), ["due", "now", "in 1 minute", "in 3 hours", "in 2 days"]);
});

test("every state is drawn; groups are open only with a problem", () => {
  const drawn = (state: HealthState): string => render(h(HealthPage, { data: healthSample(state, NOW, "UTC"),
    role: "owner", actions: { check() {}, reload() {} } }));
  for (const { id } of HEALTH_STATES) assert.ok(drawn(id).length > 50, id);
  assert.ok(!/<details[^>]* open/.test(drawn("normal")));
  assert.ok(!drawn("normal").includes('aria-label="Problems"'));
  assert.ok(/data-group="server" open/.test(drawn("warning")));
  assert.ok(drawn("failed").includes("Try again"));
});
