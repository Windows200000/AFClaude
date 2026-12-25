// The two states of a part whose data isn't there (docs/phase6c_plan.md §3.7), for a view that has none of its
// own: it is being read, or it could not be. Text and colour only, no card (D-442); the reader can ask again.
import { h } from "preact";
import { note } from "./explain.ts";
import { Button } from "./forms.ts";

export interface LoadStateProps {
  readonly load: "loading" | "failed";
  /** What is missing, as the sentence's subject: "The people". */
  readonly what: string;
  /** Read again; offered when it failed. */
  readonly onRetry: () => void;
}

export function LoadState(props: LoadStateProps) {
  if (props.load === "loading") {
    return note("p", "It is being read from the server.", { className: "load-state", role: "status" }, "Loading…");
  }
  return h("div", { className: "load-state load-state--failed", role: "alert" }, [
    note("p", "So that nothing old passes as current, nothing is shown.", {},
      `${props.what} could not be loaded.`),
    h(Button, { text: "Try again", tip: "Asks the server once more.", onClick: props.onRetry }),
  ]);
}
