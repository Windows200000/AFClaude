import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { Router } from "../router.ts";
import { inboxCount } from "../views/types.ts";
import { hashEnv, type HashWindow } from "./hashEnv.ts";
import { applyAction } from "./previewActions.ts";
import { PreviewApp, PreviewBanner, shellState } from "./previewApp.ts";
import { sample, SCENARIOS } from "./samples.ts";
import { browser, mount } from "../testing/mount.ts";

/** A window served from a sub-folder: the path says nothing, the fragment holds the view. */
function fakeWindow(hash: string) {
  const location = { pathname: "/private/AFClaude-preview/", hash };
  const listeners = new Set<() => void>();
  const win: HashWindow = {
    location,
    history: {
      pushState: (_data, _unused, url) => { location.hash = url; },
      replaceState: (_data, _unused, url) => { location.hash = url; },
    },
    addEventListener: (_type, listener) => { listeners.add(listener); },
    removeEventListener: (_type, listener) => { listeners.delete(listener); },
  };
  return { win, location, back: (to: string) => { location.hash = to; listeners.forEach((listener) => listener()); } };
}

test("navigation works under a sub-path: the view is in the fragment, the path stays", () => {
  const { win, location, back } = fakeWindow("");
  const router = new Router(hashEnv(win));
  const seen: string[] = [];
  router.subscribe((view) => seen.push(view));
  assert.equal(router.current(), "inbox");
  router.navigate("queue");
  assert.equal(location.hash, "#/queue");
  assert.equal(location.pathname, "/private/AFClaude-preview/");
  back("");
  assert.deepEqual(seen, ["queue", "inbox"]);
});

test("a link reloaded on its own shows its view, and links point into the fragment", () => {
  const html = render(h(PreviewApp, { env: hashEnv(fakeWindow("#/host").win) }));
  assert.ok(html.includes('data-view="host"'));
  assert.ok(html.includes('href="#/queue"'));
  assert.ok(!html.includes('href="/queue"'));
});

test("the banner says the data is made up and offers every state", () => {
  const html = render(h(PreviewBanner, { view: "inbox", linkTo: (path) => `#${path}`,
    choice: { value: "typical", options: SCENARIOS, onChange: () => {} } }));
  assert.ok(html.includes("made-up data"));
  for (const path of ["#/", "#/login", "#/setup", "#/account"]) {
    assert.ok(html.includes(`href="${path}"`), `no link to ${path}`);
  }
  for (const { label } of SCENARIOS) {
    assert.ok(html.includes(label), `missing state: ${label}`);
  }
});

test("the inbox badge counts what waits for the owner, and nothing before it is loaded", () => {
  assert.equal(shellState(sample("typical")).inboxCount, inboxCount(sample("typical")));
  assert.ok(shellState(sample("typical")).inboxCount > 0);
  const loading = shellState(sample("loading"));
  assert.deepEqual([loading.ready, loading.inboxCount, loading.canPause], [false, 0, false]);
  // the switch stops everything: an owner's only (D-335)
  for (const scenario of ["editor", "guest"] as const) {
    assert.equal(shellState(sample(scenario)).canPause, false);
  }
  assert.equal(shellState(sample("typical")).canPause, true);
  assert.equal(shellState(sample("guest")).inboxCount, 0);
  assert.equal(shellState(sample("editor")).inboxCount, 2, "one question and one reply of the project they write in");
});

test("pressing things changes the made-up data, and only what was pressed", () => {
  const data = sample("typical");
  const question = data.questions[0];
  const project = data.projects[0];
  const notice = data.notices[0];
  assert.ok(question !== undefined && project !== undefined && notice !== undefined);

  const answered = applyAction(data, { kind: "answer", id: question.id, text: "By bed" });
  assert.equal(answered.questions.length, data.questions.length - 1);
  assert.equal(answered.past[0]?.outcome, "Answered: By bed");
  assert.equal(inboxCount(answered), inboxCount(data) - 1);

  const ask = applyAction(data, { kind: "send", project: project.id, text: "When is it done?" });
  assert.equal(ask.projects[0]?.threads.at(-1)?.messages[0]?.sorting, true, "not decided yet (D-246)");
  const asked = applyAction(ask, { kind: "sorted" });
  assert.equal(asked.projects[0]?.threads.length, project.threads.length + 1);
  assert.equal(asked.projects[0]?.threads.at(-1)?.messages[0]?.noted, undefined, "a question waits for its reply");
  assert.equal(asked.projects[1], data.projects[1]);

  const added = applyAction(applyAction(data, { kind: "send", project: project.id, text: "Add a search" }),
    { kind: "sorted" });
  assert.equal(added.projects[0]?.threads.at(-1)?.messages[0]?.noted, true, "anything else waits for the next run");

  const replied = applyAction(data, { kind: "replyNotice", id: notice.id, text: "Thanks" });
  assert.equal(replied.notices[0]?.replies.at(-1)?.text, "Thanks");
  assert.equal(applyAction(data, { kind: "dismissNotice", id: notice.id }).notices.length, data.notices.length - 1);

  const paused = applyAction(data, { kind: "togglePause" });
  assert.notEqual(paused.paused, null);
  assert.equal(applyAction(paused, { kind: "togglePause" }).paused, null);
});

test("the preview can show the special moments: finishing a step, and the bar's own buttons", () => {
  const data = sample("typical");
  const next = data.phases?.steps.find((phase) => phase.state !== "done");
  const after = applyAction(data, { kind: "finishPhase" }).phases?.steps.find((phase) => phase.id === next?.id);
  assert.equal(after?.state, "done");
  assert.ok(after?.subtasks.every((subtask) => subtask.state === "done"));
  const html = render(h(PreviewApp, { env: hashEnv(fakeWindow("").win) }));
  for (const label of [">Splat<", ">Smear<", ">Finish a phase<"]) assert.ok(html.includes(label), label);
});

test("colours have their own tab: nothing of them is left under General, and set-up leads there", () => {
  const page = (path: string) => render(h(PreviewApp, { env: hashEnv(fakeWindow(path).win) }));
  const colours = page("#/colours");
  assert.ok(colours.includes("project-settings") && colours.includes("cp-checks"));
  assert.ok(!page("#/settings/general").includes("project-settings"));
  // the animation slider is at its end, with its default; General has none
  assert.ok(colours.indexOf('value="minimal"') > colours.indexOf("project-settings"));
  assert.match(colours, /Default: Vivid/);
  assert.ok(!page("#/settings/general").includes('value="minimal"'));
  // the preview's own bar leads there
  assert.match(colours, /href="#\/settings\/colours"[^>]*>Personalisation</);
});

test("from a project, Decisions opens at that project, and the address keeps it (D-555)", () => {
  assert.match(render(h(PreviewApp, { env: browser("/queue/garden").env })), /href="\/decisions\/garden"/);
  const open = mount(h(PreviewApp, { env: browser("/decisions/garden").env })).root.all()
    .filter((node) => node.localName === "button" && node.getAttribute("aria-expanded") === "true");
  assert.ok(open.some((node) => node.getAttribute("aria-label") === "Garden planner"));
});
