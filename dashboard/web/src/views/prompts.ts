// The Prompts page (under Settings, owner only; 16_pages.md "Prompts"): every text AFClaude gives to Claude.
// First the moments of a run as blocks in their order; a moment opens into its texts, a text opens under them
// to read, change and get back to the default (D-111, D-169, D-193, D-197). Choosing a project fills its
// values into the text itself.
import { Fragment, h, type ComponentChildren } from "preact";
import { useState } from "preact/hooks";
import { Tooltip } from "../components/tooltip.ts";
import { litClass, litMark } from "../components/marked.ts";
import { formatFull } from "../format.ts";
import { GLOSSARY, join, kw, say, type KeywordId, type Text } from "../glossary.ts";
import { note } from "./explain.ts";
import { themed } from "./parts.ts";
import { Block, Blocks, Chip, PageHead } from "./shapes.ts";
import { changed, check, filled, grouped, lineDiff, parts, sent, variableOf, type Check, type Prompt,
  type PromptProject, type Variable } from "./promptsModel.ts";

export type PromptsData =
  | { readonly load: "loading" }
  | { readonly load: "failed" }
  | { readonly load: "ok"; readonly prompts: readonly Prompt[];
    readonly variables: Readonly<Record<string, Variable>>; readonly projects: readonly PromptProject[];
    /** A manager's or editor's page: their projects' values, nothing to change. */
    readonly readOnly?: boolean;
    /** The last change was refused or did not arrive. */
    readonly problem: { readonly key: string; readonly text: string } | null;
    readonly done: { readonly key: string; readonly what: string } | null };

export interface PromptsActions {
  /** False: not saved, `problem` says why. */
  save(key: string, body: string): Promise<boolean>;
  reset(key: string): Promise<boolean>;
  undo(): void;
  dismiss(): void;
  reload(): void;
}

const MARKED: readonly KeywordId[] = ["run", "session"];

/** A sentence that comes with the data, its words that have an explanation of their own marked (D-465). */
function marked(text: string, ids: readonly KeywordId[] = MARKED): Text {
  const [id, ...rest] = ids;
  if (id === undefined) return text;
  // the longer forms first, so that "next run" is marked whole
  const forms = [...GLOSSARY[id].forms].sort((a, b) => b.length - a.length).join("|");
  const found = new RegExp(`(?<![\\w{-])(${forms})(?![\\w}-])`, "i").exec(text);
  if (found === null) return marked(text, rest);
  return join([marked(text.slice(0, found.index), rest), [kw(id, found[0])],
    marked(text.slice(found.index + found[0].length), rest)], "");
}

type Loaded = Extract<PromptsData, { load: "ok" }>;

function Press(props: { readonly label: string; readonly tip: Text; readonly disabled?: boolean;
  readonly className?: string; readonly onClick: () => void; readonly spot?: string }) {
  return h(Tooltip, {
    text: props.tip,
    control: true,
    children: h("button", {
      type: "button",
      className: props.className ?? "button button--quiet",
      disabled: props.disabled === true,
      "data-spot": props.spot,
      onClick: props.onClick,
    }, props.label),
  });
}

/** A placeholder's hint: what stands there, who fills it, and an example. */
export const placeholderTip = (variable: Variable, own: boolean): Text => join([marked(`${variable.what}. ${
  own ? "Each project's settings say what goes here." : "AFClaude fills it in when it sends the text."
}`, ["run", "session", "review", "taskManager", "phase"]),
// quoted and unmarked: what stands in the example is not a term of the page
[`For example: “${variable.example ?? variable.sample}”`]], " ");

/** A placeholder as a marked word, saying what is filled in. */
function Mark(props: { readonly name: string; readonly prompt: Prompt;
  readonly variables: Readonly<Record<string, Variable>> }) {
  const { name } = props;
  const variable = variableOf(props.variables, name, props.prompt.key);
  const own = props.prompt.project.includes(name);
  const tip = variable === undefined ? "A placeholder AFClaude does not know." : placeholderTip(variable, own);
  return note("span", tip, { className: `pr-var${own ? " pr-var--own" : ""}` }, `{${name}}`, true);
}

function Template(props: { readonly body: string; readonly prompt: Prompt;
  readonly variables: Readonly<Record<string, Variable>> }) {
  const found = parts(props.body) ?? [{ text: props.body }];
  return h(Fragment, null, found.map((part, at) => "name" in part
    ? h(Mark, { key: at, name: part.name, prompt: props.prompt, variables: props.variables }) : part.text));
}

const SIGNS = { same: " ", added: "+", removed: "−" } as const;
const LINE_TIPS = { same: "A line that is as in the default.", added: "A line you added.",
  removed: "A line of the default that you took out." } as const;

function Diff(props: { readonly before: string; readonly after: string }) {
  return h("ol", { className: "pr-diff", "aria-label": "What differs from the default" },
    lineDiff(props.before, props.after).map((line, at) => h("li", { key: at, className: `pr-line pr-line--${line.kind}` },
      note("div", LINE_TIPS[line.kind], {}, [
        h("span", { className: "pr-sign", "aria-hidden": "true" }, SIGNS[line.kind]),
        h("span", { className: "unseen" }, line.kind === "same" ? "" : `${line.kind}: `),
        // a template's doubled braces are single ones in what Claude gets
        h("span", { className: "pr-line-text" }, line.text.replace(/\{\{|\}\}/g, (two) => two[0]!)),
      ]))));
}

/** What the edit box has wrong, before anything is sent. */
function Warnings(props: { readonly found: Check }) {
  const { found } = props;
  const names = (list: readonly string[]): string => list.map((name) => `{${name}}`).join(", ");
  const lines = [
    found.unbalanced ? "A curly bracket stands alone. Write it twice to mean the bracket itself." : null,
    found.missing.length === 0 ? null
      : `${names(found.missing)} is gone: Claude would not be told this. Put it back to save.`,
    found.unknown.length === 0 ? null
      : `${names(found.unknown)} does not exist: nothing would fill it. Take it out to save.`,
  ].filter((line) => line !== null);
  return h("div", { className: "pr-warnings", role: "status" }, lines.map((line) => note("p",
    "A text is only saved with exactly its own placeholders, so that nothing is sent with a hole in it.",
    { key: line, className: "pr-warn" }, line)));
}

/** The lines that held a placeholder which the edit has lost, with it as a red patch where it stood. */
function Gone(props: { readonly prompt: Prompt; readonly names: readonly string[] }) {
  const lines = sent(props.prompt).split("\n")
    .filter((line) => props.names.some((name) => line.includes(`{${name}}`)));
  if (lines.length === 0) return null;
  return note("div", "Where it stood: put it back there, or anywhere in the text.", { className: "pr-gone" },
    lines.map((line, at) => h("p", { key: at }, (parts(line) ?? [{ text: line }]).map((part, index) =>
      !("name" in part) ? part.text : h("span", { key: index,
        className: props.names.includes(part.name) ? "pr-var pr-var--gone" : "pr-var" }, `{${part.name}}`)))));
}

function Problem(props: { readonly data: Loaded; readonly prompt: Prompt }) {
  const { data, prompt } = props;
  return data.problem?.key !== prompt.key ? null : h("div", { className: "pr-failed", role: "alert" },
    h("span", {}, data.problem.text));
}

function Editor(props: { readonly prompt: Prompt; readonly data: Loaded; readonly actions: PromptsActions;
  readonly draft: string; readonly setDraft: (draft: string | null) => void }) {
  const { prompt, data, actions, draft, setDraft } = props;
  const found = check(prompt, draft);
  const [busy, setBusy] = useState(false);
  const save = async (): Promise<void> => {
    setBusy(true);
    const saved = await actions.save(prompt.key, draft);
    setBusy(false);
    if (saved) setDraft(null);
  };
  return h("div", { className: "pr-editor" }, [
    h(Tooltip, { text: "The text Claude gets. Words in curly brackets are filled in when it is sent.", control: true,
      children: h("textarea", { className: "pr-box", "aria-label": `Text of ${prompt.name}`, value: draft,
        rows: Math.max(8, draft.split("\n").length + 3),
        onInput: (event: Event) => setDraft((event.target as HTMLTextAreaElement).value) }) }),
    h(Warnings, { found }),
    h(Gone, { prompt, names: found.missing }),
    found.missing.length === 0 ? null : h("div", { className: "actions" }, found.missing.map((name) => h(Press, {
      key: name, label: `Put {${name}} back`, className: "link-button",
      tip: "Adds it on a new line at the end; move it where you want it.",
      onClick: () => setDraft(`${draft.replace(/\n$/, "")}\n{${name}}`) }))),
    // "try again" is no help while Save is off: the warnings above say what to do first
    found.fits ? h(Problem, { data, prompt }) : null,
    h("div", { className: "actions" }, [
      h(Press, { label: busy ? "Saving…" : "Save", spot: "save", className: "button",
        disabled: busy || !found.fits || draft === sent(prompt),
        tip: !found.fits ? "Not yet: the placeholders do not fit, see above."
          : draft === sent(prompt) ? "Nothing is changed yet."
            : say`Claude gets your text from the next ${kw("run", "next run")} on. You can undo it.`,
        onClick: () => void save() }),
      h(Press, { label: "Cancel", tip: "Drops what you typed; the text stays as it was.",
        onClick: () => {
          actions.dismiss();
          setDraft(null);
        } }),
    ]),
  ]);
}

/** Back to the default, only after it is said what that does. */
function Reset(props: { readonly prompt: Prompt; readonly label: string; readonly tip: string;
  readonly actions: PromptsActions }) {
  const [asked, setAsked] = useState(false);
  if (!asked) return h(Press, { label: props.label, tip: props.tip, onClick: () => setAsked(true) });
  return h("div", { key: "confirm", className: "pr-confirm", "data-part": "", role: "group", "aria-label": "Confirm going back" }, [
    h("p", { className: "pr-warn" },
      "Your text is dropped and Claude gets the default again. You can undo it."),
    h("div", { className: "actions" }, [
      h(Press, { label: "Yes, use the default", className: "button", tip: "Drops your text. Undo brings it back.",
        onClick: () => {
          setAsked(false);
          void props.actions.reset(props.prompt.key);
        } }),
      h(Press, { label: "Keep mine", tip: "Changes nothing.", onClick: () => setAsked(false) }),
    ]),
  ]);
}

function Newer(props: { readonly prompt: Prompt; readonly data: Loaded; readonly actions: PromptsActions }) {
  const { prompt, data, actions } = props;
  return h("section", { className: "pr-newer" }, [
    h("h3", null, h(Chip, { tone: "warn", tip: "An update changed the text AFClaude comes with after you wrote yours.",
      children: "Newer default" })),
    note("p", "Nothing is taken over by itself.", { className: "pr-muted" },
      prompt.override?.fits === false
        ? "Your text no longer fits, so AFClaude cannot send it until you change it. This is the new default:"
        : "Claude still gets your text. This is the new default:"),
    h("div", { className: "pr-text pr-text--default" },
      h(Template, { body: prompt.text, prompt, variables: data.variables })),
    h("div", { className: "actions" }, [
      h(Press, { label: "Keep my text", className: "button", tip: "Your text stays, and this note goes away.",
        onClick: () => void actions.save(prompt.key, sent(prompt)) }),
      h(Reset, { prompt, actions, label: "Take the new default", tip: "Asks first, then drops your text." }),
    ]),
  ]);
}

/** The text with the chosen project's values flowed into their places; without one, the placeholders. */
function Body(props: { readonly prompt: Prompt; readonly data: Loaded; readonly project: PromptProject | null }) {
  const { prompt, data, project } = props;
  if (project === null) {
    return note("div", "The text as it stands. The patches are filled in when it is sent.", { className: "pr-text" },
      h(Template, { body: sent(prompt), prompt, variables: data.variables }));
  }
  return note("div", "What would be sent for that project. The patches are filled in; those of the moment are examples.",
    themed("pr-text pr-filled", project), filled(prompt, data.variables, project).map((part, at) =>
      "name" in part ? note("span", marked(`Filled in here: ${variableOf(data.variables, part.name, prompt.key)?.what ?? part.name}.`),
        { key: `${project.id} ${at}`, className: `pr-var pr-value${prompt.project.includes(part.name) ? " pr-var--own" : ""}` },
        part.value, true) : part.text));
}

/** One button per project, in its colour: pressed, its values are filled in; pressed again, out. */
function Projects(props: { readonly data: Loaded; readonly chosen: string | null;
  readonly onChoose: (id: string | null) => void }) {
  return h("div", { className: "chips pr-projects", role: "group", "data-one": true, "aria-label": "Which project's values" },
    props.data.projects.map((item) => h(Tooltip, { key: item.id, control: true,
      text: `Fills the text with what ${item.name} has set. Press again for the placeholders.`,
      children: h("button", { type: "button", "aria-pressed": item.id === props.chosen,
        ...themed(`chip flow${litClass(item)}`, item),
        onClick: () => props.onChoose(item.id === props.chosen ? null : item.id) },
        [item.name, litMark(item)]) })));
}

function Opened(props: { readonly prompt: Prompt; readonly data: Loaded; readonly actions: PromptsActions;
  readonly draft: string | null; readonly setDraft: (draft: string | null) => void }) {
  const { prompt, data, actions, draft, setDraft } = props;
  const { override } = prompt;
  const [chosen, setChosen] = useState<string | null>(null);
  const project = data.projects.find((item) => item.id === chosen) ?? null;
  return h("article", { className: "pr-one", "data-prompt": prompt.key, "aria-label": prompt.name }, [
    h("h2", null, note("span", marked(prompt.what), {}, prompt.name)),
    // its line has its room already, so that nothing moves when "Saved" and "Undo" arrive
    h("div", { className: "pr-status" }, [
      override === null ? null : note("span", `You changed it on ${formatFull(override.updatedAt, "UTC")}.`,
        { className: "pr-yours" }, "Changed by you"),
      data.done?.key !== prompt.key ? null : h("span", { role: "status", "data-part": "" }, [
        note("span", "Your change is in force.", {}, data.done.what),
        data.done.what === "Undone" ? null : h(Press, { label: "Undo", className: "link-button",
          tip: "Takes it back: the text is as before.", onClick: actions.undo }),
      ]),
    ]),
    override?.defaultChanged === true && draft === null ? h(Newer, { prompt, data, actions }) : null,
    draft !== null ? h(Editor, { prompt, data, actions, draft, setDraft }) : h(Fragment, null, [
      h(Projects, { data, chosen, onChoose: setChosen }),
      prompt.replaced !== true ? null : note("p",
        "Claude gets the owner's words in place of this text. Only the owner can read and change them.",
        { className: "pr-muted" }, "The owner has changed this text. You see AFClaude's own."),
      h(Body, { prompt, data, project }),
      data.readOnly === true ? null : h("div", { className: "actions" }, [
        h(Press, { label: "Edit", className: "button", tip: "Change the words Claude gets. Nothing counts until you save.",
          onClick: () => {
            actions.dismiss();
            setDraft(sent(prompt));
          } }),
        override === null || override.defaultChanged ? null : h(Reset, { prompt, actions, label: "Back to default",
          tip: "Gets AFClaude's own text back. Asks first." }),
      ]),
      h(Problem, { data, prompt }),
    ]),
    override === null || draft !== null ? null : h("details", { className: "pr-fold", open: true }, [
      h("summary", null, h(Tooltip, { text: "Your text next to the default, line by line. Press to show or hide.",
        children: h("span", null, "What you changed") })),
      h(Diff, { before: prompt.text, after: override.body }),
    ]),
    h("details", { className: "pr-fold" }, [
      h("summary", null, h(Tooltip, { text: say`The kinds of ${kw("session", "session")} that are given this text. Press to open.`,
        children: h("span", null, "Who gets it") })),
      h("ul", { className: "pr-uses" }, prompt.usedBy.map((use) => h("li", { key: use }, h("span", {}, use)))),
    ]),
  ]);
}

/** From this many texts on, they can't all be seen and a search is worth its room. */
const SEARCH_FROM = 20;

const changedCount = (prompts: readonly Prompt[]): number => prompts.filter(changed).length;

export function PromptsPage(props: { readonly data: PromptsData; readonly actions: PromptsActions;
  /** The prompt shown at first, only the moments without one. */
  readonly open?: string }) {
  const { data, actions } = props;
  const loaded = data.load === "ok" ? data.prompts : [];
  const [open, setOpen] = useState<string | null>(props.open ?? null);
  const [moment, setMoment] = useState<string | null>(
    () => loaded.find((item) => item.key === props.open)?.moment ?? null);
  const [search, setSearch] = useState("");
  // kept per text: closing one, or a look at another, loses nothing typed
  const [drafts, setDrafts] = useState<Readonly<Record<string, string>>>({});
  const page = (...children: ComponentChildren[]) => h("div", { className: "prompts" },
    [h(PageHead, { title: "Prompts" }), ...children]);
  if (data.load === "loading") return page(h("p", { className: "pr-muted", role: "status" }, "Loading…"));
  if (data.load === "failed") {
    return page(h("div", { className: "pr-failed", role: "alert" }, [
      note("p", "So that no old text passes for the one in use, nothing is shown.", {},
        "The texts could not be loaded. Is the server up?"),
      h(Press, { label: "Try again", tip: "Asks the server once more.", onClick: actions.reload }),
    ]));
  }
  const toggle = (id: string): void => {
    actions.dismiss();
    setOpen(null);
    setMoment(moment === id ? null : id);
  };
  const groups = grouped(data.prompts, search);
  return page(
    data.prompts.length < SEARCH_FROM ? null : h(Tooltip, { text: "Shows only the texts with these words in their name or in the text itself.",
      control: true, children: h("input", { type: "search", className: "pr-search", "aria-label": "Search the texts",
        placeholder: "Search", value: search,
        onInput: (event: Event) => setSearch((event.target as HTMLInputElement).value) }) }),
    groups.length > 0 ? null : note("p", "No name and no text has these words.", { className: "pr-muted", role: "status" },
      "Nothing found"),
    h(Blocks, { kind: "column", choice: true }, groups.flatMap((group) => {
      const count = changedCount(group.prompts);
      const shown = moment === group.id;
      const prompt = shown ? group.prompts.find((item) => item.key === open) : undefined;
      return [
        h(Block, { key: group.id, project: null, name: group.name, tip: marked(group.tip), open: shown,
          look: moment === null || shown ? "full" : "unchosen", onOpen: () => toggle(group.id),
          ...(count === 0 ? {} : { num: h("span", { className: "pr-count" }, `${count} changed`) }) }),
        !shown ? null : h("div", { key: `${group.id} open`, className: "pr-moment" }, [
          h("div", { className: "pr-texts" }, group.prompts.map((item) => h(Tooltip, { key: item.key, control: true,
            text: marked(`${item.what} ${data.readOnly === true ? "Press to read it." : "Press to read or change it."}`),
            children: h("button", { type: "button", className: "pr-pick flow", "data-spot": item.key, "aria-pressed": item.key === open,
              "aria-expanded": item.key === open ? "true" : "false",
              onClick: () => {
                actions.dismiss();
                setOpen(open === item.key ? null : item.key);
              } }, [
              h("span", { className: "pr-title" }, item.name),
              !changed(item) ? null : h("span", { className: item.override!.defaultChanged ? "chip chip--warn" : "chip chip--plain" },
                item.override!.defaultChanged ? "Newer default" : "Changed"),
            ]) }))),
          prompt === undefined ? null : h(Opened, { key: prompt.key, prompt, data, actions,
            draft: drafts[prompt.key] ?? null,
            setDraft: (draft: string | null) => setDrafts((all) => {
              const { [prompt.key]: _, ...rest } = all;
              return draft === null ? rest : { ...rest, [prompt.key]: draft };
            }) }),
        ]),
      ];
    })),
  );
}
