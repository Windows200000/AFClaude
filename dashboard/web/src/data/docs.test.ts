import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { render } from "preact-render-to-string";
import type { Client } from "../api/client.ts";
import type { DocNode, DocResponse } from "../api/types.gen.ts";
import { documentBody, LEFT_OUT, readDocument } from "./docs.ts";

const node = (tag: DocNode["tag"], children: DocNode["children"], href: string | null = null,
  start: number | null = null): DocNode => ({ tag, children, href, start });
const answer = (nodes: DocResponse["nodes"], next: number | null): DocResponse =>
  ({ title: "Notes", at: "2027-01-01T00:00:00.000Z", left_out: null, nodes, next_before: next });
const shown = (nodes: DocResponse["nodes"]) => render(h("div", null, documentBody({ leftOut: null, nodes })));

test("every page is read, the document in its order", async () => {
  const asked: (number | null | undefined)[] = [];
  const api = { project_doc: async (_: null, params: { before?: number | null }) => {
    asked.push(params.before);
    return { ok: true, value: params.before === null ? answer(["end"], 1) : answer(["start "], null) };
  } } as unknown as Client["api"];
  const read = await readDocument(api, 3, "d9");
  assert.deepEqual([read.ok && read.value.nodes, asked], [["start ", "end"], [null, 1]]);
});

test("a document becomes elements: text stays text, a link only to the web or another document", () => {
  const html = shown([node("p", ["<script>x</script> ", node("a", ["out"], "https://example.org/"),
    node("a", ["other"], "#doc-f4"), node("a", ["bad"], "javascript" + ":alert(1)")]),
    node("ol", [node("li", ["third"])], null, 3), node("table", [node("tbody", [])])]);
  assert.match(html, /&lt;script>x&lt;\/script>/);
  assert.match(html, /<a href="https:\/\/example.org\/" target="_blank" rel="noopener noreferrer">out<\/a>/);
  assert.match(html, /<a href="#doc-f4">other<\/a>bad/);
  assert.match(html, /<ol start="3"><li>third<\/li><\/ol><div class="pp-wide"><table>/);
});

test("a file left out says why", () => {
  assert.ok(render(h("div", null, documentBody({ leftOut: "large", nodes: [] }))).includes(LEFT_OUT.large));
});
