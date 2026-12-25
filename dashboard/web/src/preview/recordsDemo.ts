// The Decisions page over made-up data: the actions change it here, and each can be taken back.
import { h } from "preact";
import { useState } from "preact/hooks";
import type { Decision, DecisionsActions, DecisionsData, Draft } from "../views/decisionModel.ts";
import { Decisions } from "../views/decisions.ts";
import { Notes } from "../views/notes.ts";
import { decisionSample, notesSample, type DecisionState, type NotesState } from "./recordSamples.ts";

export interface Held {
  readonly data: DecisionsData;
  /** As it was before the last thing done. */
  readonly before: DecisionsData | null;
}

export type RecordAction =
  | { readonly kind: "add"; readonly draft: Draft }
  | { readonly kind: "change"; readonly id: number; readonly draft: Draft }
  | { readonly kind: "remove"; readonly id: number }
  | { readonly kind: "settle"; readonly change: string; readonly accept: boolean }
  | { readonly kind: "undo" };

export function applyRecord(held: Held, action: RecordAction): Held {
  if (action.kind === "undo") return held.before === null ? held : { data: held.before, before: null };
  const data = { ...held.data, done: null };
  const next = (more: Partial<DecisionsData>): Held => ({ data: { ...data, ...more }, before: data });
  const fields = (draft: Draft) => ({ title: draft.title, words: draft.words.trim(), topics: draft.topics,
    project: draft.project, reason: draft.reason.trim() === "" ? null : draft.reason.trim() });
  const replaced = (decision: Decision): Held => next({
    decisions: data.decisions.map((item) => item.id === decision.id ? decision : item),
    done: { what: "changed", decision },
  });
  if (action.kind === "add") {
    const decision: Decision = { id: Math.max(0, ...data.decisions.map((item) => item.id)) + 1, ...fields(action.draft),
      by: { name: "You", you: true }, fixed: data.role === "owner", replaces: null, links: [], at: data.now,
      changed: null };
    return next({ decisions: [decision, ...data.decisions], done: { what: "added", decision } });
  }
  if (action.kind === "settle") {
    if (data.role !== "owner") return held;
    const change = data.changes.find((item) => item.id === action.change);
    const old = data.decisions.find((item) => item.id === change?.decision);
    if (change === undefined || old === undefined) return held;
    const changes = data.changes.filter((item) => item !== change);
    if (!action.accept) return next({ changes, done: { what: "kept", decision: old } });
    const decision: Decision = { ...old, words: change.words, title: change.words.replace(/\.$/, ""),
      reason: change.why, replaces: old.words, by: { name: "AFClaude", you: false }, fixed: true,
      changed: { at: data.now, by: "you, confirming AFClaude" } };
    return next({ changes, decisions: data.decisions.map((item) => item === old ? decision : item),
      done: { what: "confirmed", decision } });
  }
  const old = data.decisions.find((item) => item.id === action.id);
  if (old === undefined) return held;
  if (action.kind === "remove") {
    return next({ decisions: data.decisions.filter((item) => item !== old), done: { what: "deleted", decision: old },
      // what was to change it goes with it
      changes: data.changes.filter((item) => item.decision !== old.id) });
  }
  // the wording of an owner's or confirmed entry is never edited (actions.py decision_edit)
  const words = old.fixed ? old.words : action.draft.words.trim();
  return replaced({ ...old, ...fields(action.draft), words, replaces: words === old.words ? old.replaces : old.words,
    changed: { at: data.now, by: "you" } });
}

export function DecisionsDemo(props: { readonly state: DecisionState }) {
  const [held, setHeld] = useState<Held>(() => ({ data: decisionSample(props.state), before: null }));
  const act = (action: RecordAction): void => setHeld((current) => applyRecord(current, action));
  const actions: DecisionsActions = {
    add: (draft) => act({ kind: "add", draft }),
    change: (id, draft) => act({ kind: "change", id, draft }),
    remove: (id) => act({ kind: "remove", id }),
    settle: (change, accept) => act({ kind: "settle", change, accept }),
    undo: () => act({ kind: "undo" }),
  };
  return h(Decisions, { data: held.data, actions });
}

export function NotesDemo(props: { readonly state: NotesState }) {
  const [data] = useState(() => notesSample(props.state));
  return h(Notes, { data });
}
