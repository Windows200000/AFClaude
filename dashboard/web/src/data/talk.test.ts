import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import type { ApiResult } from "../api/client.ts";
import type { HomeResponse, NoticeOut, QuestionOut, ThreadOut } from "../api/types.gen.ts";
import { App } from "../app.ts";
import { Drafts } from "../components/drafts.ts";
import { browser, mount } from "../testing/mount.ts";
import { FakeServer, PASSWORD, TOTP } from "../testing/server.ts";
import { SCREENS } from "./index.ts";
import { FAST_MS, Loader, REFRESH_MS, type LiveEnv } from "./load.ts";
import type { ScreenContext } from "./screen.ts";
import { draftsOf, GONE, NOT_SENT, onItsWay, talkActions, UNBUILT, type Away } from "./talk.ts";
import { takeKept } from "./write.ts";

const AT = "2027-01-01T10:00:00.000Z";
const mine = { mine: true, text: "How wide?", at: AT, failed: false, noted: false, sorting: false, suggestions: [],
  held_until: null, by: null, pictures: [] } as const;
const theirs = { ...mine, mine: false, text: "Two metres.", at: "2027-01-01T11:00:00.000Z",
  suggestions: ["Yes, sow the north bed"] };
const THREAD: ThreadOut = { id: 5, needs_you: true, quiet: false, seen: 1, messages: [mine, theirs] };
const QUESTION: QuestionOut = { id: 7, project: 3, proposal: false, version: null, text: "Which colour?",
  blocking: false, at: AT, options: [{ key: "A", text: "Red" }, { key: "B", text: "Blue" }], pictures: [] };
const PROPOSAL: QuestionOut = { ...QUESTION, id: 8, proposal: true, project: null, options: [], version: 4,
  text: "Change the rule?" };
const NOTICE: NoticeOut = { id: 9, project: 3, title: "The bed is dug", text: "All done.", at: AT, pictures: [],
  thread: 12, seen: 2, replies: [] };

const ok = { ok: true, value: { id: 1 } } as const;
const no = (code: string, message = "the action's words") =>
  ({ ok: false, code, message, details: null }) as ApiResult<never>;

function made(answer: () => ApiResult<unknown> = () => ok, user = 1) {
  const got = { sent: [] as unknown[][], lines: [] as (string | null)[], reloads: 0, out: 0,
    gone: new Map<string, string>() };
  const api = new Proxy({}, { get: (_target, name) => async (body: unknown, params: unknown) => {
    got.sent.push([name, body, params]);
    return answer();
  } });
  const client = { api };
  const ctx = { client, user: { id: user }, onSignedOut: () => got.out++, confirm: async () => true,
  } as unknown as ScreenContext;
  const away: Away = { hidden: () => false, hide: (key, newest) => got.gone.set(key, newest),
    show: (key) => got.gone.delete(key) };
  const talk = talkActions({ ctx, away, say: (line) => got.lines.push(line), reload: () => got.reloads++,
    threads: [THREAD], questions: [QUESTION, PROPOSAL], notices: [NOTICE] });
  return { got, talk, ctx };
}

const done = (): Promise<void> => new Promise((resolve) => setTimeout(resolve, 0));

test("each press is one request: typed words as typed, a click marked as one", async () => {
  const { got, talk } = made();
  talk.answer("7", "Green");
  talk.answer("7", "B) Blue", [], 1);
  talk.decide("8", true);
  talk.send("3", "Dig it");
  talk.followUp("3", "5", "Yes, sow the north bed", [], true);
  talk.followUp("3", "5", "Yes, sow the north bed");
  talk.replyNotice("9", "Thanks");
  talk.replyNotice("9", "Yes, go on", [], true);
  talk.dismissThread("3", "5");
  talk.retry("3", "5");
  await done();
  assert.deepEqual(got.sent, [
    ["question_answer", { text: "Green", option: null }, { question: 7 }],
    ["question_answer", { text: null, option: 1 }, { question: 7 }],
    ["question_decide", { accept: true, version: 4 }, { question: 8 }],
    ["project_message", { text: "Dig it" }, { project: 3 }],
    ["message_reply", { text: "Yes, sow the north bed", option: true, seen: 1 }, { message: 5 }],
    ["message_reply", { text: "Yes, sow the north bed", option: false, seen: null }, { message: 5 }],
    ["notice_reply", { text: "Thanks", option: false, seen: null }, { notice: 9 }],
    ["notice_reply", { text: "Yes, go on", option: true, seen: 2 }, { notice: 9 }],
    ["message_dismiss", { seen_at: theirs.at }, { message: 5 }],
    ["message_retry", {}, { message: 5 }],
  ]);
  assert.equal(got.reloads, 10);
  assert.deepEqual([...got.gone.keys()], ["q7", "q8", "t5"]);
});

test("a press that fails brings its card back and the typed text into its field", async () => {
  const { got, talk, ctx } = made(() => no("unavailable"));
  talk.answer("7", "Green");
  talk.send("3", "Dig it");
  await done();
  assert.equal(got.gone.size, 0);
  assert.equal(draftsOf(ctx).get("question:7"), "Green");
  assert.equal(draftsOf(ctx).get("send:3"), "Dig it");
  assert.deepEqual(got.lines.at(-1), `${NOT_SENT} What you wrote: “Dig it”`);
  assert.equal(got.reloads, 0);
});

test("an item that left says so and the page is read again; signed out, the text is kept", async () => {
  const left = made(() => no("not_found"));
  left.talk.send("3", "Dig it");
  await done();
  assert.deepEqual([left.got.lines.at(-1), left.got.reloads], [`${GONE} What you wrote: “Dig it”`, 1]);
  const late = made(() => no("conflict"));
  late.talk.followUp("3", "5", "Yes", [], true);
  await done();
  assert.deepEqual([late.got.lines.at(-1), late.got.reloads], ["the action's words", 1]);
  const out = made(() => no("unauthenticated"), 2);
  out.talk.send("3", "Dig it");
  await done();
  assert.equal(out.got.out, 1);
  assert.match(takeKept(2)!, /“Dig it”/);
  assert.equal(draftsOf(out.ctx).get("send:3"), "Dig it");
});

test("files aren't sent yet: nothing goes out and the words stay", async () => {
  const { got, talk, ctx } = made();
  talk.send("3", "Look", [new File([], "a.txt")]);
  await done();
  assert.deepEqual([got.sent, draftsOf(ctx).get("send:3")], [[], "Look"]);
  assert.match(got.lines.at(-1)!, new RegExp(UNBUILT));
});

test("a restored draft never overwrites what was typed since", () => {
  const drafts = new Drafts();
  const seen: string[] = [];
  drafts.subscribe("a", (text) => seen.push(text));
  drafts.restore("a", "one");
  drafts.restore("a", "two");
  assert.deepEqual([drafts.get("a"), seen], ["one", ["one"]]);
});

test("a message is on its way while it is sorted or waits for a reply, not when kept, held or failed", () => {
  assert.equal(onItsWay([{ ...mine, sorting: true }]), true);
  assert.equal(onItsWay([mine]), true);
  assert.equal(onItsWay([mine, theirs]), false);
  for (const other of [{ noted: true }, { failed: true }, { held_until: AT }, { by: "alex" }]) {
    assert.equal(onItsWay([{ ...mine, ...other }]), false, JSON.stringify(other));
  }
});

test("read every 3 seconds while a message is on its way, only while visible, and then no more", async () => {
  let now = 0;
  let visible = true;
  let tick = (): void => {};
  let reads = 0;
  const env: LiveEnv = { visible: () => visible, onVisibility: () => () => {}, now: () => now,
    every: (ms, run) => { assert.equal(ms, FAST_MS); tick = run; return () => {}; } };
  const values = [true, true, false, false];
  const loader = new Loader(async () => ({ ok: true as const, value: values[reads++]! }),
    { env, every: REFRESH_MS, fast: (busy) => busy, onSignedOut: () => {} });
  loader.start();
  const pass = async (ms: number): Promise<number> => {
    await done();
    now += ms;
    tick();
    await done();
    return reads;
  };
  assert.equal(await pass(FAST_MS), 2);
  visible = false;
  assert.equal(await pass(FAST_MS), 2);
  visible = true;
  assert.equal(await pass(0), 3);
  assert.equal(await pass(FAST_MS), 3);          // nothing on its way: back to every minute
  assert.equal(await pass(REFRESH_MS), 4);
});

const HOME: HomeResponse = { paused: null, runner: "idle", problems: [], unread: [],
  projects: [{ id: 3, name: "Garden planner", color: "#19838f", highlighted: false, current: true, can_write: true }],
  usage: { session: null, week: null, read_at: null }, holding: { kind: "unknown", at: null }, owner: null,
  plan: null, lineup: [], last_run: null };

test("in the app: an answer that fails is back in its field, and sent again it goes", async () => {
  const sent: unknown[] = [];
  let open = true;
  const value = <T>(found: T) => async (): Promise<ApiResult<T>> => ({ ok: true, value: found });
  const client = new FakeServer().client();
  const page = mount(h(App, { env: browser("/").env, screens: SCREENS, client: { ...client, api: { ...client.api,
    home: value(HOME),
    home_questions: async () => ({ ok: true as const, value: { items: open ? [QUESTION] : [], next_before: null } }),
    home_notices: value({ items: [], next_before: null }),
    project_threads: value({ threads: [], next_before: null, unread: [] }),
    past: value({ items: [], next_before: null }),
    question_answer: async (body: unknown) => {
      sent.push(body);
      if (sent.length === 1) return no("unavailable");
      open = false;
      return ok;
    },
  } } }));
  await page.until(() => page.text().includes("Password"));
  await page.send({ username: "alex", password: PASSWORD });
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: TOTP });
  await page.until(() => page.text().includes("Which colour?"));
  const option = page.root.querySelectorAll("button").find((b) => b.textContent === "BBlue")!;
  await page.press(option);
  const submit = async (): Promise<void> => {
    page.root.querySelectorAll("form").find((form) => form.textContent.includes("Answer"))!.dispatch("submit");
    await done();
  };
  await submit();
  await page.until(() => page.text().includes(NOT_SENT) && page.text().includes("Which colour?"));
  const box = (): string => page.root.querySelectorAll("textarea")
    .find((area) => area.getAttribute("aria-label") === "Your answer")!.value;
  await page.until(() => box() === "B) Blue");
  await submit();
  await page.until(() => !page.text().includes("Which colour?"));
  assert.deepEqual(sent, [{ text: null, option: 1 }, { text: null, option: 1 }]);
});
