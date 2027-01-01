// When a popup that nobody asked for may open (a new project's colour, D-557; the tidy-up's offer, D-711).
import { useEffect, useState } from "preact/hooks";
import { guiding } from "./guide.ts";

/** A popup that nobody asked for must not land on what is being typed, on another popup or on the hint guide. */
export function busy(doc: Document | undefined): boolean {
  if (doc === undefined) return false;
  if (guiding()) return true;
  const at = doc.activeElement as (HTMLElement & { readonly type?: string }) | null | undefined;
  const typing = at !== null && at !== undefined && (at.localName === "textarea"
    || (at.localName === "input" && !["button", "checkbox", "radio", "range", "submit"].includes(at.type ?? ""))
    || at.isContentEditable === true);
  return typing || (doc.querySelector?.("dialog[open]") ?? null) !== null;
}

/** How long nothing must be in the way before such a popup opens. */
export const CALM_MS = 900;

/** `waiting`, once a calm moment has come for it; until then null. */
export function useCalmMoment(waiting: string | null): string | null {
  const [calm, setCalm] = useState<string | null>(null);
  useEffect(() => {
    // what waited before may come again, and then waits for a calm moment again
    if (waiting === null) {
      setCalm(null);
      return undefined;
    }
    const timer = setInterval(() => {
      if (busy(globalThis.document)) return;
      clearInterval(timer);
      setCalm(waiting);
    }, CALM_MS);
    return () => clearInterval(timer);
  }, [waiting]);
  return calm === waiting ? calm : null;
}
