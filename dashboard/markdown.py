"""Markdown to HTML on the server (docs/phase6c_plan.md §0, §2, R2; design §9.8): the only producer
of api_types.SanitizedHtml. Questions, docs, hand-off texts and review reports reach the browser
through render(); prompts and decision words stay plain text (the frontend shows them as text).

Two lines, each enough on its own for what it checks:
  1. markdown-it-py (CommonMark plus tables and strikethrough): raw HTML off, so `<script>` in the
     text stays text; images off (no remote fetches; CSP allows none anyway); a link only with
     http(s), mailto or no scheme (relative), others stay text.
  2. nh3 (the Rust ammonia sanitiser) over its output, with a fixed tag and attribute allowlist,
     the same URL schemes, and rel="noopener noreferrer" on every link. Inline styles are dropped
     (the CSP has no 'unsafe-inline'), so a table's column alignment is not kept.

A document's page does not take that string (the CSP asks for Trusted Types and the sources may hold no HTML
sink): tree() turns the same sanitised HTML into DocNode data, and pages() cuts it to response size.

markdown-it-py and nh3 are pinned in requirements-dashboard.txt (Python 3.12, the .venv and the image).
"""
from __future__ import annotations

import json
import re
from collections.abc import Callable
from html.parser import HTMLParser
from typing import get_args

import nh3
from markdown_it import MarkdownIt

from dashboard.api_types import DocNode, DocTag, SanitizedHtml

LINK_SCHEMES = frozenset({"http", "https", "mailto"})
TAGS = frozenset({"a", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "s", "code", "pre",
                  "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td"})
ATTRIBUTES: dict[str, frozenset[str]] = {"a": frozenset({"href", "title"}), "ol": frozenset({"start"})}
_SCHEME_RE = re.compile(r"([A-Za-z][A-Za-z0-9+.\-]*):")


class _Markdown(MarkdownIt):
    def validateLink(self, url: str) -> bool:
        """A link destination (already normalised, i.e. percent-encoded) is kept only without a
        scheme (relative) or with one of LINK_SCHEMES."""
        m = _SCHEME_RE.match(url)
        return m is None or m.group(1).lower() in LINK_SCHEMES


_MD = _Markdown("commonmark", {"html": False}).enable(["table", "strikethrough"]).disable("image")
_CLEANER = nh3.Cleaner(tags=set(TAGS), attributes={k: set(v) for k, v in ATTRIBUTES.items()},
                       url_schemes=set(LINK_SCHEMES), link_rel="noopener noreferrer", strip_comments=True)


def render(text: str) -> SanitizedHtml:
    """`text` (markdown) as sanitised HTML for a SanitizedHtml response field."""
    return SanitizedHtml.model_construct(_CLEANER.clean(_MD.render(text)))


# ---- the same, as data (a document's page) ------------------------------------------------------

Tree = list[str | DocNode]
_VOID = frozenset({"br", "hr"})
# where white space between the elements is only the renderer's line breaks
_CONTAINERS = frozenset({"", "ul", "ol", "li", "table", "thead", "tbody", "tr", "blockquote"})
_DOC_TAGS: frozenset[str] = frozenset(get_args(DocTag))


class _Reader(HTMLParser):
    """Reads nh3's output into nodes: only TAGS, and of the attributes only a link's href and a list's start."""
    def __init__(self, link: Callable[[str], str | None]) -> None:
        super().__init__(convert_charrefs=True)
        self.link = link
        self.open: list[tuple[str, dict[str, str | None], Tree]] = [("", {}, [])]

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.open.append((tag, dict(attrs), []))
        if tag in _VOID:
            self.handle_endtag(tag)

    def handle_startendtag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        self.handle_starttag(tag, attrs)
        if tag not in _VOID:
            self.handle_endtag(tag)

    def handle_endtag(self, tag: str) -> None:
        if len(self.open) < 2 or self.open[-1][0] != tag:
            return                              # the end tag of a void element
        name, attrs, children = self.open.pop()
        into = self.open[-1][2]
        if name not in _DOC_TAGS:
            into.extend(children)
            return
        href: str | None = None
        if name == "a":
            href = self._target(attrs.get("href"))
            if href is None:                    # a link that leads nowhere the reader may go: its words stay
                into.extend(children)
                return
        start = attrs.get("start") if name == "ol" else None
        into.append(DocNode.model_construct(tag=name, children=tuple(children), href=href,
                                            start=int(start) if start and start.isdigit() else None))

    def _target(self, href: str | None) -> str | None:
        if not href:
            return None
        found = _SCHEME_RE.match(href)
        if found is None:
            return self.link(href)
        return href if found.group(1).lower() in LINK_SCHEMES else None

    def handle_data(self, data: str) -> None:
        if self.open[-1][0] in _CONTAINERS and "\n" in data and not data.strip():
            return
        self.open[-1][2].append(data)


def tree(text: str, link: Callable[[str], str | None]) -> Tree:
    """`text` (markdown) rendered and sanitised as render() does it, as data. A link without a scheme is asked
    of `link` (the target the page may open, or None: the link becomes its words)."""
    reader = _Reader(link)
    reader.feed(str(render(text).root))
    reader.close()
    while len(reader.open) > 1:
        reader.handle_endtag(reader.open[-1][0])
    return reader.open[0][2]


def _size(node: str | DocNode) -> int:
    """The bytes the node takes in a response."""
    return len((json.dumps(node, ensure_ascii=False) if isinstance(node, str) else node.model_dump_json()).encode()) + 1


def _split(node: str | DocNode, budget: int) -> Tree:
    """A node too large for one page as several of the same kind (a long list or table goes on in the next)."""
    if _size(node) <= budget:
        return [node]
    if isinstance(node, str):
        step = max(1, budget // 6)              # six bytes is the most a character takes in JSON
        return [node[i:i + step] for i in range(0, len(node), step)]
    parts: Tree = [part for child in node.children for part in _split(child, budget - 200)]
    out: Tree = []
    number = node.start or 1
    for group in pages(parts, budget - 200):
        out.append(DocNode.model_construct(tag=node.tag, children=tuple(group), href=node.href,
                                           start=number if node.tag == "ol" and number != 1 else None))
        number += sum(1 for child in group if isinstance(child, DocNode) and child.tag == "li")
    return out


def pages(nodes: Tree, budget: int) -> list[Tree]:
    """The nodes in their order, grouped so that no group takes more than `budget` bytes. No nodes: one empty
    group."""
    out: list[Tree] = [[]]
    size = 0
    for node in nodes:
        for part in _split(node, budget):
            took = _size(part)
            if out[-1] and size + took > budget:
                out.append([])
                size = 0
            out[-1].append(part)
            size += took
    return out
