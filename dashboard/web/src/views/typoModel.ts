// The difference between a decision's words and another wording of them (a typo fix, D-509; a change asked
// for in its chat, D-513), word by word, for the crossed-out look. Pure.

export interface Part {
  /** The blanks before it. */
  readonly space: string;
  /** The words that stay, or (with `to`) the ones that go. Empty: something is added here. */
  readonly from: string;
  /** What stands there instead. Undefined: nothing changed. Empty: the words are left out. */
  readonly to?: string;
}

interface Token {
  readonly space: string;
  readonly word: string;
}

// a word keeps its apostrophe; every other sign is a token of its own, so that a comma is one change
const TOKEN = /(\s*)([\p{L}\p{M}\p{N}]+(?:['’][\p{L}\p{M}\p{N}]+)*|[^\s\p{L}\p{M}\p{N}])/gu;

const tokens = (text: string): Token[] =>
  [...text.matchAll(TOKEN)].map((found) => ({ space: found[1]!, word: found[2]! }));

const joined = (list: readonly Token[]): string =>
  list.map((token, at) => (at === 0 ? "" : token.space) + token.word).join("");

export function diffWords(before: string, after: string): readonly Part[] {
  const a = tokens(before);
  const b = tokens(after);
  // the longest run of words both have, in order: common[i][j] counts it from a[i] and b[j] on
  const common = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i -= 1) {
    for (let j = b.length - 1; j >= 0; j -= 1) {
      common[i]![j] = a[i]!.word === b[j]!.word ? common[i + 1]![j + 1]! + 1
        : Math.max(common[i + 1]![j]!, common[i]![j + 1]!);
    }
  }
  const parts: Part[] = [];
  let gone: Token[] = [];
  let come: Token[] = [];
  const close = (): void => {
    const first = gone[0] ?? come[0];
    if (first === undefined) return;
    parts.push({ space: first.space, from: joined(gone), to: joined(come) });
    gone = [];
    come = [];
  };
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i]!.word === b[j]!.word) {
      close();
      parts.push({ space: a[i]!.space, from: a[i]!.word });
      i += 1;
      j += 1;
    } else if (j >= b.length || (i < a.length && common[i + 1]![j]! >= common[i]![j + 1]!)) {
      gone.push(a[i]!);
      i += 1;
    } else {
      come.push(b[j]!);
      j += 1;
    }
  }
  close();
  return parts;
}

/** The same with every mistyped word on its own (D-599): a run of them, word for word, is split. */
export function typoParts(before: string, after: string): readonly Part[] {
  return diffWords(before, after).flatMap((part) => {
    if (part.to === undefined) return [part];
    const [gone, come] = [tokens(part.from), tokens(part.to)];
    return gone.length < 2 || gone.length !== come.length ? [part] : gone.map((token, at) =>
      ({ space: at === 0 ? part.space : token.space, from: token.word, to: come[at]!.word }));
  });
}

/** The text of `parts` where the n-th fix reads `pick(n)`, or stays as written where that says nothing. */
export function compose(parts: readonly Part[], pick: (at: number, part: Part) => string | undefined): string {
  let at = -1;
  return parts.map((part) => {
    if (part.to === undefined) return part.space + part.from;
    at += 1;
    const word = pick(at, part) ?? part.from;
    return word === "" ? "" : part.space + word;
  }).join("");
}
