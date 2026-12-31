// What the Sign-in page holds and what a save sends (D-622). Pure: views/signin.ts draws it.

export type Ways = "all" | "sso";
export type RoleName = "owner" | "manager" | "editor" | "viewer";

/** A row of the table: a provider group, the role, and where ("" = all projects; an owner has no place). */
export interface GroupRow {
  readonly group: string;
  readonly role: RoleName;
  readonly project: string;
}

export interface SignInSettings {
  readonly ways: Ways;
  readonly enabled: boolean;
  readonly issuer: string;
  readonly clientId: string;
  /** Separated by spaces. */
  readonly scopes: string;
  readonly groupsClaim: string;
  readonly groups: readonly GroupRow[];
}

export interface Draft extends SignInSettings {
  /** Typed to replace the one kept; "" keeps it. It is never sent to the page. */
  readonly secret: string;
}

/** `{group, grant}` as the server keeps it: "owner", "all:<level>" or "project:<name>:<level>". */
export interface GroupEntry {
  readonly group: string;
  readonly grant: string;
}

export function groupRow(entry: GroupEntry): GroupRow {
  if (entry.grant === "owner") return { group: entry.group, role: "owner", project: "" };
  const colon = entry.grant.lastIndexOf(":");
  const project = entry.grant.startsWith("project:") ? entry.grant.slice("project:".length, colon) : "";
  return { group: entry.group, role: entry.grant.slice(colon + 1) as RoleName, project };
}

export function groupEntry(row: GroupRow): GroupEntry {
  const grant = row.role === "owner" ? "owner"
    : row.project === "" ? `all:${row.role}` : `project:${row.project}:${row.role}`;
  return { group: row.group, grant };
}

export interface Change {
  readonly sign_in_ways?: Ways;
  readonly enabled?: boolean;
  readonly issuer?: string;
  readonly client_id?: string;
  readonly client_secret?: string;
  readonly scopes?: string;
  readonly groups_claim?: string;
  readonly group_map?: readonly GroupEntry[];
}

/** A row without a group's name: nothing is saved until it has one or is removed. */
export function unnamed(draft: Draft): boolean {
  return draft.groups.some((row) => row.group.trim() === "");
}

/** The fields that differ, as the save takes them. A typed group name loses outer spaces; a kept one stays as it
 * is, since it has to match what the provider sends. */
export function changes(saved: SignInSettings, draft: Draft): Change {
  const kept = new Set(saved.groups.map((row) => row.group));
  const entries = (rows: readonly GroupRow[]) => rows.map((row) =>
    groupEntry(kept.has(row.group) ? row : { ...row, group: row.group.trim() }));
  const map = entries(draft.groups);
  return {
    ...(draft.ways === saved.ways ? {} : { sign_in_ways: draft.ways }),
    ...(draft.enabled === saved.enabled ? {} : { enabled: draft.enabled }),
    ...(draft.issuer.trim() === saved.issuer ? {} : { issuer: draft.issuer.trim() }),
    ...(draft.clientId.trim() === saved.clientId ? {} : { client_id: draft.clientId.trim() }),
    ...(draft.secret === "" ? {} : { client_secret: draft.secret }),
    ...(draft.scopes.trim() === saved.scopes ? {} : { scopes: draft.scopes.trim() }),
    ...(draft.groupsClaim.trim() === saved.groupsClaim ? {} : { groups_claim: draft.groupsClaim.trim() }),
    ...(JSON.stringify(map) === JSON.stringify(entries(saved.groups)) ? {} : { group_map: map }),
  };
}

/** Why "Single sign-on only" can't go with this save, or null. The server decides; this says it beforehand. */
export function ssoHeld(saved: SignInSettings, draft: Draft, blocked: string | null): string | null {
  if (saved.ways === "sso") return null;
  const change = changes(saved, draft);
  if (decides(change) || change.group_map !== undefined) {
    return "Save the provider and the group roles first, then sign out and sign in through it.";
  }
  return blocked;
}

/** Whether this changes what decides a sign-in at the provider. */
const decides = (change: Change): boolean => change.enabled !== undefined || change.issuer !== undefined
  || change.client_id !== undefined || change.client_secret !== undefined || change.scopes !== undefined
  || change.groups_claim !== undefined;

/** Whether saving this switches "Single sign-on only" off again (the server does, in the same save): it would be
 * untried. */
export function reopens(saved: SignInSettings, draft: Draft): boolean {
  if (saved.ways !== "sso" || draft.ways !== "sso") return false;
  const change = changes(saved, draft);
  return decides(change) || (saved.groups.length === 0 && (change.group_map?.length ?? 0) > 0);
}
