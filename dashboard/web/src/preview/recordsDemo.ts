// The Decisions page over made-up data: the actions change it here, and each can be taken back.
import { h } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { Decision, DecisionId, DecisionsActions, DecisionsData, Talk } from "../views/decisionModel.ts";
import { BARE, decisionId, headline, inForce, inScope, mayAdd, mayEdit, running, dismissKey, type Settled } from "../views/decisionModel.ts";
import { compose, typoParts } from "../views/typoModel.ts";
import { Decisions } from "../views/decisions.ts";
import { mayConfirm, type HomeData, type Message, type Project } from "../views/types.ts";
import { decisionSample, typoFix, withTidy, type DecisionState } from "./recordSamples.ts";
import { tidyOf, type Effects } from "./tidySamples.ts";
import { NO_TIDY, type Tidy } from "../views/tidyModel.ts";

export interface Held {
  readonly data: DecisionsData;
  /** As it was before the last thing done. */
  readonly before: DecisionsData | null;
  /** What approving a tidy-up suggestion does, and what it took away (for its Undo). */
  readonly effects?: Effects;
  readonly taken?: Readonly<Record<number, readonly Decision[]>>;
}

export type RecordAction =
  | { readonly kind: "add"; readonly project: string | null; readonly words: string }
  | { readonly kind: "talk"; readonly id: DecisionId; readonly text: string }
  | { readonly kind: "answer"; readonly id: DecisionId }
  | { readonly kind: "revert" | "close" | "retry" | "take" | "keep"; readonly id: DecisionId }
  | { readonly kind: "word"; readonly id: DecisionId; readonly at: number; readonly how: Settled["how"];
    readonly word?: string }
  | { readonly kind: "settle"; readonly change: string; readonly accept: boolean }
  | { readonly kind: "confirm"; readonly id: DecisionId; readonly accept: boolean }
  | { readonly kind: "fix"; readonly project?: string | null }
  | { readonly kind: "fixStep" }
  | { readonly kind: "takeAll" }
  | { readonly kind: "tidyStart"; readonly project: string }
  | { readonly kind: "tidyFound"; readonly project: string }
  | { readonly kind: "tidyDecide"; readonly project: string; readonly suggestion: number; readonly accept: boolean }
  | { readonly kind: "tidyUndo"; readonly project: string; readonly suggestion: number }
  | { readonly kind: "offer"; readonly project: string; readonly start: boolean }
  | { readonly kind: "global"; readonly id: DecisionId; readonly accept: boolean }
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

function withTalk(data: DecisionsData, id: DecisionId, talk: Partial<Talk>): DecisionsData {
  const old = data.talks[id] ?? { messages: [], before: null };
  return { ...data, talks: { ...data.talks, [id]: { ...old, ...talk } } };
}

const said = (data: DecisionsData, from: Message["from"], text: string): Message => ({ from, text, at: data.now });

/** The rule in force is replaced; the words as said stay, and what was written now joins them. */
const rewritten = (data: DecisionsData, old: Decision, next: Partial<Decision>): DecisionsData => ({ ...data,
  decisions: data.decisions.map((item) => item === old
    ? { ...old, changed: { at: data.now, by: "you" }, ...next } : item) });

/** Settles fixes of one decision: `how` says what becomes of each still open (nothing: it stays open). The
 * words change at once; the fix goes when none is left open. */
function settled(data: DecisionsData, id: DecisionId,
  how: (at: number, to: string) => Settled | undefined): DecisionsData {
  const fix = data.fixes[id];
  const old = data.decisions.find((item) => item.id === id);
  if (old === undefined || typeof fix?.words !== "string") return data;
  const from = fix.from ?? old.words;
  const parts = typoParts(from, fix.words);
  const done: Record<number, Settled> = { ...fix.settled };
  const dismissed = [...data.dismissed ?? []];
  let open = 0;
  let at = -1;
  for (const part of parts) {
    if (part.to === undefined) continue;
    at += 1;
    if (done[at] !== undefined) continue;
    const next = how(at, part.to);
    if (next === undefined) open += 1;
    else done[at] = next;
    if (next?.how === "dismissed") dismissed.push(dismissKey(id, part.from, part.to));
  }
  const words = compose(parts, (index) => done[index]?.word);
  const fixes = { ...data.fixes };
  if (open === 0) delete fixes[id];
  else fixes[id] = { words: fix.words, from, settled: done };
  // "How it read before" is the text before the first fix
  const next = words === old.words ? data : rewritten(data, old, { words, before: from });
  return { ...next, fixes, dismissed };
}

/** Takes every fix of one decision that is still open. */
const fixed = (data: DecisionsData, id: DecisionId): DecisionsData =>
  settled(data, id, (_, to) => ({ how: "taken", word: to }));

/** Looks one decision over: a fix, a failure (the first time only) or nothing. */
function checked(data: DecisionsData, id: DecisionId, again: boolean): DecisionsData {
  const old = data.decisions.find((item) => item.id === id);
  if (old === undefined) return data;
  let found = typoFix(old.words, again);
  // what was dismissed is not proposed again
  if (typeof found === "string") {
    const parts = typoParts(old.words, found);
    const left = compose(parts, (_, part) =>
      data.dismissed?.includes(dismissKey(id, part.from, part.to!)) === true ? undefined : part.to);
    found = left === old.words ? undefined : left;
  }
  const fixes = { ...data.fixes };
  if (found === undefined) delete fixes[id];
  else fixes[id] = { words: found };
  return { ...data, fixes };
}

/** The tidy-up, its popup and the global decisions (D-706 to D-711), in the made-up data. */
function tidied(held: Held, action: Extract<RecordAction,
  { kind: "tidyStart" | "tidyFound" | "tidyDecide" | "tidyUndo" | "offer" | "global" }>): Held {
  const { data } = held;
  const own = (project: string): Tidy => data.tidy?.[project] ?? NO_TIDY;
  const put = (project: string, tidy: Tidy, more: Partial<DecisionsData> = {}): Held =>
    ({ ...held, data: { ...data, ...more, tidy: { ...data.tidy, [project]: tidy } } });
  if (action.kind === "offer") {
    const next = { ...held, data: { ...data,
      offers: (data.offers ?? []).filter((one) => one.project !== action.project) } };
    return !action.start ? next : tidied(next, { kind: "tidyStart", project: action.project });
  }
  if (action.kind === "global") {
    if (data.role !== "owner") return held;
    return { ...held, data: { ...data, decisions: data.decisions.map((item) => {
      if (item.id !== action.id || item.global !== "waits") return item;
      const { global: _, ...rest } = item;
      return action.accept ? { ...rest, project: null, confirmed: { at: data.now, by: "you" } } : rest;
    }) } };
  }
  if (!mayAdd(data, action.project === "" ? null : action.project)) return held;
  const tidy = own(action.project);
  if (action.kind === "tidyStart") {
    return tidy.run !== null ? held : put(action.project, { run: { doing: "the first of three groups (data)" },
      suggestions: tidy.suggestions });
  }
  if (action.kind === "tidyFound") {
    if (tidy.run === null) return held;
    const made = tidyOf(data, "waiting");
    const found = made.tidy[action.project]?.suggestions ?? [];
    return { ...put(action.project, { run: null, suggestions: found }), effects: made.effects };
  }
  const one = tidy.suggestions.find((item) => item.id === action.suggestion);
  if (one === undefined) return held;
  const change = (status: "open" | "approved" | "rejected", decidedAt: string | null): Tidy => ({ ...tidy,
    suggestions: tidy.suggestions.map((item) => item === one ? { ...item, status, decidedAt } : item) });
  const effect = held.effects?.[one.id];
  if (action.kind === "tidyUndo") {
    if (one.status !== "approved") return held;
    const back = held.taken?.[one.id] ?? [];
    const ids = new Set(back.map((item) => item.id));
    return { ...put(action.project, change("open", null), { decisions: [...data.decisions.filter((item) => !ids.has(item.id)),
      ...back] }) };
  }
  if (one.status !== "open" && !(one.status === "stale" && !action.accept)) return held;
  if (!action.accept) return put(action.project, change("rejected", data.now));
  const gone = new Set(effect?.gone);
  const touched = data.decisions.filter((item) => gone.has(item.id) || item.id === effect?.change?.id);
  const decisions = data.decisions.filter((item) => !gone.has(item.id)).map((item) => {
    if (item.id !== effect?.change?.id) return item;
    const { id: _, ...patch } = effect.change;
    return { ...item, ...patch, changed: { at: data.now, by: "you" } };
  });
  return { ...put(action.project, change("approved", data.now), { decisions }),
    taken: { ...held.taken, [one.id]: touched } };
}

export function applyRecord(held: Held, action: RecordAction): Held {
  if (action.kind === "tidyStart" || action.kind === "tidyFound" || action.kind === "tidyDecide"
    || action.kind === "tidyUndo" || action.kind === "offer" || action.kind === "global") return tidied(held, action);
  if (action.kind === "undo") {
    // what was written meanwhile stays
    return held.before === null ? held : { data: { ...held.before, talks: held.data.talks }, before: null };
  }
  const data = { ...held.data, done: null };
  const now = (next: DecisionsData): Held => ({ data: next, before: held.before });
  const undoable = (next: DecisionsData): Held => ({ data: next, before: data });
  if (action.kind === "add") {
    if (!mayAdd(data, action.project)) return held;
    const top = Math.max(0, ...data.decisions.map((item) => Number(item.id.slice(2))));
    const decision: Decision = { ...BARE, id: decisionId(top + 1),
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
    const next = Object.keys(data.fixes).reduce(fixed, data);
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
    case "word": {
      const fix = data.fixes[old.id];
      if (typeof fix?.words !== "string") return held;
      const part = typoParts(fix.from ?? old.words, fix.words).filter((one) => one.to !== undefined)[action.at];
      if (part === undefined) return held;
      const word = action.how === "taken" ? part.to! : action.how === "dismissed" ? part.from
        : (action.word ?? "").trim();
      if (action.how === "written" && word === "") return held;
      const next = settled(data, old.id, (at) => at === action.at ? { how: action.how, word } : undefined);
      return undoable({ ...next, done: { what: action.how,
        decision: next.decisions.find((item) => item.id === old.id)! } });
    }
    case "keep": {
      const fixes = { ...data.fixes };
      delete fixes[old.id];
      return now({ ...data, fixes });
    }
  }
}

/** The made-up decisions. The app holds them, not the Decisions page: a tidy-up's popup and what it started
 * show on every page (D-711), and Claude goes on reading while another is open. */
export function useDecisionsDemo() {
  const start = (state: DecisionState): Held =>
    // the guest's sample carries the waiting state already; the effects are what approving does
    ({ data: decisionSample(state), before: null, effects: withTidy(decisionSample("normal"), state).effects });
  const [state, setState] = useState<DecisionState>("normal");
  /** Counts the states shown: each starts the page afresh, its popup included. */
  const [round, setRound] = useState(0);
  const [held, setHeld] = useState<Held>(() => start("normal"));
  /** Runs started here end after a moment; the one that is shown as reading stays so. */
  const [started, setStarted] = useState<readonly string[]>([]);
  const act = (action: RecordAction): void => setHeld((current) => applyRecord(current, action));
  const show = (next: DecisionState): void => {
    setState(next);
    setRound((count) => count + 1);
    setHeld(start(next));
    setStarted([]);
  };
  const busy = running(held.data.run);
  useEffect(() => {
    if (!busy) return undefined;
    const timer = setInterval(() => act({ kind: "fixStep" }), 450);
    return () => clearInterval(timer);
  }, [busy]);
  useEffect(() => {
    const [project] = started;
    if (project === undefined) return undefined;
    const timer = setTimeout(() => {
      act({ kind: "tidyFound", project });
      setStarted((all) => all.slice(1));
    }, 2500);
    return () => clearTimeout(timer);
  }, [started]);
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
    word: (id, at, how, word) => act({ kind: "word", id, at, how, ...(word === undefined ? {} : { word }) }),
    keep: (id) => act({ kind: "keep", id }),
    takeAll: () => act({ kind: "takeAll" }),
    undo: () => act({ kind: "undo" }),
    tidyStart: (project) => {
      act({ kind: "tidyStart", project });
      setStarted((all) => [...all, project]);
    },
    tidyDecide: (project, suggestion, accept) => act({ kind: "tidyDecide", project, suggestion, accept }),
    tidyUndo: (project, suggestion) => act({ kind: "tidyUndo", project, suggestion }),
    offerAnswer: (project, start) => {
      act({ kind: "offer", project, start });
      if (start) setStarted((all) => [...all, project]);
    },
    global: (id, accept) => act({ kind: "global", id, accept }),
  };
  return { state, round, show, data: held.data, actions };
}

export function DecisionsDemo(props: { readonly demo: ReturnType<typeof useDecisionsDemo>;
  readonly open?: string | null; readonly onShow?: (key: string | null) => void;
  /** The Projects page's projects: those the sample of decisions doesn't know have none yet. */
  readonly also?: readonly Project[];
  readonly marked?: ReadonlySet<string> }) {
  const { data: held, actions } = props.demo;
  const listed = new Set(held.projects.map((project) => project.id));
  const data = { ...held, projects: [...held.projects,
    ...(props.also ?? []).filter((project) => !listed.has(project.id))] };
  return h(Decisions, { data, actions,
    ...(props.onShow === undefined ? {} : { open: props.open ?? null, onShow: props.onShow }),
    ...(props.marked === undefined ? {} : { marked: props.marked }) });
}
