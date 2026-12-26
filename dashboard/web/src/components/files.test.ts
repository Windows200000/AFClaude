import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import render from "preact-render-to-string";
import { sample } from "../preview/samples.ts";
import { mount } from "../testing/mount.ts";
import { fileOf, Files, kindOf } from "./files.ts";
import { BROKEN, PdfTrouble, setPdfLoader } from "./pdfDraw.ts";

// no worker and no canvas here: pdf.test.ts has the PDFs
setPdfLoader(() => Promise.resolve(() => Promise.reject(new PdfTrouble(BROKEN))));

const later = (): Promise<void> => new Promise((done) => setTimeout(done, 150));
const of = (name: string, type: string, body = "1") => fileOf(new File([body], name, { type }));

test("what a file is shown as", () => {
  const kinds = [["a.png", "image/png"], ["a.svg", "image/svg+xml"], ["a.html", "text/html"], ["a.md", ""],
    ["a.ts", "video/mp2t"], ["a.mp4", "video/mp4"], ["a.wav", "audio/wav"], ["a.pdf", "application/pdf"],
    ["a.zip", "application/zip"], ["a.tiff", "image/tiff"]].map(([name, type]) => kindOf(name!, type!));
  assert.deepEqual(kinds, ["picture", "text", "text", "text", "text", "video", "sound", "pdf", "other", "other"]);
});

test("nothing of a file runs: markup is text, and nothing opens in the browser itself", async () => {
  const view = mount(h(Files, { files: [of("page.html", "text/html", "<script>alert(1)</script>"),
    of("a.zip", "application/zip"), of("b.pdf", "application/pdf")] }));
  await later();
  assert.equal(view.root.querySelectorAll("script").length, 0);
  assert.ok(view.text().includes("<script>alert(1)</script>"));
  const links = view.root.querySelectorAll("a").map((link) => [link.getAttribute("download"),
    link.getAttribute("target")]);
  assert.deepEqual(links, [["page.html", null], ["a.zip", null], ["b.pdf", null]]);
});

test("each kind has its preview; no autoplay; a removed file says so", () => {
  const html = render(h(Files, { files: [of("p.png", "image/png"), of("v.mp4", "video/mp4"),
    of("s.wav", "audio/wav"), { name: "old.png", type: "image/png", size: 4, src: null }] }));
  for (const part of ["<img", "<video", "<audio", "old.png was removed"]) assert.ok(html.includes(part), part);
  assert.ok(!html.includes("autoplay") && !html.includes("controls"));
});

test("the task-manager's sample message sends one file of each kind", () => {
  const files = sample("typical").projects.flatMap((project) => project.threads)
    .flatMap((thread) => thread.messages).filter((message) => message.from === "assistant")
    .flatMap((message) => message.files ?? []);
  assert.deepEqual([...new Set(files.map((file) => kindOf(file.name, file.type)))].sort(),
    ["other", "pdf", "picture", "sound", "text", "video"]);
});
