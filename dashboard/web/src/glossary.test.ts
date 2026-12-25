// The words with their own explanation (D-465, D-466): every chain of explanations ends, none shows too many
// marked words, each says what it is for, and none is cut off for being too long (it has to be written again).
import assert from "node:assert/strict";
import { test } from "node:test";
import { bare, GLOSSARY, join, kw, MAX_ENTRY, MAX_KEYWORDS_SHOWN, mostShown, plain, refsOf, say, unmarked,
  type Entry, type KeywordId } from "./glossary.ts";

const ids = Object.keys(GLOSSARY) as KeywordId[];

test("a marked sentence keeps its words and says which are marked", () => {
  const text = say`A ${kw("phase", "phase")} of ${3} ${kw("task", "tasks")}.`;
  assert.equal(plain(text), "A phase of 3 tasks.");
  assert.deepEqual(refsOf(text), ["phase", "task"]);
  assert.equal(say`Only ${"words"}.`, "Only words.");
  assert.equal(plain(join(["One.", null, text], "\n")), "One.\nA phase of 3 tasks.");
});

test("the check names a circle and counts along the longest chain", () => {
  const entry = (how: Entry["how"]): Entry => ({ name: "x", forms: [], tone: "app", purpose: "p", how });
  const round = { ...GLOSSARY, phase: entry(say`${kw("task", "t")}`), task: entry(say`${kw("phase", "p")}`) };
  assert.throws(() => mostShown(["phase"], [], round), /circle: phase > task > phase/);
  assert.deepEqual(mostShown(["phase"]), { count: 2, path: "phase > task" });
  assert.deepEqual(unmarked("The cache is warm.", []), ["cache"]);
  assert.deepEqual(unmarked("The cache is warm.", ["cache"]), []);
});

test("every entry says what it is for, ends, and reads in one go", () => {
  for (const id of ids) {
    const entry = GLOSSARY[id];
    const text = join([entry.purpose, entry.how]);
    assert.ok(plain(entry.purpose).trim() !== "", `${id}: say what it is good for (purpose)`);
    assert.ok(plain(text).length <= MAX_ENTRY,
      `${id}: ${plain(text).length} characters, at most ${MAX_ENTRY}: shorten purpose or how`);
    const shown = mostShown([id]);
    assert.ok(shown.count <= MAX_KEYWORDS_SHOWN,
      `${id}: ${shown.count} marked words shown at once along ${shown.path}: mark fewer`);
    assert.deepEqual(unmarked(bare(text), [id, ...refsOf(text)]), [],
      `${id}: mark these words with kw(), or say it without them`);
  }
});

/** The words of a text that carry it. */
const carrying = (text: string): Set<string> => new Set(text.toLowerCase().match(/[a-z]{5,}/g));

test("no entry says the same thing twice", () => {
  for (const id of ids) {
    const how = carrying(plain(GLOSSARY[id].how));
    const both = [...carrying(plain(GLOSSARY[id].purpose))].filter((word) => how.has(word));
    assert.deepEqual(both, [], `${id}: purpose and how repeat each other`);
  }
});
