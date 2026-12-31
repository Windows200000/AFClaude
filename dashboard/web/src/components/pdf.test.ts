import assert from "node:assert/strict";
import { test } from "node:test";
import { h } from "preact";
import { pdf } from "../preview/sampleFiles.ts";
import type { FakeElement } from "../testing/dom.ts";
import { mount } from "../testing/mount.ts";
import { fileOf, Files } from "./files.ts";
import {
  BROKEN, drawPage, LOCKED, NO_VIEWER, openPdf, openWith, PAGE_PIXELS, pageWindow, PDF_MOST, PdfTrouble,
  setPdfLoader, setPdfTransport, TOO_LARGE, type PdfDocument, type PdfLibrary,
} from "./pdfDraw.ts";

const later = (): Promise<void> => new Promise((done) => setTimeout(done, 250));
const real = async (text: string) => openWith(
  await import("pdfjs-dist/legacy/build/pdf.mjs") as unknown as PdfLibrary, new TextEncoder().encode(text),
  new URL("file:///nowhere/"), { useWorkerFetch: false, verbosity: 0 });
const trouble = (message: string) => (error: unknown) => error instanceof PdfTrouble && error.message === message;

test("the real pdf.js reads the preview's PDF and one with many pages", async () => {
  for (const count of [2, 300]) {
    const opened = await real(pdf(Array.from({ length: count }, (_, n) => [`Page ${n + 1}`])));
    assert.equal(opened.doc.numPages, count);
    assert.ok((await opened.doc.getPage(count)).getViewport({ scale: 1 }).height > 800);
    opened.close();
  }
});

test("a broken file and a locked one are said so", async () => {
  await assert.rejects(real("%PDF-1.4\nnothing else"), trouble(BROKEN));
  const hash = "0".repeat(64);
  const locked = pdf([["Secret"]]).replace("/Root 1 0 R",
    `/Root 1 0 R /ID [<00> <00>] /Encrypt << /Filter /Standard /V 1 /R 2 /O <${hash}> /U <${hash}> /P -4 >>`);
  await assert.rejects(real(locked), trouble(LOCKED));
});

test("too large a file is not read, and a viewer that doesn't load is said so and tried again", async () => {
  let loads = 0;
  setPdfLoader(() => Promise.reject(new Error(`no ${loads += 1}`)));
  await assert.rejects(openPdf({ src: "", size: PDF_MOST + 1 }), trouble(TOO_LARGE));
  assert.equal(loads, 0);
  await assert.rejects(openPdf({ src: "", size: 1 }), trouble(NO_VIEWER));
  await assert.rejects(openPdf({ src: "", size: 1 }), trouble(NO_VIEWER));
  assert.equal(loads, 2);
});

test("a server's file comes through the transport, and an error page is not handed to pdf.js", async () => {
  const asked: string[] = [];
  const opened: number[] = [];
  let status = 404;
  setPdfLoader(() => Promise.resolve((data) => {
    opened.push(data.length);
    return Promise.reject(new PdfTrouble(LOCKED));
  }));
  setPdfTransport({ fetch: (path) => {
    asked.push(path);
    return Promise.resolve(new Response("%PDF-", { status }));
  } });
  try {
    await assert.rejects(openPdf({ src: "files/1", size: 5 }), trouble(BROKEN));
    assert.deepEqual(opened, []);
    status = 200;
    await assert.rejects(openPdf({ src: "files/1", size: 5 }), trouble(LOCKED));
    assert.deepEqual(opened, [5]);
    assert.deepEqual(asked, ["files/1", "files/1"]);
  } finally {
    setPdfTransport(null);
    setPdfLoader(null);
  }
});

test("only pages near the screen are drawn, never more than a few", () => {
  const drawn = new Set<number>();
  let most = 0;
  const view = pageWindow((n) => { drawn.add(n); most = Math.max(most, drawn.size); }, (n) => drawn.delete(n));
  for (let n = 1; n <= 1000; n += 1) view.near(n, true);
  assert.equal(most, 6);
  assert.deepEqual([...drawn], [995, 996, 997, 998, 999, 1000]);
  view.near(995, false);
  assert.equal(drawn.size, 5);
});

test("a huge page is drawn within the pixel limit", async () => {
  const canvas = { width: 0, height: 0 } as HTMLCanvasElement;
  const doc: PdfDocument = { numPages: 1, getPage: () => Promise.resolve({
    getViewport: ({ scale }) => ({ width: 100_000 * scale, height: 200_000 * scale }),
    render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
    cleanup: () => {},
  }) };
  assert.equal(await drawPage(doc, 1, canvas, 4000), 2);
  assert.ok(canvas.width * canvas.height <= PAGE_PIXELS && canvas.width > 1000);
});

/** pdf.js stood in for: says how often it was loaded. */
function stand(open: () => Promise<PdfDocument>) {
  const counted = { loads: 0, opens: 0 };
  setPdfLoader(() => {
    counted.loads += 1;
    return Promise.resolve(async () => {
      counted.opens += 1;
      return { doc: await open(), close: () => {} };
    });
  });
  return counted;
}

const paper: PdfDocument = { numPages: 3, getPage: () => Promise.resolve({
  getViewport: ({ scale }) => ({ width: 595 * scale, height: 842 * scale }),
  render: () => ({ promise: Promise.resolve(), cancel: () => {} }),
  cleanup: () => {},
}) };

const of = (name: string, type: string, body = "%PDF-1.4") => fileOf(new File([body], name, { type }));
const opener = (root: FakeElement): FakeElement | undefined =>
  root.querySelectorAll("button").find((button) => button.getAttribute("aria-label")?.endsWith(", open large") === true);

test("without a PDF nothing of pdf.js is loaded", async () => {
  const counted = stand(() => Promise.resolve(paper));
  mount(h(Files, { files: [of("a.txt", "text/plain", "x"), of("a.bin", "", "x"), of("a.png", "image/png", "x")] }));
  await later();
  assert.equal(counted.loads, 0);
});

test("a PDF, sent or still at the field, has its first page and opens large by its row", async () => {
  for (const chosen of [false, true]) {
    const counted = stand(() => Promise.resolve(paper));
    const view = mount(h(Files, chosen ? { files: [of("r.pdf", "application/pdf")], onRemove: () => {} }
      : { files: [of("r.pdf", "application/pdf")] }));
    await later();
    assert.equal(counted.opens, 1);
    assert.ok((view.root.querySelector("canvas") as unknown as { width: number }).width > 0);
    await view.press(opener(view.root)!);
    await later();
    assert.match(view.document.body.textContent, /r\.pdf \u00b7 3 pages/);
    const pages = view.document.body.querySelectorAll("div").filter((div) => div.getAttribute("role") === "img");
    assert.equal(pages.length, 3);
    // without a way to tell what is on screen, the first ones are drawn
    assert.equal(pages.filter((page) => page.querySelector("canvas") !== null).length, 3);
    assert.equal(view.document.body.querySelectorAll("a").length, chosen ? 0 : 1);
    const close = view.document.body.querySelectorAll("button")
      .find((button) => button.getAttribute("aria-label") === "Close")!;
    await view.press(close);
    assert.equal(view.document.body.querySelectorAll("dialog").length, 0);
    assert.equal(view.root.querySelectorAll("a").length, chosen ? 0 : 1);
  }
});

test("a PDF with neither ending nor type is known by its first bytes", async () => {
  stand(() => Promise.resolve(paper));
  const view = mount(h(Files, { files: [of("document", "")] }));
  await later();
  assert.ok(opener(view.root) !== undefined);
});

test("one that can't be read says so and keeps its button beside it", async () => {
  for (const chosen of [false, true]) {
    stand(() => Promise.reject(new PdfTrouble(LOCKED)));
    const file = of("locked.pdf", "application/pdf");
    const view = mount(h(Files, chosen ? { files: [file], onRemove: () => {} } : { files: [file] }));
    await later();
    assert.ok(view.text().includes(LOCKED));
    assert.ok(opener(view.root) === undefined);
    assert.equal(view.root.querySelectorAll("a").length, chosen ? 0 : 1);
    assert.equal(view.root.querySelectorAll("button").length, chosen ? 1 : 0);
  }
  setPdfLoader(null);
});
