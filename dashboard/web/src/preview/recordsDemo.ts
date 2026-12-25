// The Decisions page over made-up data: the actions change it here, and each can be taken back.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { Decision, DecisionsActions, DecisionsData, Talk } from "../views/decisionModel.ts";
import { BARE, headline, inForce, inScope, mayAdd, mayEdit, running } from "../views/decisionModel.ts";
import { Decisions } from "../views/decisions.ts";
import { Notes } from "../views/notes.ts";
import { mayConfirm, type HomeData, type Message, type Project } from "../views/types.ts";
import { decisionSample, notesSample, typoFix, type DecisionState, type NotesState } from "./recordSamples.ts";

export interface Held {
  readonly data: DecisionsData;
  /** As it was before the last thing done. */
  readonly before: DecisionsData | null;
}

export type RecordAction =
  | { readonly kind: "add"; readonly project: string | null; readonly words: string }
  | { readonly kind: "talk"; readonly id: number; readonly text: string }
  | { readonly kind: "answer"; readonly id: number }
  | { readonly kind: "revert" | "close" | "retry" | "take" | "keep"; readonly id: number }
  | { readonly kind: "settle"; readonly change: string; readonly accept: boolean }
  | { readonly kind: "confirm"; readonly id: number; readonly accept: boolean }
  | { readonly kind: "fix"; readonly project?: string | null }
  | { readonly kind: "fixStep" }
  | { readonly kind: "takeAll" }
  | { readonly kind: "undo" };

/** How the made-up AFClaude changes a decision over what was written; a question changes nothing. */
export function answered(words: string, text: string): { readonly words: string; readonly reply: string } {
  if (text.endsWith("?")) return { words, reply: "Nothing changed. It holds as written." };
  if (words.includes("also for") && /old beds/i.test(text)) {
    return { words: words.replace("also for", "except for"), reply: "Changed. The old beds keep their inches." };
  }
  const added = `${text.slice(0, 1).toUpperCase()}${text.slice(1).replace(/[.!]$/, "")}.`;
  return { words: `${words} ${added}`, reply: "Changed. I added it at the end." };
}

function withTalk(data: DecisionsData, id: number, talk: Partial<Talk>): DecisionsData {
  const old = data.talks[id] ?? { messages: [], before: null };
  return { ...data, talks: { ...data.talks, [id]: { ...old, ...talk } } };
}

const said = (data: DecisionsData, from: Message["from"], text: string): Message => ({ from, text, at: data.now });

/** The rule in force is replaced; the words as said stay, and what was written now joins them. */
const rewritten = (data: DecisionsData, old: Decision, next: Partial<Decision>): DecisionsData => ({ ...data,
  decisions: data.decisions.map((item) => item === old
    ? { ...old, changed: { at: data.now, by: "you" }, ...next } : item) });

function fixed(data: DecisionsData, id: number): DecisionsData {
  const words = data.fixes[id]?.words;
  const old = data.decisions.find((item) => item.id === id);
  const fixes = { ...data.fixes };
  delete fixes[id];
  if (old === undefined || typeof words !== "string") return data;
  return { ...rewritten(data, old, { words, before: old.words }), fixes };
}

/** Looks one decision over: a fix, a failure (the first time only) or nothing. */
function checked(data: DecisionsData, id: number, again: boolean): DecisionsData {
  const old = data.decisions.find((item) => item.id === id);
  if (old === undefined) return data;
  const found = typoFix(old.words, again);
  const fixes = { ...data.fixes };
  if (found === undefined) delete fixes[id];
  else fixes[id] = { words: found };
  return { ...data, fixes };
}

export function applyRecord(held: Held, action: RecordAction): Held {
  if (action.kind === "undo") {
    // what was written meanwhile stays
    return held.before === null ? held : { data: { ...held.before, talks: held.data.talks }, before: null };
  }
  const data = { ...held.data, done: null };
  const now = (next: DecisionsData): Held => ({ data: next, before: held.before });
  const undoable = (next: DecisionsData): Held => ({ data: next, before: data });
  if (action.kind === "add") {
    if (!mayAdd(data, action.project)) return held;
    const decision: Decision = { ...BARE, id: Math.max(0, ...data.decisions.map((item) => item.id)) + 1,
      title: headline(action.words), words: action.words, by: { name: "You", you: true }, project: action.project,
      source: "Typed on this page", at: data.now };
    return undoable({ ...data, decisions: [decision, ...data.decisions], done: { what: "added", decision } });
  }
  if (action.kind === "fix") {
    if (running(data.run)) return held;
    return now({ ...data, run: { ids: inScope(data, action.project), at: 0 }, fixes: {} });
  }
  if (action.kind === "fixStep") {
    const run = data.run;
    if (run === null || !running(run)) return held;
    // thirty steps at most, however many there are
    const at = Math.min(run.ids.length, run.at + Math.max(1, Math.ceil(run.ids.length / 30)));
    const next = run.ids.slice(run.at, at).reduce((found, id) => checked(found, id, false), held.data);
    return { data: { ...next, run: { ...run, at } }, before: held.before };
  }
  if (action.kind === "takeAll") {
    const next = Object.keys(data.fixes).map(Number).reduce(fixed, data);
    return undoable({ ...next, done: { what: "taken", decision: null } });
  }
  if (action.kind === "settle") {
    const change = data.changes.find((item) => item.id === action.change);
    const old = data.decisions.find((item) => item.id === change?.decision);
    if (!mayConfirm(data as unknown as HomeData) || change === undefined || old === undefined) return held;
    const changes = data.changes.filter((item) => item !== change);
    if (!action.accept) return undoable({ ...data, changes, done: { what: "kept", decision: old } });
    const decision: Decision = { ...old, rule: change.words, reading: change.why, before: inForce(old),
      confirmed: { at: data.now, by: "you" }, changed: { at: data.now, by: "AFClaude" } };
    return undoable({ ...data, changes, decisions: data.decisions.map((item) => item === old ? decision : item),
      done: { what: "confirmed", decision } });
  }
  const old = data.decisions.find((item) => item.id === action.id);
  if (action.kind === "confirm") {
    if (!mayConfirm(data as unknown as HomeData) || old === undefined || !old.proposed) return held;
    if (!action.accept) {
      return undoable({ ...data, decisions: data.decisions.filter((item) => item !== old),
        done: { what: "kept", decision: null } });
    }
    const decision: Decision = { ...old, proposed: false, confirmed: { at: data.now, by: "you" } };
    return undoable({ ...data, decisions: data.decisions.map((item) => item === old ? decision : item),
      done: { what: "confirmed", decision } });
  }
  if (old === undefined || !mayEdit(data, old)) return held;
  const talk = data.talks[old.id];
  switch (action.kind) {
    case "talk":
      return now(withTalk(data, old.id, { messages: [...talk?.messages ?? [], said(data, "you", action.text)] }));
    case "answer": {
      const last = talk?.messages.at(-1);
      if (talk === undefined || last?.from !== "you") return held;
      const was = inForce(old);
      const { words, reply } = answered(was, last.text);
      const messages = [...talk.messages, said(data, "assistant", reply)];
      if (words === was) return now(withTalk(data, old.id, { messages }));
      const also = [...old.also, { label: "You added", words: last.text, at: data.now }];
      return now(withTalk(rewritten(data, old, { rule: words, before: was, also }), old.id,
        { messages, before: talk.before ?? was }));
    }
    case "revert": {
      if (talk === undefined || talk.before === null) return held;
      const messages = [...talk.messages, said(data, "assistant", "Taken back. It reads as before.")];
      return now(withTalk(rewritten(data, old, { rule: talk.before === old.words ? null : talk.before,
        before: inForce(old), also: old.also.filter((quote) => quote.label !== "You added") }), old.id,
      { messages, before: null }));
    }
    case "close":
      return talk === undefined ? held : now(withTalk(held.data, old.id, { before: null }));
    case "retry":
      return now(checked(data, old.id, true));
    case "take": {
      const next = fixed(data, old.id);
      return undoable({ ...next, done: { what: "taken",
        decision: next.decisions.find((item) => item.id === old.id)! } });
    }
    case "keep": {
      const fixes = { ...data.fixes };
      delete fixes[old.id];
      return now({ ...data, fixes });
    }
  }
}

export function DecisionsDemo(props: { readonly state: DecisionState;
  readonly open?: string | null; readonly onShow?: (key: string | null) => void;
  /** The Projects page's projects: those the sample of decisions doesn't know have none yet. */
  readonly also?: readonly Project[];
  readonly marked?: ReadonlySet<string> }) {
  const [held, setHeld] = useState<Held>(() => ({ data: decisionSample(props.state), before: null }));
  const act = (action: RecordAction): void => setHeld((current) => applyRecord(current, action));
  const busy = running(held.data.run);
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(() => act({ kind: "fixStep" }), 450);
    return () => clearInterval(timer);
  }, [busy]);
  const actions: DecisionsActions = {
    add: (project, words) => act({ kind: "add", project, words }),
    talk: (id, text) => {
      act({ kind: "talk", id, text });
      setTimeout(() => act({ kind: "answer", id }), 900);
    },
    revert: (id) => act({ kind: "revert", id }),
    close: (id) => act({ kind: "close", id }),
    settle: (change, accept) => act({ kind: "settle", change, accept }),
    confirm: (id, accept) => act({ kind: "confirm", id, accept }),
    fix: (project) => act(project === undefined ? { kind: "fix" } : { kind: "fix", project }),
    retry: (id) => act({ kind: "retry", id }),
    take: (id) => act({ kind: "take", id }),
    keep: (id) => act({ kind: "keep", id }),
    takeAll: () => act({ kind: "takeAll" }),
    undo: () => act({ kind: "undo" }),
  };
  const listed = new Set(held.data.projects.map((project) => project.id));
  const data = { ...held.data, projects: [...held.data.projects,
    ...(props.also ?? []).filter((project) => !listed.has(project.id))] };
  return h(Decisions, { data, actions,
    ...(props.onShow === undefined ? {} : { open: props.open ?? null, onShow: props.onShow }),
    ...(props.marked === undefined ? {} : { marked: props.marked }) });
}

export function NotesDemo(props: { readonly state: NotesState }) {
  const [data] = useState(() => notesSample(props.state));
  return h(Notes, { data });
}
