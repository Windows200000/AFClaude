// The preview's "File test" screen (D-451): each button asks for files in another way, the tester notes
// which system screen opened, and one line sums it up to paste back. Nothing is uploaded.
import { VerboseToggle } from "../components/tooltip.ts";
import { h } from "preact";
import { useRef, useState } from "preact/hooks";
import { formatSize, shortName } from "../components/attach.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "../views/explain.ts";
import { asks, browserName, SEEN, summary, VARIANTS, type Result, type Variant } from "./fileTestModel.ts";
import { SoundTest } from "./soundTest.ts";

type Picker = (options: { multiple: boolean }) => Promise<readonly { getFile(): Promise<File> }[]>;

const picker = (): Picker | undefined => typeof window === "undefined" ? undefined
  : (window as unknown as { showOpenFilePicker?: Picker }).showOpenFilePicker?.bind(window);

function Item(props: { readonly variant: Variant; readonly result: Result;
  readonly onChange: (part: Partial<Result>) => void }) {
  const { variant, result } = props;
  const input = useRef<HTMLInputElement | null>(null);
  const missing = variant.picker === true && picker() === undefined;
  const got = (files: readonly File[]): void => props.onChange({
    files: files.map((file) => ({ name: file.name, type: file.type, size: file.size })), error: undefined });
  const open = (): void => {
    const choose = variant.picker === true ? picker() : undefined;
    if (choose === undefined) {
      // opened right here: a browser only opens a chooser while it handles the press
      input.current?.click();
      return;
    }
    choose({ multiple: true })
      .then((handles) => Promise.all(handles.map((handle) => handle.getFile())))
      .then(got, (error: unknown) => {
        const name = error instanceof Error ? error.name : String(error);
        if (name === "AbortError") got([]);
        else props.onChange({ error: name });
      });
  };

  return h("section", { className: "filetest-item" }, [
    h(Tooltip, { control: true, short: "Opens a chooser. Note below what you see.", verbose: asks(variant),
      children: h("button", { type: "button", className: "filetest-button", disabled: missing, onClick: open },
        `${variant.n}: ${variant.label}`) }),
    variant.picker === true ? null : h("input", {
      ref: input,
      type: "file",
      hidden: true,
      accept: variant.accept,
      capture: variant.capture,
      multiple: variant.multiple === true,
      onCancel: () => got([]),
      onChange: (event: Event) => {
        const target = event.target as HTMLInputElement;
        const files = [...(target.files ?? [])];
        // emptied, so that the same file can be chosen again
        target.value = "";
        got(files);
      },
    }),
    missing ? note("p", tip("This browser has no such window.", ""), {}, "Not in this browser") : null,
    result.files === undefined ? null : note("ul", tip("What came back.", "Name, kind and size."), {},
      result.files.length === 0 ? h("li", null, "Closed without a file")
        : result.files.map((file, index) => h("li", { key: index },
          `${shortName(file.name)} · ${file.type === "" ? "unknown type" : file.type} · ${formatSize(file.size)}`))),
    result.error === undefined ? null : note("p", tip("The window did not open.", ""), {}, result.error),
    h("div", { className: "filetest-seen" }, SEEN.map((seen) => h(Tooltip, { key: seen, control: true,
      short: `Note: ${seen === "Nothing" ? "nothing opened" : `${seen.toLowerCase()} opened`}.`,
      verbose: "Only for the line at the end.",
      children: h("button", { type: "button", className: "filetest-button",
        "aria-pressed": result.seen === seen ? "true" : "false",
        onClick: () => props.onChange({ seen }) }, seen) }))),
    result.seen !== "Other" ? null : h(Tooltip, { control: true, short: "What opened instead.",
      verbose: "A few words, for example: camera, or a list of apps.",
      children: h("input", { type: "text", className: "filetest-other", "aria-label": `What opened for ${variant.n}`,
        placeholder: "What opened?", value: result.other ?? "",
        onInput: (event: Event) => props.onChange({ other: (event.target as HTMLInputElement).value }) }) }),
  ]);
}

export function FileTest() {
  const [results, setResults] = useState<Readonly<Record<number, Result>>>({});
  const [recording, setRecording] = useState("not tried");
  const [copied, setCopied] = useState("");
  const browser = browserName(typeof navigator === "undefined" ? "" : navigator.userAgent ?? "");
  const line = summary(browser, results, recording);
  const copy = (): void => {
    const failed = (): void => setCopied("Copying failed: select the line by hand.");
    if (navigator.clipboard === undefined) failed();
    else navigator.clipboard.writeText(line).then(() => setCopied("Copied."), failed);
  };

  return h("main", { className: "filetest" }, [
    h("div", { className: "bare-help" }, h(VerboseToggle, {})),
    note("h1", tip("Which chooser does your phone open?", "Try each, close it again or pick a file."), {}, "File test"),
    note("p", tip("Read from your browser.", "Shown here only; nothing is sent."), {}, browser),
    ...VARIANTS.map((variant) => h(Item, {
      key: variant.n,
      variant,
      result: results[variant.n] ?? {},
      onChange: (part: Partial<Result>) => {
        setCopied("");
        setResults((all) => ({ ...all, [variant.n]: { ...all[variant.n], ...part } }));
      },
    })),
    h(SoundTest, { onResult: (result: string) => {
      setCopied("");
      setRecording(result);
    } }),
    h("section", { className: "filetest-item" }, [
      note("h2", tip("Everything you noted, in one line.", "File names are left out."), {}, "Send me this"),
      h(Tooltip, { control: true, short: "The line to paste into the chat.", verbose: "It holds no file names.",
        children: h("textarea", { readOnly: true, rows: 5, "aria-label": "Summary", value: line }) }),
      h(Tooltip, { control: true, short: "Copies the line.", verbose: "Then paste it into your chat.",
        children: h("button", { type: "button", className: "filetest-button filetest-copy", onClick: copy }, "Copy") }),
      copied === "" ? null : note("p", tip("How the copying went.", ""), { role: "status" }, copied),
    ]),
  ]);
}
