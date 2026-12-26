// A PDF of a message (D-670): its first page small, and that with the file's name opens it large, every page
// under the other, the way a picture opens large (pictures.ts). One that can't be read says why.
import { h, type ComponentChildren } from "preact";
import { useEffect, useLayoutEffect, useRef, useState } from "preact/hooks";
import type { SentFile } from "../views/types.ts";
import { drawPage, openPdf, pageWindow, PdfTrouble, BROKEN, queue, type PdfDocument } from "./pdfDraw.ts";
import { growFrom, openOver, useBackCloses } from "./pictures.ts";
import { Tooltip } from "./tooltip.ts";

const THUMB = 72;
const thumbs = queue();

const said = (error: unknown): string => {
  if (error instanceof PdfTrouble) return error.message;
  console.error(error);
  return BROKEN;
};

/** Draws the first page once the row comes near the screen. */
function useFirstPage(file: SentFile) {
  const box = useRef<HTMLSpanElement | null>(null);
  const [trouble, setTrouble] = useState("");
  const [shown, setShown] = useState(false);
  useEffect(() => {
    let gone = false;
    const draw = (): void => void thumbs(async () => {
      if (gone) return;
      const opened = await openPdf({ body: file.body, src: file.src!, size: file.size });
      try {
        const canvas = box.current?.querySelector?.("canvas");
        if (!gone && canvas) await drawPage(opened.doc, 1, canvas, THUMB);
        if (!gone) setShown(true);
      } finally {
        opened.close();
      }
    }).catch((error: unknown) => { if (!gone) setTrouble(said(error)); });
    const element = box.current;
    let watch: IntersectionObserver | undefined;
    if (element !== null && typeof IntersectionObserver === "function") {
      watch = new IntersectionObserver((entries) => {
        if (!entries.some((entry) => entry.isIntersecting)) return;
        watch!.disconnect();
        draw();
      }, { rootMargin: "300px" });
      watch.observe(element);
    } else {
      draw();
    }
    return () => {
      gone = true;
      watch?.disconnect();
    };
  }, [file.src]);
  return { box, trouble, shown };
}

/** The row of one PDF. `about` is its kind and size, `after` the buttons beside it. */
export function PdfRow(props: { readonly file: SentFile; readonly name: string; readonly about: string;
  readonly download: boolean; readonly after: ComponentChildren }) {
  const { file } = props;
  const { box, trouble, shown } = useFirstPage(file);
  const shut = useRef<(() => void) | null>(null);
  useEffect(() => () => shut.current?.(), []);
  // the room of the page is held before it is drawn
  const thumb = h("span", { ref: box, className: shown ? "pdf-thumb pdf-thumb--drawn" : "pdf-thumb",
    "aria-hidden": "true" }, trouble === "" ? h("canvas", null) : "PDF");
  const words = h("span", { className: "pdf-words" }, [
    h("span", { className: "file-name" }, props.name),
    h("span", { className: "age" }, props.about),
    trouble === "" ? null : h("span", { className: "file-said", role: "status" }, trouble),
  ]);
  const open = (): void => {
    const from = box.current?.getBoundingClientRect?.() ?? null;
    shut.current?.();
    shut.current = openOver((close) => h(PdfViewer, { file, from, download: props.download, onClose: close }));
  };
  return h("div", { className: "pdf-row" }, [
    trouble === "" ? h(Tooltip, {
      text: `Opens it large, with all its pages: ${file.name}`,
      control: true,
      className: "pdf-tip",
      children: h("button", { type: "button", className: "pdf-open", "aria-label": `${file.name}, open large`,
        onClick: open }, [thumb, words]),
    }) : h("div", { className: "pdf-open" }, [thumb, words]),
    props.after,
  ]);
}

/** The pages, one under the other. Only those near the screen are drawn. */
function Pages(props: { readonly doc: PdfDocument; readonly name: string }) {
  const { doc } = props;
  const list = useRef<HTMLDivElement | null>(null);
  // height for a width of 1, as the first page has it until a page says its own
  const [ratios, setRatios] = useState<ReadonlyMap<number, number>>(new Map());
  const [failed, setFailed] = useState<ReadonlySet<number>>(new Set());
  useEffect(() => {
    const element = list.current;
    if (element === null) return undefined;
    let gone = false;
    const draws = queue();
    const page = (n: number): Element | undefined => element.childNodes[n - 1] as Element | undefined;
    const view = pageWindow((n) => void draws(async () => {
      const holder = page(n);
      if (gone || holder === undefined || !view.drawn().includes(n)) return;
      const canvas = document.createElement("canvas");
      const width = (holder as HTMLElement).clientWidth || 360;
      const ratio = await drawPage(doc, n, canvas, width, () => gone);
      if (gone || !view.drawn().includes(n)) return;
      holder.appendChild(canvas);
      setRatios((now) => new Map(now).set(n, ratio));
    }).catch((error: unknown) => {
      console.error(error);
      if (!gone) setFailed((now) => new Set(now).add(n));
    }), (n) => {
      const canvas = page(n)?.querySelector("canvas");
      if (!canvas) return;
      // its memory goes at once, not when the browser gets to it
      canvas.width = 0;
      canvas.height = 0;
      canvas.remove();
    });
    let watch: IntersectionObserver | undefined;
    if (typeof IntersectionObserver === "function") {
      watch = new IntersectionObserver((entries) => {
        // those that left first, so that their room is free
        for (const entry of [...entries].sort((a, b) => Number(a.isIntersecting) - Number(b.isIntersecting))) {
          view.near(Number((entry.target as HTMLElement).dataset["page"]), entry.isIntersecting);
        }
      }, { root: element, rootMargin: "50% 0px" });
      for (const holder of element.childNodes) watch.observe(holder as Element);
    } else {
      for (let n = 1; n <= Math.min(3, doc.numPages); n += 1) view.near(n, true);
    }
    return () => {
      gone = true;
      watch?.disconnect();
    };
  }, [doc]);
  const first = ratios.get(1) ?? Math.SQRT2;
  return h("div", { ref: list, className: "pdf-pages", tabIndex: 0 },
    Array.from({ length: doc.numPages }, (_, at) => h("div", {
      key: at,
      className: "pdf-page",
      "data-page": at + 1,
      role: "img",
      "aria-label": `Page ${at + 1} of ${doc.numPages} of ${props.name}`,
      // the policy forbids style attributes in markup; preact sets this through the element's style object
      style: { aspectRatio: `1 / ${ratios.get(at + 1) ?? first}` },
    }, failed.has(at + 1) ? h("p", { className: "file-said" }, "This page can't be drawn.") : null)));
}

export function PdfViewer(props: { readonly file: SentFile; readonly from: DOMRect | null;
  readonly download: boolean; readonly onClose: () => void }) {
  const { file } = props;
  const dialog = useRef<HTMLDialogElement | null>(null);
  const [doc, setDoc] = useState<PdfDocument | null>(null);
  const [trouble, setTrouble] = useState("");
  useBackCloses(props.onClose);
  useLayoutEffect(() => {
    const box = dialog.current;
    if (box !== null && !box.open) box.showModal?.();
    if (box !== null) growFrom(box, props.from);
    return () => box?.close?.();
  }, []);
  useEffect(() => {
    let gone = false;
    let close = (): void => {};
    openPdf({ body: file.body, src: file.src!, size: file.size }).then((opened) => {
      if (gone) return opened.close();
      close = opened.close;
      setDoc(opened.doc);
    }, (error: unknown) => { if (!gone) setTrouble(said(error)); });
    return () => {
      gone = true;
      close();
    };
  }, [file]);
  return h("dialog", {
    ref: dialog,
    className: "viewer pdf-viewer",
    "aria-label": file.name,
    onCancel: (event: Event) => {
      event.preventDefault();
      props.onClose();
    },
  }, [
    trouble !== "" ? h("p", { className: "viewer-caption pdf-said", role: "status" }, trouble)
      : doc === null ? h("p", { className: "viewer-caption pdf-said", role: "status" }, "Reading the PDF.")
        : h(Pages, { doc, name: file.name }),
    h("div", { className: "pdf-bar" }, [
      h("p", { className: "viewer-caption" },
        doc === null ? file.name : `${file.name} \u00b7 ${doc.numPages === 1 ? "1 page" : `${doc.numPages} pages`}`),
      !props.download ? null : h(Tooltip, {
        text: "Saves the file to your device.",
        control: true,
        children: h("a", { className: "button file-open", href: file.src!, download: file.name }, "Download"),
      }),
    ]),
    h(Tooltip, {
      text: "Back to the page. Escape and the back gesture do the same.",
      control: true,
      className: "viewer-close",
      children: h("button", { type: "button", className: "viewer-button", "aria-label": "Close",
        onClick: props.onClose }, "\u00d7"),
    }),
  ]);
}
