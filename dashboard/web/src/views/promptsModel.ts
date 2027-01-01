// What the Prompts page works on, shaped like the real thing (prompts.py, D-111/D-169/D-193/D-197): the
// defaults ship with the code, only the owner's edits are stored (prompt_overrides), a project only fills
// its variables. Grouping, search, the placeholder check and the line differences live here, without a view.

export type Moment = "start" | "go_on" | "end" | "messages" | "reviews" | "rules";

/** By when a text is used, in the order a run goes through them. */
export const MOMENTS: readonly { readonly id: Moment; readonly name: string; readonly tip: string }[] = [
  { id: "start", name: "Starting work", tip: "What Claude reads when AFClaude gets it going." },
  { id: "go_on", name: "Going on", tip: "What keeps Claude working after a stop." },
  { id: "end", name: "The end of a session", tip: "What makes sure nothing is lost when a session ends." },
  { id: "messages", name: "Messages from you", tip: "How what you write reaches Claude." },
  { id: "reviews", name: "Reviews", tip: "What Claude is asked when it looks back at its own work." },
  { id: "rules", name: "Rules", tip: "What Claude is told to keep to, whatever it is doing." },
];

export interface Override {
  readonly body: string;
  /** The default is no longer the one this edit was made against (base_sha256). */
  readonly defaultChanged: boolean;
  readonly updatedAt: string;
  /** False: it no longer has the text's placeholders, so AFClaude sends nothing. */
  readonly fits?: boolean;
}

export interface Prompt {
  /** prompt_overrides.name without ".md": the key, never shown as the name. */
  readonly key: string;
  readonly moment: Moment;
  readonly name: string;
  readonly what: string;
  /** Placeholders AFClaude fills when it sends, and those a project's settings fill (D-197). */
  readonly system: readonly string[];
  readonly project: readonly string[];
  /** The kinds of session that get it. */
  readonly usedBy: readonly string[];
  readonly text: string;
  readonly override: Override | null;
  /** For a reader who is not the owner: the owner's words are in use and not shown. */
  readonly replaced?: boolean;
}

export interface Variable {
  /** What fills it, in words. */
  readonly what: string;
  /** For a system one, an example of what it may be; for a project one, the value without the project's own. */
  readonly sample: string;
  /** An example where `sample` is not one: a project's value. */
  readonly example?: string;
  /** The prompts in which the name stands for something else, by their key. */
  readonly in?: Readonly<Record<string, Variable>>;
}

/** What `{name}` stands for in the prompt `key`. */
export const variableOf = (variables: Readonly<Record<string, Variable>>, name: string,
  key: string): Variable | undefined => variables[name]?.in?.[key] ?? variables[name];

export interface PromptProject {
  /** Highlighted on Priority (D-503): it looks leaky wherever it is shown. */
  readonly highlighted?: boolean;
  readonly id: string;
  readonly name: string;
  readonly color: string;
  readonly values: Readonly<Record<string, string>>;
}

/** What Claude is sent: your edit if there is one, else the default. */
export const sent = (prompt: Prompt): string => prompt.override?.body ?? prompt.text;
export const changed = (prompt: Prompt): boolean => prompt.override !== null;

/** The moments that have a prompt matching every word of the search, over names, lines and texts. */
export function grouped(prompts: readonly Prompt[], search: string) {
  const words = search.toLowerCase().split(/\s+/).filter((word) => word !== "");
  const matching = prompts.filter((prompt) => {
    const all = `${prompt.name}\n${prompt.what}\n${sent(prompt)}`.toLowerCase();
    return words.every((word) => all.includes(word));
  });
  return MOMENTS.map((moment) => ({ ...moment, prompts: matching.filter((prompt) => prompt.moment === moment.id) }))
    .filter((group) => group.prompts.length > 0);
}

export type Part = { readonly text: string } | { readonly name: string };

/** A template read as Python's str.format does: "{name}" is a placeholder, "{{" and "}}" are braces.
 * Null when a brace is left alone, which the server refuses. */
export function parts(template: string): readonly Part[] | null {
  const found: Part[] = [];
  let plain = "";
  const token = /\{\{|\}\}|\{([^{}]*)\}|[{}]|[^{}]+/g;
  for (const [whole, name] of template.matchAll(token)) {
    if (whole === "{{") plain += "{";
    else if (whole === "}}") plain += "}";
    else if (name !== undefined) {
      if (plain !== "") found.push({ text: plain });
      plain = "";
      found.push({ name: name.split(/[.[:!]/)[0]! });
    } else if (whole === "{" || whole === "}") return null;
    else plain += whole;
  }
  if (plain !== "") found.push({ text: plain });
  return found;
}

export interface Check {
  readonly unbalanced: boolean;
  readonly missing: readonly string[];
  readonly unknown: readonly string[];
  /** Nothing to complain about: it may be saved. */
  readonly fits: boolean;
}

/** An edit must have exactly its prompt's placeholders (prompt.set refuses anything else). */
export function check(prompt: Prompt, body: string): Check {
  const found = parts(body);
  if (found === null) return { unbalanced: true, missing: [], unknown: [], fits: false };
  const have = new Set(found.flatMap((part) => "name" in part ? [part.name] : []));
  const want = [...prompt.system, ...prompt.project];
  const missing = want.filter((name) => !have.has(name));
  const unknown = [...have].filter((name) => !want.includes(name));
  return { unbalanced: false, missing, unknown, fits: missing.length === 0 && unknown.length === 0 };
}

export interface Line {
  readonly kind: "same" | "added" | "removed";
  readonly text: string;
}

/** Line by line, from `before` to `after` (longest common run of lines; texts are short). */
export function lineDiff(before: string, after: string): readonly Line[] {
  const a = before.replace(/\n$/, "").split("\n");
  const b = after.replace(/\n$/, "").split("\n");
  // common[i][j]: how many lines a from i and b from j have in common
  const common = Array.from({ length: a.length + 1 }, () => new Array<number>(b.length + 1).fill(0));
  for (let i = a.length - 1; i >= 0; i--) {
    for (let j = b.length - 1; j >= 0; j--) {
      common[i]![j] = a[i] === b[j] ? common[i + 1]![j + 1]! + 1 : Math.max(common[i + 1]![j]!, common[i]![j + 1]!);
    }
  }
  const lines: Line[] = [];
  let i = 0;
  let j = 0;
  while (i < a.length || j < b.length) {
    if (i < a.length && j < b.length && a[i] === b[j]) {
      lines.push({ kind: "same", text: a[i]! });
      i++;
      j++;
    } else if (i < a.length && (j >= b.length || common[i + 1]![j]! >= common[i]![j + 1]!)) {
      lines.push({ kind: "removed", text: a[i++]! });
    } else lines.push({ kind: "added", text: b[j++]! });
  }
  return lines;
}

export type Filled = { readonly text: string } | { readonly name: string; readonly value: string };

/** The text with its values in, as prompts.render fills it: a project's own value or the declared one; a
 * system one gets an example. A line that is only an empty value leaves no line. */
export function filled(prompt: Prompt, variables: Readonly<Record<string, Variable>>,
  project: PromptProject): readonly Filled[] {
  const value = (name: string): string => (prompt.project.includes(name) ? project.values[name] : undefined)
    ?? variableOf(variables, name, prompt.key)?.sample ?? `{${name}}`;
  const body = sent(prompt).split("\n")
    .filter((line) => {
      const alone = /^\{([a-z_]+)\}$/.exec(line);
      return alone === null || value(alone[1]!) !== "";
    }).join("\n");
  return (parts(body) ?? [{ text: body }]).map((part) => "name" in part
    ? { name: part.name, value: value(part.name) } : part);
}
