// What the sign-in, setup and account screens do, rendered into a DOM and pressed: the steps, what
// is kept after sending, double presses, where the focus goes and how a failure is said again.
import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { AccountDemo, SetupDemo, SignInDemo, type Answer } from "../preview/previewAuth.ts";
import { settle, type FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { sampleAccount } from "../preview/previewAuth.ts";
import { Account, type AccountActions } from "./account.ts";
import { Setup, SignIn, TimeZonePopup, type SetupState } from "./auth.ts";

const nothing = (): void => {};
const NOW = "2027-03-17T15:40:00+01:00";

const signIn = (answer: Answer, onSignedIn = nothing) => mount(h(SignInDemo, { answer, onSignedIn }));
const account = (answer: Answer, onSignOut = nothing) => mount(h(AccountDemo,
  { answer, role: "owner", now: NOW, timeZone: "Europe/Berlin", onSignOut, onTimeZone: nothing }));
const CREDENTIALS = { username: "alex", password: "made up one" };

const NEXT = { onProject: nothing, onSettings: nothing, onColors: nothing, onSkip: nothing };

// elements are compared with ===, never assert.equal: its failure message walks the whole DOM and can use up
// the machine's memory
test("sign-in: password, then code, then in; no keyboard at the start, then the focus goes to the code", async () => {
  let signedIn = 0;
  const page = signIn("works", () => { signedIn += 1; });
  await settle();
  assert.equal(page.document.activeElement?.textContent, "Sign in", "the heading, not the name field (D-623)");
  await page.send(CREDENTIALS);
  await page.until(() => page.text().includes("Enter your code"));
  assert.ok(page.document.activeElement === page.field("code"), "the code field has the focus");
  assert.equal(signedIn, 0);
  await page.send({ code: "123456" });
  await page.until(() => signedIn === 1);
});

test("sign-in: a refused password is emptied and focused, and the same refusal is said again", async () => {
  const page = signIn("wrong");
  await page.send(CREDENTIALS);
  await page.until(() => page.alert() !== undefined);
  assert.equal(page.field("password").value, "");
  assert.equal(page.field("username").value, "alex");
  assert.ok(page.document.activeElement === page.field("password"), "the password field has the focus");
  const first = page.alert();
  assert.equal(first?.textContent, "Name or password is wrong.");
  await page.send({ password: "made up two" });
  await page.until(() => page.alert() !== first);
  assert.equal(page.alert()?.textContent, "Name or password is wrong.");
  assert.ok(page.alert() !== first, "a new element, so a screen reader announces it");
  assert.equal(page.field("password").value, "");
});

test("sign-in: a server that can't be reached used nothing, so what was typed stays", async () => {
  const page = signIn("away");
  await page.send(CREDENTIALS);
  await page.until(() => page.alert() !== undefined);
  assert.equal(page.field("password").value, "made up one");
  assert.ok(page.alert()?.textContent.includes("reach AFClaude"));
});

test("second step: a wrong or late code is said and emptied; the other kind of code starts clean", async () => {
  const page = signIn("wrong_code");
  await page.send(CREDENTIALS);
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: "000000" });
  await page.until(() => page.alert() !== undefined);
  assert.equal(page.alert()?.textContent, "That code is wrong.");
  assert.equal(page.field("code").value, "");
  await page.press(page.button("Use a recovery code"));
  assert.equal(page.alert(), undefined);
  await page.press(page.button("Start over"));
  await page.until(() => !page.text().includes("Enter your code"));
  assert.ok(page.field("username").value === "" && page.field("password").value === "");

  const late = signIn("expired");
  await late.send(CREDENTIALS);
  await late.until(() => late.text().includes("Enter your code"));
  await late.send({ code: "123456" });
  await late.until(() => late.alert() !== undefined);
  assert.equal(late.alert()?.textContent, "That took too long. Start over.");
});

test("sign-in: an account without a second step, a server error and no access yet each say so", async () => {
  for (const [answer, words] of [["no_second_factor", "no second sign-in step set up"],
    ["broken", "Something went wrong."], ["locked", "Try again in 15 minutes."]] as const) {
    const page = signIn(answer);
    await page.send(CREDENTIALS);
    await page.until(() => page.alert() !== undefined);
    assert.ok(page.alert()?.textContent.includes(words), answer);
  }
  let signedIn = 0;
  const page = signIn("no_access", () => { signedIn += 1; });
  await page.send(CREDENTIALS);
  await page.until(() => page.text().includes("Enter your code"));
  await page.send({ code: "123456" });
  await page.until(() => page.text().includes("No access yet"));
  assert.equal(signedIn, 0);
  await page.press(page.button("Sign out"));
  await page.until(() => !page.text().includes("No access yet"));
  assert.ok(page.field("username"));
});

test("while something is being sent, another press or Enter sends nothing and the focus stays", async () => {
  let sent = 0;
  const page = mount(h(SignIn, { busy: true, onSignIn: () => { sent += 1; } }));
  await page.send(CREDENTIALS);
  assert.equal(sent, 0);
  assert.equal(page.button("Sign in").getAttribute("aria-disabled"), "true");
  assert.equal(page.button("Sign in").getAttribute("disabled"), null);
  await page.redraw(h(SignIn, { busy: false, onSignIn: () => { sent += 1; } }));
  await page.send(CREDENTIALS);
  assert.equal(sent, 1);
});

test("setup: away at first can be retried; the app step leads back; a wrong code empties", async () => {
  const offline = mount(h(SetupDemo, { answer: "offline", next: NEXT }));
  await settle();
  const first = offline.alert();
  assert.ok(first?.textContent.includes("reach AFClaude"));
  await offline.press(offline.button("Try again"));
  assert.notEqual(offline.alert(), first);

  const page = mount(h(SetupDemo, { answer: "wrong_code", next: NEXT }));
  await page.press(page.button("Use a password instead"));
  await page.send(CREDENTIALS);
  assert.ok(page.text().includes("Step 2 of 3"));
  assert.equal(page.document.activeElement?.textContent, "Add your app");
  await page.send({ code: "000000" });
  assert.equal(page.field("code").value, "");
  assert.equal(page.alert()?.textContent, "That code is wrong.");
  await page.press(page.button("Start over"));
  await page.press(page.button("Use a password instead"));
  assert.ok(page.text().includes("Step 1 of 3"));
  assert.equal(page.field("password").value, "", "the password of the earlier try is gone");
});

test("setup: the codes go on only after the saved tick, and busy steps send nothing", async () => {
  let done = 0;
  const page = mount(h(SetupDemo, { answer: "new", next: { ...NEXT, onSkip: () => { done += 1; } } }));
  await page.press(page.button("Use a password instead"));
  await page.send(CREDENTIALS);
  await page.send({ code: "123456" });
  assert.equal(page.document.activeElement?.textContent, "Save your recovery codes");
  assert.ok(page.button("Done").getAttribute("disabled") !== null
    || (page.button("Done") as unknown as { disabled: boolean }).disabled);
  await page.press(page.button("I saved them"));
  await settle();
  await page.press(page.button("Done"));
  assert.ok(page.text().includes("Where may chats run?"));
  await page.press(page.button("Continue"));
  // the end of set-up: what comes next, and from there on into the app
  assert.ok(page.text().includes("What's next?"));
  await page.press(page.button("Go to the dashboard"));
  assert.equal(done, 1);

  let sent = 0;
  const state: SetupState = { step: "app", app: { qr: null, secret: "ABCD" } };
  const busy = mount(h(Setup, { state, busy: true, onAccount: nothing, onPasskey: nothing, onChoose: nothing, onCode: () => { sent += 1; },
    onRetry: nothing, onStartOver: nothing, onSignOut: nothing, onDone: nothing }));
  await busy.send({ code: "123456" });
  assert.equal(sent, 0);
});

test("account: both password fields empty after every answer, the second change too", async () => {
  const page = account("works");
  await page.press(page.block("Password"));
  for (const round of [1, 2]) {
    await page.send({ current: "old made up one", password: "new made up one" });
    assert.equal(page.field("current").value, "", `round ${round}`);
    assert.equal(page.field("password").value, "", `round ${round}`);
    assert.ok(page.text().includes("Password changed."));
  }
  const wrong = account("wrong");
  await wrong.press(wrong.block("Password"));
  await wrong.send({ current: "not it at all", password: "new made up one" });
  assert.equal(wrong.field("current").value, "");
  assert.ok(wrong.document.activeElement === wrong.field("current"), "the current field has the focus");
});

test("account: replacing the app can be cancelled; new codes are gone once saved", async () => {
  const page = account("works");
  await page.press(page.block("Second sign-in step"));
  await page.press(page.button("Replace"));
  assert.ok(page.text().includes("Scan this"));
  await page.press(page.button("Cancel"));
  assert.ok(!page.text().includes("Scan this") && page.text().includes("Replace"));
  await page.press(page.block("Recovery codes"));
  await page.press(page.button("Make new codes"));
  assert.ok(page.text().includes("DEMO-AAAA"));
  await page.press(page.button("I saved them"));
  await settle();
  await page.press(page.button("Done"));
  assert.ok(!page.text().includes("DEMO-AAAA") && page.text().includes("10 codes left"));
});

test("account: with the server away no button pretends to work", async () => {
  let out = 0;
  const page = account("away", () => { out += 1; });
  for (const [tile, text] of [["Second sign-in step", "Replace"], ["Recovery codes", "Make new codes"],
    ["Devices", "Forget"], [null, "Sign out"]] as const) {
    if (tile !== null) await page.press(page.block(tile));
    await page.press(page.button(text));
    assert.ok(page.alert()?.textContent.includes("reach AFClaude"), text);
  }
  assert.equal(out, 0);
  assert.ok(page.text().includes("Chrome on Windows") && !page.text().includes("Scan this"));
  assert.ok(!page.text().includes("DEMO-AAAA"));
});

test("account: while busy no button acts", async () => {
  const pressed: string[] = [];
  const note = (what: string) => (): void => { pressed.push(what); };
  const actions: AccountActions = { changePassword: note("password"), replaceApp: note("replace"),
    confirmApp: note("confirm"), cancelApp: note("cancel"), newCodes: note("codes"), codesSaved: note("saved"),
    cancelCodes: note("keep"), signOut: note("out"),
    endSession: note("session"), endOtherSessions: note("sessions"), forgetDevice: note("forget"),
    forgetAllDevices: note("devices"), linkProvider: note("link"), unlinkProvider: note("unlink"), addPasskey: note("add"), reviewPasskey: note("review"),
    keepPasskey: note("keep-passkey"), dropPasskey: note("drop-passkey"), renamePasskey: note("rename"),
    removePasskey: note("remove-passkey"), timeZone: note("zone") };
  const page = mount(h(Account, { data: { ...sampleAccount("owner", NOW, "Europe/Berlin"), busy: true }, actions }));
  for (const [tile, text] of [["Second sign-in step", "Replace"], ["Recovery codes", "Make new codes"], ["Devices", "Forget"],
    [null, "Sign out"], ["Passkeys", "Add a passkey"], [null, "Remove"]] as const) {
    if (tile !== null) await page.press(page.block(tile));
    await page.press(page.button(text));
  }
  await page.press(page.block("Password"));
  await page.send({ current: "old made up one", password: "new made up one" });
  assert.deepEqual(pressed, []);
});

test("the time-zone popup opens as a modal, says a failure and is closed when it goes", async () => {
  const popup = (more: object = {}) => h(TimeZonePopup,
    { browser: "UTC", current: "Europe/Berlin", movesRunHours: true, onSave: nothing, onKeep: nothing, ...more });
  const page = mount(popup());
  const dialog = page.root.querySelector("dialog");
  assert.equal(dialog?.open, true);
  await page.redraw(popup({ error: { kind: "away" } }));
  assert.ok(page.alert()?.textContent.includes("reach AFClaude"));
  await page.redraw(null);
  assert.equal(dialog?.open, false);
});

test("account: passkeys show their kind, the note on its kinds and a synced one's warning", async () => {
  const data = sampleAccount("owner", NOW, "Europe/Berlin");
  const actions = new Proxy({}, { get: () => nothing }) as AccountActions;
  const page = mount(h(Account, { data, actions, open: "passkeys" }));
  for (const text of ["Hardware", "Synced", "On a phone or a security key?", "Add a passkey"]) assert.ok(page.text().includes(text), text);
  await page.redraw(h(Account, { data: { ...data, synced: { warning: "made-up warning" } }, actions, open: "passkeys" }));
  assert.equal(page.root.querySelector("dialog")?.open, true);
  assert.ok(page.text().includes("made-up warning"));
  await page.redraw(h(Account, { data: { ...data, canPasskey: false }, actions, open: "passkeys" }));
  assert.ok(page.text().includes("can't use passkeys") && !page.text().includes("Add a passkey"));
});

test("the preview's sign-in offers a passkey and the provider", async () => {
  const page = mount(h(SignInDemo, { answer: "works", onSignedIn: nothing }));
  await page.until(() => page.text().includes("Sign in with Single sign-on"));
  assert.ok(page.text().includes("Sign in with a passkey"));
});
