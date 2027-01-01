// Settings, Sign-in: the provider's heading is its switch, and "Single sign-on only" warns in red first (D-613).
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { mount } from "../testing/mount.ts";
import type { FakeElement } from "../testing/dom.ts";
import { SignInPage, type SignInData } from "./signin.ts";
import type { Change } from "./signinModel.ts";

const DATA: SignInData = { ways: "all", enabled: true, issuer: "https://login.example.test", clientId: "afclaude",
  secretSet: true, scopes: "openid", groupsClaim: "groups", groups: [], blocked: null, lost: 2,
  redirectUri: "https://afclaude.example.test/cb", projects: [], tested: null, refused: null };

function page(data: SignInData = DATA) {
  const saved: Change[] = [];
  const view = mount(h(SignInPage, { data, actions: { save: (change: Change) => { saved.push(change); }, test() {} } }));
  const button = (label: string): FakeElement => [...view.root.querySelectorAll("button")]
    .find((one) => one.textContent === label || one.getAttribute("aria-label") === label)!;
  return { view, saved, button };
}

test("the provider's heading is its switch: pressed state, the word, and no On and Off pair", async () => {
  const { view, button } = page();
  const heading = button("Provider");
  assert.equal(heading.getAttribute("aria-pressed"), "true");
  assert.equal(heading.textContent, "ProviderOn");
  assert.ok(button("Off") === undefined && button("On") === undefined);
  await view.press(heading);
  assert.equal(button("Provider").getAttribute("aria-pressed"), "false");
  assert.equal(button("Provider").textContent, "ProviderOff");
});

test("saving single sign-on only warns first; turning back saves nothing and keeps the choice", async () => {
  const { view, saved, button } = page();
  await view.press(button("Single sign-on only"));
  assert.ok(view.root.querySelector("dialog") === null, "choosing alone changes nothing");
  await view.press(button("Save"));
  const warning = view.root.querySelector("dialog")!;
  assert.ok(warning.textContent.includes("2 accounts lose their way in"));
  assert.ok(warning.textContent.includes("afclaude admin sso-only off"));
  await view.press(button("Keep every way"));
  assert.ok(view.root.querySelector("dialog") === null);
  assert.equal(saved.length, 0);
  assert.equal(button("Single sign-on only").getAttribute("aria-pressed"), "true");
  await view.press(button("Save"));
  await view.press(button("Yes, provider only"));
  assert.deepEqual(saved, [{ sign_in_ways: "sso" }]);
});

test("going back to every way has no warning", async () => {
  const { view, saved, button } = page({ ...DATA, ways: "sso", lost: 0 });
  await view.press(button("Every way"));
  await view.press(button("Save"));
  assert.ok(view.root.querySelector("dialog") === null);
  assert.deepEqual(saved, [{ sign_in_ways: "all" }]);
});
