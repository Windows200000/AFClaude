// Files at a message box (D-451): the paperclip and its menu, what is said when nothing came of it, the row
// of chosen files, and on a computer dropping and pasting. No browser is told apart: every browser gets the
// same menu, each entry asking in the way that opened something on all phones tried, and features are asked
// for at the moment of use. Nothing is uploaded here; a field hands the chosen files to its onSend.
import { hasFinger, inputKind } from "./input.ts";
import { h, type ComponentChildren } from "preact";
import { useEffect, useId, useLayoutEffect, useRef, useState } from "preact/hooks";
import { note } from "../views/explain.ts";
import { Icon } from "./icons.ts";
import { flowOpen, flowShut } from "./menuFlow.ts";
import { canRecord, micReport } from "./microphone.ts";
import { Listen, newAudio, Recorder } from "./recorder.ts";
import { Tooltip } from "./tooltip.ts";

/** One entry of the menu. */
export interface Source {
  readonly id: "photos" | "videos" | "photo" | "video" | "record" | "sound" | "files";
  readonly label: string;
  /** What it is for. */
  readonly tip: string;
  readonly accept?: string;
  readonly capture?: "environment";
  readonly multiple?: boolean;
  /** Only on a touch screen: on a computer it is the file window again. */
  readonly touchOnly?: boolean;
}

/** Sound by file or by the phone's recorder, for where the page can't record. No entry of its own, and never
 * with `capture`: that opened nothing in one browser. */
export const SOUND: Source = { id: "sound", label: "Choose a sound", 
  tip: "Picks a sound file; some phones offer their recorder there too.", accept: "audio/*", multiple: true };

const FILES: Source = { id: "files", label: "Files", multiple: true, 
  tip: "Any file at all: opens the file manager, cloud drives on your device included." };

export const SOURCES: readonly Source[] = [
  { id: "photos", label: "Photos", accept: "image/*", multiple: true, touchOnly: true,
    tip: "Pictures you already have, several at once if you like." },
  { id: "videos", label: "Videos", accept: "video/*", multiple: true, touchOnly: true,
    tip: "Videos you already have, several at once if you like." },
  { id: "photo", label: "Take a photo", accept: "image/*", capture: "environment", touchOnly: true,
    tip: "Shows it instead of describing it: opens the camera and adds the new picture." },
  { id: "video", label: "Record a video", accept: "video/*", capture: "environment", touchOnly: true,
    tip: "Shows it in motion: opens the video camera and adds what you record." },
  { id: "record", label: "Record sound", 
    tip: "Say it instead of typing: records here and adds it like a file. The browser asks for the microphone first." },
  FILES,
];

/** What a box says after a try that added nothing: it stays until it is dismissed or something else is
 * tried. "quiet" where the page can't know whether anything went wrong. */
export interface Notice {
  readonly tone: "warn" | "quiet";
  readonly text: string;
  readonly ways: readonly ("again" | "files" | "sound")[];
  /** What was tried. */
  readonly of: Source;
}

/** A file window tells the page nothing about a refused permission, only "cancel" or nothing at all. */
export function nothingAdded(of: Source): Notice {
  if (of.capture !== undefined) {
    return { tone: "quiet", of, ways: ["again", "files"],
      text: "Nothing was added. If the camera was blocked, allow it in the browser's settings, or choose a file." };
  }
  if (of.id === "photos" || of.id === "videos") {
    return { tone: "quiet", of, ways: ["again", "files"],
      text: "Nothing was added. If something was blocked, allow it in the browser's settings, or choose a file." };
  }
  return { tone: "quiet", of, ways: ["again"], text: "Nothing was added." };
}

/** A file can reach the page a moment after the person does. */
export const LATE_MS = 2000;

/** After a file window was asked for: says `nothing` once the person is back on the page without a file (focus,
 * the page shown again, or a touch of it, which also covers a window that never opened). The returned call
 * ends the watch: a file came, or something else is tried. */
export function watchChoice(nothing: () => void, late: number = LATE_MS): () => void {
  let timer: ReturnType<typeof setTimeout> | undefined;
  const back = (): void => {
    if (document.visibilityState === "hidden") return;
    clearTimeout(timer);
    timer = setTimeout(() => {
      stop();
      nothing();
    }, late);
  };
  const stop = (): void => {
    clearTimeout(timer);
    window.removeEventListener?.("focus", back);
    document.removeEventListener("visibilitychange", back);
    document.removeEventListener("pointerdown", back, true);
  };
  window.addEventListener?.("focus", back);
  document.addEventListener("visibilitychange", back);
  document.addEventListener("pointerdown", back, true);
  return stop;
}

type Picker = (options: { multiple: boolean }) => Promise<readonly { getFile(): Promise<File> }[]>;

const picker = (): Picker | undefined => typeof window === "undefined" ? undefined
  : (window as unknown as { showOpenFilePicker?: Picker }).showOpenFilePicker?.bind(window);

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

/** Whether a box has left the room between `ceiling` and `floor` altogether. */
export const outOfSight = (box: { readonly top: number; readonly bottom: number }, ceiling: number,
  floor: number): boolean => box.bottom > box.top && (box.bottom <= ceiling || box.top >= floor);

/** Whether a list the paperclip stands in has scrolled it away. */
function scrolledAway(anchor: HTMLElement, at: DOMRect): boolean {
  for (let list = anchor.parentElement; list; list = list.parentElement) {
    if (list === document.body || !/auto|scroll/.test(getComputedStyle(list).overflowY)) continue;
    const shown = list.getBoundingClientRect();
    if (outOfSight(at, shown.top, shown.bottom)) return true;
  }
  return false;
}

/** Above the paperclip when there is room below the top bar, else below it, its right edge at the paperclip's;
 * never behind the phone's bottom menu and never past a side of the screen. False, and the menu left where it
 * is, once the paperclip is out of sight: a menu never stays without it. */
function place(anchor: HTMLElement, menu: HTMLElement): boolean {
  const at = anchor.getBoundingClientRect();
  const size = menu.getBoundingClientRect();
  const bar = document.querySelector(".topbar");
  const nav = document.querySelector(".nav");
  const ceiling = (bar === null ? 0 : bar.getBoundingClientRect().bottom) + EDGE;
  let floor = window.innerHeight;
  if (nav !== null && getComputedStyle(nav).position === "fixed") floor = nav.getBoundingClientRect().top;
  if (outOfSight(at, ceiling - EDGE, floor) || scrolledAway(anchor, at)) return false;
  floor -= EDGE;
  let top = at.top - 6 - size.height;
  if (top < ceiling) top = Math.max(ceiling, Math.min(at.bottom + 6, floor - size.height));
  const width = document.documentElement?.clientWidth ?? 0;
  menu.style.setProperty("top", `${Math.round(top)}px`);
  menu.style.setProperty("left",
    `${Math.round(Math.max(EDGE, Math.min(at.right - size.width, width - EDGE - size.width)))}px`);
  return true;
}

const WAYS = {
  again: { label: "Try again", tip: "The same once more." },
  files: { label: "Choose a file", tip: "Opens your files." },
  sound: { label: "Choose a sound", tip: "A sound file, or the phone's recorder." },
} as const;

/** Everything about adding files to one box: `clip` is the paperclip with its menu, `status` what stands at the
 * box (the recorder, or what did not work), `nothing` for a try that brought no file another way. */
export function useAttach(onFiles: (files: readonly File[]) => void,
  /** What came of each try, for the File test's line. */
  onOutcome?: (of: Source, outcome: string) => void): {
  readonly clip: ComponentChildren;
  readonly status: ComponentChildren;
  readonly nothing: () => void;
} {
  const [open, setOpen] = useState(false);
  const [onceMore, setOnceMore] = useState(false);
  const [notice, setNotice] = useState<Notice | null>(null);
  const [recording, setRecording] = useState<{ readonly id: number; readonly audio: AudioContext | null } | null>(
    null);
  const root = useRef<HTMLDivElement | null>(null);
  const watch = useRef<(() => void) | null>(null);
  const pickerFailed = useRef(false);
  const drain = useRef<(() => void) | null>(null);
  const takes = useRef(0);
  // a file window answers long after this drawing of the box
  const add = useRef(onFiles);
  add.current = onFiles;
  const id = useId();
  const touch = hasFinger();
  const sources = SOURCES.filter((source) => touch || source.touchOnly !== true);
  const clip = (): HTMLButtonElement | null => root.current?.querySelector("button") ?? null;

  const unwatch = (): void => {
    watch.current?.();
    watch.current = null;
  };
  const told = useRef(onOutcome);
  told.current = onOutcome;
  const got = (files: readonly File[], of: Source): void => {
    unwatch();
    setNotice(null);
    told.current?.(of, `added ${files.length} ${files[0]?.type || "unknown type"}`);
    add.current(files);
  };
  const none = (of: Source): void => {
    unwatch();
    told.current?.(of, "nothing added");
    setNotice(nothingAdded(of));
  };

  /** Opened right here: a browser only opens a chooser while it handles the press. */
  const press = (source: Source): void => {
    const inputs = [...(root.current?.querySelectorAll("input") ?? [])];
    const input = inputs.find((one) => one.getAttribute("data-source") === source.id);
    if (input === undefined) return;
    unwatch();
    watch.current = watchChoice(() => none(source));
    input.click();
  };

  const pickFiles = (choose: Picker): void => {
    choose({ multiple: true })
      .then((handles) => Promise.all(handles.map((handle) => handle.getFile())))
      .then((files) => got(files, FILES), (error: unknown) => {
        if (error instanceof Error && error.name === "AbortError") {
          none(FILES);
          return;
        }
        // the plain input from now on; it needs the press to be still fresh, else one more tap
        pickerFailed.current = true;
        told.current?.(FILES, `file window failed (${error instanceof Error ? error.name : String(error)})`);
        if (navigator.userActivation?.isActive === true) press(FILES);
        else {
          setOnceMore(true);
          setOpen(true);
        }
      });
  };

  const run = (source: Source): void => {
    setNotice(null);
    setOnceMore(false);
    if (source.id === "record") {
      if (!canRecord()) {
        press(SOUND);
        told.current?.(source, "can't record in the page");
        setNotice({ tone: "warn", of: source, ways: ["sound"],
          text: "This browser can't record in the page. Choose a sound instead." });
      } else if (recording === null) {
        takes.current += 1;
        setRecording({ id: takes.current, audio: newAudio() });
      }
      return;
    }
    const choose = source.id === "files" && !pickerFailed.current ? picker() : undefined;
    if (choose === undefined) press(source);
    else {
      unwatch();
      pickFiles(choose);
    }
  };

  useEffect(() => guardDrops(document), []);
  useEffect(() => unwatch, []);

  useLayoutEffect(() => {
    const box = root.current;
    const menu = box?.querySelector("ul");
    if (!open || !box || !menu) return undefined;
    // the top layer: no list that scrolls and no moving card cuts it off
    menu.showPopover?.();
    const move = (): void => {
      if (place(box, menu)) return;
      // back to the paperclip without scrolling the page after it
      if (menu.contains(document.activeElement)) clip()?.focus({ preventScroll: true });
      setOpen(false);
    };
    move();
    menu.querySelector("button")?.focus();
    document.addEventListener("scroll", move, true);
    // also when the phone's keyboard or the window changes the room
    window.addEventListener?.("resize", move);
    return () => {
      document.removeEventListener("scroll", move, true);
      window.removeEventListener?.("resize", move);
    };
  }, [open, onceMore]);

  // out of the paperclip and back into it
  useLayoutEffect(() => {
    const box = root.current;
    const menu = box?.querySelector("ul");
    const button = clip();
    if (!open || !box || !menu || !button) return undefined;
    drain.current?.();
    flowOpen(menu, button);
    return () => {
      drain.current = flowShut(menu, box, button);
    };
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

  const menu = h("div", {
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
      text: "Shows AFClaude what you mean: add pictures, videos, sound or other files to this message.",
      control: true,
      children: h("button", {
        type: "button",
        className: "attach-button",
        "aria-label": "Add files",
        "aria-expanded": open ? "true" : "false",
        "aria-controls": open ? id : undefined,
        onClick: () => {
          setOnceMore(false);
          setOpen((value) => !value);
        },
      }, h(Icon, { name: "clip" })),
    }),
    open
      ? h("ul", { id, className: "attach-menu", popover: "manual" }, [
        !onceMore ? null : note("li", "The first way did not open, so the next tap uses the plain one.",
          { className: "attach-hint", role: "status" }, "Tap Files once more."),
        ...sources.map((source) => h("li", { key: source.id }, h(Tooltip, {
          text: source.tip,
          control: true,
          children: h("button", {
            type: "button",
            onClick: (event: Event) => {
              // it stays filled while the menu drains
              (event.currentTarget as Element | null)?.setAttribute("data-chosen", "");
              setOpen(false);
              clip()?.focus();
              run(source);
            },
          }, source.label),
        }))),
      ])
      : null,
    ...[...sources, SOUND].filter((source) => source.id !== "record").map((source) => h("input", {
      key: source.id,
      type: "file",
      hidden: true,
      "data-source": source.id,
      accept: source.accept,
      capture: source.capture,
      multiple: source.multiple,
      onCancel: () => none(source),
      onChange: (event: Event) => {
        const input = event.target as HTMLInputElement;
        const files = [...(input.files ?? [])];
        // emptied, so that the same file can be chosen again
        input.value = "";
        if (files.length > 0) got(files, source);
        else none(source);
      },
    })),
  ]);

  const RECORD = SOURCES.find((source) => source.id === "record") as Source;
  const status = recording !== null
    ? h(Recorder, {
      key: recording.id,
      audio: recording.audio,
      onDone: (file) => {
        setRecording(null);
        got([file], RECORD);
      },
      onFail: (text, failure) => {
        setRecording(null);
        told.current?.(RECORD, failure === undefined ? text : micReport(failure));
        setNotice({ tone: "warn", of: RECORD, text,
          ways: failure?.name === "unsupported" ? ["sound"] : ["again", "sound"] });
      },
      onDiscard: () => setRecording(null),
    })
    : notice === null ? null : h("div", { className: `attach-notice attach-notice--${notice.tone}`, role: "status", "data-part": "" }, [
      note("p", "What became of your last try; it stays until you dismiss it or try again.",
        { className: "attach-said" }, notice.text),
      ...notice.ways.map((way) => h(Tooltip, { key: way, control: true, text: `Another way: ${WAYS[way].tip}`,
        children: h("button", { type: "button", className: "button attach-way",
          onClick: () => run(way === "again" ? notice.of : way === "files" ? FILES : SOUND) },
        WAYS[way].label) })),
      h(Tooltip, { control: true, text: "Puts this away. Nothing else changes.",
        children: h("button", { type: "button", className: "chosen-remove", "aria-label": "Dismiss",
          onClick: () => setNotice(null) }, "✕") }),
    ]);

  return { clip: menu, status, nothing: () => setNotice(nothingAdded(FILES)) };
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
    h("ul", null, props.files.map((file) => note("li", `Goes with your message: ${file.name}, ${formatSize(file.size)}.`, { key: fileId(file), "data-part": "" }, [
      file.type.startsWith("image/") ? h(Thumbnail, { file }) : null,
      h("span", { className: "chosen-name" }, shortName(file.name)),
      h("span", { className: "age" }, formatSize(file.size)),
      file.type.startsWith("audio/") ? h(Listen, { file }) : null,
      h(Tooltip, {
        text: "Takes this file off the message. The file itself stays on your device.",
        control: true,
        children: h("button", {
          type: "button",
          className: "chosen-remove",
          "aria-label": `Remove ${file.name}`,
          onClick: () => props.onRemove(file),
        }, "✕"),
      }),
    ]))),
    note("p", "This preview uploads nothing: your files stay on your device, a message only shows their names.",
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
export function fileDrop(onFiles: (files: readonly File[]) => void, onNothing?: () => void) {
  if (inputKind() === "touch") return {};
  const take = (event: Event, files: readonly File[]): void => {
    if (files.length === 0) return;
    event.preventDefault();
    onFiles(files);
  };
  return {
    onDragOver: (event: DragEvent) => {
      if (event.dataTransfer?.types.includes("Files") === true) event.preventDefault();
    },
    onDrop: (event: DragEvent) => {
      const files = [...(event.dataTransfer?.files ?? [])];
      if (files.length === 0 && event.dataTransfer?.types.includes("Files") === true) onNothing?.();
      take(event, files);
    },
    onPaste: (event: ClipboardEvent) => {
      // cells and formatted text come with a picture of themselves: there the words are what is meant
      if (event.clipboardData?.types?.includes("text/plain") === true) return;
      take(event, [...(event.clipboardData?.files ?? [])].filter((file) => file.type.startsWith("image/")));
    },
  };
}
