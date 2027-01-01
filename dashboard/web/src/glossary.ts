// The words that explanations use and explain (D-465, D-466, D-263): a text names one with `kw`, it shows as a
// word in its colour, and the same bubble says what it is for and how it works here. A word's own explanation may
// use further words, never one that leads back; glossary.test.ts keeps every chain short and ending. Nothing is
// ever cut off: a text that is too long or marks too many words has to be written again.
import { h, type ComponentChildren } from "preact";

/** At most this many marked words are shown at once: the text and the explanations opened from it. */
export const MAX_KEYWORDS_SHOWN = 5;

export type KeywordId = "afclaude" | "highlight" | "run" | "nextRun" | "session" | "cache" | "context"
  | "taskManager" | "phase" | "task" | "review" | "decision" | "tidyUp" | "sprint" | "passkey";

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
  /** What it is good for, for the reader. */
  readonly purpose: Text;
  /** How it works here. */
  readonly how: Text;
}

/** How long one explanation may be, so that it reads while a finger is down and fits a phone. */
export const MAX_TEXT = 300;
export const MAX_ENTRY = 190;
/** A hint and its explanations together, so that the bubble fits past the finger on a phone. */
export const MAX_BUBBLE = 480;

/** How high a bubble stands on a phone 390 px wide, estimated from its words (styles.css `.tooltip-bubble`: 260 px
 * wide, 360 px with explanations; 12.5 px type at a line height of 1.35; 0.5 rem above each explanation). On the
 * generous side: a check that fails has a hint written again, never cut. */
export function bubbleHeight(words: string, ids: readonly KeywordId[]): number {
  const paragraphs = [...words.split("\n"), ...ids.map((id) =>
    `${GLOSSARY[id].name} ${plain(join([GLOSSARY[id].purpose, GLOSSARY[id].how]))}`)];
  const wide = ids.length === 0 ? 38 : 56;
  const lines = paragraphs.reduce((sum, paragraph) => sum + Math.max(1, Math.ceil(paragraph.length / wide)), 0);
  return Math.ceil(lines * 16.9 + ids.length * 8 + 17);
}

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

/** What a bubble holds: the text, and under it at once each marked word with its explanation (D-552). Each word
 * has a blob of its own colour, the same at its explanation (D-585): the number says which. */
export function renderBubble(text: Text): ComponentChildren {
  const ids = explained(text);
  return [renderText(text, ids), ...ids.map((id, index) => {
    const entry = GLOSSARY[id];
    return h("span", { key: id, className: "kw-more" },
      h("strong", { className: `kw kw--${index}` }, entry.name), " ", renderText(entry.purpose, ids), " ",
      renderText(entry.how, ids));
  })];
}

/** The words of a text, the marked ones on their blobs; `ids`: the bubble's words, in the order of their colours. */
export function renderText(text: Text, ids: readonly KeywordId[] = refsOf(text)): ComponentChildren {
  if (typeof text === "string") return text;
  return text.map((part, index) => typeof part === "string" ? part : h("span", {
    key: index, className: `kw kw--${ids.indexOf(part.kw)}`, "data-kw": part.kw,
  }, part.word));
}

export const GLOSSARY: Readonly<Record<KeywordId, Entry>> = {
  afclaude: { name: "AFClaude", forms: [],
    purpose: "Puts the Claude usage you would leave unused to work on your projects,",
    how: "and asks when it needs you." },
  highlight: { name: "highlight", forms: ["highlight", "highlights", "highlighted"],
    purpose: "For what you want done first.",
    how: "Highlighted repeating projects start first, all at once. Then other highlighted ones, in list order. Then the other repeating ones, one by one. Then the rest." },
  run: { name: "run", forms: ["a run", "next run", "last run", "the run", "earlier runs"],
    purpose: "AFClaude's work while you are away.",
    how: "It starts in your hours, at the start of a session, if your week has room." },
  nextRun: { name: "holding until", forms: [],
    purpose: "When AFClaude goes on by itself.",
    how: "It is the next session start where a full session still fits your week." },
  session: { name: "session", forms: ["session", "sessions"],
    purpose: "Claude counts your use in blocks of 5 hours.",
    how: "Once a block is full, all work waits for the session end reset." },
  cache: { name: "cache", forms: ["cache", "cached"],
    purpose: "Saves usage.",
    how: "For an hour after a message, Claude still has the chat at hand, so the next message is cheap. Later it reads the whole chat again." },
  context: { name: "context", forms: ["context"],
    purpose: "Shows what a message costs.",
    how: "It is everything the chat holds: the bigger, the more each message uses." },
  taskManager: { name: "task-manager", forms: ["task-manager"],
    purpose: "Keeps a project moving while you are away.",
    how: "One Claude chat per project: it plans, hands out work and asks you." },
  phase: { name: "phase", forms: ["phase", "phases"],
    purpose: "Shows how far a project is.",
    how: say`One part of its plan, made of ${kw("task", "tasks")}.` },
  task: { name: "task", forms: [],
    purpose: "Lets progress be seen.",
    how: "One piece of work, small enough to finish." },
  review: { name: "usage review", forms: ["usage review"],
    purpose: "Lets AFClaude fill your week without getting in your way.",
    how: "Once a month it studies when and how much you use Claude." },
  decision: { name: "decision", forms: [],
    purpose: "Keeps choices stable, so none is forgotten or slowly drifts.",
    how: "Yours change only with your yes. Two that clash must be resolved." },
  tidyUp: { name: "tidying up", forms: [],
    purpose: "Keeps what Claude reads at a start short enough to hold your words.",
    how: "Claude suggests, you approve each change one by one; undo works for a week." },
  sprint: { name: "sprint", forms: [],
    purpose: "For using up your week fast.",
    how: "Claude works without pauses until the week is full, holding back before a session limit." },
  passkey: { name: "passkey", forms: ["passkey", "passkeys"],
    purpose: "Signs you in without a password.",
    how: "A key kept on your device or security key; a fake page can't use it." },
};
