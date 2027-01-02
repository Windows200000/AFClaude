import assert from "node:assert/strict";
import { test } from "node:test";
import { RequestCore, type ApiResult } from "../api/client.ts";
import { takeKept, write, type Press } from "./write.ts";

const no = (code: string, message = "the action's words"): ApiResult<unknown> =>
  ({ ok: false, code, message, details: null }) as ApiResult<unknown>;

async function pressed(answers: ApiResult<unknown>[], more: Partial<Press> = {}) {
  const got = { lines: [] as (string | null)[], done: 0, out: 0, sent: 0 };
  await write({ send: async () => answers[got.sent++]!, otherwise: "Not done.", onSignedOut: () => got.out++,
    done: () => got.done++, failed: (line) => got.lines.push(line), ...more });
  return got;
}

const typed = { user: 1, text: "Use clay pots" };

test("a press that the server wants confirmed is sent again after the fresh sign-in, once", async () => {
  const got = await pressed([no("step_up_required"), { ok: true, value: null }], { confirm: async () => true });
  assert.deepEqual([got.sent, got.done, got.lines], [2, 1, []]);
});

test("a called off sign-in keeps what was typed", async () => {
  const got = await pressed([no("step_up_required")], { confirm: async () => false, typed });
  assert.deepEqual([got.sent, got.lines], [1, ["Not sent. What you wrote: “Use clay pots”"]]);
  const bare = await pressed([no("step_up_required")], { confirm: async () => false });
  assert.deepEqual(bare.lines, [null]);
});

test("a refusal says the server's words where it wrote them for the person, and what was typed", async () => {
  assert.deepEqual((await pressed([no("conflict")])).lines, ["the action's words"]);
  assert.deepEqual((await pressed([no("internal")])).lines, ["Not done."]);
  assert.deepEqual((await pressed([no("unavailable")], { typed })).lines,
    ["Not done. What you wrote: “Use clay pots”"]);
});

test("signed out, what was typed is kept for that person and shown once", async () => {
  const got = await pressed([no("unauthenticated")], { typed });
  assert.deepEqual([got.out, got.done], [1, 0]);
  assert.equal(takeKept(2), null);
  assert.match(takeKept(1)!, /signed out.*“Use clay pots”/);
  assert.equal(takeKept(1), null);
});

test("a send that throws brings the block back and is not swallowed", async () => {
  const lines: (string | null)[] = [];
  await assert.rejects(write({ send: async () => {
    throw new Error("a bug");
  }, otherwise: "Not done.", typed, onSignedOut: () => {}, failed: (line) => lines.push(line) }), /a bug/);
  assert.deepEqual(lines, ["Not done. What you wrote: “Use clay pots”"]);
});

test("the retry key is one press: the same text keeps it, another text gets its own", async () => {
  const keys: string[] = [];
  let down = true;
  const core = new RequestCore({ fetch: async (_input, init) => {
    keys.push((init.headers as Record<string, string>)["idempotency-key"]!);
    if (down) throw new Error("no connection");
    return new Response("{}", { status: 200 });
  } });
  const send = (text: string) => core.send("POST", "/api/v1/x", { text }, { idempotent: true });
  await send("one");
  await send("two");
  down = false;
  await send("one");
  await send("one");
  assert.equal(keys[0], keys[2]);
  assert.notEqual(keys[0], keys[1]);
  assert.notEqual(keys[2], keys[3]);       // it went through: the next press is a new one
});
