// Files at a message box (D-451): the paperclip and its menu, the row of chosen files, and on a computer
// dropping and pasting. Nothing is uploaded here; a field hands the chosen files to its onSend.
import { h } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { note, tip } from "../views/explain.ts";
import { Icon } from "./icons.ts";
import { Tooltip } from "./tooltip.ts";

/** One way to choose: phones open a different chooser for each kind of file input. */
export interface Source {
  readonly id: string;
  readonly label: string;
  readonly tip: string;
  readonly verbose: string;
  readonly accept?: string;
  readonly capture?: "environment" | "user";
  readonly multiple?: boolean;
  /** Only on a touch screen: a computer ignores `capture`, so it would open the plain file dialog. */
  readonly touchOnly?: boolean;
}

export const SOURCES: readonly Source[] = [
  { id: "media", label: "Photos and videos", accept: "image/*,video/*", multiple: true,
    tip: "Pictures and videos you already have.",
    verbose: "Opens the gallery or photo picker. Several can be chosen at once." },
  { id: "photo", label: "Take a photo", accept: "image/*", capture: "environment", touchOnly: true,
    tip: "Opens the camera.", verbose: "Takes a new picture with the camera on the back and adds it." },
  { id: "video", label: "Record a video", accept: "video/*", capture: "environment", touchOnly: true,
    tip: "Opens the video camera.", verbose: "Records a new video with the camera on the back and adds it." },
  { id: "audio", label: "Record audio", accept: "audio/*", capture: "user", touchOnly: true,
    tip: "Opens a recorder, where the phone has one.",
    verbose: "Records a voice note. Some phones offer their files or the video camera instead." },
  { id: "files", label: "Files", multiple: true, tip: "Any file.",
    verbose: "Opens the file manager, including cloud drives set up on the device." },
];

export function hasTouch(): boolean {
  return typeof window !== "undefined" && window.matchMedia !== undefined
    && window.matchMedia("(pointer: coarse)").matches;
}

export function formatSize(bytes: number): string {
  if (bytes < 1000) return `${bytes} B`;
  if (bytes < 1_000_000) return `${Math.round(bytes / 1000)} kB`;
  return `${(bytes / 1_000_000).toFixed(1)} MB`;
}

/** Cut in the middle, so that the ending stays readable. */
export function shortName(name: string, max = 24): string {
  return name.length <= max ? name : `${name.slice(0, max - 9)}…${name.slice(-8)}`;
}

const EDGE = 8;

/** Above the paperclip when there is room below the top bar, else below it; never behind the phone's bottom
 * menu. With room on neither side the page moves. */
function place(anchor: HTMLElement, menu: HTMLElement): void {
  const at = anchor.getBoundingClientRect();
  const size = menu.getBoundingClientRect();
  const bar = document.querySelector(".topbar");
  const nav = document.querySelector(".nav");
  const ceiling = (bar === null ? 0 : bar.getBoundingClientRect().bottom) + EDGE;
  let floor = window.innerHeight;
  if (nav !== null && getComputedStyle(nav).position === "fixed") floor = nav.getBoundingClientRect().top;
  floor -= EDGE;
  let top = at.top - 6 - size.height;
  if (top < ceiling) top = Math.max(ceiling, Math.min(at.bottom + 6, floor - size.height));
  const width = document.documentElement?.clientWidth ?? 0;
  menu.style.setProperty("top", `${Math.round(top)}px`);
  menu.style.setProperty("left", `${Math.round(Math.max(EDGE, Math.min(at.left, width - EDGE - size.width)))}px`);
}

/** The paperclip with its menu. The inputs stay in the page while the menu is closed, or their choice would
 * be lost. */
export function Attach(props: { readonly onFiles: (files: readonly File[]) => void }) {
  const [open, setOpen] = useState(false);
  const root = useRef<HTMLDivElement | null>(null);
  const id = useId();
  const touch = hasTouch();
  const sources = SOURCES.filter((source) => touch || source.touchOnly !== true);
  const clip = (): HTMLButtonElement | null => root.current?.querySelector("button") ?? null;

  useEffect(() => guardDrops(document), []);

  useLayoutEffect(() => {
    const box = root.current;
    const menu = box?.querySelector("ul");
    if (!open || !box || !menu) return undefined;
    // the top layer: no list that scrolls and no moving card cuts it off
    menu.showPopover?.();
    const move = (): void => place(box, menu);
    move();
    menu.querySelector("button")?.focus();
    document.addEventListener("scroll", move, true);
    return () => document.removeEventListener("scroll", move, true);
  }, [open]);

  useEffect(() => {
    if (!open) return undefined;
    const onKey = (event: KeyboardEvent): void => {
      if (event.key === "Escape") setOpen(false);
    };
    const onOutside = (event: Event): void => {
      if (root.current?.contains(event.target as Node) === false) setOpen(false);
    };
    document.addEventListener("keydown", onKey);
    document.addEventListener("pointerdown", onOutside);
    return () => {
      document.removeEventListener("keydown", onKey);
      document.removeEventListener("pointerdown", onOutside);
    };
  }, [open]);

  return h("div", {
    ref: root,
    className: "attach",
    onFocusOut: (event: FocusEvent) => {
      const next = event.relatedTarget as Node | null;
      if (next !== null && root.current?.contains(next) === false) setOpen(false);
    },
    // Escape closes only this menu, not also a list it stands in
    onKeyDown: (event: KeyboardEvent) => {
      if (event.key !== "Escape" || !open) return;
      event.stopPropagation();
      clip()?.focus();
      setOpen(false);
    },
  }, [
    h(Tooltip, {
      short: "Add files",
      verbose: "Add pictures, videos or other files to this message.",
      control: true,
      children: h("button", {
        type: "button",
        className: "attach-button",
        "aria-label": "Add files",
        "aria-expanded": open ? "true" : "false",
        "aria-controls": open ? id : undefined,
        onClick: () => setOpen((value) => !value),
      }, h(Icon, { name: "clip" })),
    }),
    open
      ? h("ul", { id, className: "attach-menu", popover: "manual" }, sources.map((source) =>
        h("li", { key: source.id }, h(Tooltip, {
          short: source.tip,
          verbose: source.verbose,
          control: true,
          children: h("button", {
            type: "button",
            // opened right here: a browser only opens a chooser while it handles the press
            onClick: () => {
              root.current?.querySelectorAll("input")[sources.indexOf(source)]?.click();
              clip()?.focus();
              setOpen(false);
            },
          }, source.label),
        }))))
      : null,
    ...sources.map((source) => h("input", {
      key: source.id,
      type: "file",
      hidden: true,
      "data-source": source.id,
      accept: source.accept,
      capture: source.capture,
      multiple: source.multiple,
      onChange: (event: Event) => {
        const input = event.target as HTMLInputElement;
        const files = [...(input.files ?? [])];
        // emptied, so that the same file can be chosen again
        input.value = "";
        if (files.length > 0) props.onFiles(files);
      },
    })),
  ]);
}

const THUMB = 64;
/** Decoded this high: a full photo is some 200 MB in memory, and several at once end a phone's tab. */
const DECODE_HIGH = 128;

/** Pictures are decoded one after the other. */
let decoding: Promise<unknown> = Promise.resolve();

export function decodeInTurn(file: File, wanted: () => boolean, done: (picture: ImageBitmap) => void,
  failed: () => void): Promise<unknown> {
  decoding = decoding.then(async () => {
    // one taken off meanwhile is not decoded
    if (!wanted()) return;
    let picture: ImageBitmap;
    try {
      picture = await createImageBitmap(file, { resizeHeight: DECODE_HIGH });
    } catch {
      failed();
      return;
    }
    if (wanted()) done(picture);
    picture.close();
  });
  return decoding;
}

const fileIds = new WeakMap<File, number>();
let lastId = 0;

/** The same file keeps its row, and its picture, when another one is taken off. */
export function fileId(file: File): number {
  let id = fileIds.get(file);
  if (id === undefined) {
    lastId += 1;
    id = lastId;
    fileIds.set(file, id);
  }
  return id;
}

/** A small square of a picture, drawn on a canvas: the page's policy (img-src) loads no blob: addresses. A
 * format this browser can't decode says so instead. */
function Thumbnail(props: { readonly file: File }) {
  const canvas = useRef<HTMLCanvasElement | null>(null);
  const [failed, setFailed] = useState(false);
  useEffect(() => {
    if (typeof createImageBitmap === "undefined") {
      setFailed(true);
      return undefined;
    }
    let gone = false;
    void decodeInTurn(props.file, () => !gone, (picture) => {
      const side = Math.min(picture.width, picture.height);
      canvas.current?.getContext("2d")?.drawImage(picture, (picture.width - side) / 2,
        (picture.height - side) / 2, side, side, 0, 0, THUMB, THUMB);
    }, () => setFailed(true));
    return () => { gone = true; };
  }, [props.file]);
  if (failed) return h("span", { className: "age" }, "No preview");
  return h("canvas", { ref: canvas, width: THUMB, height: THUMB, "aria-hidden": "true" });
}

/** The files chosen for one message, each with its remove button. */
export function Chosen(props: { readonly files: readonly File[]; readonly onRemove: (file: File) => void }) {
  if (props.files.length === 0) return null;
  return h("div", { className: "chosen" }, [
    h("ul", null, props.files.map((file) => note("li", tip("A file that goes with your message.",
      `${file.name}, ${formatSize(file.size)}.`), { key: fileId(file) }, [
      file.type.startsWith("image/") ? h(Thumbnail, { file }) : null,
      h("span", { className: "chosen-name" }, shortName(file.name)),
      h("span", { className: "age" }, formatSize(file.size)),
      h(Tooltip, {
        short: "Take this file off.",
        verbose: "It is not sent with the message. The file itself stays on your device.",
        control: true,
        children: h("button", {
          type: "button",
          className: "chosen-remove",
          "aria-label": `Remove ${file.name}`,
          onClick: () => props.onRemove(file),
        }, "✕"),
      }),
    ]))),
    note("p", tip("This preview uploads nothing.", "Your files stay on your device; a message only shows their names."),
      { className: "chosen-note" }, "Preview: files are not sent yet."),
  ]);
}

const guarded = new WeakSet<Document>();

/** A file dropped beside a box would be opened by the browser, in place of the page and what was typed. */
export function guardDrops(page: Document): void {
  if (guarded.has(page)) return;
  guarded.add(page);
  for (const type of ["dragover", "drop"] as const) {
    page.addEventListener(type, (event: DragEvent) => {
      // a box that takes the file has said so already
      if (event.defaultPrevented || event.dataTransfer?.types.includes("Files") !== true) return;
      event.preventDefault();
      event.dataTransfer.dropEffect = "none";
    });
  }
}

/** On a computer: files dragged onto a box and pictures pasted into it. To spread into the box's props. */
export function fileDrop(onFiles: (files: readonly File[]) => void) {
  if (hasTouch()) return {};
  const take = (event: Event, files: readonly File[]): void => {
    if (files.length === 0) return;
    event.preventDefault();
    onFiles(files);
  };
  return {
    onDragOver: (event: DragEvent) => {
      if (event.dataTransfer?.types.includes("Files") === true) event.preventDefault();
    },
    onDrop: (event: DragEvent) => take(event, [...(event.dataTransfer?.files ?? [])]),
    onPaste: (event: ClipboardEvent) => {
      // cells and formatted text come with a picture of themselves: there the words are what is meant
      if (event.clipboardData?.types?.includes("text/plain") === true) return;
      take(event, [...(event.clipboardData?.files ?? [])].filter((file) => file.type.startsWith("image/")));
    },
  };
}
