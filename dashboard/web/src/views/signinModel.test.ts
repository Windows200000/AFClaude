import assert from "node:assert/strict";
import { test } from "node:test";
import { changes, groupEntry, groupRow, ssoHeld, type Draft, type SignInSettings } from "./signinModel.ts";

const saved: SignInSettings = { ways: "all", enabled: true, issuer: "https://idp.example.test", clientId: "afclaude",
  groups: [{ group: "admins", role: "owner", project: "" }, { group: "team", role: "viewer", project: "" },
    { group: "web", role: "editor", project: "a:b" }] };
const draft: Draft = { ...saved, secret: "" };

test("a row and its grant go both ways", () => {
  for (const grant of ["owner", "all:viewer", "project:a:b:editor"]) {
    assert.equal(groupEntry(groupRow({ group: "g", grant })).grant, grant);
  }
});

test("a save sends only what changed, the secret only when typed", () => {
  assert.deepEqual(changes(saved, draft), {});
  assert.deepEqual(changes(saved, { ...draft, ways: "sso", secret: "s", groups: [...saved.groups,
    { group: "  ", role: "viewer", project: "" }] }), { sign_in_ways: "sso", client_secret: "s" });
  assert.deepEqual(changes(saved, { ...draft, groups: [] }), { group_map: [] });
});

test("single sign-on only is held back with a change of the provider, or by the server's reason", () => {
  assert.equal(ssoHeld(saved, draft, null), null);
  assert.equal(ssoHeld(saved, draft, "why"), "why");
  assert.match(String(ssoHeld(saved, { ...draft, secret: "s" }, null)), /Save the provider first/);
  assert.equal(ssoHeld({ ...saved, ways: "sso" }, draft, "why"), null);
});
