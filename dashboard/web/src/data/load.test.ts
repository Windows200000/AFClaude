import assert from "node:assert/strict";
import { test } from "node:test";
import type { ApiResult } from "../api/client.ts";
import type { ErrorCode } from "../api/types.gen.ts";
import { Loader, REFRESH_MS, type LiveEnv } from "./load.ts";

/** A tab whose visibility and time the test turns. */
function tab() {
  const state = { visible: true, now: 0, tick: null as (() => void) | null, look: null as (() => void) | null };
  const env: LiveEnv = {
    visible: () => state.visible,
    onVisibility: (listener) => {
      state.look = listener;
      return () => { state.look = null; };
    },
    every: (_ms, tick) => {
      state.tick = tick;
      return () => { state.tick = null; };
    },
    now: () => state.now,
  };
  return { state, env };
}

/** A server answered by hand, in any order. */
function server() {
  const asked: ((result: ApiResult<number>) => void)[] = [];
  return { asked, read: () => new Promise<ApiResult<number>>((answer) => asked.push(answer)) };
}

const ok = (value: number): ApiResult<number> => ({ ok: true, value });
const refused = (code: ErrorCode): ApiResult<number> => ({ ok: false, code, message: "no", details: null });
const answered = (): Promise<void> => new Promise((done) => setImmediate(done));

function loader(every?: number) {
  const at = tab();
  const api = server();
  let signedOut = 0;
  const made = new Loader(api.read, { env: at.env, every, onSignedOut: () => { signedOut += 1; } });
  made.start();
  return { ...at, ...api, made, signedOut: () => signedOut };
}

test("a page without a refresh reads once, when it opens", async () => {
  const { state, asked, made } = loader();
  assert.deepEqual(made.state, { load: "loading" });
  asked[0]!(ok(1));
  await answered();
  assert.deepEqual(made.state, { load: "ok", value: 1 });
  assert.equal(state.tick, null);
});

test("Home and the top bar read again every minute while visible, and at once on coming back", async () => {
  const { state, asked, made } = loader(REFRESH_MS);
  state.now = REFRESH_MS;
  state.tick!();                                    // the first read is still out: no second one beside it
  assert.equal(asked.length, 1);
  asked[0]!(ok(1));
  await answered();
  state.visible = false;
  state.now += 5 * REFRESH_MS;
  state.tick!();
  state.look!();
  assert.equal(asked.length, 1);                    // nothing while hidden
  state.visible = true;
  state.look!();
  assert.equal(asked.length, 2);
  assert.deepEqual(made.state, { load: "ok", value: 1 });   // no flash to "loading" meanwhile
  asked[1]!(ok(2));
  await answered();
  assert.deepEqual(made.state, { load: "ok", value: 2 });
  state.look!();                                    // just read: nothing missed
  assert.equal(asked.length, 2);
  made.close();
  assert.deepEqual([state.tick, state.look], [null, null]);
});

test("a read that fails takes the old value away, and 'try again' reads anew", async () => {
  const { state, asked, made, signedOut } = loader(REFRESH_MS);
  asked[0]!(ok(1));
  await answered();
  state.now = REFRESH_MS;
  state.tick!();
  asked[1]!(refused("unavailable"));
  await answered();
  assert.deepEqual(made.state, { load: "failed", code: "unavailable" });
  made.reload();
  assert.deepEqual(made.state, { load: "loading" });
  asked[2]!(refused("unauthenticated"));
  await answered();
  assert.equal(signedOut(), 1);
});

test("an older read that answers late, or after the page closed, changes nothing", async () => {
  const { asked, made } = loader();
  made.reload();                                    // after a change: the first answer is from before it
  asked[1]!(ok(2));
  await answered();
  asked[0]!(ok(1));
  await answered();
  assert.deepEqual(made.state, { load: "ok", value: 2 });
  made.reload();
  made.close();
  asked[2]!(ok(3));
  await answered();
  assert.deepEqual(made.state, { load: "ok", value: 2 });
});
