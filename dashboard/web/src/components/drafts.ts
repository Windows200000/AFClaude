// What is being typed, kept beside the fields (D-235): a field that names its draft gets its text back after a
// read that failed, and the data layer puts the text of a press that didn't get through back into it. In memory
// only. Without a store (the preview) a field keeps nothing.
import { createContext } from "preact";
import { useContext, useEffect, useRef } from "preact/hooks";

export class Drafts {
  private readonly texts = new Map<string, string>();
  private readonly listeners = new Map<string, Set<(text: string) => void>>();

  get(key: string): string {
    return this.texts.get(key) ?? "";
  }

  set(key: string, text: string): void {
    this.texts.set(key, text);
  }

  /** Give a text back to its field. What was typed there since stays: the failed one is in the page's line. */
  restore(key: string, text: string): void {
    if (this.get(key) !== "") return;
    this.texts.set(key, text);
    for (const listener of [...this.listeners.get(key) ?? []]) listener(text);
  }

  subscribe(key: string, listener: (text: string) => void): () => void {
    const found = this.listeners.get(key) ?? new Set();
    this.listeners.set(key, found.add(listener));
    return () => found.delete(listener);
  }
}

export const DraftContext = createContext<Drafts | null>(null);

/** `then` is called with a draft's text when a part with text already waiting appears, and when one is given
 * back: to open what hides its field. */
export function useReturned(key: string, then: (text: string) => void): void {
  const drafts = useContext(DraftContext);
  const latest = useRef(then);
  latest.current = then;
  useEffect(() => {
    if (drafts === null) return undefined;
    const waiting = drafts.get(key);
    if (waiting !== "") latest.current(waiting);
    return drafts.subscribe(key, (text) => latest.current(text));
  }, [drafts, key]);
}
