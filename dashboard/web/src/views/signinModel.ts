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
  return { group: row.group.trim(), grant };
}

export interface Change {
  readonly sign_in_ways?: Ways;
  readonly enabled?: boolean;
  readonly issuer?: string;
  readonly client_id?: string;
  readonly client_secret?: string;
  readonly group_map?: readonly GroupEntry[];
}

/** The fields that differ, as the save takes them. A row without a group's name is left out. */
export function changes(saved: SignInSettings, draft: Draft): Change {
  const entries = (rows: readonly GroupRow[]) => rows.map(groupEntry).filter((entry) => entry.group !== "");
  const map = entries(draft.groups);
  return {
    ...(draft.ways === saved.ways ? {} : { sign_in_ways: draft.ways }),
    ...(draft.enabled === saved.enabled ? {} : { enabled: draft.enabled }),
    ...(draft.issuer.trim() === saved.issuer ? {} : { issuer: draft.issuer.trim() }),
    ...(draft.clientId.trim() === saved.clientId ? {} : { client_id: draft.clientId.trim() }),
    ...(draft.secret === "" ? {} : { client_secret: draft.secret }),
    ...(JSON.stringify(map) === JSON.stringify(entries(saved.groups)) ? {} : { group_map: map }),
  };
}

/** Why "Single sign-on only" can't go with this save, or null. The server decides; this says it beforehand. */
export function ssoHeld(saved: SignInSettings, draft: Draft, blocked: string | null): string | null {
  if (saved.ways === "sso") return null;
  const change = changes(saved, draft);
  if (change.enabled !== undefined || change.issuer !== undefined || change.client_id !== undefined
    || change.client_secret !== undefined) {
    return "Save the provider first, then sign out and sign in through it.";
  }
  return blocked;
}
