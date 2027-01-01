// What holds for all projects (D-708): sorted by topic, folded, and a new global decision waiting as a card of
// its own until an owner approves it (until then it holds for the project it was said in).
import { h } from "preact";
import { Button, Entry, type Listing } from "./decisionEntry.ts";
import { byNewest, type Decision } from "./decisionModel.ts";
import { Fold } from "./tidy.ts";
import { sizeWords } from "./tidyModel.ts";

const NO_TOPIC = "no topic";

/** The decisions for all projects by their first topic, the topics by name. */
export function byTopic(decisions: readonly Decision[]): readonly (readonly [string, readonly Decision[]])[] {
  const found = new Map<string, Decision[]>();
  for (const decision of byNewest(decisions)) {
    const topic = decision.topics[0] ?? NO_TOPIC;
    found.set(topic, [...found.get(topic) ?? [], decision]);
  }
  return [...found].sort(([a], [b]) => a.localeCompare(b));
}

export function Categories(props: Listing & { readonly decisions: readonly Decision[] }) {
  return h("div", { className: "dec-cats" }, byTopic(props.decisions).map(([topic, decisions]) => h(Fold, {
    key: topic, className: "dec-cat", label: `${topic.slice(0, 1).toUpperCase()}${topic.slice(1)} (${decisions.length})`,
    tip: `Global decisions about ${topic}: they apply in every project.`,
    // one gone to, or open, shows where it is
    open: decisions.some((decision) => decision.id === props.sought || decision.id === props.opened),
    children: () => h("ul", { className: "dec-list" }, decisions.map((decision) =>
      h(Entry, { ...props, key: decision.id, decision }))),
  })));
}

/** One new global decision waiting. */
export function GlobalCard(props: { readonly decision: Decision; readonly from: string; readonly owner: boolean;
  readonly onSettle: (accept: boolean) => void }) {
  const { decision } = props;
  const text = decision.rule ?? decision.words;
  return h("article", { className: "global-card", "data-part": "", "data-global": decision.id }, [
    h("h3", { key: "head", className: "global-head" }, "New global decision"),
    h("p", { key: "title", className: "global-title" }, decision.title),
    h("p", { key: "words", className: "dec-words" }, text),
    h("p", { key: "what", className: "tidy-warn" },
      "This is a global decision: it will use context in every project."),
    h("p", { key: "size", className: "dec-note" }, `${sizeWords(text)}, read at every start in every project.`),
    h("p", { key: "from", className: "dec-note" },
      `Said in ${props.from}. Until an owner approves it, it holds there only.`),
    !props.owner ? h("p", { key: "wait", className: "dec-note" }, "Waiting for an owner.")
      : h("div", { key: "acts", className: "dec-buttons" }, [
        h(Button, { label: "Approve for all", tip: "Makes it hold in every project from now on.",
          onClick: () => props.onSettle(true) }),
        h(Button, { label: `Only ${props.from}`, quiet: true,
          tip: "Says no to global: it stays a decision of that project alone.", onClick: () => props.onSettle(false) }),
      ]),
  ]);
}
