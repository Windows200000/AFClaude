// Mozilla's pdf.js, which draws a PDF's pages onto canvases (D-670): a phone's browser has no PDF view of its
// own to hand a file to. It comes from the page's own assets (build.mjs copies it there) and only once a PDF
// is on the page. A PDF is somebody else's file: only its pages are drawn. Nothing of it is run (pdf.js runs a
// document's scripts only in its own viewer's sandbox, which isn't used, and evaluates no code), and no link
// in it can be pressed or followed (no annotation or text layer is made).
import type { Transport } from "../api/client.ts";

/** The folder under assets/; build.mjs stops if another version is installed. */
export const PDFJS = "pdfjs-6.5.438";

/** Above this a file is not read into the page. */
export const PDF_MOST = 80_000_000;
/** The most pixels of one drawn page, and of one picture inside it. */
export const PAGE_PIXELS = 4_000_000;
export const IMAGE_PIXELS = 32_000_000;

export interface Drawing {
  readonly promise: Promise<void>;
  cancel(): void;
}

export interface PdfPage {
  getViewport(options: { scale: number }): { readonly width: number; readonly height: number };
  render(options: { canvas: HTMLCanvasElement; viewport: unknown }): Drawing;
  cleanup(): void;
}

export interface PdfDocument {
  readonly numPages: number;
  getPage(n: number): Promise<PdfPage>;
}

export interface Opened {
  readonly doc: PdfDocument;
  close(): void;
}

/** What of pdf.js is used. */
export interface PdfLibrary {
  getDocument(options: Record<string, unknown>): { readonly promise: Promise<PdfDocument>; destroy(): Promise<void> };
}

/** What the page says instead of a preview. */
export class PdfTrouble extends Error {}
export const LOCKED = "This PDF has a password, so it can't be shown here.";
export const BROKEN = "This PDF can't be read.";
export const TOO_LARGE = "This PDF is too large to show here.";
export const NO_VIEWER = "The PDF view did not load. Reload the page to try again.";

/** Opens the bytes with pdf.js, its limits set. `from`: where its fonts and tables are. */
export async function openWith(library: PdfLibrary, data: Uint8Array, from: URL,
  more: Record<string, unknown> = {}): Promise<Opened> {
  const task = library.getDocument({
    data,
    cMapUrl: new URL("cmaps/", from).href,
    standardFontDataUrl: new URL("standard_fonts/", from).href,
    wasmUrl: new URL("wasm/", from).href,
    // no WebAssembly and no fonts handed to the page: the content security policy needs nothing added
    useWasm: false,
    useWorkerFetch: true,
    disableFontFace: true,
    useSystemFonts: false,
    disableWorkerRendering: true,
    enableXfa: false,
    maxImageSize: IMAGE_PIXELS,
    canvasMaxAreaInBytes: PAGE_PIXELS * 4,
    ...more,
  });
  const close = (): void => void task.destroy();
  try {
    return { doc: await task.promise, close };
  } catch (error) {
    close();
    throw new PdfTrouble((error as Error | null)?.name === "PasswordException" ? LOCKED : BROKEN, { cause: error });
  }
}

interface Trusted {
  createPolicy(name: string, rules: { createScriptURL: (url: string) => string }):
    { createScriptURL(url: string): string };
}

type Opener = (data: Uint8Array) => Promise<Opened>;

async function load(): Promise<Opener> {
  // beside the page's own script, whether it is served at the root or (the preview) from a folder
  const from = new URL(`./${PDFJS}/`, import.meta.url);
  const library = await import(new URL("pdf.min.js", from).href) as PdfLibrary
    & { PDFWorker: new (options: { port: Worker }) => unknown };
  const script = new URL("pdf.worker.min.js", from).href;
  // the policy allows a worker's address only through a Trusted Type, and only this one address
  const trusted = (globalThis as unknown as { trustedTypes?: Trusted }).trustedTypes;
  const policy = trusted?.createPolicy("afclaude-pdf", { createScriptURL: (url) => {
    if (url !== script) throw new TypeError("not the PDF worker");
    return url;
  } });
  const port = new Worker(policy === undefined ? script : policy.createScriptURL(script), { type: "module" });
  // a worker that can't start answers nothing: without this an opening would wait for ever
  const failed = new Promise<never>((_, reject) => {
    port.onerror = (event) => reject(new PdfTrouble(NO_VIEWER, { cause: event }));
  });
  failed.catch(() => {});
  const worker = new library.PDFWorker({ port });
  return (data) => Promise.race([openWith(library, data, from, { worker }), failed]);
}

let loader: () => Promise<Opener> = load;
let opener: Promise<Opener> | null = null;

/** For tests, where there is no worker and no canvas. */
export function setPdfLoader(next: (() => Promise<Opener>) | null): void {
  loader = next ?? load;
  opener = null;
}

let files: Transport | null = null;

/** How a server's file is fetched: the api client's transport, set by the entry point. The preview sets none
 * (its PDFs are all at hand, and it may not reach a network). */
export function setPdfTransport(next: Transport | null): void {
  files = next;
}

async function fromServer(address: string): Promise<Blob> {
  if (files === null) throw new Error("no transport for the server's files");
  const response = await files.fetch(address, { credentials: "same-origin" });
  if (!response.ok) throw new Error(`HTTP ${response.status}`);
  return response.blob();
}

/** Opens a PDF; throws PdfTrouble with what to say. */
export async function openPdf(source: { readonly body?: Blob | undefined; readonly src: string; readonly size: number }):
  Promise<Opened> {
  if (source.size > PDF_MOST) throw new PdfTrouble(TOO_LARGE);
  opener ??= loader();
  let open: Opener;
  try {
    open = await opener;
  } catch (error) {
    opener = null;
    throw new PdfTrouble(NO_VIEWER, { cause: error });
  }
  let data: ArrayBuffer;
  try {
    // a file of this device is at hand; one from the server is fetched from its address
    data = await (source.body ?? await fromServer(source.src)).arrayBuffer();
  } catch (error) {
    throw new PdfTrouble(BROKEN, { cause: error });
  }
  return open(new Uint8Array(data));
}

/** Draws page `n` `width` CSS pixels wide, as sharp as the screen (within PAGE_PIXELS). Returns the page's
 * height for a width of 1, and what stops the drawing. */
export async function drawPage(doc: PdfDocument, n: number, canvas: HTMLCanvasElement, width: number,
  stopped: () => boolean = () => false): Promise<number> {
  const page = await doc.getPage(n);
  const whole = page.getViewport({ scale: 1 });
  if (stopped()) return whole.height / whole.width;
  const sharp = Math.min(2.5, (globalThis as { devicePixelRatio?: number }).devicePixelRatio ?? 1);
  const scale = Math.min(width * sharp / whole.width, Math.sqrt(PAGE_PIXELS / (whole.width * whole.height)));
  const viewport = page.getViewport({ scale });
  canvas.width = Math.max(1, Math.floor(viewport.width));
  canvas.height = Math.max(1, Math.floor(viewport.height));
  await page.render({ canvas, viewport }).promise;
  page.cleanup();
  return whole.height / whole.width;
}

/** One after another, so that several PDFs or pages don't take the phone's memory at once. */
export function queue(): <T>(job: () => Promise<T>) => Promise<T> {
  let last: Promise<unknown> = Promise.resolve();
  return (job) => {
    const next = last.then(job, job);
    last = next.catch(() => {});
    return next;
  };
}

/** Which pages are drawn: those near the screen, never more than `most`; the rest give their canvas back. */
export function pageWindow(draw: (n: number) => void, drop: (n: number) => void, most = 6) {
  const drawn: number[] = [];
  const out = (n: number): void => {
    const at = drawn.indexOf(n);
    if (at < 0) return;
    drawn.splice(at, 1);
    drop(n);
  };
  return {
    near(n: number, is: boolean): void {
      if (!is) return out(n);
      if (drawn.includes(n)) return;
      if (drawn.length >= most) out(drawn[0]!);
      drawn.push(n);
      draw(n);
    },
    drawn: (): readonly number[] => drawn,
  };
}
