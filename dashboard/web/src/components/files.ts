// The files of a message, the same for the reader's own and the task-manager's (D-579), in a bubble and at
// the field before sending: each shows what it is wherever the browser can without running anything of it,
// without a box around it (D-577). Pictures open large (pictures.ts), video and sound play on a press, text
// shows its first lines. HTML and SVG are text here, never markup. A PDF shows its first page and opens large,
// drawn by the page itself (pdfView.ts); every other kind is a file to download.
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { note } from "../views/explain.ts";
import type { Picture, SentFile } from "../views/types.ts";
import { formatSize, shortName } from "./fileNames.ts";
import { PdfRow } from "./pdfView.ts";
import { Pictures, REMOVED, useViewer } from "./pictures.ts";
import { clock } from "./recorder.ts";
import { Tooltip } from "./tooltip.ts";

export type Kind = "picture" | "video" | "sound" | "text" | "pdf" | "other";

const TEXT_ENDINGS = new Set(("txt md markdown csv tsv log json yaml yml toml ini xml html htm svg css js mjs ts "
  + "tsx jsx py sh sql c h cpp java rs go rb php diff patch conf").split(" "));

const ending = (name: string): string => {
  const dot = name.lastIndexOf(".");
  return dot > 0 ? name.slice(dot + 1).toLowerCase() : "";
};

export function kindOf(name: string, type: string): Kind {
  // by its ending first: a browser calls a .ts file a video and often has no name for Markdown
  if (ending(name) === "pdf") return "pdf";
  if (TEXT_ENDINGS.has(ending(name)) || type.startsWith("text/") || type === "application/json") return "text";
  if (/^image\/(png|jpeg|gif|webp|avif|bmp|heic|heif)$/.test(type)) return "picture";
  if (type.startsWith("video/")) return "video";
  if (type.startsWith("audio/")) return "sound";
  return type === "application/pdf" || type === "application/x-pdf" ? "pdf" : "other";
}

const sniffed = new WeakMap<Blob, boolean>();

/** A phone may hand over a PDF with neither the ending nor the type: its first bytes still say what it is. */
function useSniffed(files: readonly SentFile[]): (file: SentFile) => Kind {
  const [, setSeen] = useState(0);
  const unsure = files.filter((file) => file.body !== undefined && !sniffed.has(file.body)
    && kindOf(file.name, file.type) === "other");
  useEffect(() => {
    let gone = false;
    for (const file of unsure) {
      const body = file.body!;
      body.slice(0, 8).text().then((start) => {
        sniffed.set(body, start.includes("%PDF-"));
        if (!gone) setSeen((n) => n + 1);
      }, (error: unknown) => console.error(error));
    }
    return () => { gone = true; };
  }, [unsure.map((file) => file.src).join(" ")]);
  return (file) => file.body !== undefined && sniffed.get(file.body) === true ? "pdf" : kindOf(file.name, file.type);
}

export function kindName(name: string, type: string): string {
  const end = ending(name);
  if (end !== "" && end.length <= 5) return `${end.toUpperCase()} file`;
  return type === "" ? "Unknown kind" : type;
}

const made = new WeakMap<File, SentFile>();

/** A file of this device as a sent one. What isn't shown gets an address of no kind, so that opening it can
 * only save it, whatever it is. */
export function fileOf(file: File): SentFile {
  let sent = made.get(file);
  if (sent === undefined) {
    const kind = kindOf(file.name, file.type);
    const shown = kind === "text" || kind === "pdf" || kind === "other" ? new Blob([file], { type: "application/octet-stream" }) : file;
    sent = { name: file.name, type: file.type, size: file.size, src: URL.createObjectURL(shown), body: file };
    made.set(file, sent);
  }
  return sent;
}

/** For a file taken off before it was sent. */
export function forgetFile(file: File): void {
  const sent = made.get(file);
  if (sent?.src) URL.revokeObjectURL(sent.src);
  made.delete(file);
}

/** The most of a text that is read into the page. */
export const TEXT_MOST = 200_000;

function TextPreview(props: { readonly file: SentFile }) {
  const { file } = props;
  const [text, setText] = useState<string | null>(file.text ?? null);
  const [failed, setFailed] = useState(file.text === undefined && file.body === undefined);
  const [open, setOpen] = useState(false);
  useEffect(() => {
    if (file.text !== undefined || file.body === undefined) return undefined;
    let gone = false;
    file.body.slice(0, TEXT_MOST).text().then((read) => { if (!gone) setText(read); },
      () => { if (!gone) setFailed(true); });
    return () => { gone = true; };
  }, [file]);
  if (failed) return h("p", { className: "file-said" }, "This file can't be read here.");
  if (text === "") return h("p", { className: "file-said" }, "Empty file.");
  const more = text !== null && (text.split("\n").length > 6 || text.length > 240);
  return h("div", { className: "file-text" }, [
    // text only: nothing in it is ever taken as markup
    note("pre", "What is in the file, as plain text: nothing in it runs.",
      { className: open ? "file-lines file-lines--all" : "file-lines" }, text ?? ""),
    open && file.size > TEXT_MOST ? h("p", { className: "file-said" }, "Only the beginning is shown.") : null,
    more ? h(Tooltip, {
      text: open ? "Back to the first lines." : "Shows the whole text here.",
      control: true,
      children: h("button", { type: "button", className: "button file-more", "aria-expanded": open ? "true" : "false",
        onClick: () => setOpen(!open) }, open ? "Show less" : "Show all"),
    }) : null,
  ]);
}

/** Video or sound with the app's own controls; nothing starts by itself. */
function Player(props: { readonly file: SentFile; readonly video: boolean }) {
  const media = useRef<HTMLMediaElement | null>(null);
  const [playing, setPlaying] = useState(false);
  const [at, setAt] = useState(0);
  const [length, setLength] = useState(0);
  const [failed, setFailed] = useState(false);
  const { video } = props;
  const what = video ? "video" : "sound";
  if (failed) return h("p", { className: "file-said" }, `This browser can't play this ${what}.`);
  // a recording made in a browser has no length until it has played through
  const known = Number.isFinite(length) && length > 0;
  const toggle = (): void => {
    const element = media.current;
    if (element === null) return;
    if (playing) element.pause();
    else void element.play()?.catch?.(() => setFailed(true));
  };
  return h("div", { className: `player player--${what}` }, [
    h(video ? "video" : "audio", {
      ref: media,
      src: props.file.src ?? undefined,
      preload: "metadata",
      playsInline: true,
      onClick: toggle,
      onPlay: () => setPlaying(true),
      onPause: () => setPlaying(false),
      onEnded: () => setPlaying(false),
      onError: () => setFailed(true),
      onLoadedMetadata: () => setLength(media.current?.duration ?? 0),
      onDurationChange: () => setLength(media.current?.duration ?? 0),
      onTimeUpdate: () => setAt(media.current?.currentTime ?? 0),
    }),
    h("div", { className: "player-bar" }, [
      h(Tooltip, {
        text: playing ? `Stops the ${what} here.` : `Plays the ${what}. Nothing plays by itself.`,
        control: true,
        children: h("button", { type: "button", className: "button player-play",
          "aria-label": playing ? "Pause" : "Play", onClick: toggle }, playing ? "❚❚" : "▶"),
      }),
      note("input", `Where the ${what} is; drag to go elsewhere in it.`, {
        type: "range", className: "player-seek", "aria-label": "Position", min: 0, step: "any",
        max: known ? length : 1, value: known ? at : 0, disabled: !known,
        onInput: (event: Event) => {
          const to = Number((event.target as HTMLInputElement).value);
          if (media.current !== null) media.current.currentTime = to;
          setAt(to);
        },
      }, null),
      h("span", { className: "age player-time" }, known ? `${clock(at)} / ${clock(length)}` : clock(at)),
    ]),
  ]);
}

/** The files of one message. With `onRemove` they are the chosen ones at the field: each has its remove button
 * and no way to download what is on the device anyway. */
export function Files(props: { readonly files?: readonly SentFile[] | undefined; readonly pictures?: readonly Picture[] | undefined;
  readonly onRemove?: (at: number) => void }) {
  const files = props.files ?? [];
  const [broken, setBroken] = useState<ReadonlySet<string>>(new Set());
  const asPicture = (file: SentFile): boolean =>
    file.src !== null && !broken.has(file.src) && kindOf(file.name, file.type) === "picture";
  const gallery: readonly Picture[] = files.filter(asPicture).map((file) =>
    ({ label: "", src: file.src, alt: file.name, width: 0, height: 0 }));
  const thumb = useViewer(gallery, (src) => setBroken((now) => new Set(now).add(src)));
  const choosing = props.onRemove !== undefined;
  const kindFor = useSniffed(files);
  let pictures = 0;

  const preview = (file: SentFile, kind: Kind) => {
    if (kind === "picture") {
      if (broken.has(file.src!)) return h("p", { className: "file-said" }, "This browser can't show this picture.");
      return thumb(gallery[pictures++]!);
    }
    if (kind === "video" || kind === "sound") return h(Player, { file, video: kind === "video" });
    return kind === "text" ? h(TextPreview, { file }) : null;
  };

  return h("div", { className: "files" }, [
    props.pictures === undefined ? null : h(Pictures, { pictures: props.pictures }),
    files.length === 0 ? null : h("ul", { "aria-label": "Files" }, files.map((file, index) => {
      const kind = kindFor(file);
      if (file.src === null) {
        return note("li", "Files are kept for a while after their message is closed, then removed.",
          { key: `${index} ${file.name}`, className: "file file-said" }, `${shortName(file.name)} was ${REMOVED}.`);
      }
      const small = asPicture(file);
      const tip = choosing ? `Goes with your message: ${file.name}, ${formatSize(file.size)}.`
        : `A file of this message: ${file.name}, ${formatSize(file.size)}.`;
      const about = `${kind === "pdf" ? "PDF file" : kindName(file.name, file.type)} · ${formatSize(file.size)}`;
      const after = [
        choosing || small ? null : h(Tooltip, {
          text: "Saves the file to your device.",
          control: true,
          children: h("a", { className: "button file-open", href: file.src, download: file.name }, "Download"),
        }),
        !choosing ? null : h(Tooltip, {
          text: "Takes this file off the message. The file itself stays on your device.",
          control: true,
          children: h("button", { type: "button", className: "chosen-remove", "aria-label": `Remove ${file.name}`,
            onClick: () => props.onRemove!(index) }, "✕"),
        }),
      ];
      return note("li", tip, { key: file.src, className: small ? "file file--picture" : "file", "data-part": "" },
        kind === "pdf" ? [h(PdfRow, { file, name: shortName(file.name, 32), about, download: !choosing, after })] : [
          preview(file, kind),
          h("div", { className: "file-line" }, [
            h("span", { className: "file-name" }, shortName(file.name, small ? 13 : 32)),
            small ? null : h("span", { className: "age" }, about),
            after,
          ]),
        ]);
    })),
  ]);
}
