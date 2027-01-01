// A document as the server rendered it, as elements (docs/phase6c_plan.md §4.4; dashboard/markdown.py tree()):
// built one by one from data, so no string is ever taken as HTML. Only the tags below are made, and a link only
// with an address of the web, of mail, or of another document of the list ("#doc-<id>").
import { h, type ComponentChildren } from "preact";

export type DocPart = string | {
  readonly tag: string;
  readonly children: readonly DocPart[];
  readonly href: string | null;
  readonly start: number | null;
};

export const DOC_LINK = "#doc-";
const TAGS: ReadonlySet<string> = new Set(["a", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em",
  "s", "code", "pre", "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td"]);
const WIDE: ReadonlySet<string> = new Set(["table", "pre"]);   // scroll sideways inside the page
const OUTSIDE = /^(https?:|mailto:)/i;

export function documentParts(parts: readonly DocPart[]): ComponentChildren[] {
  return parts.map((part, index) => {
    if (typeof part === "string") return part;
    const children = documentParts(part.children);
    if (!TAGS.has(part.tag)) return children;
    if (part.tag === "a") {
      const href = part.href ?? "";
      if (href.startsWith(DOC_LINK)) return h("a", { key: index, href }, children);
      return OUTSIDE.test(href)
        ? h("a", { key: index, href, target: "_blank", rel: "noopener noreferrer" }, children) : children;
    }
    const made = h(part.tag, { key: index, ...(part.start === null ? {} : { start: part.start }) },
      ...(children.length === 0 ? [] : [children]));
    return WIDE.has(part.tag) ? h("div", { key: index, className: "pp-wide" }, made) : made;
  });
}
