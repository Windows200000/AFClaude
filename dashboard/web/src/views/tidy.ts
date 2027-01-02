// "Tidy up decisions" on the Decisions page (D-706, D-707, D-709, D-711): the state of a run, the suggestions
// checked one at a time or all by kind, and the popup that offers one. Nothing changes without an approval: of
// who may write the project's decisions (D-192), of owners only where they hold for all (D-708).
// Made for doing a few on the phone and going on later: what was decided leaves, so it opens at the next one.
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { useCalmMoment } from "../components/calm.ts";
import { Dialog } from "../components/dialog.ts";
import { Tooltip } from "../components/tooltip.ts";
import { formatFull } from "../format.ts";
import { kw, say } from "../glossary.ts";
import { Button, projectOf } from "./decisionEntry.ts";
import { FOR_ALL, mayAdd, type DecisionsActions, type DecisionsData } from "./decisionModel.ts";
import { note } from "./explain.ts";
import {
  approvedOnes, count, KIND_SIGNS, KIND_WORDS, lastDecided, NO_TIDY, openOnes, savedBy, suggestions, TIDY_KINDS,
  tidyState, type Offer, type Part, type ReplacedBy, type Row, type Suggestion, type TidyKind,
} from "./tidyModel.ts";

const KIND_TIPS: Readonly<Record<TidyKind, string>> = {
  remove: "These go away. Their numbers are never used again and still lead to what replaced them.",
  merge: "Several say the same matter: they become one, under one of their numbers.",
  shorten: "The same in fewer words; why it was decided is kept.",
  categories: "Only the topics and search words change, not what was decided.",
};

function Kind(props: { readonly kind: TidyKind; readonly count?: number }) {
  return note("span", KIND_TIPS[props.kind], { className: `tidy-kind tidy-kind--${props.kind}` }, [
    h("span", { key: "sign", "aria-hidden": "true" }, KIND_SIGNS[props.kind]),
    h("span", { key: "word" }, props.count === undefined ? KIND_WORDS[props.kind]
      : `${KIND_WORDS[props.kind]} (${props.count})`),
  ]);
}

/** A part that opens below a button and stays filled while open (D-544). */
export function Fold(props: { readonly label: string; readonly tip: string; readonly open?: boolean;
  readonly className?: string; readonly children: () => unknown }) {
  // the reader's last press; one gone to from a link opens it again
  const [held, setHeld] = useState<boolean | null>(null);
  useEffect(() => {
    if (props.open === true) setHeld(null);
  }, [props.open]);
  const open = held ?? props.open === true;
  return h("div", { className: props.className === undefined ? "tidy-fold" : `tidy-fold ${props.className}` }, [
    h(Button, { key: "button", label: props.label, tip: props.tip, quiet: true, expanded: open,
      onClick: () => setHeld(!open) }),
    open ? h("div", { key: "in", className: "tidy-folded" }, props.children() as never) : null,
  ]);
}

/** A long stretch nothing happens in: a press shows it. */
function Unchanged(props: { readonly label: string; readonly text: string }) {
  const [open, setOpen] = useState(false);
  return open ? h("span", null, props.text) : h(Tooltip, { text: "Shows this stretch; nothing in it changes.",
    control: true, children: h("button", { type: "button", className: "tidy-more", "aria-expanded": "false",
      onClick: () => setOpen(true) }, props.label) });
}

const parts = (list: readonly Part[]) => list.map((part, at) => part[0] === "same" ? part[1]
  : part[0] === "fold" ? h(Unchanged, { key: at, label: `… ${part[2]} words unchanged …`, text: part[1] })
    : h(part[0], { key: at }, part[1]));

const ROW_TIPS: Readonly<Record<"diff" | "gone" | "from" | "lost" | "entry" | "list", string>> = {
  gone: "This text goes completely.",
  diff: "What goes is crossed out, what is new is underlined; the rest stays.",
  from: "The text as it would read. The number before each piece says which decision it comes from.",
  lost: "These words would stand nowhere in the merged decision.",
  entry: "A whole decision: the one that goes, or the one that says what holds now.",
  list: "These only help to find the decision; what was decided stays.",
};

function Change(props: { readonly row: Row }) {
  const row = props.row;
  const name = (label: string) => row.type === "note" ? null
    : note("h4", ROW_TIPS[row.type], { key: "name", className: "tidy-field-name" }, label);
  const text = (children: unknown) => h("p", { key: "text", className: "tidy-text" }, children as never);
  switch (row.type) {
    case "diff":
      return h("div", { className: "tidy-field" }, [name(row.label), text(parts(row.parts))]);
    case "gone":
      return h("div", { className: "tidy-field" }, [name(row.label), text(h("del", null, row.text))]);
    case "from":
      return h("div", { className: "tidy-field" }, [name(row.label), text(row.pieces.map(([from, piece], at) =>
        h("span", { key: at }, [at === 0 ? null : " ", h("b", { className: "tidy-from" }, `[${from}]`), " ",
          from === "new" ? h("ins", null, piece.trim()) : piece.trim()])))]);
    case "lost":
      return h("div", { className: "tidy-field" }, [name(row.label),
        text(row.texts.map((gone, at) => [at === 0 ? null : " … ", h("del", { key: at }, gone)]))]);
    case "note":
      return h("p", { className: "tidy-note" }, row.text);
    case "list":
      return h("div", { className: "tidy-field" }, [name(row.label), text([
        ...row.removed.map((word) => h("del", { key: `-${word}` }, word)),
        ...row.added.map((word) => h("ins", { key: `+${word}` }, word)),
      ].flatMap((one, at) => at === 0 ? [one] : [", ", one]))]);
    case "entry":
      return h("div", { className: "tidy-field" }, [name(row.label), h("p", { key: "title" }, row.title),
        ...[[row.what, row.text] as const, ...row.also].map(([what, words]) =>
          h("p", { key: what, className: "tidy-text" }, [h("b", { className: "tidy-from" }, `${what}: `), words]))]);
  }
}

const REPLACED_WORDS: Readonly<Record<ReplacedBy["kind"], readonly [string, string]>> = {
  already: ["Already in", "This decision says it too, so it is not lost."],
  replaced: ["Replaced by", "This decision says what holds in its place afterwards."],
};

/** The owner's words that go (D-722, D-725), each piece whole with what goes of it crossed out, and what holds
 * them or took their place (D-726). */
function dropped(one: Suggestion) {
  const pieces = one.dropped.flatMap((group) => group.pieces);
  const name = (label: string, tip: string) => note("h4", tip, { key: "name", className: "tidy-dropped-name" }, label);
  return [
    pieces.length === 0
      ? note("p", "Everything you said is still in the decisions afterwards.", { key: "none" },
        "None of your words are dropped.")
      : h("div", { key: "yours", className: "tidy-field" }, [
        name("Your words, dropped", "What is crossed out would stand nowhere in this decision afterwards."),
        ...pieces.map((piece, at) => h("p", { key: at, className: "tidy-text" },
          piece.map(([text, goes], run) => goes ? h("del", { key: run }, text) : text))),
      ]),
    ...one.replacedBy.map((by, at) => h("div", { key: `by ${at}`, className: "tidy-field" }, [
      name(...REPLACED_WORDS[by.kind]),
      h("p", { key: "title" }, by.title),
      ...by.pieces.map((words, i) => h("p", { key: i, className: "tidy-text" }, words)),
    ])),
  ];
}

/** Everything else about a suggestion, behind its closed line. */
const whole = (one: Suggestion) => [
  note("ul", "What approving would change. The first line is about your own words.",
    { key: "lines", className: "tidy-lines" }, one.lines.map((line) => h("li", { key: line }, line))),
  note("p", "Which decisions this is about, by their numbers.", { key: "what", className: "dec-note" }, one.what),
  one.status !== "stale" || one.staleWhy === null ? null
    : h("p", { key: "stale", className: "dec-note" }, `Out of date: ${one.staleWhy}.`),
  ...one.rows.map((row, at) => h(Change, { key: `row ${at}`, row })),
  one.reason === one.sentence ? null
    : note("p", "Why Claude suggests this.", { key: "why", className: "dec-note" }, one.reason),
  ...one.full.map((side) => h("div", { key: side.title, className: "tidy-full" }, [
    h("p", { className: "dec-how" }, side.title),
    h("pre", null, side.text),
  ])),
];

/** One suggestion: a sentence, what is dropped and what replaces it, the buttons and one closed line with the
 * rest (D-722, D-726). */
function Card(props: { readonly one: Suggestion; readonly actions: DecisionsActions; readonly project: string;
  readonly may: boolean; readonly done?: boolean;
  /** There is more than one project: only then is it said that one holds for every project (D-727). */
  readonly several: boolean;
  /** With the suggestion that follows this one on the page, if one does. */
  readonly onDecided?: (next: Element | null) => void }) {
  const { one, actions, project } = props;
  const stale = one.status === "stale";
  const self = useRef<HTMLElement>(null);
  const decide = (accept: boolean) => {
    const cards = [...self.current?.closest?.(".tidy-review")?.querySelectorAll(".tidy-item") ?? []];
    const next = cards[cards.indexOf(self.current!) + 1] ?? null;
    actions.tidyDecide(project, one.id, accept);
    props.onDecided?.(next);
  };
  return h("article", { ref: self, className: `tidy-item tidy-item--${one.kind}`,
    "data-part": "", "data-suggestion": one.id }, [
    h("div", { key: "body", className: "tidy-body" }, [
      note("p", "What this suggestion does.", { key: "say", className: "tidy-say" }, one.sentence),
      !stale ? null : h("p", { key: "stale", className: "tidy-warn" }, "Out of date, it can only be rejected."),
      one.byCode !== true ? null : h("p", { key: "code", className: "dec-note" },
        "Done by AFClaude, without asking: none of your words are dropped."),
      ...dropped(one),
      one.globalNote === null || !props.several ? null : h("p", { key: "global", className: "tidy-warn" }, one.globalNote),
    ]),
    !props.may ? null : h("div", { key: "acts", className: "dec-buttons tidy-acts" }, props.done === true
      ? [h(Button, { label: "Undo", quiet: true, tip: "Takes the approval back: the entries read as before. For a week.",
        onClick: () => actions.tidyUndo(project, one.id) })]
      : [stale ? null : h(Button, { key: "yes", label: "Approve",
        tip: "Does it now, without waiting for the others. It can be undone for a week.",
        onClick: () => decide(true) }),
      h(Button, { key: "no", label: "Reject", quiet: true, tip: "Says no. The entries stay as they are.",
        onClick: () => decide(false) })]),
    h(Fold, { key: "full", label: "Whole text before and after",
      tip: "Every change, why, and the whole texts as they read now and after.", children: () => whole(one) }),
  ]);
}

/** The suggestions to be decided, one at a time or by kind, and what was approved. */
function Review(props: { readonly data: DecisionsData; readonly actions: DecisionsActions; readonly project: string;
  readonly may: boolean }) {
  const { data, actions, project, may } = props;
  const tidy = data.tidy?.[project] ?? NO_TIDY;
  const several = data.projects.length > 1;
  const [byKind, setByKind] = useState(false);
  const [at, setAt] = useState(0);
  const open = openOnes(tidy);
  const index = Math.max(0, Math.min(at, open.length - 1));
  const decided = tidy.done ?? tidy.suggestions.length - open.length;
  const all = tidy.total ?? tidy.suggestions.length;
  const top = useRef<HTMLDivElement>(null);
  // the next one starts at its top, once it is drawn
  const toStart = (to: () => Element | null) => setTimeout(() => to()?.scrollIntoView?.({ block: "start" }), 0);
  const toTop = () => toStart(() => top.current);
  const card = (one: Suggestion) =>
    h(Card, { key: one.id, one, actions, project, may, several, onDecided: (next) => toStart(() => next) });
  const choice = (label: string, on: boolean, tip: string, press: () => void) => h(Tooltip, { text: tip,
    control: true, children: h("button", { type: "button", className: "chip flow", "aria-pressed": on ? "true" : "false",
      onClick: press }, label) });
  return h("div", { className: "tidy-review" }, [
    h("div", { key: "progress", className: "tidy-progress" }, [
      note("span", "How far you are, and how much shorter the decisions got by what you approved. Leave any time: "
        + "it goes on here at the next open one.", {}, `${decided} of ${all} decided, `
        + `${open.length} waiting, ${count(savedBy(tidy))} characters saved`),
      h("span", { className: "tidy-bar", "aria-hidden": "true" }, h("i", {
        style: `--share:${Math.round(decided / Math.max(1, all) * 100)}%` })),
    ]),
    h("div", { key: "views", className: "tidy-views", role: "group", "data-one": true, "aria-label": "How to look" }, [
      choice("One at a time", !byKind, "Shows the next open suggestion alone. Best on a phone.", () => setByKind(false)),
      choice("All by kind", byKind, "Shows every open suggestion, grouped by what it does.", () => setByKind(true)),
    ]),
    byKind ? TIDY_KINDS.map((kind) => {
      const own = open.filter((one) => one.kind === kind);
      return own.length === 0 ? null : h("section", { key: kind, className: "tidy-group" }, [
        h("h3", { className: "tidy-group-head" }, h(Kind, { kind, count: own.length })),
        ...own.map(card)]);
    }) : h("div", { key: "one", className: "tidy-one", ref: top }, [
      open.length < 2 ? null : h("div", { key: "nav", className: "tidy-nav" }, [
        h(Button, { label: "Previous", quiet: true, tip: "Goes back one, without deciding anything.",
          onClick: () => { setAt(Math.max(0, index - 1)); toTop(); } }),
        note("span", "Which of the open ones you look at.", {}, `${index + 1} of ${open.length}`),
        h(Button, { label: "Next", quiet: true, tip: "Skips this one for now; it stays open.",
          onClick: () => { setAt(Math.min(open.length - 1, index + 1)); toTop(); } }),
      ]),
      open.length === 0 ? null
        : h(Card, { key: open[index]!.id, one: open[index]!, actions, project, may, several, onDecided: toTop }),
    ]),
  ]);
}

/** Approved suggestions of the last week, with their way back. */
function Approved(props: { readonly data: DecisionsData; readonly actions: DecisionsActions; readonly project: string;
  readonly may: boolean }) {
  const ones = approvedOnes(props.data.tidy?.[props.project] ?? NO_TIDY, props.data.now);
  if (ones.length === 0 || !props.may) return null;
  return h(Fold, { label: `Approved lately (${ones.length}), with Undo`,
    tip: ones.some((one) => one.byCode === true) ? "What was approved in the last week. Each can be taken back."
      : "What you approved in the last week. Each can be taken back.",
    children: () => ones.map((one) => h(Card, { key: one.id, one, actions: props.actions, project: props.project,
      may: props.may, several: props.data.projects.length > 1, done: true })) });
}

/** The state of tidying one project, above its decisions. Suggestions that wait stand open there (D-716). */
export function TidyPanel(props: { readonly data: DecisionsData; readonly actions: DecisionsActions;
  readonly project: string; readonly may: boolean }) {
  const { data, actions, project, may } = props;
  const tidy = data.tidy?.[project] ?? NO_TIDY;
  const state = tidyState(tidy);
  const open = openOnes(tidy).length;
  const start = (label: string) => !may ? null : h(Button, { key: "start", label,
    tip: "Claude reads these decisions and suggests what can go, be merged or be shortened. Nothing changes "
      + "until you approve it, one by one.", onClick: () => actions.tidyStart(project) });
  const when = lastDecided(tidy);
  const line = state === "reading"
    ? note("span", "Claude reads in the background. The suggestions wait here when it is done.", {},
      `Claude is reading: ${tidy.run!.doing}. You can leave this page.`)
    : state === "waiting"
      ? h("span", null, may ? `${suggestions(open)} wait for you.` : `${suggestions(open)} wait for someone who may write here.`)
      : state === "done"
        ? h("span", null, `All decided${when === null ? "" : ` on ${formatFull(when, data.timeZone)}`}: `
          + `${count(savedBy(tidy))} characters saved.`)
        : may ? note("span", say`${kw("tidyUp", "Tidying up")} makes room: old, double and long entries.`, {},
          "Nothing is being tidied.") : h("span", null, "Nothing is being tidied.");
  return h("div", { className: "tidy-panel" }, [
    h("div", { key: "state", className: `tidy-state tidy-state--${state}`, role: "status" }, [
      line,
      state === "idle" ? start("Tidy up") : state === "done" ? start("Tidy up again") : null,
    ]),
    may && state === "waiting"
      ? h(Review, { key: "review", data, actions, project, may }) : null,
    h(Approved, { key: "approved", data, actions, project, may }),
  ]);
}

function TidyOffer(props: { readonly offer: Offer;
  /** "of Garden planner", or "for all projects". */
  readonly whose: string;
  readonly onAnswer: (start: boolean) => void }) {
  const { offer } = props;
  const why = offer.occasion === "limit"
    ? `The decisions ${props.whose} have grown so much that Claude no longer gets all your exact words at a start.`
    : `It has been a while since the last tidy-up, and the decisions ${props.whose} have grown by `
      + `${offer.grown ?? 0}% since.`;
  return h(Dialog, { title: "Tidy up your decisions?", onClose: () => props.onAnswer(false), children: [
    h("p", { key: "why" }, why),
    h("p", { key: "what" }, "Claude reads them and suggests what can go, be merged or be shortened. Nothing changes "
      + "without your approval."),
    h("div", { key: "buttons", className: "dec-buttons" }, [
      h(Button, { label: "Start", tip: "Starts the reading now. You can leave; the suggestions wait in Decisions.",
        onClick: () => props.onAnswer(true) }),
      h(Button, { label: "Not now", quiet: true, tip: "Puts it away. Tidy up stays on the page for later.",
        onClick: () => props.onAnswer(false) }),
    ]),
  ] });
}

/** The popup that offers a tidy-up (D-711), on whatever page is open: one, once after the page has loaded, and
 * never onto typing, another dialog or the hint guide (it waits). When it comes is the server's job
 * (tidyModel.ts). */
export function TidyOfferPopup(props: { readonly data: DecisionsData;
  /** Loaded, and not at sign-in or set-up. */
  readonly ready: boolean;
  readonly onAnswer: (project: string, start: boolean) => void }) {
  const { data } = props;
  // a second one that is due waits for the next time the page is loaded
  const [answered, setAnswered] = useState(false);
  const offer = !props.ready || answered ? undefined
    : data.offers?.find((one) => mayAdd(data, one.project === FOR_ALL ? null : one.project));
  const calm = useCalmMoment(offer?.project ?? null);
  if (offer === undefined || calm === null) return null;
  const project = projectOf(data, offer.project === FOR_ALL ? null : offer.project);
  const whose = project === null ? "for all projects" : `of ${project.name}`;
  return h(TidyOffer, { offer, whose, onAnswer: (start: boolean) => {
    setAnswered(true);
    props.onAnswer(offer.project, start);
  } });
}
