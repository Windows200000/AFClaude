import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import { healthFacts, hostSample, SERVER_STATES, serverSample, type ServerDemoState } from "../preview/serverDemo.ts";
import { FAILS_LIMIT, parts, problems, sizeWords, type HealthFacts } from "./healthModel.ts";
import { guardLine, partLine } from "./hostPartModel.ts";
import { checked, ServerPage } from "./server.ts";
import { barOf, copyAt, momentAt, momentWords, passwordProblem, positionOf, rollbackCommand, spanWords,
  stepFrom } from "./serverModel.ts";

const NOW = "2026-03-10T12:00:00.000Z";
const nothing = (): void => {};
const drawn = (state: ServerDemoState): string => render(h(ServerPage, { data: serverSample(state, NOW, "UTC"),
  actions: { check: nothing, copyNow: nothing, install: nothing, look: async () => [], rollback: async () => true, makeMove: nothing,
    download: nothing, reload: nothing } }));
const facts = (state: ServerDemoState): HealthFacts => healthFacts(state, NOW, "UTC");
const found = (state: ServerDemoState): string[] => problems(facts(state)).map((problem) => problem.id);

test("what stops everything comes first, and only real failures count", () => {
  assert.deepEqual(found("normal"), []);
  assert.deepEqual(found("one"), ["disk"]);
  assert.deepEqual(found("several"), ["logged_in", "disk"]);
  assert.deepEqual(found("failing"), ["backup", "continuous"]);
  assert.deepEqual(found("stopped"), ["stopped"]);
  const failing = (fails: number): HealthFacts => ({ ...facts("normal"),
    jobs: [{ name: "sampler", lastAt: NOW, nextAt: NOW, fails }] });
  assert.deepEqual(problems(failing(FAILS_LIMIT - 1)), []);
  assert.deepEqual(problems(failing(FAILS_LIMIT)).map((problem) => problem.id), ["part-usage"]);
  const base = facts("normal");
  assert.deepEqual(problems({ ...base, backup: { ...base.backup, verifiedAt: null } }).map((one) => one.level), ["warn"]);
});

test("a part stands for its jobs, and a job without a name is not lost", () => {
  const list = parts({ ...facts("normal"), jobs: [
    { name: "sampler", lastAt: "2026-03-10T10:00:00Z", nextAt: "2026-03-10T14:00:00Z", fails: 0 },
    { name: "usage_review", lastAt: "2026-03-10T11:00:00Z", nextAt: "2026-03-10T13:00:00Z", fails: 2 },
    { name: "brand_new", lastAt: null, nextAt: null, fails: 0 },
  ] });
  assert.deepEqual(list.map((part) => part.id), ["usage", "other"]);
  assert.deepEqual([list[0]!.lastAt, list[0]!.fails], ["2026-03-10T11:00:00Z", 2]);
});

test("every check is listed, the failing ones first with their fix", () => {
  const list = checked(facts("several"), problems(facts("several")));
  assert.deepEqual(list.slice(0, 2).map((one) => [one.id, one.state]), [["logged_in", "error"], ["disk", "warn"]]);
  assert.ok(list.slice(0, 2).every((one) => one.fix !== undefined));
  assert.equal(list.at(-1)!.state, "skip");
  assert.ok(checked(facts("normal"), []).every((one) => one.state === "ok"));
  const names = checked(facts("normal"), []).map((one) => one.name);
  assert.equal(new Set(names).size, names.length, "no thing is looked at twice");
});

const bar = () => {
  const data = serverSample("several", NOW, "UTC");
  assert.ok(data.load === "ok");
  return barOf(data.copies, data.historyFrom, data.gaps, NOW)!;
};

test("the bar: single copies left of the history, every moment in it, none in a gap", () => {
  const one = bar();
  assert.equal(positionOf(one, one.now), 1);
  assert.equal(positionOf(one, one.from), one.split);
  assert.equal(positionOf(one, one.oldest), 0);
  assert.equal(momentAt(one, 1), one.now);
  const older = momentAt(one, 0.1);
  assert.ok(one.older.some((copy) => Date.parse(copy.at) === older));
  assert.ok(copyAt(one, older) !== null && copyAt(one, one.now) === null);
  const gap = one.gaps[0]!;
  const inside = momentAt(one, positionOf(one, (gap.from + gap.to) / 2 + 60_000));
  assert.ok(inside <= gap.from || inside >= gap.to);
});

test("an arrow key goes half an hour, or one copy, and jumps a gap", () => {
  const one = bar();
  assert.equal(stepFrom(one, one.now, -1), one.now - 30 * 60_000);
  assert.equal(stepFrom(one, one.now, 1), one.now);
  const last = Date.parse(one.older.at(-1)!.at);
  assert.equal(stepFrom(one, one.from, -1), last);
  assert.equal(stepFrom(one, last, 1), one.from);
  const gap = one.gaps[0]!;
  assert.equal(stepFrom(one, gap.to, -1), gap.from);
  assert.equal(stepFrom(one, gap.from, 1), gap.to);
});

test("no history, no bar; words for moments, spans, sizes", () => {
  assert.equal(barOf([], null, [], NOW), null);
  assert.deepEqual(momentWords(Date.parse(NOW), "UTC"), { day: "Tuesday 10", hour: "12", minutes: "00" });
  assert.equal(momentWords(Date.parse("2026-02-10T09:05:00Z"), "UTC", Date.parse(NOW)).day, "Tuesday 10 Feb");
  assert.deepEqual([28 * 24, 7 * 24, 5].map((hours) => spanWords(hours * 3_600_000)), ["4 weeks", "7 days", "5 hours"]);
  assert.deepEqual([48e6, 3.4e9, 41.6e9].map(sizeWords), ["48 MB", "3.4 GB", "42 GB"]);
});

test("the move password is typed twice and long enough; the command carries the moment", () => {
  assert.match(passwordProblem("short", "short", 12)!, /at least 12/);
  assert.match(passwordProblem("long enough one", "long enough two", 12)!, /differ/);
  assert.equal(passwordProblem("long enough one", "long enough one", 12), null);
  assert.equal(rollbackCommand(NOW, true), 'python3 backup.py rollback --at "2026-03-10T12:00:00Z" --dry-run');
});

test("each state says what it is, and a locked server offers no write", () => {
  for (const { id } of SERVER_STATES) assert.ok(drawn(id).length > 50, id);
  const fine = drawn("normal");
  assert.ok(fine.includes("All fine") && fine.includes("checked 25m ago") && !fine.includes("Check again"));
  assert.ok(fine.includes("Make a copy now") && fine.includes("Move to another server") && fine.includes("sv-go--rest"));
  assert.ok(drawn("one").includes("Disk space is low") && drawn("one").includes("Check again"));
  const several = drawn("several");
  assert.ok(several.includes("Claude is signed out") && several.includes("claude auth login"));
  // what only warns is not red
  assert.equal(several.match(/block--error/g)!.length, 1);
  assert.equal(several.match(/block--wait/g)!.length, 1);
  assert.ok(drawn("failing").includes("sv-gap"));
  assert.ok(drawn("nocopy").includes("No copy yet") && drawn("nocopy").includes("sv-track--empty"));
  assert.ok(drawn("copying").includes("Copying…"));
  assert.ok(drawn("making").includes("Locking this server…"));
  assert.ok(drawn("ready").includes("Download the file") && drawn("ready").includes("On the new server"));
  const moved = drawn("moved");
  assert.ok(moved.includes("unfence") && !moved.includes("Make a copy now") && !moved.includes(">Move to another server</button>"));
  assert.ok(drawn("failed").includes("Try again"));
});

test("the part on the server: a button only where something is to install, never under Coolify or Kubernetes", () => {
  const press = (state: ServerDemoState): string | undefined => partLine(hostSample(state, NOW), facts(state)).press;
  assert.equal(press("normal"), undefined);
  assert.equal(press("part-ready"), "Install now");
  assert.equal(press("part-old"), "Install now");
  assert.equal(press("part-failed"), "Try again");
  assert.equal(press("part-installing"), undefined);
  assert.equal(press("part-kubernetes"), undefined);
  assert.equal(press("part-coolify"), undefined);
  assert.match(drawn("part-coolify"), /install_host_bridge\.sh --renew/);
  assert.match(drawn("part-ready"), />Install now</);
  assert.doesNotMatch(drawn("normal"), />Install now<|>Try again</);
});

test("the two lines say their state in words, in every state", () => {
  for (const { id } of SERVER_STATES.filter((one) => one.id !== "loading" && one.id !== "failed")) {
    const host = hostSample(id, NOW);
    for (const line of [partLine(host, facts(id)), guardLine(host, facts(id))]) {
      assert.ok(line.word !== "" && line.text !== "" && !line.text.includes("undefined"), id);
    }
    assert.match(drawn(id), /Part on the server/);
  }
});
