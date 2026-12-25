// Addresses in a question, a notice or a reply become links (D-428). Only http and https; the rest stays
// text, and nothing is ever inserted as HTML.
import { h, type ComponentChildren } from "preact";
import { Tooltip } from "./components/tooltip.ts";

export type Part = { readonly text: string } | { readonly href: string; readonly label: string };

/** Longer than this, an address is shown as its host and its end. */
export const LONG_ADDRESS = 48;
const END = 14;

// an address runs to the next space, quote mark or angle bracket; the characters that turn the reading
// direction end it too, so that none can be hidden in it
const ADDRESS = /https?:\/\/[^\s<>"`\u201c\u201d\u201e\u00ab\u00bb\u202a-\u202e\u2066-\u2069]+/giu;
/** What may stand right before an address: nothing that would make it part of another one. */
const BEFORE = /[\s([{<"'\u201c\u201e\u00ab\u00bb\u2018\u201a\u2013\u2014]/u;
const PAIRS: Readonly<Record<string, string>> = { ")": "(", "]": "[", "}": "{" };
const SENTENCE = /[.,;:!?'\u2018\u2019\u2026*_]/u;

/** The address without the sentence's own marks after it: a full stop, or a bracket it never opened. */
function trimmed(found: string): string {
  const unopened: Record<string, number> = {};
  for (const [close, open] of Object.entries(PAIRS)) {
    unopened[close] = found.split(close).length - found.split(open).length;
  }
  let end = found.length;
  while (end > 0) {
    const last = found[end - 1]!;
    if ((unopened[last] ?? 0) > 0) unopened[last]! -= 1;
    else if (!SENTENCE.test(last)) break;
    end -= 1;
  }
  return found.slice(0, end);
}

/** What is written on the link. A short, honest address stands as it is; else its host and its end. */
function labelOf(written: string, url: URL): string {
  const rest = written.slice(written.indexOf("//") + 2);
  const authority = rest.split(/[/?#]/u, 1)[0]!;
  // letters of another script can pass for Latin ones: such a host is shown in its coded form
  const latin = !/(?!\p{Script=Latin})\p{L}/u.test(authority);
  const plainHost = latin && url.username === "" && url.password === "";
  if (plainHost && written.length <= LONG_ADDRESS) return written;
  const host = plainHost ? authority : url.host;
  const tail = rest.slice(authority.length);
  if (tail === "" || tail === "/") return host;
  return tail.length <= END + 2 ? `${host}${tail}` : `${host}/\u2026${[...tail].slice(-END).join("")}`;
}

/** The text in pieces: what is plain, and what is an address. */
export function parts(text: string): readonly Part[] {
  const out: Part[] = [];
  let done = 0;
  for (const match of text.matchAll(ADDRESS)) {
    const at = match.index;
    if (at > 0 && !BEFORE.test(text[at - 1]!)) continue;
    const written = trimmed(match[0]);
    let url: URL;
    try {
      url = new URL(written);
    } catch {
      continue; // not an address after all, so it stays text
    }
    if ((url.protocol !== "http:" && url.protocol !== "https:") || url.hostname === "") continue;
    if (at > done) out.push({ text: text.slice(done, at) });
    out.push({ href: url.href, label: labelOf(written, url) });
    done = at + written.length;
  }
  if (done < text.length) out.push({ text: text.slice(done) });
  return out;
}

/** The text as the page shows it, its addresses as links. */
export function rich(text: string): ComponentChildren {
  const found = parts(text);
  if (found.every((part) => "text" in part)) return text;
  return found.map((part, index) => "text" in part ? part.text : h(Tooltip, {
    key: index,
    control: true,
    className: "link-tip",
    text: `Opens in a new tab, this one stays. The whole address: ${part.href}`,
    children: h("a", { className: "text-link", href: part.href, target: "_blank", rel: "noopener noreferrer" },
      part.label),
  }));
}
