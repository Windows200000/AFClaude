// The preview's "File test" screen (D-451): each button asks for files in another way, the tester notes
// which system screen opened, and one line sums it up to paste back. Nothing is uploaded.
import { VerboseToggle } from "../components/tooltip.ts";
import { h } from "preact";
import { useEffect, useRef, useState } from "preact/hooks";
import { formatSize, shortName, type Source } from "../components/attach.ts";
import { Tooltip } from "../components/tooltip.ts";
import { note, tip } from "../views/explain.ts";
import { Field } from "../views/parts.ts";
import { asks, BROWSERS, browserText, CHOICES, detect, NOT_TRIED, pack, summary, toggled, unpack, VARIANTS,
  type Result, type Saved, type Variant } from "./fileTestModel.ts";
import { SoundTest } from "./soundTest.ts";

type Picker = (options: { multiple: boolean }) => Promise<readonly { getFile(): Promise<File> }[]>;

const picker = (): Picker | undefined => typeof window === "undefined" ? undefined
  : (window as unknown as { showOpenFilePicker?: Picker }).showOpenFilePicker?.bind(window);

const GROUPS = [
  { id: "choose", title: "Offered to choose:", more: "Entries in a list the phone showed.", said: "offered" },
  { id: "direct", title: "Opened directly:", more: "It opened with no list first.", said: "opened directly" },
  { id: "rest", title: "", more: "", said: "" },
] as const;

const KEY = "afclaude-filetest";

/** The browser's storage, or nothing outside one. Reading `localStorage` itself may throw. */
const store = (): Storage | undefined => typeof window === "undefined" ? undefined : window.localStorage;

function load(): { readonly saved?: Saved; readonly failed: boolean } {
  try {
    const text = store()?.getItem(KEY);
    return typeof text === "string" ? { saved: unpack(text), failed: false } : { failed: false };
  } catch {
    // said on the page: the entries start empty
    return { failed: true };
  }
}

function Item(props: { readonly variant: Variant; readonly result: Result;
  readonly onChange: (part: Partial<Result>) => void }) {
  const { variant, result } = props;
  const opened = result.opened ?? [];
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
    ...GROUPS.map((group) => h("div", { key: group.id, className: `filetest-group filetest-group--${group.id}` }, [
      group.title === "" ? null : note("p", tip(group.title, group.more), {}, group.title),
      ...CHOICES.filter((choice) => choice.group === group.id).map((choice) => h(Tooltip, { key: choice.id,
        control: true,
        short: group.said === "" ? (choice.id === "nothing" ? "Note: nothing opened." : "Note: something else.")
          : `Note: ${choice.said} ${group.said}.`,
        verbose: "Only for the line at the end.",
        children: h("button", { type: "button", className: "filetest-button",
          "aria-pressed": opened.includes(choice.id) ? "true" : "false",
          onClick: () => props.onChange({ opened: toggled(opened, choice.id) }) }, choice.label) })),
    ])),
    !opened.includes("else") ? null : h(Tooltip, { control: true, short: "What opened instead.",
      verbose: "A few words, for example: gallery, or a list of apps.",
      children: h("input", { type: "text", className: "filetest-other", "aria-label": `What opened for ${variant.n}`,
        placeholder: "What opened?", value: result.other ?? "",
        onInput: (event: Event) => props.onChange({ other: (event.target as HTMLInputElement).value }) }) }),
  ]);
}

interface UserAgentData {
  readonly userAgentData?: { readonly brands?: readonly { readonly brand: string }[] };
}

export function FileTest() {
  const nav = typeof navigator === "undefined" ? undefined : navigator as Navigator & UserAgentData;
  const found = detect(nav?.userAgent ?? "", nav?.userAgentData?.brands?.map((item) => item.brand) ?? []);
  const fresh: Saved = { browser: found.sure, results: {}, recording: NOT_TRIED, menu: {} };
  const [start] = useState(load);
  const [saved, setSaved] = useState<Saved>(start.saved ?? fresh);
  const [unsaved, setUnsaved] = useState(start.failed);
  const [round, setRound] = useState(0);
  const [copied, setCopied] = useState("");
  const { browser, results, recording } = saved;
  useEffect(() => {
    try {
      store()?.setItem(KEY, pack(saved));
    } catch {
      setUnsaved(true);
    }
  }, [saved]);
  const change = (part: (now: Saved) => Partial<Saved>): void => {
    setCopied("");
    setSaved((now) => ({ ...now, ...part(now) }));
  };
  const line = summary(browserText(found, browser), results, recording, saved.menu);
  const copy = (): void => {
    const failed = (): void => setCopied("Copying failed: select the line by hand.");
    if (navigator.clipboard === undefined) failed();
    else navigator.clipboard.writeText(line).then(() => setCopied("Copied."), failed);
  };

  return h("main", { className: "filetest" }, [
    h("div", { className: "bare-help" }, h(VerboseToggle, {})),
    note("h1", tip("Which chooser does your phone open?", "Try each, close it again or pick a file."), {}, "File test"),
    h("div", { className: "filetest-group filetest-group--browser" }, [
      note("p", tip("Which browser is this?", "Picked for you only where the browser says so for certain."), {},
        "Your browser:"),
      ...BROWSERS.map((name) => h(Tooltip, { key: name, control: true, short: `You are using ${name}.`,
        verbose: "It goes into the line at the end.",
        children: h("button", { type: "button", className: "filetest-button",
          "aria-pressed": browser === name ? "true" : "false",
          onClick: () => change(() => ({ browser: name })) }, name) })),
    ]),
    note("p", tip("What the browser says of itself.", "Shown here only; nothing is sent."), {},
      browserText(found, browser)),
    !unsaved ? null : note("p", tip("This browser does not let the page store.", ""), { role: "status" },
      "Entries are lost on reload."),
    h("section", { className: "filetest-item" }, [
      note("h2", tip("The message box as it is now.", "Tap the paperclip and try the entries you want."), {},
        "The new menu itself"),
      h(Field, { key: round, placeholder: "Try the paperclip", button: "Send", onSend: () => {},
        onOutcome: (of: Source, outcome: string) => change((now) => ({ menu: { ...now.menu, [of.label]: outcome } })) }),
      saved.menu === undefined || Object.keys(saved.menu).length === 0 ? null : note("ul", tip("What came of each entry.", "It is part of the line below."),
        {}, Object.entries(saved.menu).map(([entry, outcome]) => h("li", { key: entry }, `${entry}: ${outcome}`))),
    ]),
    note("h2", tip("Single ways, to compare with the first round.", "Note below each what you saw."), {},
      "Single ways"),
    ...VARIANTS.map((variant) => h(Item, {
      key: `${round} ${variant.n}`,
      variant,
      result: results[variant.n] ?? {},
      onChange: (part: Partial<Result>) => change((now) => (
        { results: { ...now.results, [variant.n]: { ...now.results[variant.n], ...part } } })),
    })),
    h(SoundTest, { key: round, onResult: (result: string) => change(() => ({ recording: result })) }),
    h("section", { className: "filetest-item" }, [
      note("h2", tip("Everything you noted, in one line.", "File names are left out."), {}, "Send me this"),
      h(Tooltip, { control: true, short: "The line to paste into the chat.", verbose: "It holds no file names.",
        children: h("textarea", { readOnly: true, rows: 5, "aria-label": "Summary", value: line }) }),
      h(Tooltip, { control: true, short: "Copies the line.", verbose: "Then paste it into your chat.",
        children: h("button", { type: "button", className: "filetest-button filetest-copy", onClick: copy }, "Copy") }),
      h(Tooltip, { control: true, short: "Clears every entry.", verbose: "Also the browser you picked.",
        children: h("button", { type: "button", className: "filetest-button", onClick: () => {
          setRound((n) => n + 1);
          change(() => fresh);
        } }, "Start over") }),
      copied === "" ? null : note("p", tip("How the copying went.", ""), { role: "status" }, copied),
    ]),
  ]);
}
