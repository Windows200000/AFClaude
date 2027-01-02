// One decision on the Decisions page (16_pages.md "Decisions", D-545, D-569): a title that opens into
// everything the decision carries, the author's own words first, then what touches it, then the rest, and the
// box for changing it by saying so (D-513). Nothing empty is shown (D-538).
import { kw, say } from "../glossary.ts";
import { h, type ComponentChildren } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { formatAge, formatFull } from "../format.ts";
import {
  hits, inForce, mayEdit, numberOf, related, sharing,
  type Decision, type DecisionId, type DecisionsActions, type DecisionsData, type Fix, type Related, type Settled,
} from "./decisionModel.ts";
import { note } from "./explain.ts";
import { Bubbles } from "./messages.ts";
import { Field, themed } from "./parts.ts";
import { Chip } from "./shapes.ts";
import { diffWords, typoParts } from "./typoModel.ts";
import { mayConfirm, projectOf as findProject, type HomeData, type Project } from "./types.ts";

export const projectOf = (data: DecisionsData, id: string | null): Project | null =>
  findProject(data as unknown as HomeData, id);

const ago = (at: string, now: string): string => {
  const age = formatAge(at, now);
  return age === "now" ? "just now" : `${age} ago`;
};

/** One wording against another. "change": what goes is crossed out, the new filled beside it; "marked": only
 * the new wording, its changed pieces filled. */
export function Words(props: { readonly text: string; readonly next?: string;
  readonly look?: "change" | "marked" }) {
  if (props.next === undefined) return h("p", { className: "dec-words" }, props.text);
  const look = props.look ?? "change";
  return h("p", { className: `dec-words dec-words--${look}` },
    diffWords(props.text, props.next).map((part, at) => {
      if (part.to === undefined) return part.space + part.from;
      const gone = part.from === "" || look === "marked" ? null : h("del", { key: "del" }, part.from);
      return [part.space, gone, gone === null || part.to === "" ? null : " ",
        part.to === "" ? null : h("ins", { key: "ins" }, part.to)];
    }));
}

/** The original with each correction above its word (D-509). A word still open is pressed for its three
 * choices (D-599); a settled one says by a sign and its line what became of it, not by colour alone. */
function TypoFix(props: { readonly decision: Decision; readonly fix: Fix; readonly actions: DecisionsActions }) {
  const { decision, fix, actions } = props;
  const [asked, setAsked] = useState<number | null>(null);
  /** The word being written instead; null: the three choices are shown. */
  const [own, setOwn] = useState<string | null>(null);
  const root = useRef<HTMLDivElement | null>(null);
  const parts = typoParts(fix.from ?? decision.words, fix.words!);
  const changed = parts.filter((part) => part.to !== undefined);
  const open = asked !== null && fix.settled?.[asked] === undefined ? changed[asked] : undefined;
  // the keyboard goes on in what has just opened
  useEffect(() => {
    root.current?.querySelector?.<HTMLElement>(".typo-choices input, .typo-choices button")?.focus();
  }, [asked, own === null]);
  const close = (): void => {
    setAsked(null);
    setOwn(null);
  };
  const choose = (how: Settled["how"], word?: string): void => {
    const at = asked!;
    close();
    actions.word(decision.id, at, how, word);
  };
  const name = (part: { readonly from: string; readonly to?: string }): string =>
    part.from === "" ? `Add “${part.to}”` : part.to === "" ? `Leave out “${part.from}”` : `“${part.from}” → “${part.to}”`;
  let count = -1;
  return h("div", { ref: root, className: "typo", onKeyDown: (event: KeyboardEvent) => {
    if (event.key !== "Escape" || asked === null) return;
    const back = root.current?.querySelector?.<HTMLElement>(`[data-fix="${asked}"]`);
    close();
    back?.focus();
  } }, [
    h("p", { key: "words", className: "dec-words dec-words--typo" }, parts.map((part) => {
      if (part.to === undefined) return part.space + part.from;
      count += 1;
      const at = count;
      const settled = fix.settled?.[at];
      if (settled !== undefined) {
        const said = settled.how === "taken" ? `Taken: it read “${part.from}”.`
          : settled.how === "written" ? `Your own word: it read “${part.from}”.` : "Dismissed: it stays as written.";
        return [part.space, note("span", said, { key: at, className: `typo-set typo-set--${settled.how}` },
          settled.word)];
      }
      return [part.space, h(Tooltip, { key: at, control: true,
        text: `${name(part)}. Press to take it, write your own word or dismiss it.`,
        children: h("button", { type: "button", className: "typo-word", "data-fix": at, "data-spot": `fix ${at}`,
          "aria-expanded": asked === at ? "true" : "false", "aria-label": `Fix ${name(part)}`,
          onClick: () => {
            setOwn(null);
            setAsked(asked === at ? null : at);
          } },
          h("ruby", null, [part.from === "" ? h("span", { className: "dec-gap" }, "‸") : h("del", null, part.from),
            h("rt", null, part.to)])) })];
    })),
    open === undefined ? null : h("div", { key: "choices", className: "typo-choices", role: "group",
      "aria-label": name(open) }, [
      note("span", "The correction you are deciding on: the word as you wrote it, and what is proposed.",
        { className: "typo-which" }, name(open)),
      own === null ? h("div", { key: "three", className: "dec-buttons" }, [
        h(Button, { label: "Take", tip: "Takes this one correction. It can be undone.",
          onClick: () => choose("taken") }),
        h(Button, { label: "Write it", quiet: true, tip: "You type the word that belongs there.",
          onClick: () => setOwn(open.to === "" ? open.from : open.to!) }),
        h(Button, { label: "Dismiss", quiet: true,
          tip: "Leaves this word as you wrote it. It is not proposed again. It can be undone.",
          onClick: () => choose("dismissed") }),
      ]) : h("form", { key: "own", className: "dec-buttons", onSubmit: (event: Event) => {
        event.preventDefault();
        if (own.trim() !== "") choose("written", own);
      } }, [
        h(Tooltip, { control: true, text: "The word that belongs there.",
          children: h("input", { className: "typo-own", value: own, "aria-label": "Your word",
            autocapitalize: "off", onInput: (event: Event) => setOwn((event.target as HTMLInputElement).value) }) }),
        h(Button, { label: "Put it in", tip: "Puts your word there. It can be undone.",
          onClick: () => {
            if (own.trim() !== "") choose("written", own);
          } }),
      ]),
    ]),
  ]);
}

export function Button(props: { readonly label: string; readonly tip: string; readonly quiet?: boolean;
  /** Given: it opens something below, and says whether that is open. */
  readonly expanded?: boolean; readonly head?: boolean; readonly onClick: () => void }) {
  return h(Tooltip, { text: props.tip, control: true,
    children: h("button", { type: "button",
      className: props.head === true ? "head-button" : props.quiet === true ? "button button--keep" : "button",
      ...(props.expanded === undefined ? {} : { "aria-expanded": props.expanded ? "true" : "false" }),
      onClick: props.onClick }, props.label) });
}

/** What was just done, where it was done, with its way back. */
export function Undone(props: { readonly words: string; readonly onUndo: () => void }) {
  return h("div", { className: "dec-done", role: "status", "data-part": "" }, [
    h("span", null, props.words),
    h(Button, { label: "Undo", quiet: true, tip: "Takes it back: it is again as it was before.",
      onClick: props.onUndo }),
  ]);
}

/** The text with what was searched for marked in it. */
function found(text: string, typed: readonly string[]): ComponentChildren {
  if (typed.length === 0) return text;
  const pattern = new RegExp(`(${typed.map((word) => word.replace(/[.*+?^${}()|[\]\\]/g, "\\$&")).join("|")})`, "gi");
  return text.split(pattern).map((piece, at) => at % 2 === 1 ? h("mark", { key: at }, piece) : piece);
}

/** Another decision by its title, to be gone to. */
function Other(props: { readonly data: DecisionsData; readonly other: Decision; readonly onGo: (id: DecisionId) => void }) {
  const { data, other } = props;
  return h(Tooltip, { text: `Opens it: “${inForce(other)}”`, control: true,
    children: h("button", { type: "button", ...themed("dec-link", projectOf(data, other.project)),
      onClick: () => props.onGo(other.id) }, [other.title, " ",
      h("span", { className: "dec-num" }, numberOf(other.id))]) });
}

function Part(props: { readonly label: string; readonly className?: string; readonly children: ComponentChildren }) {
  return h("div", { className: props.className === undefined ? "dec-part" : `dec-part ${props.className}` },
    [h("h3", { className: "dec-label" }, props.label), props.children]);
}

function Affects(props: { readonly data: DecisionsData; readonly lines: readonly Related[];
  readonly onGo: (id: DecisionId) => void }) {
  return h(Part, { label: "Decisions linked to it", children: h("ul", { className: "dec-affects" }, props.lines.map((line) =>
    h("li", { key: `${line.how} ${line.id}` }, [
      h("span", { className: "dec-how" }, line.how),
      line.other === null ? h("span", null, `${numberOf(line.id)}, no longer kept`)
        : h(Other, { data: props.data, other: line.other, onGo: props.onGo }),
      line.note === null ? null : h("p", { className: "dec-note" }, line.note),
    ]))) });
}

/** Keywords and topics; one pressed shows the others that have it. */
function Tags(props: { readonly data: DecisionsData; readonly decision: Decision;
  readonly onGo: (id: DecisionId) => void }) {
  const { data, decision } = props;
  const [tag, setTag] = useState<string | null>(null);
  const groups = [["Keywords", decision.keywords], ["Topics", decision.topics]] as const;
  const others = tag === null ? [] : sharing(data, decision, tag);
  return h("div", { className: "dec-tagged" }, [
    ...groups.map(([label, tags]) => tags.length === 0 ? null : h(Part, { key: label, label,
      children: h("div", { className: "dec-tags" }, tags.map((name) => h(Tooltip, { key: name, control: true,
        text: `Shows the other decisions that have “${name}”.`,
        children: h("button", { type: "button", className: "dec-tag", "aria-expanded": tag === name ? "true" : "false",
          onClick: () => setTag(tag === name ? null : name) }, name) }))) })),
    tag === null ? null : others.length === 0 ? h("p", { key: "none", className: "dec-note" },
      `No other decision has “${tag}”.`)
      : h("ul", { key: "others", className: "dec-shared", "aria-label": `Others with “${tag}”` }, others.map((other) =>
        h("li", { key: other.id }, h(Other, { data, other, onGo: props.onGo })))),
  ]);
}

export interface Listing {
  readonly data: DecisionsData;
  readonly actions: DecisionsActions;
  /** The one that is open. */
  readonly opened: DecisionId | null;
  /** One that was gone to from a link: it is drawn however far down it stands. */
  readonly sought: DecisionId | null;
  /** The titles gone through to get to the open one, the last the nearest. */
  readonly trail: readonly DecisionId[];
  /** What is searched for: it is marked where it was found. */
  readonly typed: readonly string[];
  /** Those another decision has replaced. */
  readonly replaced: ReadonlyMap<DecisionId, "all" | "part">;
  readonly onToggle: (id: DecisionId) => void;
  readonly onGo: (id: DecisionId) => void;
  readonly onBack: () => void;
}

/** The title of the decision gone from, and the way back to it. */
function Back(props: Listing) {
  const from = props.data.decisions.find((item) => item.id === props.trail.at(-1));
  return from === undefined ? null : h("div", { className: "dec-back" },
    h(Button, { label: `‹ Back to “${from.title}”`, quiet: true, tip: "Goes to the decision you came from.",
      onClick: props.onBack }));
}

function Open(props: Listing & { readonly decision: Decision }) {
  const { data, actions, decision } = props;
  const talk = data.talks[decision.id];
  const fix = data.fixes[decision.id];
  const change = data.changes.find((item) => item.decision === decision.id);
  const edits = mayEdit(data, decision);
  const who = decision.by.you ? "Your" : `${decision.by.name}'s`;
  // what stands against the text in force: the change just made in its chat
  const marked = talk?.before ?? null;
  const rule = marked !== null ? h(Words, { text: marked, next: inForce(decision), look: "marked" })
    : decision.rule === null || decision.rule === decision.title || decision.rule === decision.words ? null
    : h(Words, { text: decision.rule });
  const lines = related(data, decision);
  const facts: ComponentChildren[] = [
    decision.at === null ? h("span", null, `Decided by ${decision.by.you ? "you" : decision.by.name}`)
      : note("span", `So you know how old it is: decided ${formatFull(decision.at, data.timeZone)}.`, {},
        `Decided by ${decision.by.you ? "you" : decision.by.name} ${ago(decision.at, data.now)}`),
    decision.source === null ? null : h("span", null, decision.source),
    decision.changed === null ? null : note("span", `So you know whether it is still as first said: changed ${formatFull(decision.changed.at, data.timeZone)}.`, {},
      `Changed by ${decision.changed.by} ${ago(decision.changed.at, data.now)}`),
    decision.confirmed === null ? null : note("span", `So you know a yes was given: confirmed ${formatFull(decision.confirmed.at, data.timeZone)}.`, {},
      `Confirmed by ${decision.confirmed.by} ${ago(decision.confirmed.at, data.now)}`),
    decision.proposed ? h("span", null, "Waiting to be confirmed") : null,
    decision.status === null ? null : h("span", null, decision.status),
  ];
  const ask = (yes: () => void, no: () => void, words: string, tips: readonly [string, string]) =>
    mayConfirm(data, decision.project) ? h("div", { className: "dec-buttons" }, [
      h(Button, { label: "Confirm", tip: tips[0], onClick: yes }),
      h(Button, { label: words, quiet: true, tip: tips[1], onClick: no }),
    ]) : h("p", { className: "dec-note" },
      decision.project === null ? "Waiting for the owner." : "Waiting for an editor or manager.");
  return h("div", { className: "dec-open" }, [
    h(Back, { ...props, key: "back" }),
    change === undefined ? null : h("div", { key: "ask", className: "dec-ask", "data-part": "" }, [
      h("h3", { className: "dec-label" }, "AFClaude wants to change it"),
      h(Words, { text: inForce(decision), next: change.words }),
      h("p", { className: "dec-note" }, change.why),
      ask(() => actions.settle(change.id, true), () => actions.settle(change.id, false), "Keep as it is",
        ["The new words replace the old and count from now on.", "Says no. What was decided stays as it is."]),
    ]),
    !decision.proposed ? null : h("div", { key: "proposed", className: "dec-ask", "data-part": "" }, [
      h("h3", { className: "dec-label" }, "AFClaude proposes this"),
      ask(() => actions.confirm(decision.id, true), () => actions.confirm(decision.id, false), "Do not take it on",
        ["It counts from now on.", "Says no. The proposal is dropped."]),
    ]),
    // a correction shows in the words themselves, above, while the entry is closed or open
    typeof fix?.words === "string" ? null : h(Part, { key: "words", label: `${who} words`, className: "dec-said",
      children: h(Words, { text: decision.words }) }),
    ...decision.also.map((quote, at) => h(Part, { key: `also ${at}`, className: "dec-said",
      label: quote.at === null ? quote.label : `${quote.label}, ${ago(quote.at, data.now)}`,
      children: h(Words, { text: quote.words }) })),
    lines.length === 0 ? null : h(Affects, { key: "affects", data, lines, onGo: props.onGo }),
    decision.supersedes === null ? null : h(Part, { key: "supersedes", label: "It also replaced",
      children: h("p", null, decision.supersedes) }),
    rule === null ? null : h(Part, { key: "rule", label: "What holds, in full", children: rule }),
    decision.reading === null ? null : h(Part, { key: "reading", label: "AFClaude's reading (not a rule)",
      children: h("p", null, decision.reading) }),
    decision.scope === null ? null : h(Part, { key: "scope", label: "Applies to", children: h("p", null, decision.scope) }),
    h(Tags, { key: "tags", data, decision, onGo: props.onGo }),
    decision.before === null || marked !== null ? null : h(Part, { key: "before", label: "How it read before",
      children: h("p", { className: "dec-before" }, decision.before) }),
    h("p", { key: "facts", className: "dec-meta" }, [...facts,
      note("span", say`The ${kw("taskManager", "task-manager")} names it by this number. The search finds it too.`, {}, numberOf(decision.id))]),
    change !== undefined || decision.proposed || fix !== undefined ? null
      : h("div", { key: "talk", className: "dec-talk" }, [
        talk === undefined ? null : h(Bubbles, { messages: talk.messages, clock: data, canWrite: edits }),
        !edits ? h("p", { className: "dec-note" }, decision.project === null
          ? "Only an owner can change a decision that holds for all projects."
          : "You can read this project's decisions, not change them.")
          : h(Field, { placeholder: "What should be different?", label: `Change: ${decision.title}`, button: "Send",
            tip: "Say what should be different. It is changed at once and can be undone.",
            onSend: (text: string) => actions.talk(decision.id, text) }),
        !edits || marked === null ? null : h("div", { className: "dec-buttons" },
          h(Button, { label: "Undo", quiet: true, tip: "Takes the change back: it reads as before.",
            onClick: () => actions.revert(decision.id) })),
      ]),
  ]);
}

/** An opened entry whose text is not here yet. */
function Waiting(props: Listing & { readonly decision: Decision }) {
  return h("div", { className: "dec-open" }, [h(Back, { ...props, key: "back" }),
    props.decision.load === "loading" ? h("p", { key: "wait", className: "dec-note", role: "status" }, "Loading.")
      : h("div", { key: "failed", className: "dec-buttons" }, [
        h("p", { key: "said", className: "dec-note", role: "alert" }, "This decision could not be loaded."),
        h(Button, { key: "again", label: "Try again", tip: "Reads it once more.",
          onClick: () => props.actions.open?.(props.decision.id) }),
      ])]);
}

export function Entry(props: Listing & { readonly decision: Decision }) {
  const { data, actions, decision, typed } = props;
  const open = props.opened === decision.id;
  const fix = data.fixes[decision.id];
  const done = data.done !== null && data.done.decision?.id === decision.id ? data.done : null;
  const waiting = decision.proposed || data.changes.some((change) => change.decision === decision.id);
  const replaced = props.replaced.get(decision.id);
  const snippets = typed.length === 0 ? [] : hits(data, decision, typed);
  const by = decision.by.you ? "you" : decision.by.name;
  // one gone to by its title is brought up
  const item = useRef<HTMLLIElement | null>(null);
  useEffect(() => {
    if (open && props.sought === decision.id) item.current?.scrollIntoView?.({ block: "start" });
  }, [open, props.sought]);
  // only a proposal can be put away whole (D-551): a title gone to must not leave the old one in paint
  return h("li", { ref: item, "data-decision": decision.id, ...(decision.proposed ? { "data-part": "" } : {}),
    ...themed("dec", projectOf(data, decision.project)) }, [
    h(Tooltip, { control: true, className: "dec-row-box",
      text: open ? "Closes it again."
        : `Decided by ${by}${decision.at === null ? "" : ` ${ago(decision.at, data.now)}`}. Press for everything about `
        + "it: the words, the decisions linked to it, and the box to change it.",
      children: h("button", { type: "button", className: "dec-row", "data-spot": decision.id, "aria-expanded": open ? "true" : "false",
        onClick: () => props.onToggle(decision.id) }, [
        h("span", { className: "dec-title" }, found(decision.title, typed)),
        waiting ? h(Chip, { tone: "wait", children: "To confirm" }) : null,
        decision.global === "waits" ? h(Chip, { tone: "wait", children: "Waits to be global" }) : null,
        replaced === undefined ? null : h(Chip, { tone: "plain", children: replaced === "all" ? "Replaced" : "Partly replaced" }),
        h("span", { className: "dec-num" }, numberOf(decision.id)),
      ]) }),
    snippets.length === 0 || open ? null : h("ul", { className: "dec-found" }, snippets.map((hit) =>
      h("li", { key: hit.label }, [h("span", { className: "dec-how" }, hit.label), " ", found(hit.text, typed)]))),
    // a correction waits to be taken, open or not
    typeof fix?.words !== "string" ? null : h("div", { key: "fix", className: "dec-fix", "data-part": "" }, [
      h(TypoFix, { decision, fix, actions }),
      h("div", { className: "dec-buttons" }, [
        h(Button, { label: fix.settled === undefined ? "Take all" : "Take the rest",
          tip: "Takes every correction still open. It can be undone.", onClick: () => actions.take(decision.id) }),
        h(Button, { label: fix.settled === undefined ? "Keep mine" : "Keep the rest", quiet: true,
          tip: "Leaves the words still open as you wrote them.", onClick: () => actions.keep(decision.id) }),
      ]),
    ]),
    fix?.words !== null ? null : h("div", { key: "unchecked", className: "dec-buttons", "data-part": "" }, [
      h(Chip, { tone: "error", children: "Not checked" }),
      h(Button, { label: "Try again", tip: "The check failed and your words are unchanged. This runs it once more.",
        onClick: () => actions.retry(decision.id) }),
    ]),
    done === null ? null : h(Undone, { words: done.what === "added" ? "Added." : done.what === "kept"
      ? "Kept as it was." : done.what === "taken" ? "Corrected." : done.what === "written" ? "Written."
      : done.what === "dismissed" ? "Dismissed." : "Changed.", onUndo: actions.undo }),
    data.notice?.id === decision.id ? h("p", { key: "notice", className: "unbuilt", role: "status" },
      data.notice.words) : null,
    !open ? null : h(decision.load === undefined ? Open : Waiting, { ...props, key: "open" }),
  ]);
}
