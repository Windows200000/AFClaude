// Just enough of the CSS cascade to say which elements styles.css draws a box for, so that "no box inside
// a box" (D-442) is checked against the style sheet and not against a list of class names. Only tests
// import it. It throws on a selector it can't judge.

export interface Styled {
  readonly tag: string;
  readonly attributes: Readonly<Record<string, string>>;
  readonly children: readonly (Styled | string)[];
  readonly parent: Styled | null;
}

export interface Rule {
  readonly selector: string;
  /** "" for a rule that always applies, else the media query around it. */
  readonly media: string;
  readonly declarations: readonly (readonly [string, string])[];
}

/** The same text gives the same answer: worked out once (every element asks about every rule). */
function once<T>(work: (text: string) => T): (text: string) => T {
  const known = new Map<string, T>();
  return (text) => {
    if (!known.has(text)) known.set(text, work(text));
    return known.get(text) as T;
  };
}

export const cssRules: (css: string) => readonly Rule[] = once(readRules);

function readRules(css: string): Rule[] {
  const rules: Rule[] = [];
  const stack: string[] = [];
  let text = "";
  for (const char of css.replace(/\/\*[\s\S]*?\*\//g, "")) {
    if (char === "{") {
      stack.push(text.trim());
      text = "";
    } else if (char === "}") {
      const head = stack.pop() ?? "";
      const media = stack.find((outer) => outer.startsWith("@media")) ?? "";
      if (!head.startsWith("@") && !stack.some((outer) => outer.startsWith("@keyframes"))) {
        const declarations = text.split(";").flatMap((part) => {
          const at = part.indexOf(":");
          return at < 0 ? [] : [[part.slice(0, at).trim(), part.slice(at + 1).trim()] as const];
        });
        // not at a comma inside :is()
        for (const selector of head.split(/,(?![^(]*\))/)) rules.push({ selector: selector.trim(), media, declarations });
      }
      text = "";
    } else {
      text += char;
    }
  }
  return rules;
}

/** Looks a press or the pointer gives, and parts that are no element: no box of the page as it lies there. */
const PASSING = /:(hover|focus|focus-visible|active|disabled|read-only|empty)\b|::(before|after|backdrop|placeholder|-(webkit|moz)-)/;
const passing = once((selector) => PASSING.test(selector));

function siblings(element: Styled): Styled[] {
  return (element.parent?.children ?? []).filter((child): child is Styled => typeof child !== "string");
}

const simple = once((selector) => {
  const parts = selector.match(/\*|^[a-z][a-z0-9]*|\.[\w-]+|\[[^\]]+\]|:[\w-]+(\([^)]*\))?/g) ?? [];
  if (parts.join("") !== selector) throw new Error(`the box check can't judge "${selector}"`);
  return parts;
});

function compound(element: Styled, selector: string): boolean {
  return simple(selector).every((part) => {
    if (part === "*") return true;
    if (part.startsWith(".")) return (element.attributes["class"] ?? "").split(" ").includes(part.slice(1));
    if (part.startsWith("[")) {
      const [name = "", value] = part.slice(1, -1).split("=");
      return value === undefined ? name in element.attributes
        : element.attributes[name] === value.replace(/"/g, "");
    }
    if (part === ":root") return element.tag === "html";
    if (part === ":first-child") return siblings(element)[0] === element;
    if (part === ":last-child") return siblings(element).at(-1) === element;
    const either = /^:(?:is|where)\(([\s\S]*)\)$/.exec(part)?.[1];
    if (either !== undefined) return either.split(",").some((one) => compound(element, one.trim()));
    const not = /^:not\((.*)\)$/.exec(part)?.[1];
    if (not !== undefined) return !compound(element, not);
    if (part.startsWith(":")) throw new Error(`the box check can't judge "${selector}"`);
    return element.tag === part;
  });
}

function matches(element: Styled, parts: readonly string[]): boolean {
  const last = parts.at(-1) ?? "";
  if (!compound(element, last)) return false;
  if (parts.length === 1) return true;
  const combinator = parts.at(-2) ?? " ";
  const rest = parts.slice(0, -2);
  if (combinator === ">") return element.parent !== null && matches(element.parent, rest);
  if (combinator === "+" || combinator === "~") {
    const before = siblings(element).slice(0, siblings(element).indexOf(element));
    return (combinator === "+" ? before.slice(-1) : before).some((other) => matches(other, rest));
  }
  for (let at = element.parent; at !== null; at = at.parent) {
    if (matches(at, parts.slice(0, -1).slice(0, -1))) return true;
  }
  return false;
}

/** Selector to [compound, combinator, compound, ...]. */
const split = once((selector: string): string[] => {
  // a space inside :is() is no combinator
  const tokens = selector.replace(/\s*([>+~])(?![^[(]*[\])])\s*/g, " $1 ").trim()
    .match(/(?:[^\s(]|\((?:[^()]|\([^()]*\))*\))+/g) ?? [];
  const parts: string[] = [];
  for (const token of tokens) {
    const combinator = token === ">" || token === "+" || token === "~";
    if (!combinator && parts.length > 0 && ![" ", ">", "+", "~"].includes(parts.at(-1) ?? "")) parts.push(" ");
    parts.push(token);
  }
  return parts;
});

const weight = once((selector: string): number =>
  100 * (selector.match(/\.[\w-]+|\[[^\]]+\]|(?<!:):(?!not\b)[\w-]+/g)?.length ?? 0)
  + (selector.match(/(^|[\s>+~])[a-z]/g)?.length ?? 0));

const unseen = (value: string): boolean => /^(none|transparent|0|inherit|initial|unset)\b/.test(value);

/** All that `drawsBox` reads: a rule without one of these can't change its answer. */
const DRAWS = ["background", "background-color", "border", "border-color", "box-shadow"];
const prepared = new WeakMap<readonly Rule[], Map<string, readonly Rule[]>>();

/** The rules that can draw a box under these media queries, the weaker first: worked out once, as every
 * element of every page asks. */
function drawing(rules: readonly Rule[], media: readonly string[]): readonly Rule[] {
  const known = prepared.get(rules) ?? new Map<string, readonly Rule[]>();
  prepared.set(rules, known);
  const key = media.join("\n");
  const list = known.get(key) ?? rules.filter((rule) => (rule.media === "" || media.includes(rule.media))
    && !passing(rule.selector) && rule.declarations.some(([name]) => DRAWS.includes(name)))
    .sort((one, other) => weight(one.selector) - weight(other.selector));
  known.set(key, list);
  return list;
}

/** Whether the style sheet draws a box for it under these media queries: a filled background, a border all
 * round or a shadow. A line at one side is no box. */
export function drawsBox(element: Styled, rules: readonly Rule[], media: readonly string[] = []): boolean {
  const applying = drawing(rules, media).filter((rule) => matches(element, split(rule.selector)));
  let fill = false;
  let border = false;
  let coloured = true;
  let shadow = false;
  for (const [name, value] of applying.flatMap((rule) => rule.declarations)) {
    if (name === "background" || name === "background-color") fill = !unseen(value);
    if (name === "border") [border, coloured] = [!unseen(value), !value.includes("transparent")];
    if (name === "border-color") coloured = !unseen(value);
    if (name === "box-shadow") shadow = !unseen(value);
  }
  return fill || (border && coloured) || shadow;
}
