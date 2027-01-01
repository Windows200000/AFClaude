// The People page (under Settings, 16_pages.md "People"): per person a picture, a name and a patch of paint for
// every project they are in; how full the patch is shows the right. Invites and computers look the same way.
// Every change of rights is read before it is made.
import { Fragment, h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark } from "../components/marked.ts";
import { formatAge, formatFull } from "../format.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { themed, type Clock } from "./parts.ts";
import { Chip, PageHead } from "./shapes.ts";
import { describe, grantBlock, isComputer, lacking, offered, ownerBlock, readerOf, removeBlock, ROLE_LETTER, ROLE_MEANS,
  ROLE_WORDS, roleIn, STEERS, steers, visiblePeople, visibleProjects, waiting, type Change, type Grant, type Invite,
  type Member, type PeopleProject, type PeopleState, type ProjectRole, type Secret, intoServerBy, movable, nameOf, onServer, projectName, STEERS_OWN } from "./peopleModel.ts";
import { Warning } from "../components/dialog.ts";
import { intoServer, listed, PLACE_MEANS } from "./places.ts";

/** The one change under way or just made. */
export interface Job {
  readonly change: Change;
  readonly state: "running" | "done" | "failed" | "conflict";
  /** Failed: why. Conflict: who changed it meanwhile. */
  readonly why?: string;
  readonly secret?: Secret;
  /** What takes a done change back. */
  readonly undo?: Change | null;
}

export type PeopleData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | ({ readonly load: "ok"; readonly job: Job | null } & PeopleState);

/** `act` asks for a fresh check that it is you where the change gives or takes rights (design §09). */
export interface PeopleActions {
  act(change: Change): void;
  /** Closes what is said about the last change; a secret is gone with it. */
  dismiss(): void;
  reload(): void;
}

type Loaded = Extract<PeopleData, { load: "ok" }>;

/** What is open: under one member (`id`) a project's patch, "+", their name or "Everything". */
interface Open {
  readonly id: string;
  readonly spot: string;
}

/** What the rows share. `asking`: the change being read before it is made. */
interface Ctx {
  readonly data: Loaded;
  readonly actions: PeopleActions;
  readonly clock: Clock;
  readonly open: Open | null;
  readonly asking: Change | null;
  readonly show: (open: Open | null) => void;
  readonly ask: (change: Change | null) => void;
}

/** `open`: for a button that opens a question below, whether it is open; it then stays filled. */
function Press(props: { readonly label: string; readonly tip: Text; readonly quiet?: boolean; readonly busy?: boolean;
  readonly open?: boolean; readonly onPress: () => void; readonly spot?: string }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button",
    className: props.quiet === false ? "button" : "button button--quiet",
    "aria-disabled": props.busy === true ? "true" : undefined,
    "data-spot": props.spot,
    ...(props.open === undefined ? {} : { "aria-expanded": props.open ? "true" : "false" }),
    onClick: () => { if (props.busy !== true) props.onPress(); } }, props.label) });
}

function SecretBox(props: { readonly secret: Secret; readonly clock: Clock; readonly onDone: () => void }) {
  const { secret, clock } = props;
  const [refused, setRefused] = useState<string | null>(null);
  const code = secret.kind === "code";
  const until = `Works once, until ${formatFull(secret.until, clock.timeZone)}.`;
  const share = typeof navigator !== "undefined" && "share" in navigator;
  return h("div", { className: "pl-secret", "data-part": "" }, [
    note("p", "It is not kept anywhere you could look it up again. If it is lost, make a new one.", { className: "pl-strong" },
      code ? "Run this on that computer. It is shown only now." : "Copy the link now. It is shown only this once."),
    note("pre", code ? "The command with its one-time code. Press and hold to select it."
      : "Whoever opens this link first gets the access. Send it only to the one it is for.", { className: "pl-link" },
      h("code", null, secret.text)),
    muted(until, "After that it opens nothing and you make a new one."),
    h("div", { className: "pl-buttons" }, [
      h(Press, { label: code ? "Copy command" : "Copy link", quiet: false, tip: "Puts it on the clipboard, to paste where you send it.",
        onPress: () => {
          void Promise.resolve().then(() => navigator.clipboard.writeText(secret.text))
            .then(() => setRefused(null), () => setRefused("Copying was refused. Select the text above and copy it yourself."));
        } }),
      !share ? null : h(Press, { label: "Share", tip: "Hands it to another app on this device, such as a messenger.",
        onPress: () => {
          void navigator.share({ text: secret.text }).catch((error: unknown) => {
            if (!(error instanceof Error && error.name === "AbortError")) {
              setRefused("Sharing did not work. Copy the text instead.");
            }
          });
        } }),
      h(Press, { label: "I have it", tip: "Closes this. It can't be shown again.", onPress: props.onDone }),
    ]),
    refused === null ? null : note("p", "Nothing was copied or sent.", { className: "pl-bad", role: "alert" }, refused),
  ]);
}

/** What became of the last change, where it was made. */
function Outcome(props: { readonly ctx: Ctx; readonly job: Job }) {
  const { job } = props;
  const { data, actions, clock } = props.ctx;
  if (job.state === "running") {
    return muted("Saving…", "The server is making the change. You can go on reading.", { role: "status" });
  }
  if (job.state === "done") {
    if (job.secret !== undefined) return h(SecretBox, { secret: job.secret, clock, onDone: () => actions.dismiss() });
    const undo = job.undo ?? null;
    return h("div", { className: "pl-result", role: "status", "data-part": "" }, [
      note("p", "The change is made and noted in History.", { className: "pl-good" }, "Saved."),
      h("div", { className: "pl-buttons" }, [
        undo === null ? null : h(Press, { label: "Undo", tip: "Puts it back as it was before, as a new change.",
          onPress: () => actions.act(undo) }),
        h(Press, { label: "OK", tip: "Closes this note.", onPress: () => actions.dismiss() }),
      ]),
    ]);
  }
  const conflict = job.state === "conflict";
  return h("div", { className: "pl-result", role: "alert", "data-part": "" }, [
    note("p", conflict ? "So that nobody overwrites someone else unseen, yours was not saved. The page shows how it stands now."
      : "It is still as it was before you pressed.", { className: "pl-bad" }, conflict
      ? `${job.why ?? "Someone"} changed this while you were looking. Nothing of yours was saved.`
      : `Not saved. ${job.why ?? ""}`.trim()),
    h("div", { className: "pl-buttons" }, [
      h(Press, { label: conflict ? "Make my change anyway" : "Try again", tip: describe(data, job.change).says,
        onPress: () => actions.act(job.change) }),
      h(Press, { label: conflict ? "Keep theirs" : "Leave it", tip: "Closes this and changes nothing.",
        onPress: () => actions.dismiss() }),
    ]),
  ]);
}

/** A choice: filled while it is how things stand. */
function Choice(props: { readonly label: string; readonly on: boolean; readonly tip: Text; readonly off?: boolean;
  readonly onPress: () => void }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button", className: "pl-choice flow",
    "aria-pressed": props.on ? "true" : "false", "aria-disabled": props.off === true ? "true" : undefined,
    onClick: () => { if (props.off !== true && !props.on) props.onPress(); } }, props.label) });
}

const muted = (text: string, tip: Text, more: Record<string, string> = {}) =>
  note("p", tip, { className: "pl-muted", ...more }, text);

/** Which row a change belongs to. */
const subject = (change: Change): string => "who" in change ? change.who
  : change.kind === "withdraw" ? change.invite : change.kind === "addComputer" ? "computers" : "invites";

/** Where in the row it is said: under the patch or the name it came from. */
const spotOf = (change: Change): string => change.kind === "grant" ? change.project : "name";

/** Whether `change` is told at `spot` of the row `id`; an owner's is told under the name and under "Everything". */
const toldAt = (change: Change, id: string, spot: string): boolean => subject(change) === id
  && (spot === spotOf(change) || (spot === "all" && change.kind === "owner"));

/** What stands open under this member. A secret stays open until it is put away; a change told elsewhere
 * keeps its place. */
function openSpot(ctx: Ctx, id: string): string | null {
  const job = ctx.data.job;
  const told = job !== null && subject(job.change) === id ? spotOf(job.change) : null;
  if (job?.secret !== undefined && told !== null) return told;
  return ctx.open?.id === id ? ctx.open.spot : told;
}

/** Opens or closes; what was said about a change there goes with the closing. */
function toggle(ctx: Ctx, id: string, spot: string): void {
  const shown = openSpot(ctx, id) === spot;
  const job = ctx.data.job;
  if (shown && job !== null && job.state !== "running" && job.secret === undefined && toldAt(job.change, id, spot)) {
    ctx.actions.dismiss();
  }
  ctx.ask(null);
  ctx.show(shown ? null : { id, spot });
}

/** A button that asks before a change: `open` while its question stands; a second press takes it back. */
function asker(ctx: Ctx, change: Change): { readonly open: boolean; readonly onPress: () => void } {
  const open = ctx.asking !== null && ctx.asking.kind === change.kind && subject(ctx.asking) === subject(change);
  return { open, onPress: () => ctx.ask(open ? null : change) };
}

/** What the warning says before somebody gets a way into the server through a project's chats (D-455). */
const intoServerSays = (who: string, projects: string) => [
  h("p", { key: "into", className: "danger-lead" }, intoServer([who],
    `Chats of ${projects} run on the server itself, so what is written there can reach everything on it.`)),
  h("p", { key: "means" }, `${PLACE_MEANS.server} Taking the right back later does not undo what they already ran.`),
];

/** The question before a change, or what became of one. */
function Below(props: { readonly ctx: Ctx; readonly id: string; readonly spot: string }) {
  const { ctx, id, spot } = props;
  const { asking, data, actions, ask } = ctx;
  const job = data.job !== null && toldAt(data.job.change, id, spot) ? data.job : null;
  if (asking !== null && toldAt(asking, id, spot)) {
    const { says, go } = describe(data, asking);
    const warn = (asking.kind === "grant" && steers(asking.to)) || (asking.kind === "owner" && asking.to);
    const into = intoServerBy(data, asking);
    const names = into === null ? "" : listed(into.projects.map((project) => projectName(data, project)));
    const move = into !== null && asking.kind === "grant" && movable(data, into.projects);
    const owning = asking.kind === "owner" && asking.to;
    // a new way into the server, or a new owner: the red warning, and nothing beside it (D-662)
    if (into !== null || owning) {
      return h(Warning, { key: "ask", onClose: () => ask(null),
        title: owning ? `Make ${nameOf(data, asking.who)} an owner?` : `Let ${into!.name} into this server?`,
        keep: { label: "Keep as it is", tip: "Closes this and changes nothing." },
        go: [!move ? null : { label: `${go}, and give ${names} its own space`, safe: true,
          tip: `${says} ${PLACE_MEANS.own} Checks that it is you, then makes both changes.`,
          onPress: () => actions.act({ ...asking, ownSpace: true }) },
        { label: into === null ? go : `${go} anyway`, tip: `${says} Checks that it is you, then makes the change.`,
          onPress: () => actions.act(asking) }],
        children: into !== null ? intoServerSays(into.name, names) : [
          h("p", { key: "says", className: "danger-lead" }, says),
          h("p", { key: "steers" }, `${STEERS} Taking it away later does not undo what they already did.`),
        ] });
    }
    return h("div", { key: "ask", className: "pl-ask", "data-part": "" }, [
      // one sentence where the change hands out steering
      warn ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pl-warn" },
          asking.kind === "grant" && !onServer(data, asking.project) ? STEERS_OWN : STEERS)
          : h("p", { className: "pl-strong" }, says),
      h("div", { className: "pl-buttons" }, [
          h(Press, { label: go, spot: "go", quiet: false,
          tip: `${says} Checks that it is you, then makes the change.`,
          onPress: () => { ask(null); actions.act(asking); } }),
        h(Press, { label: "Keep as it is", tip: "Closes this and changes nothing.", onPress: () => ask(null) }),
      ]),
    ]);
  }
  return job === null ? null : h(Outcome, { ctx, job });
}

/** The paint of a patch: nothing but the edge (viewer), the half below the diagonal (editor), all (manager).
 * flow.ts pours it in and out; the step from half to all is the style sheet's. */
const Paint = (props: { readonly role: ProjectRole | null; readonly spot: string }) =>
  h("span", { className: `pl-share pl-share--${props.role ?? "none"}`, "aria-hidden": "true" },
    h("span", { className: "pl-paint flow", "data-spot": props.spot,
      "data-on": steers(props.role) ? "true" : "false" }));

/** One project's patch. */
function Patch(props: { readonly project: PeopleProject; readonly role: ProjectRole | null; readonly tip: Text;
  readonly open?: boolean; readonly onPress?: () => void }) {
  const { project, role } = props;
  const face = [
    h("span", { key: "area", className: `pl-area pl-area--${role ?? "none"}${role === "manager" ? litClass(project) : ""}` }, [
      h(Paint, { role, spot: project.id }),
      role === null ? null : h("span", { className: "pl-letter" }, ROLE_LETTER[role]),
      role === "manager" ? litMark(project) : null,
    ]),
    // a manager's area already leaks; else the name does (D-503)
    project.highlighted === true && role !== "manager"
      ? h("span", { key: "name", ...themed(`pl-project pj-name${litClass(project)}`, project) }, [project.name, litMark(project)])
      : h("span", { key: "name", className: "pl-project" }, project.name),
  ];
  const attrs = themed("pl-patch tip-project", project);
  const label = `${project.name}: ${role === null ? "no access" : ROLE_WORDS[role]}`;
  if (props.onPress === undefined) return note("span", props.tip, { ...attrs, "aria-label": label }, face);
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button", ...attrs,
    "data-spot": project.id, "aria-label": label, "aria-expanded": props.open === true ? "true" : "false", onClick: props.onPress }, face) });
}

/** The four choices for one project, or why there are none. */
function Rights(props: { readonly ctx: Ctx; readonly member: Member; readonly project: PeopleProject }) {
  const { ctx, member, project } = props;
  const { data } = ctx;
  const role = roleIn(member, project.id)?.role ?? null;
  const blocked = grantBlock(data, member, project.id);
  const busy = data.job?.state === "running";
  return h("div", { ...themed("pl-panel", project), role: "group", "aria-label": project.name }, [
    h("h3", null, note("span", `So you can change what they may do in ${project.name} only.`,
      project.highlighted === true ? themed(`pj-name${litClass(project)}`, project) : {},
      [project.name, litMark(project)])),
    blocked !== null ? h(Fragment, null, [
      muted(role === null ? "No access" : ROLE_WORDS[role], ROLE_MEANS[role ?? "none"]),
      muted(blocked, "So there are no buttons here."),
    ]) : h("div", { className: "pl-choices", "data-one": "true" }, offered(data).map((to) => h(Choice, {
      key: to ?? "none", label: to === null ? "No access" : ROLE_WORDS[to], on: role === to, off: busy,
      tip: `${ROLE_MEANS[to ?? "none"]} Press to choose; you read what happens first.`,
      onPress: () => ctx.ask({ kind: "grant", who: member.id, project: project.id, to }) }))),
    h(Below, { ctx, id: member.id, spot: project.id }),
  ]);
}

/** Making or unmaking an owner, or why that can't be done. */
function OwnerPart(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  if (readerOf(ctx.data).kind !== "owner") return muted("An owner has everything already.", ROLE_MEANS.owner);
  const blocked = ownerBlock(ctx.data, member);
  if (blocked !== null) return muted(blocked, "So there is no button for this.");
  return h("div", { className: "pl-buttons" }, h(Press, { label: member.owner ? "Stop being owner" : "Make owner", spot: `owner ${member.id}`,
    busy: ctx.data.job?.state === "running",
    tip: member.owner ? "Only the project roles count then. You read what happens first."
      : `${ROLE_MEANS.owner} You read what happens first.`,
    ...asker(ctx, { kind: "owner", who: member.id, to: !member.owner }) }));
}

function Rename(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const [name, setName] = useState(member.name);
  return h("div", { className: "pl-buttons" }, [
    h(Tooltip, { control: true, text: "The name it goes by here and in History. Change it, then press Rename.",
      children: h("input", { type: "text", className: "pl-input", "aria-label": `Name of ${member.name}`, value: name,
        maxLength: 64, onInput: (event: Event) => setName((event.target as HTMLInputElement).value) }) }),
    h(Press, { label: "Rename", tip: "Saves the new name. Its access stays the same.",
      busy: name.trim() === "" || name.trim() === member.name,
      onPress: () => ctx.actions.act({ kind: "rename", who: member.id, name: name.trim() }) }),
  ]);
}

/** What the name opens: reset sign-in, make owner, remove; for a computer its name and key. */
function Own(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const { data, clock } = ctx;
  const computer = isComputer(data, member.id);
  const you = member.id === data.you;
  const removed = removeBlock(data, member);
  const steer = member.owner || member.grants.some((grant) => steers(grant.role));
  return h("div", { className: "pl-panel pl-own", role: "group", "aria-label": member.name }, [
    !computer ? null : muted(member.lastUsed === undefined || member.lastUsed === null ? "Never used"
      : `Used ${formatAge(member.lastUsed, clock.now)} ago`, "When its Claude last asked AFClaude for something."),
    steer ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pl-warn" },
      computer ? "Claude there can steer Claude on this server with its safety prompts off."
        : you ? "You can steer Claude on this server with its safety prompts off."
          : "Can steer Claude on this server with its safety prompts off.") : null,
    computer ? h(Rename, { ctx, member }) : null,
    h(OwnerPart, { ctx, member }),
    h("div", { className: "pl-buttons" }, computer ? [
      h(Press, { label: "New key", tip: "For a lost or copied key, or a cloned machine. You read what happens first.",
        ...asker(ctx, { kind: "token", who: member.id }) }),
      h(Press, { label: "Revoke", tip: "Shuts this computer out. You read what happens first.",
        ...asker(ctx, { kind: "revoke", who: member.id }) }),
    ] : [
      you ? null : h(Press, { label: "Reset sign-in", tip: "For someone locked out. Only a signed-in owner can, never a Claude chat.",
        ...asker(ctx, { kind: "reset", who: member.id }) }),
      removed !== null ? null : h(Press, { label: "Remove", tip: "Takes them off AFClaude. You read what happens first.",
        ...asker(ctx, { kind: "remove", who: member.id }) }),
    ]),
    computer || removed === null || (member.owner && removed === ownerBlock(data, member)) ? null
      : muted(removed, "So there is no button to remove them."),
    h(Below, { ctx, id: member.id, spot: "name" }),
  ]);
}

/** "+": which of the projects they lack; one press on it shows the four choices. */
function Add(props: { readonly ctx: Ctx; readonly member: Member; readonly projects: readonly PeopleProject[] }) {
  const { ctx, member } = props;
  return h("div", { className: "pl-panel pl-add", role: "group", "aria-label": "Another project" },
    props.projects.map((project) => h(Tooltip, { key: project.id, control: true,
      text: `${member.name} has no part in ${project.name} yet. Press to choose their rights there.`,
      children: h("button", { type: "button", ...themed(`pl-pick tip-project${litClass(project)}`, project),
        onClick: () => { ctx.ask(null); ctx.show({ id: member.id, spot: project.id }); } },
      [project.name, litMark(project)]) })));
}

const Face = (props: { readonly member: Pick<Member, "name" | "picture">; readonly kind: "person" | "computer" | "invite" }) =>
  h("span", { className: `pl-face pl-face--${props.kind}`, "aria-hidden": "true" },
    props.member.picture !== undefined ? h("img", { src: props.member.picture, alt: "" })
      : props.kind === "computer" ? ">_" : props.member.name.slice(0, 1).toUpperCase());

/** One person or computer: picture and name, their patches, and under the pressed one its choices. */
function Row(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const { data } = ctx;
  const computer = isComputer(data, member.id);
  const you = member.id === data.you;
  const owner = readerOf(data).kind === "owner";
  const spot = openSpot(ctx, member.id);
  const projects = visibleProjects(data);
  const group = member.ownerGroup ?? member.grants.find((grant) => grant.group !== null)?.group ?? null;
  const lacks = lacking(data, member);
  const name = [
    h(Face, { key: "face", member, kind: computer ? "computer" : "person" }),
    h("span", { key: "name", className: "pl-name" }, member.name),
    you ? h("strong", { key: "you", className: "pl-you" }, "You") : null,
  ];
  const patches: ComponentChildren[] = [];
  if (member.owner) {
    patches.push(h(Tooltip, { key: "all", control: true, text: `${ROLE_MEANS.owner} Press to open or close.`,
      children: h("button", { type: "button", className: "pl-everything", "aria-expanded": spot === "all" ? "true" : "false",
        onClick: () => toggle(ctx, member.id, "all") }, "Everything") }));
    if (spot === "all") {
      patches.push(h("div", { key: "all-panel", className: "pl-panel" }, [
        h(OwnerPart, { ctx, member }), h(Below, { ctx, id: member.id, spot: "all" })]));
    }
  } else {
    for (const project of projects) {
      const role = roleIn(member, project.id)?.role ?? null;
      const open = spot === project.id;
      // an open choice keeps its patch, so the paint has somewhere to go
      if (role === null && !open) continue;
      const blocked = grantBlock(data, member, project.id);
      patches.push(h(Patch, { key: project.id, project, role, open,
        tip: `${project.name}: ${role === null ? "no access" : ROLE_WORDS[role]}. ${ROLE_MEANS[role ?? "none"]} ${
          blocked === null ? "Press to change it." : "Press to see why it can't be changed here."}`,
        onPress: () => toggle(ctx, member.id, project.id) }));
      if (open) patches.push(h(Rights, { key: `${project.id}-panel`, ctx, member, project }));
    }
    if (lacks.length > 0) {
      patches.push(h(Tooltip, { key: "+", control: true,
        text: "A project they have no part in yet. Press to add one.",
        children: h("button", { type: "button", className: "pl-patch pl-plus", "aria-label": `Add a project for ${member.name}`,
          // with one project lacking it opens that one straight away
          "aria-expanded": spot === "+" || (lacks.length === 1 && spot === lacks[0]!.id) ? "true" : "false",
          onClick: () => lacks.length === 1 ? toggle(ctx, member.id, lacks[0]!.id) : toggle(ctx, member.id, "+") },
        h("span", { className: "pl-area pl-area--plus" }, "+")) }));
      if (spot === "+") patches.push(h(Add, { key: "+-panel", ctx, member, projects: lacks }));
    }
  }
  return h("li", { className: "pl-member", "data-part": "", "data-member": member.id }, [
    h("div", { className: "pl-head" }, [
      !owner ? note("span", "So you know who shares a project you manage.", { className: "pl-who" }, name)
        : h(Tooltip, { control: true, text: computer ? "To rename it, see its key or change who owns it. Press to open or close."
          : "So you can manage who gets in: sign-in, ownership and removal. Press to open or close.",
        children: h("button", { type: "button", className: "pl-who", "data-spot": member.id,
          "aria-expanded": spot === "name" ? "true" : "false",
          onClick: () => toggle(ctx, member.id, "name") }, name) }),
      !waiting(member) ? null : h(Chip, { tone: "wait", tip: "They see nothing until you give them a project.",
        children: "No access yet" }),
      group === null ? null : note("span", `The sign-in service's group “${group}” gives this. Change it there.`,
        { className: "pl-muted" }, `From group ${group}`),
    ]),
    spot === "name" ? h(Own, { ctx, member }) : null,
    h("div", { className: "pl-patches" }, patches),
  ]);
}

/** A new person: the same patches, chosen before the link is made. */
function InviteForm(props: { readonly ctx: Ctx }) {
  const { ctx } = props;
  const { data, actions } = ctx;
  const [name, setName] = useState("");
  const [owner, setOwner] = useState(false);
  const [roles, setRoles] = useState<Readonly<Record<string, ProjectRole>>>({});
  const [picked, pick] = useState<string | null>(null);
  const grants: Grant[] = owner ? [] : data.projects.flatMap((project) => {
    const role = roles[project.id];
    return role === undefined ? [] : [{ project: project.id, role, group: null }];
  });
  const ready = name.trim() !== "";
  const invite = { kind: "invite", name: name.trim(), owner, grants } as const;
  const into = intoServerBy(data, { ...invite, name: name.trim() === "" ? "This person" : name.trim() });
  const intoNames = into === null ? "" : listed(into.projects.map((project) => projectName(data, project)));
  const move = into !== null && movable(data, into.projects);
  const risky = owner || into !== null;
  const [warning, setWarning] = useState(false);
  const patches: ComponentChildren[] = [];
  if (!owner) {
    for (const project of data.projects) {
      const role = roles[project.id] ?? null;
      const open = picked === project.id;
      patches.push(h(Patch, { key: project.id, project, role, open,
        tip: `The rights they get in ${project.name}. ${ROLE_MEANS[role ?? "none"]} Press to choose.`,
        onPress: () => pick(open ? null : project.id) }));
      if (open) {
        patches.push(h("div", { key: `${project.id}-panel`, ...themed("pl-panel", project), role: "group",
          "aria-label": project.name }, h("div", { className: "pl-choices", "data-one": "true" },
          ([null, "viewer", "editor", "manager"] as const).map((to) => h(Choice, { key: to ?? "none",
            label: to === null ? "No access" : ROLE_WORDS[to], on: role === to, tip: ROLE_MEANS[to ?? "none"],
            onPress: () => {
              const { [project.id]: _, ...rest } = roles;
              setRoles(to === null ? rest : { ...rest, [project.id]: to });
            } })))));
      }
    }
  }
  return h("div", { className: "pl-invite-form", role: "group", "aria-label": "Invite someone" }, [
    h("div", { className: "pl-buttons" }, [
      h(Tooltip, { control: true, text: "What you call them here, so you know whose link it is.",
        children: h("input", { type: "text", className: "pl-input", "aria-label": "Name", placeholder: "Their name",
          value: name, maxLength: 64, onInput: (event: Event) => setName((event.target as HTMLInputElement).value) }) }),
      h("div", { className: "pl-choices pl-who-kind", "data-one": "true", role: "group", "aria-label": "Owner" }, [
        h(Choice, { label: "Projects", on: !owner, tip: "They get only what you choose per project.",
          onPress: () => setOwner(false) }),
        h(Choice, { label: "Owner", on: owner, tip: ROLE_MEANS.owner, onPress: () => setOwner(true) }),
      ]),
    ]),
    owner ? null : h("div", { className: "pl-patches" }, patches),
    !risky && grants.some((grant) => steers(grant.role))
      ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pl-warn" },
        STEERS_OWN)
      : null,
    h("div", { className: "pl-buttons" }, [
      h(Press, { label: "Make the link", spot: "link", quiet: false, busy: !ready,
        tip: ready ? "Checks that it is you, then shows the link once." : "Give a name first.",
        onPress: () => (risky ? setWarning(true) : actions.act(invite)) }),
    ]),
    !warning || !risky ? null : h(Warning, { onClose: () => setWarning(false),
      title: owner ? `Make ${invite.name} an owner?` : `Let ${invite.name} into this server?`,
      keep: { label: "Keep as it is", tip: "Closes this; no link is made." },
      go: [!move ? null : { label: `Make the link, and give ${intoNames} its own space`, safe: true,
        tip: `${PLACE_MEANS.own} Checks that it is you, then shows the link once.`,
        onPress: () => actions.act({ ...invite, ownSpace: true }) },
      { label: into === null ? "Make the link" : "Make the link anyway",
        tip: "Checks that it is you, then shows the link once.", onPress: () => actions.act(invite) }],
      children: into !== null ? intoServerSays(invite.name, intoNames) : [
        h("p", { key: "says", className: "danger-lead" },
          `${invite.name} becomes an owner: everything, in every project, and can remove you too.`),
        h("p", { key: "steers" }, `${STEERS} Taking it away later does not undo what they already did.`),
      ] }),
  ]);
}

function InviteRow(props: { readonly ctx: Ctx; readonly invite: Invite }) {
  const { ctx, invite } = props;
  return h("li", { className: "pl-member pl-member--invite", "data-part": "" }, [
    h("div", { className: "pl-head" }, [
      note("span", "A link you made that nobody has opened yet. The link itself can't be shown again.", { className: "pl-who" }, [
        h(Face, { member: invite, kind: "invite" }),
        h("span", { className: "pl-name" }, invite.name),
      ]),
      h(Chip, { tone: "plain", tip: `The link works until ${formatFull(invite.until, ctx.clock.timeZone)}.`,
        children: "Invite open" }),
      h(Press, { label: "Take back", tip: "Makes the link stop working. You read what happens first.",
        ...asker(ctx, { kind: "withdraw", invite: invite.id }) }),
    ]),
    h("div", { className: "pl-patches" }, invite.owner
      ? note("span", ROLE_MEANS.owner, { className: "pl-everything" }, "Everything")
      : ctx.data.projects.map((project) => {
        const role = invite.grants.find((grant) => grant.project === project.id)?.role;
        return role === undefined ? null : h(Patch, { key: project.id, project, role,
          tip: `${project.name}: ${ROLE_WORDS[role]} once they open the link.` });
      })),
    h(Below, { ctx, id: invite.id, spot: "name" }),
  ]);
}

/** A change whose row is gone (removed, taken back) is told at the top. */
function placed(data: Loaded, change: Change): boolean {
  const id = subject(change);
  return id === "invites" || data.invites.some((invite) => invite.id === id)
    || visiblePeople(data).some((member) => member.id === id);
}

/** The computers' rows, drawn on the Server page (D-574): each opens for its rights, name and key. */
export function ComputerRows(props: { readonly data: PeopleData; readonly actions: PeopleActions;
  readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const [asking, ask] = useState<Change | null>(null);
  const [open, show] = useState<Open | null>(null);
  if (data.load !== "ok") return null;
  const ctx: Ctx = { data, actions, clock, open, asking, show, ask };
  // a computer that is gone has no row to say it in; a new code is the guide's
  const gone = data.job !== null && data.job.change.kind !== "addComputer"
    && !data.computers.some((member) => member.id === subject(data.job!.change));
  return h("div", { className: "people pl-computers" }, [
    gone ? h(Outcome, { key: "gone", ctx, job: data.job! }) : null,
    data.computers.length === 0 ? null : h("ul", { key: "list", className: "pl-list" },
      data.computers.map((member) => h(Row, { key: member.id, ctx, member }))),
  ]);
}

export function PeoplePage(props: { readonly data: PeopleData; readonly actions: PeopleActions; readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const [asking, ask] = useState<Change | null>(null);
  const [open, show] = useState<Open | null>(null);
  const [inviting, setInviting] = useState(false);
  const head = (more: Partial<Parameters<typeof PageHead>[0]> = {}) => h(PageHead, { title: "People", ...more });
  const page = (children: ComponentChildren) => h("div", { className: "people" }, children);
  if (data.load === "loading") return page([head(), muted("Loading…", "", { role: "status" })]);
  if (data.load === "failed") {
    return page([head(), h("div", { role: "alert" }, [
      note("p", "So that no old list passes for who may get in now, nothing is shown.", { className: "pl-bad" },
        "This page could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", tip: "Asks the server once more.", onPress: () => actions.reload() }),
    ])]);
  }
  const reader = readerOf(data);
  if (reader.kind === "none") {
    return page([head(), muted("Only owners and project managers see who has access.", "Ask one of them to change yours.")]);
  }
  const owner = reader.kind === "owner";
  const ctx: Ctx = { data, actions, clock, open, asking, show, ask };
  const people = visiblePeople(data);
  const invitation = data.job !== null && data.job.change.kind === "invite" ? data.job : null;
  const rows = (members: readonly Member[]) => h("ul", { className: "pl-list" },
    members.map((member) => h(Row, { key: member.id, ctx, member })));
  return page([
    head(owner ? { action: { label: "Invite", tip: "A one-time link lets a new person in. Press to open or close.",
      open: inviting || invitation !== null,
      onPress: () => { if (invitation !== null) actions.dismiss(); setInviting(!inviting && invitation === null); } } }
      : { tip: "Who has a part in a project you manage. You can give and take Editor and Viewer there." }),
    data.job !== null && !placed(data, data.job.change) ? h(Outcome, { ctx, job: data.job }) : null,
    invitation !== null ? h(Outcome, { ctx, job: invitation }) : null,
    owner && inviting && invitation === null ? h(InviteForm, { ctx }) : null,
    rows(people),
    !owner || data.invites.length === 0 ? null : h("ul", { className: "pl-list" },
      data.invites.map((invite) => h(InviteRow, { key: invite.id, ctx, invite }))),
    owner && people.length === 1 && data.invites.length === 0
      ? muted("Only you so far.", "Invite someone to let them in; nobody gets in without it.") : null,
  ]);
}
