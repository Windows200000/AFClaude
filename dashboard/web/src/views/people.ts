// The People page (under Settings): who may use AFClaude, what they may do, the invites still open and the
// computers whose Claude may use it (design §2, §9.4, §9.7). Every change is read before it is made.
import { Fragment, h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark, paintedClass, paintedLine } from "../components/marked.ts";
import { formatAge, formatFull } from "../format.ts";
import type { Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { Heading, themed, type Clock } from "./parts.ts";
import { describe, grantBlock, isComputer, offered, ownerBlock, readerOf, removeBlock, ROLE_MEANS, ROLE_WORDS,
  roleIn, STEERS, steers, visiblePeople, visibleProjects, waiting, type Change, type Invite, type Member,
  type PeopleState, type Secret } from "./peopleModel.ts";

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

/** What the rows share. `ask`: the change being read before it is made. */
interface Ctx {
  readonly data: Loaded;
  readonly actions: PeopleActions;
  readonly clock: Clock;
  readonly asking: Change | null;
  readonly ask: (change: Change | null) => void;
}

function Press(props: { readonly label: string; readonly tip: Text; readonly quiet?: boolean; readonly busy?: boolean;
  readonly onPress: () => void }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button",
    className: props.quiet === false ? "button" : "button button--quiet",
    "aria-disabled": props.busy === true ? "true" : undefined,
    onClick: () => { if (props.busy !== true) props.onPress(); } }, props.label) });
}

/** A choice: filled while it is how things stand. */
function Choice(props: { readonly label: string; readonly on: boolean; readonly tip: Text; readonly off?: boolean;
  readonly onPress: () => void }) {
  return h(Tooltip, { control: true, text: props.tip, children: h("button", { type: "button", className: "option flow",
    "aria-pressed": props.on ? "true" : "false", "aria-disabled": props.off === true ? "true" : undefined,
    onClick: () => { if (props.off !== true && !props.on) props.onPress(); } }, props.label) });
}

const muted = (text: string, tip: Text, more: Record<string, string> = {}) =>
  note("p", tip, { className: "pp-muted", ...more }, text);

/** Which row a change belongs to. */
const subject = (change: Change): string => "who" in change ? change.who
  : change.kind === "withdraw" ? change.invite : change.kind === "addComputer" ? "computers" : "invites";

/** Where in the row it is said: right under the buttons it came from. */
const spotOf = (change: Change): string =>
  change.kind === "grant" ? change.project : change.kind === "owner" ? "owner" : "actions";

function SecretBox(props: { readonly secret: Secret; readonly clock: Clock; readonly onDone: () => void }) {
  const { secret, clock } = props;
  const [refused, setRefused] = useState<string | null>(null);
  const code = secret.kind === "code";
  const until = `Works once, until ${formatFull(secret.until, clock.timeZone)}.`;
  const share = typeof navigator !== "undefined" && "share" in navigator;
  return h("div", { className: "pp-secret" }, [
    note("p", "It is not kept anywhere you could look it up again. If it is lost, make a new one.", { className: "pp-strong" },
      code ? "Run this on that computer. It is shown only now." : "Copy the link now. It is shown only this once."),
    note("pre", code ? "The command with its one-time code. Press and hold to select it."
      : "Whoever opens this link first gets the access. Send it only to the one it is for.", { className: "pp-link" },
      h("code", null, secret.text)),
    muted(until, "After that it opens nothing and you make a new one."),
    h("div", { className: "pp-buttons" }, [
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
    refused === null ? null : note("p", "Nothing was copied or sent.", { className: "pp-bad", role: "alert" }, refused),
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
    return h("div", { className: "pp-result", role: "status" }, [
      note("p", "The change is made and noted in History.", { className: "pp-good" }, "Saved."),
      h("div", { className: "pp-buttons" }, [
        undo === null ? null : h(Press, { label: "Undo", tip: "Puts it back as it was before, as a new change.",
          onPress: () => actions.act(undo) }),
        h(Press, { label: "OK", tip: "Closes this note.", onPress: () => actions.dismiss() }),
      ]),
    ]);
  }
  const conflict = job.state === "conflict";
  return h("div", { className: "pp-result", role: "alert" }, [
    note("p", conflict ? "So that nobody overwrites someone else unseen, yours was not saved. The page shows how it stands now."
      : "It is still as it was before you pressed.", { className: "pp-bad" }, conflict
      ? `${job.why ?? "Someone"} changed this while you were looking. Nothing of yours was saved.`
      : `Not saved. ${job.why ?? ""}`.trim()),
    h("div", { className: "pp-buttons" }, [
      h(Press, { label: conflict ? "Make my change anyway" : "Try again", tip: describe(data, job.change).says,
        onPress: () => actions.act(job.change) }),
      h(Press, { label: conflict ? "Keep theirs" : "Leave it", tip: "Closes this and changes nothing.",
        onPress: () => actions.dismiss() }),
    ]),
  ]);
}

/** The question before a change, or what became of one. */
function Below(props: { readonly ctx: Ctx; readonly id: string; readonly spot?: string }) {
  const { ctx, id, spot } = props;
  const { asking, data, actions, ask } = ctx;
  const here = (change: Change): boolean => subject(change) === id && (spot === undefined || spotOf(change) === spot);
  const job = data.job !== null && here(data.job.change) ? data.job : null;
  if (asking !== null && here(asking)) {
    const { says, go } = describe(data, asking);
    const warn = (asking.kind === "grant" && steers(asking.to)) || (asking.kind === "owner" && asking.to);
    return h("div", { className: "pp-ask" }, [
      h("p", { className: "pp-strong" }, says),
      warn ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pp-warn" }, STEERS)
        : null,
      h("div", { className: "pp-buttons" }, [
        h(Press, { label: go, quiet: false, tip: asking.kind === "rename" ? says
          : "Checks that it is you, then makes the change.", onPress: () => { ask(null); actions.act(asking); } }),
        h(Press, { label: "Keep as it is", tip: "Closes this and changes nothing.", onPress: () => ask(null) }),
      ]),
    ]);
  }
  return job === null ? null : h(Outcome, { ctx, job });
}

function Face(props: { readonly member: Member; readonly computer: boolean }) {
  const { member, computer } = props;
  return h("span", { className: computer ? "pp-face pp-face--computer" : "pp-face", "aria-hidden": "true" },
    member.picture === undefined ? computer ? ">_" : member.name.slice(0, 1).toUpperCase()
      : h("img", { src: member.picture, alt: "" }));
}

function Tags(props: { readonly ctx: Ctx; readonly grants: Member["grants"]; readonly owner: boolean }) {
  const projects = visibleProjects(props.ctx.data);
  return h(Fragment, null, [
    props.owner ? h("span", { className: "tag pp-owner" }, "Owner") : null,
    ...projects.map((project) => {
      const grant = props.grants.find((item) => item.project === project.id);
      return grant === undefined ? null
        : h("span", { key: project.id, ...themed(`tag tag--project${litClass(project)}`, project) },
          [`${project.name}: ${ROLE_WORDS[grant.role]}`, litMark(project)]);
    }),
  ]);
}

function Roles(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const { data } = ctx;
  const busy = data.job?.state === "running";
  return h(Fragment, null, visibleProjects(data).map((project) => {
    const grant = roleIn(member, project.id);
    const blocked = grantBlock(data, member, project.id);
    const role = grant?.role ?? null;
    return h("div", { key: project.id, ...themed(`pp-project${paintedClass(project)}`, project), role: "group", "aria-label": project.name }, [
      paintedLine(project),
      h("h3", null, note("span", `Their role in ${project.name} only.`,
        project.highlighted === true ? themed(`pj-name${litClass(project)}`, project) : {},
        [project.name, litMark(project)])),
      blocked !== null
        ? h(Fragment, null, [
          muted(role === null ? "No access" : ROLE_WORDS[role], ROLE_MEANS[role ?? "none"]),
          muted(blocked, "So there are no buttons here."),
        ])
        : h(Fragment, null, [
          h("div", { className: "pp-buttons" }, offered(data).map((to) => h(Choice, { key: to ?? "none",
            label: to === null ? "No access" : ROLE_WORDS[to], on: role === to, off: busy,
            tip: `${ROLE_MEANS[to ?? "none"]} Press to choose; you read what happens first.`,
            onPress: () => ctx.ask({ kind: "grant", who: member.id, project: project.id, to }) }))),
          muted(ROLE_MEANS[role ?? "none"], ""),
        ]),
      h(Below, { ctx, id: member.id, spot: project.id }),
    ]);
  }));
}

function OwnerPart(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const blocked = ownerBlock(ctx.data, member);
  return h("div", { className: "pp-project", role: "group", "aria-label": "Owner" }, [
    h("h3", null, note("span", ROLE_MEANS.owner, {}, "Owner")),
    blocked !== null ? h(Fragment, null, [
      muted(member.owner ? "Is an owner" : "Not an owner", ROLE_MEANS.owner),
      muted(blocked, "So there are no buttons here."),
    ]) : h("div", { className: "pp-buttons" }, ([[false, "No"], [true, "Owner"]] as const).map(([to, label]) =>
      h(Choice, { key: label, label, on: member.owner === to, off: ctx.data.job?.state === "running",
        tip: to ? `${ROLE_MEANS.owner} Press to choose; you read what happens first.`
          : "Only the project roles count. Press to choose; you read what happens first.",
        onPress: () => ctx.ask({ kind: "owner", who: member.id, to }) }))),
    blocked === null ? muted(ROLE_MEANS.owner, "") : null,
    h(Below, { ctx, id: member.id, spot: "owner" }),
  ]);
}

function Rename(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const [name, setName] = useState(member.name);
  return h("div", { className: "pp-buttons" }, [
    h(Tooltip, { control: true, text: "The name it goes by here and in History. Change it, then press Rename.",
      children: h("input", { type: "text", className: "pp-input", "aria-label": `Name of ${member.name}`, value: name,
        maxLength: 64, onInput: (event: Event) => setName((event.target as HTMLInputElement).value) }) }),
    h(Press, { label: "Rename", tip: "Saves the new name. Its access stays the same.",
      busy: name.trim() === "" || name.trim() === member.name,
      onPress: () => ctx.actions.act({ kind: "rename", who: member.id, name: name.trim() }) }),
  ]);
}

function Row(props: { readonly ctx: Ctx; readonly member: Member }) {
  const { ctx, member } = props;
  const { data, clock } = ctx;
  const computer = isComputer(data, member.id);
  const you = member.id === data.you;
  const owner = readerOf(data).kind === "owner";
  const full = visibleMember(data, member);
  const wait = waiting(full);
  const used = !computer ? null : member.lastUsed === undefined || member.lastUsed === null ? "Never used"
    : `Used ${formatAge(member.lastUsed, clock.now)} ago`;
  const group = member.ownerGroup ?? member.grants.find((grant) => grant.group !== null)?.group ?? null;
  const steer = member.owner || member.grants.some((grant) => steers(grant.role));
  const removed = removeBlock(data, full);
  const active = data.job !== null && subject(data.job.change) === member.id;
  return h("li", { className: wait ? "pp-item pp-item--wait" : "pp-item", "data-member": member.id },
    h("details", active ? { open: true } : null, [
      h("summary", null, note("span", computer ? "Claude on this computer may use AFClaude as shown. Press to open or close."
        : "What this person may do. Press to open or close.", { className: "pp-row" }, [
        h(Face, { member, computer }),
        h("span", { className: "pp-main" }, [
          h("span", { className: "pp-name" }, [member.name, you ? h("strong", { className: "pp-you" }, "You") : null]),
          h("span", { className: "pp-facts" }, [
            wait ? h("strong", { className: "pp-state" }, computer ? "No access yet" : "Waiting for access") : null,
            h(Tags, { ctx, grants: member.grants, owner: member.owner }),
            group === null ? null : h("span", { className: "pp-group" }, `From group ${group}`),
            used === null ? null : h("span", null, used),
          ]),
        ]),
      ])),
      h("div", { className: "pp-body" }, [
        owner ? h(OwnerPart, { ctx, member: full }) : null,
        member.owner ? muted("An owner needs no project roles.", "Every project is open to them already.")
          : h(Roles, { ctx, member: full }),
        steer ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pp-warn" },
          computer ? "Claude there can steer Claude on this server with its safety prompts off."
            : you ? "You can steer Claude on this server with its safety prompts off."
              : "Can steer Claude on this server with its safety prompts off.") : null,
        !owner ? null : computer ? h(Fragment, null, [
          h(Rename, { ctx, member }),
          h("div", { className: "pp-buttons" }, [
            h(Press, { label: "New key", tip: "For a lost or copied key, or a cloned machine. You read what happens first.",
              onPress: () => ctx.ask({ kind: "token", who: member.id }) }),
            h(Press, { label: "Revoke", tip: "Shuts this computer out. You read what happens first.",
              onPress: () => ctx.ask({ kind: "revoke", who: member.id }) }),
          ]),
        ]) : h(Fragment, null, [
          h("div", { className: "pp-buttons" }, [
            you ? null : h(Press, { label: "Reset sign-in", tip: "For someone locked out. Only a signed-in owner can, never a Claude chat.",
              onPress: () => ctx.ask({ kind: "reset", who: member.id }) }),
            removed !== null ? null : h(Press, { label: "Remove", tip: "Takes them off AFClaude. You read what happens first.",
              onPress: () => ctx.ask({ kind: "remove", who: member.id }) }),
          ]),
          removed === null || (member.owner && removed === ownerBlock(data, full)) ? null
            : muted(removed, "So there is no button to remove them."),
        ]),
        h(Below, { ctx, id: member.id, spot: "actions" }),
      ]),
    ]));
}

/** A manager's list leaves other projects out; the rights are judged on the whole of what is seen. */
const visibleMember = (data: Loaded, member: Member): Member =>
  data.computers.find((item) => item.id === member.id)
    ?? visiblePeople(data).find((item) => item.id === member.id) ?? member;

function InviteForm(props: { readonly ctx: Ctx }) {
  const { ctx } = props;
  const { data, actions } = ctx;
  const [name, setName] = useState("");
  const [owner, setOwner] = useState(false);
  const [roles, setRoles] = useState<Readonly<Record<string, "viewer" | "editor" | "manager">>>({});
  const grants = owner ? [] : data.projects.flatMap((project) => {
    const role = roles[project.id];
    return role === undefined ? [] : [{ project: project.id, role, group: null }];
  });
  const gets = owner ? "everything, as an owner" : grants.length === 0 ? "no access yet; you give it later"
    : grants.map((grant) => `${ROLE_WORDS[grant.role]} of ${data.projects.find((p) => p.id === grant.project)?.name ?? ""}`)
      .join(", ");
  const ready = name.trim() !== "";
  return h("details", { className: "pp-fold" }, [
    h("summary", null, h(Tooltip, { text: "A one-time link lets a new person in. Press to open or close.",
      children: h("span", null, "Invite someone") })),
    h("div", { className: "pp-body" }, [
      note("div", "What you call them here, so you know whose link it is.", { className: "entry" }, [
        h("label", { for: "pp-invite-name" }, "Name"),
        h("input", { id: "pp-invite-name", type: "text", className: "pp-input", value: name, maxLength: 64,
          onInput: (event: Event) => setName((event.target as HTMLInputElement).value) }),
      ]),
      h("div", { className: "pp-buttons", role: "group", "aria-label": "Owner" }, [
        h(Choice, { label: "Project roles", on: !owner, tip: "They get only the roles you choose per project.",
          onPress: () => setOwner(false) }),
        h(Choice, { label: "Owner", on: owner, tip: ROLE_MEANS.owner, onPress: () => setOwner(true) }),
      ]),
      owner ? null : h(Fragment, null, data.projects.map((project) =>
        h("div", { key: project.id, ...themed("pp-project", project), role: "group", "aria-label": project.name }, [
          h("h3", null, note("span", `The role they get in ${project.name}.`, {}, project.name)),
          h("div", { className: "pp-buttons" }, ([undefined, "viewer", "editor", "manager"] as const).map((role) =>
            h(Choice, { key: role ?? "none", label: role === undefined ? "No access" : ROLE_WORDS[role],
              on: roles[project.id] === role, tip: ROLE_MEANS[role ?? "none"], onPress: () => {
                const { [project.id]: _, ...rest } = roles;
                setRoles(role === undefined ? rest : { ...rest, [project.id]: role });
              } }))),
        ]))),
      note("p", "What whoever opens the link will be able to do.", { className: "pp-strong" }, `They get: ${gets}.`),
      owner || grants.some((grant) => steers(grant.role))
        ? note("p", "What they write reaches a Claude that runs commands without asking first.", { className: "pp-warn" }, STEERS)
        : null,
      h("div", { className: "pp-buttons" }, h(Press, { label: "Make the link", quiet: false, busy: !ready,
        tip: ready ? "Checks that it is you, then shows the link once." : "Give a name first.",
        onPress: () => actions.act({ kind: "invite", name: name.trim(), owner, grants }) })),
    ]),
  ]);
}

function InviteRow(props: { readonly ctx: Ctx; readonly invite: Invite }) {
  const { ctx, invite } = props;
  return h("li", { className: "pp-item" }, [
    h("div", { className: "pp-invite" }, [
      note("span", "A link you made that nobody has opened yet. The link itself can't be shown again.", { className: "pp-main" }, [
        h("span", { className: "pp-name" }, invite.name),
        h("span", { className: "pp-facts" }, [
          h(Tags, { ctx, grants: invite.grants, owner: invite.owner }),
          h("span", null, `Until ${formatFull(invite.until, ctx.clock.timeZone)}`),
        ]),
      ]),
      h(Press, { label: "Take back", tip: "Makes the link stop working. You read what happens first.",
        onPress: () => ctx.ask({ kind: "withdraw", invite: invite.id }) }),
    ]),
    h(Below, { ctx, id: invite.id }),
  ]);
}

/** A change whose row is gone (removed, taken back) is told at the top. */
function placed(data: Loaded, change: Change): boolean {
  const id = subject(change);
  return id === "invites" || id === "computers" || data.invites.some((invite) => invite.id === id)
    || data.computers.some((member) => member.id === id) || visiblePeople(data).some((member) => member.id === id);
}

export function PeoplePage(props: { readonly data: PeopleData; readonly actions: PeopleActions; readonly clock: Clock }) {
  const { data, actions, clock } = props;
  const [asking, ask] = useState<Change | null>(null);
  if (data.load === "loading") {
    return h("div", { className: "people" },
      muted("Loading…", "", { role: "status" }));
  }
  if (data.load === "failed") {
    return h("div", { className: "people" }, h("div", { role: "alert" }, [
      note("p", "So that no old list passes for who may get in now, nothing is shown.", { className: "pp-bad" },
        "This page could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", tip: "Asks the server once more.", onPress: () => actions.reload() }),
    ]));
  }
  const reader = readerOf(data);
  if (reader.kind === "none") {
    return h("div", { className: "people" },
      muted("Only owners and project managers see who has access.", "Ask one of them to change yours."));
  }
  const owner = reader.kind === "owner";
  const ctx: Ctx = { data, actions, clock, asking, ask };
  const people = visiblePeople(data);
  const part = (title: string, tip: string, children: ComponentChildren) =>
    h("section", { className: "pp-part" }, [h(Heading, { text: title, tip }), children]);
  const rows = (members: readonly Member[]) => h("ul", { className: "pp-list" },
    members.map((member) => h(Row, { key: member.id, ctx, member })));
  const alone = owner && people.length === 1 && data.invites.length === 0;
  return h("div", { className: "people" }, [
    data.job !== null && !placed(data, data.job.change) ? h(Outcome, { ctx, job: data.job }) : null,
    part("People", owner ? "Everyone who can sign in. Those still waiting for access come first."
      : "Who has a role in a project you manage. You can give and take Editor and Viewer there.", [
      rows(people),
      alone ? muted("Only you so far.", "Invite someone to let them in; nobody gets in without it.") : null,
    ]),
    !owner ? null : part("Invites", "Links you made that nobody has opened yet, and the way to make one.", [
      data.invites.length === 0 ? null : h("ul", { className: "pp-list" },
        data.invites.map((invite) => h(InviteRow, { key: invite.id, ctx, invite }))),
      h(Below, { ctx, id: "invites" }),
      h(InviteForm, { ctx }),
    ]),
    !owner ? null : part("Computers", "Claude Code on other machines that may use AFClaude, each with its own rights.", [
      data.computers.length === 0 ? muted("None yet.", "A computer gets in with a one-time code.") : rows(data.computers),
      h(Below, { ctx, id: "computers" }),
      h("div", { className: "pp-buttons pp-add" }, h(Press, { label: "Add a computer",
        tip: "Gives a one-time code and the command to run there. You read what happens first.",
        onPress: () => ask({ kind: "addComputer" }) })),
    ]),
  ]);
}
