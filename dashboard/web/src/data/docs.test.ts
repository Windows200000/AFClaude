import assert from "node:assert/strict";
import { test } from "node:test";
import * as docs from "./docs.ts";

test("not connected yet: nothing to read a document with", () => {
  assert.deepEqual(Object.keys(docs), []);
});
