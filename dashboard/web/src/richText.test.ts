import assert from "node:assert/strict";
import { test } from "node:test";
import { LONG_ADDRESS, parts } from "./richText.ts";

const links = (text: string) => parts(text).filter((part) => "href" in part);
const hrefs = (text: string): string[] => links(text).map((part) => part.href);
const rejoined = (text: string): string => parts(text).map((part) => "text" in part ? part.text : part.label).join("");

test("plain text stays one piece", () => {
  assert.deepEqual(parts("No address here."), [{ text: "No address here." }]);
  assert.deepEqual(parts(""), []);
});

test("the sentence's marks and a bracket around an address are not part of it", () => {
  for (const [text, address] of [
    ["See https://example.org/a.", "https://example.org/a"],
    ["(see https://example.org/a)", "https://example.org/a"],
    ["(see https://example.org/a).", "https://example.org/a"],
    ["[https://example.org/a]!", "https://example.org/a"],
    ["Is it https://example.org/a?", "https://example.org/a"],
    ['It says "https://example.org/a", so', "https://example.org/a"],
    ["<https://example.org/a>", "https://example.org/a"],
    ["\u201ehttps://example.org/a\u201c", "https://example.org/a"],
    ["https://example.org/a_(b) is it", "https://example.org/a_(b)"],
  ] as const) {
    assert.deepEqual(hrefs(text), [address], text);
    assert.equal(rejoined(text), text);
  }
});

test("two addresses, each its own link", () => {
  const text = "One: http://example.org/1, two: https://example.net/2.";
  assert.deepEqual(hrefs(text), ["http://example.org/1", "https://example.net/2"]);
  assert.equal(rejoined(text), text);
});

test("umlauts are read, written as they are and encoded in the address", () => {
  const found = links("https://example.org/Gem\u00fcse/\u00dcbersicht")[0]!;
  assert.equal(found.label, "https://example.org/Gem\u00fcse/\u00dcbersicht");
  assert.equal(found.href, "https://example.org/Gem%C3%BCse/%C3%9Cbersicht");
  assert.equal(links("https://gem\u00fcse.example/a")[0]!.label, "https://gem\u00fcse.example/a");
});

test("only http and https become links", () => {
  for (const text of ["javascript:alert(1)", "data:text/html,<b>x</b>", "file:///etc/hosts", "www.example.org",
    "javascript://https://example.org", "javascript:https://example.org", "xhttps://example.org", "https://",
    "ftp://example.org"]) {
    assert.deepEqual(hrefs(text), [], text);
    assert.equal(rejoined(text), text);
  }
});

test("a very long address is shortened to its host and its end, the whole of it kept", () => {
  const address = `https://example.org/${"segment/".repeat(2000)}last-page.html`;
  const [link] = links(`Read ${address}.`);
  assert.equal(link!.href, address);
  assert.ok(link!.label.startsWith("example.org/\u2026"), link!.label);
  assert.ok(link!.label.endsWith("last-page.html"), link!.label);
  assert.ok(link!.label.length <= LONG_ADDRESS);
  const [host] = links(`https://example.org/?q=${"x".repeat(200)}`);
  assert.equal(host!.label, `example.org/\u2026${"x".repeat(14)}`);
});

test("an address that would show a false host shows the real one", () => {
  assert.equal(links("https://bank.example@evil.example/a")[0]!.label, "evil.example/a");
  assert.ok(links("https://ex\u0430mple.org/a")[0]!.label.startsWith("xn--"));
  assert.deepEqual(hrefs("https://example.org/\u202egpj.exe"), ["https://example.org/"]);
});
