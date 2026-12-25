// The owner's own Claude chats that stopped at a limit (design F2, D-041, D-299), as plain data. Which
// decision holds mirrors store.effective_decision: the chat's own, else its rule, else the most specific
// folder rule. 6c swaps the preview's data for the API's.

export type Verdict = "continue" | "ignore";

export interface Rule {
  readonly id: number;
  /** "project": a folder and all below it (store.RULE_SCOPES). */
  readonly scope: "session" | "project";
  readonly match: string;
  readonly decision: Verdict;
}

export interface Stopped {
  readonly id: string;
  /** Its title, or its first words. */
  readonly title: string;
  readonly folder: string;
  readonly stoppedAt: string;
  readonly resetAt: string;
  /** Started by AFClaude, which continues it by itself. */
  readonly own: boolean;
  /** Open in Remote Control: AFClaude never takes such a chat over. */
  readonly remote: boolean;
  /** The one-off answer for this stop. */
  readonly decision: Verdict | null;
}

export interface Effective {
  readonly verdict: Verdict | null;
  readonly rule: Rule | null;
}

const within = (folder: string, root: string): boolean => folder === root || folder.startsWith(`${root}/`);

export function effective(chat: Stopped, rules: readonly Rule[]): Effective {
  if (chat.decision !== null) return { verdict: chat.decision, rule: null };
  const own = rules.find((rule) => rule.scope === "session" && rule.match === chat.id);
  const folder = rules.filter((rule) => rule.scope === "project" && within(chat.folder, rule.match))
    .sort((a, b) => b.match.length - a.match.length)[0];
  const rule = own ?? folder ?? null;
  return { verdict: rule?.decision ?? null, rule };
}

/** Newest stop first, split into what waits for the owner and what is settled. */
export function sorted(chats: readonly Stopped[], rules: readonly Rule[], withOwn: boolean):
  { readonly open: readonly Stopped[]; readonly settled: readonly Stopped[] } {
  const shown = chats.filter((chat) => withOwn || !chat.own)
    .sort((a, b) => Date.parse(b.stoppedAt) - Date.parse(a.stoppedAt));
  const waits = (chat: Stopped): boolean => !chat.own && !chat.remote && effective(chat, rules).verdict === null;
  return { open: shown.filter(waits), settled: shown.filter((chat) => !waits(chat)) };
}
