// The words that explanations use and explain (D-465, D-466, D-263): a text names one with `kw`, it shows as a
// word in its colour, and the same bubble says what it is for and how it works here. A word's own explanation may
// use further words, never one that leads back; glossary.test.ts keeps every chain short and ending. Nothing is
// ever cut off: a text that is too long or marks too many words has to be written again.
import { h, type ComponentChildren } from "preact";

/** At most this many marked words are shown at once: the text and the explanations opened from it. */
export const MAX_KEYWORDS_SHOWN = 5;

export type KeywordId = "afclaude" | "run" | "nextRun" | "session" | "week" | "reset" | "cache" | "context"
  | "taskManager" | "project" | "phase" | "task" | "review" | "decision" | "question" | "notice" | "sorting"
  | "stalled" | "passkey" | "secondStep" | "recoveryCode" | "hostChecks" | "claudeAccount" | "backup";

export interface Ref {
  readonly kw: KeywordId;
  readonly word: string;
}

/** A text of an explanation: a plain string, or words and marked ones. */
export type Text = string | readonly (string | Ref)[];

export interface Entry {
  readonly name: string;
  /** How it reads in a sentence: where one of these stands unmarked, the check asks to mark it. Empty: an
   * everyday word, marked only where it helps. */
  readonly forms: readonly string[];
  /** The colour of its meaning. */
  readonly tone: "app" | "ok" | "warn" | "info" | "neutral";
  /** What it is good for, for the reader. */
  readonly purpose: Text;
  /** How it works here. */
  readonly how: Text;
}

/** How long one explanation may be, so that it reads while a finger is down and fits a phone. */
export const MAX_TEXT = 300;
export const MAX_ENTRY = 90;
/** A hint and its explanations together, so that the bubble fits past the finger on a phone. */
export const MAX_BUBBLE = 480;

/** The most marked words on screen for a text with these marks: its own, and those of each explanation opened
 * from it, one after the other (one is open per step). `path` names the chain that gives the most. Throws when
 * a chain leads back to a word already on it. */
export function mostShown(marks: readonly KeywordId[], path: readonly KeywordId[] = [],
  entries: Readonly<Record<KeywordId, Entry>> = GLOSSARY): { readonly count: number; readonly path: string } {
  let count = 0;
  let longest: string = path.join(" > ");
  for (const id of marks) {
    if (path.includes(id)) throw new Error(`explanations go in a circle: ${[...path, id].join(" > ")}`);
    const entry = entries[id];
    if (entry === undefined) throw new Error(`no entry for the marked word "${id}"`);
    const next = mostShown([...refsOf(entry.purpose), ...refsOf(entry.how)], [...path, id], entries);
    if (next.count > count || (next.count === count && next.path.length > longest.length)) {
      count = next.count;
      longest = next.path;
    }
  }
  return { count: marks.length + count, path: longest };
}

/** The words outside the marks. */
export const bare = (text: Text): string => typeof text === "string" ? text
  : text.map((part) => typeof part === "string" ? part : " ").join("");

/** The words with their own explanation that stand in `words` without being marked in `marks`. */
export function unmarked(words: string, marks: readonly KeywordId[]): KeywordId[] {
  return (Object.keys(GLOSSARY) as KeywordId[]).filter((id) => !marks.includes(id)
    && GLOSSARY[id].forms.some((form) => new RegExp(`(?<![\\w-])${form}(?![\\w-])`, "i").test(words)));
}

/** A marked word: `word` is how it reads in this sentence. */
export const kw = (id: KeywordId, word: string): Ref => ({ kw: id, word });

/** A sentence with marked words: say`A ${kw("phase", "phase")} of ...`. */
export function say(strings: TemplateStringsArray, ...parts: readonly (Ref | string | number)[]): Text {
  const out: (string | Ref)[] = [];
  strings.forEach((string, index) => {
    out.push(string);
    const part = parts[index];
    if (part !== undefined) out.push(typeof part === "object" ? part : String(part));
  });
  return tidy(out);
}

/** Neighbouring strings as one; a text without a marked word is just its string. */
function tidy(parts: readonly (string | Ref)[]): Text {
  const out: (string | Ref)[] = [];
  for (const part of parts) {
    const last = out[out.length - 1];
    if (typeof part === "string" && typeof last === "string") out[out.length - 1] = last + part;
    else if (part !== "") out.push(part);
  }
  if (out.length === 0) return "";
  return out.length === 1 && typeof out[0] === "string" ? out[0] : out;
}

/** Several texts as one, with `by` between them; null is left out. */
export function join(texts: readonly (Text | null)[], by = " "): Text {
  const parts = texts.filter((text): text is Text => text !== null && text !== "");
  return tidy(parts.flatMap((text, index) => [
    ...(index === 0 ? [] : [by]), ...(typeof text === "string" ? [text] : text)]));
}

/** The words alone. */
export const plain = (text: Text): string => typeof text === "string" ? text
  : text.map((part) => typeof part === "string" ? part : part.word).join("");

export const refsOf = (text: Text): readonly KeywordId[] => typeof text === "string" ? []
  : text.flatMap((part) => typeof part === "string" ? [] : [part.kw]);

/** The words a text's bubble explains: its own, then the ones their explanations use, five at most. */
export function explained(text: Text): readonly KeywordId[] {
  const out = [...new Set(refsOf(text))].slice(0, MAX_KEYWORDS_SHOWN);
  for (let index = 0; index < out.length; index += 1) {
    const entry = GLOSSARY[out[index]!];
    for (const next of [...refsOf(entry.purpose), ...refsOf(entry.how)]) {
      if (out.length < MAX_KEYWORDS_SHOWN && !out.includes(next)) out.push(next);
    }
  }
  return out;
}

/** What a bubble holds: the text, and under it at once each marked word with its explanation (D-552). */
export function renderBubble(text: Text): ComponentChildren {
  return [renderText(text), ...explained(text).map((id) => {
    const entry = GLOSSARY[id];
    return h("span", { key: id, className: `kw-more kw--${entry.tone}` },
      h("strong", null, entry.name), " ", renderText(entry.purpose), " ", renderText(entry.how));
  })];
}

/** The words of a text, the marked ones in their colour. */
export function renderText(text: Text): ComponentChildren {
  if (typeof text === "string") return text;
  return text.map((part, index) => typeof part === "string" ? part : h("span", {
    key: index, className: `kw kw--${GLOSSARY[part.kw].tone}`, "data-kw": part.kw,
  }, part.word));
}

export const GLOSSARY: Readonly<Record<KeywordId, Entry>> = {
  afclaude: { name: "AFClaude", forms: [], tone: "app",
    purpose: "Uses your spare Claude usage on your projects.",
    how: "Asks when it needs you." },
  run: { name: "run", forms: ["a run", "next run", "last run", "the run", "earlier runs"], tone: "app",
    purpose: "Work done while you are away.",
    how: say`Starts with a ${kw("session", "session")}, if there is room.` },
  nextRun: { name: "holding until", forms: [], tone: "app",
    purpose: "When work goes on.",
    how: say`Checked at each ${kw("session", "session")} start.` },
  session: { name: "session", forms: ["session", "sessions"], tone: "info",
    purpose: "So work fits your limit.",
    how: say`5 hours of Claude; once full, you wait for the ${kw("reset", "reset")}.` },
  week: { name: "week", forms: [], tone: "info",
    purpose: "So nothing is wasted.",
    how: say`A limit over seven days: what is left at its ${kw("reset", "reset")} is lost.` },
  reset: { name: "reset", forms: ["reset", "resets"], tone: "info",
    purpose: "When you can go on.",
    how: "The limit starts again from zero." },
  cache: { name: "cache", forms: ["cache", "cached"], tone: "info",
    purpose: "Makes the next message cheap.",
    how: "A chat stays ready for an hour." },
  context: { name: "context", forms: ["context"], tone: "info",
    purpose: "Tells what a message costs.",
    how: "All a chat holds: the more, the dearer." },
  taskManager: { name: "task-manager", forms: ["task-manager"], tone: "app",
    purpose: "Keeps a project moving.",
    how: "Its Claude chat: plans and asks you." },
  project: { name: "project", forms: [], tone: "app",
    purpose: "Keeps your things apart.",
    how: "Own goals, messages and colour." },
  phase: { name: "phase", forms: ["phase", "phases"], tone: "neutral",
    purpose: "So you see how far it is.",
    how: say`A group of ${kw("task", "tasks")} for one part.` },
  task: { name: "task", forms: [], tone: "neutral",
    purpose: "So progress can be seen.",
    how: "One piece of work, small enough to finish." },
  review: { name: "usage review", forms: ["usage review"], tone: "app",
    purpose: "Fills your week, out of your way.",
    how: "Monthly, AFClaude learns how you use it." },
  decision: { name: "decision", forms: [], tone: "warn",
    purpose: "So you are not asked twice.",
    how: "Yours change only with your yes." },
  question: { name: "question", forms: [], tone: "warn",
    purpose: "Your say, without stopping all.",
    how: "Only that work waits." },
  notice: { name: "notice", forms: [], tone: "app",
    purpose: "So you know what happened.",
    how: "Nothing waits on it; dismiss it once read." },
  sorting: { name: "now or next run", forms: ["now or next run"], tone: "app",
    purpose: "Saves your usage.",
    how: say`What is urgent now, the rest in the ${kw("run", "next run")}.` },
  stalled: { name: "stopped chat", forms: ["stopped chat", "stopped chats"], tone: "warn",
    purpose: "So your chat is not left idle.",
    how: say`Stopped at a limit; goes on at the ${kw("reset", "reset")}.` },
  passkey: { name: "passkey", forms: ["passkey", "passkeys"], tone: "ok",
    purpose: "Signs in with no password.",
    how: "A key on your device, useless to fake pages." },
  secondStep: { name: "second step", forms: ["second step"], tone: "ok",
    purpose: "Keeps others out.",
    how: say`A code or ${kw("passkey", "passkey")} after the password.` },
  recoveryCode: { name: "recovery code", forms: ["recovery code", "recovery codes"], tone: "ok",
    purpose: "Gets you back in.",
    how: "Saved at set-up; each works once." },
  hostChecks: { name: "server checks", forms: ["host checks", "server checks"], tone: "warn",
    purpose: "Early word of server trouble.",
    how: "Checked every hour." },
  claudeAccount: { name: "Claude account", forms: ["Claude account"], tone: "app",
    purpose: "Does the work and has the limits.",
    how: "The server is signed in with it." },
  backup: { name: "safety copy", forms: ["safety copy"], tone: "ok",
    purpose: "Brings your data back.",
    how: "A copy a day; a few are kept." },
};
