// Who may use AFClaude and what they may do (design §2, §9.4, §9.7): the rights rules of the People page, the
// words for a change, and what a change does. No DOM. The server decides every request again; this only keeps
// the page honest.

import { placeOf, type Place, type Places } from "./places.ts";

export type ProjectRole = "viewer" | "editor" | "manager";

export interface Grant {
  readonly project: string;
  readonly role: ProjectRole;
  /** The sign-in provider's group it comes from; null: given here. */
  readonly group: string | null;
}

/** A signed-in person, or a computer (a machine user, D-195). */
export interface Member {
  readonly id: string;
  readonly name: string;
  /** An address of a picture from the sign-in; without one, the initial. */
  readonly picture?: string;
  readonly owner: boolean;
  readonly ownerGroup: string | null;
  readonly grants: readonly Grant[];
  /** What a write names, so that two people can't overwrite each other (design §8). */
  readonly version: number;
  /** A computer's last request; null: never. */
  readonly lastUsed?: string | null;
}

export interface Invite {
  readonly id: string;
  readonly name: string;
  readonly owner: boolean;
  readonly grants: readonly Grant[];
  readonly until: string;
}

export interface PeopleProject {
  /** Where its chats run; left out: the usual place (D-455). */
  readonly place?: Place;
  /** Highlighted on Priority (D-503): it looks leaky wherever it is shown. */
  readonly highlighted?: boolean;
  readonly id: string;
  readonly name: string;
  readonly color: string;
}

export interface PeopleState {
  readonly you: string;
  readonly people: readonly Member[];
  readonly invites: readonly Invite[];
  readonly computers: readonly Member[];
  /** Computers are listed on another page (D-574): no part for them here. */
  readonly computersElsewhere?: boolean;
  readonly projects: readonly PeopleProject[];
  readonly places: Places;
  /** Where AFClaude is reached, for the command a new computer runs. */
  readonly address: string;
}

export type Change =
  /** `ownSpace`: the project moves to a space of its own with it, so that nobody gets into the server. */
  | { readonly kind: "grant"; readonly who: string; readonly project: string; readonly to: ProjectRole | null;
    readonly ownSpace?: boolean }
  | { readonly kind: "owner"; readonly who: string; readonly to: boolean }
  | { readonly kind: "remove"; readonly who: string }
  | { readonly kind: "invite"; readonly name: string; readonly owner: boolean; readonly grants: readonly Grant[];
    readonly ownSpace?: boolean }
  | { readonly kind: "withdraw"; readonly invite: string }
  | { readonly kind: "reset"; readonly who: string }
  | { readonly kind: "addComputer" }
  | { readonly kind: "rename"; readonly who: string; readonly name: string }
  | { readonly kind: "token"; readonly who: string }
  | { readonly kind: "revoke"; readonly who: string };

/** Shown once, right after it was made, and kept nowhere. */
export interface Secret {
  readonly kind: "invite" | "reset" | "code";
  /** The link, or the whole command with the code in it. */
  readonly text: string;
  readonly until: string;
}

export const ROLE_WORDS: Readonly<Record<ProjectRole, string>> = { viewer: "Viewer", editor: "Editor", manager: "Manager" };

/** On the patch, so that the right never hangs on how full it is alone. */
export const ROLE_LETTER: Readonly<Record<ProjectRole, string>> = { viewer: "V", editor: "E", manager: "M" };

export const ROLE_MEANS: Readonly<Record<ProjectRole | "none" | "owner", string>> = {
  none: "Sees nothing of this project.",
  viewer: "Reads along and changes nothing.",
  editor: "Gives tasks and answers; the work waits for its turn.",
  manager: "Like an editor, and can start work at once, pause the project and let others in.",
  owner: "Everything, in every project, with the settings and the people.",
};

export const STEERS = "This lets them steer Claude on this server with its safety prompts off.";

export const steers = (role: ProjectRole | null): boolean => role === "editor" || role === "manager";
/** The same for a project whose chats run in a space of their own. */
export const STEERS_OWN = "This lets them steer Claude with its safety prompts off, inside that project's own space.";

export const onServer = (state: PeopleState, id: string): boolean =>
  placeOf(state.places, state.projects.find((project) => project.id === id)?.place) === "server";

/** Whether this one has a way into the server already: an owner, or writing to a chat that runs on it. */
export const reachesServer = (state: PeopleState, member: Member): boolean =>
  member.owner || member.grants.some((grant) => steers(grant.role) && onServer(state, grant.project));

/** Who gets a way into the server by this change (D-455), and through which projects; null: nobody. */
export function intoServerBy(state: PeopleState, change: Change):
  { readonly name: string; readonly projects: readonly string[] } | null {
  if (change.kind === "grant") {
    const member = find(state, change.who);
    return member === undefined || !steers(change.to) || !onServer(state, change.project)
      || reachesServer(state, member) ? null : { name: member.name, projects: [change.project] };
  }
  if (change.kind !== "invite" || change.owner) return null;
  const projects = change.grants.filter((grant) => steers(grant.role) && onServer(state, grant.project))
    .map((grant) => grant.project);
  return projects.length === 0 ? null : { name: change.name, projects };
}

/** The projects of this change that may be moved off the server with it; empty: there is no such choice. */
export const movable = (state: PeopleState, projects: readonly string[]): boolean =>
  state.places.offered === "both" && readerOf(state).kind === "owner" && projects.length > 0;

export const roleIn = (member: Member, project: string): Grant | undefined =>
  member.grants.find((grant) => grant.project === project);

export const waiting = (member: Member): boolean => !member.owner && member.grants.length === 0;

const find = (state: PeopleState, id: string): Member | undefined =>
  state.people.find((member) => member.id === id) ?? state.computers.find((member) => member.id === id);

export const isComputer = (state: PeopleState, id: string): boolean =>
  state.computers.some((member) => member.id === id);

/** What the reader may do here: owners everything, managers their own projects' people, others nothing. */
export type Reader =
  | { readonly kind: "owner" }
  | { readonly kind: "manager"; readonly projects: readonly string[] }
  | { readonly kind: "none" };

export function readerOf(state: PeopleState): Reader {
  const me = state.people.find((member) => member.id === state.you);
  if (me === undefined) return { kind: "none" };
  if (me.owner) return { kind: "owner" };
  const projects = me.grants.filter((grant) => grant.role === "manager").map((grant) => grant.project);
  return projects.length === 0 ? { kind: "none" } : { kind: "manager", projects };
}

/** Waiting ones first, then owners, then by name. A manager sees who has a role in one of their projects,
 * with those projects only. */
export function visiblePeople(state: PeopleState): readonly Member[] {
  const reader = readerOf(state);
  if (reader.kind === "none") return [];
  const seen = reader.kind === "owner" ? state.people : state.people
    .map((member) => ({ ...member, grants: member.grants.filter((grant) => reader.projects.includes(grant.project)) }))
    .filter((member) => member.grants.length > 0);
  const rank = (member: Member): number => waiting(member) ? 0 : member.owner ? 1 : 2;
  return [...seen].sort((a, b) => rank(a) - rank(b) || a.name.localeCompare(b.name));
}

export function visibleProjects(state: PeopleState): readonly PeopleProject[] {
  const reader = readerOf(state);
  return reader.kind === "owner" ? state.projects
    : reader.kind === "none" ? [] : state.projects.filter((project) => reader.projects.includes(project.id));
}

/** Why the reader can't change this member's role in this project at all; null: they can. */
export function grantBlock(state: PeopleState, member: Member, project: string): string | null {
  const reader = readerOf(state);
  const grant = roleIn(member, project);
  if (grant !== undefined && grant.group !== null) {
    return `Comes from the sign-in service's group “${grant.group}”. Change it there.`;
  }
  if (reader.kind === "owner") return null;
  if (reader.kind === "none" || !reader.projects.includes(project)) return "Not one of your projects.";
  if (member.owner) return "An owner has everything already.";
  if (grant?.role === "manager") return "Only an owner can change a manager.";
  return null;
}

/** The choices offered to the reader for one project; null stands for no access. */
export function offered(state: PeopleState): readonly (ProjectRole | null)[] {
  return readerOf(state).kind === "owner" ? [null, "viewer", "editor", "manager"] : [null, "viewer", "editor"];
}

/** The projects they have no part in and the reader may give them: what "+" offers. */
export const lacking = (state: PeopleState, member: Member): readonly PeopleProject[] => member.owner ? []
  : visibleProjects(state).filter((project) => roleIn(member, project.id) === undefined
    && grantBlock(state, member, project.id) === null);

/** Owners who are people and were made so here: at least one must stay (D-183). */
const ownOwners = (state: PeopleState): number =>
  state.people.filter((member) => member.owner && member.ownerGroup === null).length;

export function ownerBlock(state: PeopleState, member: Member): string | null {
  if (readerOf(state).kind !== "owner") return "Only an owner can make or unmake owners.";
  if (member.ownerGroup !== null) return `Owner through the sign-in service's group “${member.ownerGroup}”. Change it there.`;
  if (member.owner && !isComputer(state, member.id) && ownOwners(state) < 2) {
    return "The only owner who was made here. Make another person owner first, so nobody gets locked out.";
  }
  return null;
}

export function removeBlock(state: PeopleState, member: Member): string | null {
  if (readerOf(state).kind !== "owner") return "Only an owner can remove someone.";
  const group = member.ownerGroup ?? member.grants.find((grant) => grant.group !== null)?.group ?? null;
  if (group !== null) return `The group “${group}” of the sign-in service lets them in. Take them out there first.`;
  return member.owner ? ownerBlock(state, member) : null;
}

/** Whether the reader may make this change: the same rules as the buttons. */
export function allowed(state: PeopleState, change: Change): boolean {
  const reader = readerOf(state);
  if (change.kind === "grant") {
    const member = find(state, change.who);
    return member !== undefined && grantBlock(state, member, change.project) === null
      && offered(state).includes(change.to) && (reader.kind === "owner" || !isComputer(state, change.who));
  }
  if (reader.kind !== "owner") return false;
  if (change.kind === "owner" || change.kind === "remove") {
    const member = find(state, change.who);
    return member !== undefined
      && (change.kind === "remove" ? removeBlock(state, member) : ownerBlock(state, member)) === null;
  }
  return true;
}

/** Changes that give or take rights ask for a fresh check that it is you (design §09). */
export const needsStepUp = (change: Change): boolean => change.kind !== "rename";

export const nameOf = (state: PeopleState, id: string): string => {
  if (id === state.you) return "you";
  return find(state, id)?.name ?? "this one";
};

export const projectName = (state: PeopleState, id: string): string =>
  state.projects.find((project) => project.id === id)?.name ?? "this project";

/** Said before the change is made. `go` is the button that makes it. */
export function describe(state: PeopleState, change: Change): { readonly says: string; readonly go: string } {
  const who = "who" in change ? nameOf(state, change.who) : "";
  const you = "who" in change && change.who === state.you;
  switch (change.kind) {
    case "grant": {
      const project = projectName(state, change.project);
      return change.to === null
        ? { says: `Takes away ${you ? "your" : `${who}'s`} access to ${project}.`, go: "Take it away" }
        : { says: `${you ? "You become" : `${who} becomes`} ${ROLE_WORDS[change.to]} of ${project}. ${
          ROLE_MEANS[change.to]}`, go: `Make ${you ? "yourself" : "them"} ${ROLE_WORDS[change.to]}` };
    }
    case "owner": return change.to
      ? { says: `${who} becomes an owner: everything, in every project, and can remove you too.`, go: "Make owner" }
      : { says: you ? "You stop being an owner and keep only your project roles. Another owner has to make you one again."
        : `${who} stops being an owner and keeps only the project roles.`, go: "Stop being owner" };
    case "remove": return { says: you ? "Removes you: you are signed out and can't get back in without a new invite."
      : `Removes ${who}: signed out everywhere and no way back in without a new invite. This can't be undone.`,
    go: "Remove" };
    case "invite": return { says: `Makes a link for ${change.name}.`, go: "Make the link" };
    case "withdraw": return { says: "The link stops working at once. This can't be undone.", go: "Take it back" };
    case "reset": return { says: `Makes a one-time link with which ${who} sets up a new way to sign in. Give it only to them.`,
      go: "Make the reset link" };
    case "addComputer": return { says: "Makes a one-time code for one computer.", go: "Get a code" };
    case "rename": return { says: `The computer is called ${change.name}.`, go: "Rename" };
    case "token": return { says: `${who}'s key stops working at once. Its Claude can't reach AFClaude until you run the new command there.`,
      go: "Make a new key" };
    case "revoke": return { says: `${who}'s Claude can't use AFClaude any more. This can't be undone.`, go: "Revoke it" };
  }
}

/** The change that takes `change` back, worked out from how things stood before it; null: it can't be. */
export function undoOf(state: PeopleState, change: Change): Change | null {
  if (change.kind === "grant") {
    const member = find(state, change.who);
    return member === undefined ? null : { ...change, to: roleIn(member, change.project)?.role ?? null };
  }
  if (change.kind === "owner") return { ...change, to: !change.to };
  if (change.kind === "rename") {
    const old = find(state, change.who)?.name;
    return old === undefined ? null : { ...change, name: old };
  }
  return null;
}

/** How things stand after a change. */
export function applied(before: PeopleState, change: Change, until: string): PeopleState {
  const moved = (change.kind === "grant" || change.kind === "invite") && change.ownSpace === true
    ? intoServerBy(before, change)?.projects ?? [] : [];
  const state: PeopleState = moved.length === 0 ? before : { ...before, projects: before.projects.map((project) =>
    moved.includes(project.id) ? { ...project, place: "own" } : project) };
  const each = (who: string, next: (member: Member) => Member): PeopleState => {
    const on = (member: Member): Member => member.id === who ? { ...next(member), version: member.version + 1 } : member;
    return { ...state, people: state.people.map(on), computers: state.computers.map(on) };
  };
  switch (change.kind) {
    case "grant": return each(change.who, (member) => ({ ...member, grants: [
      ...member.grants.filter((grant) => grant.project !== change.project),
      ...(change.to === null ? [] : [{ project: change.project, role: change.to, group: null }])] }));
    case "owner": return each(change.who, (member) => ({ ...member, owner: change.to }));
    case "rename": return each(change.who, (member) => ({ ...member, name: change.name }));
    case "remove": return { ...state, people: state.people.filter((member) => member.id !== change.who) };
    case "revoke": return { ...state, computers: state.computers.filter((member) => member.id !== change.who) };
    case "withdraw": return { ...state, invites: state.invites.filter((invite) => invite.id !== change.invite) };
    case "invite": return { ...state, invites: [...state.invites, { id: `invite-${state.invites.length + 1}`,
      name: change.name, owner: change.owner, grants: change.grants, until }] };
    case "reset":
    case "token":
    case "addComputer": return state;
  }
}
