// The words that explanations use and explain (D-465, D-466, D-263): a text names one with `kw`, it shows as a
// word in its colour, and reaching it shows what it is for and how it works here. A word's own explanation may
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
export const MAX_ENTRY = 220;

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

/** What a bubble holds: the words, the marked ones in their colour. */
export function renderText(text: Text): ComponentChildren {
  if (typeof text === "string") return text;
  return text.map((part, index) => typeof part === "string" ? part : h("span", {
    key: index, className: `kw kw--${GLOSSARY[part.kw].tone}`, "data-kw": part.kw,
  }, part.word));
}

export const GLOSSARY: Readonly<Record<KeywordId, Entry>> = {
  afclaude: { name: "AFClaude", forms: [], tone: "app",
    purpose: "Uses the Claude usage you would leave unused, on your projects.",
    how: "It works by itself inside your hours when your usage allows, and asks you when it needs you." },
  run: { name: "run", forms: ["a run", "next run", "last run", "the run", "earlier runs"], tone: "app",
    purpose: "Gets work done while you are away.",
    how: say`One stretch of AFClaude working, started at the start of a ${kw("session", "session")} if there is room.` },
  nextRun: { name: "holding until", forms: [], tone: "app",
    purpose: "Tells you when work goes on by itself.",
    how: say`At each ${kw("session", "session")} start in your hours AFClaude checks that a full one fits without using up your week.` },
  session: { name: "session", forms: ["session", "sessions"], tone: "info",
    purpose: "Tells how much you can use Claude right now.",
    how: say`Claude counts usage in 5-hour stretches. At 100% everything waits for the ${kw("reset", "reset")}.` },
  week: { name: "week", forms: [], tone: "info",
    purpose: "The bigger limit: what you don't use of it is lost.",
    how: say`Claude also counts usage over seven days, until the ${kw("reset", "reset")}. AFClaude keeps a spare part of it for you.` },
  reset: { name: "reset", forms: ["reset", "resets"], tone: "info",
    purpose: "Gives you the whole limit again.",
    how: "The moment a limit starts again from zero. What was left unused is gone." },
  cache: { name: "cache", forms: ["cache", "cached"], tone: "info",
    purpose: "Makes the next message cheap.",
    how: "Claude keeps a chat ready for an hour after its last request. Later, the whole chat is read again, which costs usage." },
  context: { name: "context", forms: ["context"], tone: "info",
    purpose: "Shows how heavy a chat has become, so it stays affordable.",
    how: "It is everything the chat holds. The more there is, the more every message costs." },
  taskManager: { name: "task-manager", forms: ["task-manager"], tone: "app",
    purpose: "Keeps your project moving without you.",
    how: "The Claude chat that runs one project: it plans, hands the work to helpers and asks you when it is stuck." },
  project: { name: "project", forms: [], tone: "app",
    purpose: "Keeps your things apart, so each gets on by itself.",
    how: "Each has its own goals, messages and colour. AFClaude works on one at a time." },
  phase: { name: "phase", forms: ["phase", "phases"], tone: "neutral",
    purpose: "Shows at a glance how far a project is.",
    how: say`A phase groups the ${kw("task", "tasks")} for one part of the project, such as sign-in or backups.` },
  task: { name: "task", forms: [], tone: "neutral",
    purpose: "Keeps work small enough to finish and check.",
    how: "One piece of work with a clear end." },
  review: { name: "usage review", forms: ["usage review"], tone: "app",
    purpose: "Helps AFClaude learn how you use Claude, so it can fill your week without getting in your way.",
    how: "About once a month Claude checks its forecasts against what really happened and corrects them." },
  decision: { name: "decision", forms: [], tone: "warn",
    purpose: "So that you are not asked twice.",
    how: "What was settled, by you or AFClaude. Work follows it, and yours change only with your yes." },
  question: { name: "question", forms: [], tone: "warn",
    purpose: "Gets your say without stopping everything.",
    how: "Only the work that needs the answer waits. The rest carries on." },
  notice: { name: "notice", forms: [], tone: "app",
    purpose: "Keeps you informed without holding anything up.",
    how: "News from AFClaude. Nothing waits on it: put it away once you have read it." },
  sorting: { name: "now or next run", forms: ["now or next run"], tone: "app",
    purpose: "Saves your usage.",
    how: say`A question that can't wait is answered now. Anything else is read with the ${kw("run", "next run")}.` },
  stalled: { name: "stalled chat", forms: ["stalled chat"], tone: "warn",
    purpose: "So a chat of yours does not sit idle after a limit.",
    how: say`Your own Claude chat that stopped at a limit. If you allow it, AFClaude continues it at the ${kw("reset", "reset")}.` },
  passkey: { name: "passkey", forms: ["passkey", "passkeys"], tone: "ok",
    purpose: "Signs you in without typing a password, and a fake page can't steal it.",
    how: "A key kept by your phone, computer or security key, opened with your fingerprint, face or PIN." },
  secondStep: { name: "second step", forms: ["second step"], tone: "ok",
    purpose: "Keeps others out even if they learn your password.",
    how: say`After the password, a code from your app or a ${kw("passkey", "passkey")}.` },
  recoveryCode: { name: "recovery code", forms: ["recovery code", "recovery codes"], tone: "ok",
    purpose: "Gets you back in when you lose what you sign in with.",
    how: "One of the codes you saved when setting up. Each works once." },
  hostChecks: { name: "server checks", forms: ["host checks", "server checks"], tone: "warn",
    purpose: "Warn you early if the server AFClaude runs on is in trouble.",
    how: "Disk, memory, services and safety copies are looked at every hour." },
  claudeAccount: { name: "Claude account", forms: ["Claude account"], tone: "app",
    purpose: "It does the work, and the limits belong to it.",
    how: "The Claude app on the server is signed in with it. Your own use counts against the same limits." },
  backup: { name: "safety copy", forms: ["safety copy"], tone: "ok",
    purpose: "Brings your data back after a mistake or a broken update.",
    how: "AFClaude copies its data once a day and keeps a few older copies." },
};
