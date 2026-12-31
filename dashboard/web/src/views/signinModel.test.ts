import assert from "node:assert/strict";
import { test } from "node:test";
import { changes, groupEntry, groupRow, reopens, ssoHeld, unnamed, type Draft, type SignInSettings } from "./signinModel.ts";

const saved: SignInSettings = { ways: "all", enabled: true, issuer: "https://idp.example.test", clientId: "afclaude",
  scopes: "openid groups", groupsClaim: "groups", groups: [{ group: "admins", role: "owner", project: "" }, { group: "team", role: "viewer", project: "" },
    { group: "web", role: "editor", project: "a:b" }] };
const draft: Draft = { ...saved, secret: "" };

test("a row and its grant go both ways", () => {
  for (const grant of ["owner", "all:viewer", "project:a:b:editor"]) {
    assert.equal(groupEntry(groupRow({ group: "g", grant })).grant, grant);
  }
});

test("a save sends only what changed, the secret only when typed", () => {
  assert.deepEqual(changes(saved, draft), {});
  assert.deepEqual(changes(saved, { ...draft, ways: "sso", secret: "s" }),
    { sign_in_ways: "sso", client_secret: "s" });
  assert.deepEqual(changes(saved, { ...draft, scopes: "openid", groupsClaim: "roles" }),
    { scopes: "openid", groups_claim: "roles" });
  assert.deepEqual(changes(saved, { ...draft, groups: [] }), { group_map: [] });
});

test("single sign-on only is held back with a change of the provider, or by the server's reason", () => {
  assert.equal(ssoHeld(saved, draft, null), null);
  assert.equal(ssoHeld(saved, draft, "why"), "why");
  assert.match(String(ssoHeld(saved, { ...draft, secret: "s" }, null)), /Save the provider and/);
  assert.match(String(ssoHeld(saved, { ...draft, groups: [] }, null)), /Save the provider and/);
  assert.equal(ssoHeld({ ...saved, ways: "sso" }, draft, "why"), null);
});

test("a row without a group's name is said, not dropped, and a kept name stays as it is", () => {
  assert.equal(unnamed(draft), false);
  assert.equal(unnamed({ ...draft, groups: [...saved.groups, { group: "  ", role: "viewer", project: "" }] }), true);
  const spaced = { ...saved, groups: [{ group: " ops ", role: "viewer" as const, project: "" }] };
  assert.deepEqual(changes(spaced, { ...spaced, secret: "", groups: [...spaced.groups,
    { group: " new ", role: "editor", project: "" }] }).group_map,
  [{ group: " ops ", grant: "all:viewer" }, { group: "new", grant: "all:editor" }]);
});

test("under single sign-on only, a change of what decides a sign-in says it opens every way", () => {
  const on: SignInSettings = { ...saved, ways: "sso" };
  const now: Draft = { ...on, secret: "" };
  for (const part of [{ secret: "s" }, { issuer: "https://other.example.test" }, { clientId: "x" },
    { scopes: "openid" }, { groupsClaim: "roles" }, { enabled: false }]) {
    assert.equal(reopens(on, { ...now, ...part }), true, JSON.stringify(part));
  }
  assert.equal(reopens(on, now), false);
  assert.equal(reopens(on, { ...now, groups: [] }), false);
  assert.equal(reopens({ ...on, groups: [] }, { ...now, groups: saved.groups }), true);
  assert.equal(reopens(saved, { ...draft, secret: "s" }), false);
});
