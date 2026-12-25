// The "File test" preview screen's data: the ways of choosing files worth telling apart, the browser's
// name, and the one line that sums up what the tester saw. No DOM here.

export interface Variant {
  readonly n: number;
  readonly label: string;
  readonly accept?: string;
  readonly multiple?: boolean;
  readonly capture?: "environment";
  /** Asks with window.showOpenFilePicker instead of a file input. */
  readonly picker?: boolean;
}

/** In the order to try them: the most promising for a gallery first. */
export const VARIANTS: readonly Variant[] = [
  { n: 1, label: "Pictures only, several", accept: "image/*", multiple: true },
  { n: 2, label: "Pictures only, one", accept: "image/*" },
  { n: 3, label: "Videos only, several", accept: "video/*", multiple: true },
  { n: 4, label: "Media plus made-up kind", accept: "image/*,video/*,application/x-none", multiple: true },
  { n: 5, label: "Named picture kinds", accept: "image/jpeg,image/png,image/webp", multiple: true },
  { n: 6, label: "Picture file endings", accept: ".jpg,.jpeg,.png", multiple: true },
  { n: 7, label: "Camera, photo", accept: "image/*", capture: "environment" },
  { n: 8, label: "Camera, video", accept: "video/*", capture: "environment" },
  { n: 9, label: "Sound files", accept: "audio/*", multiple: true },
  { n: 10, label: "Sound recorder", accept: "audio/*", capture: "environment" },
  { n: 11, label: "Pictures and PDF", accept: "image/*,application/pdf", multiple: true },
  { n: 12, label: "Everything", accept: "*/*", multiple: true },
  { n: 13, label: "Pictures and videos", accept: "image/*,video/*", multiple: true },
  { n: 14, label: "Newer file window", multiple: true, picker: true },
];

export const SEEN = ["Gallery", "Files", "Nothing", "Other"] as const;
export type Seen = (typeof SEEN)[number];

export interface Got {
  readonly name: string;
  readonly type: string;
  readonly size: number;
}

export interface Result {
  readonly seen?: Seen;
  /** What the tester typed for "Other". */
  readonly other?: string;
  /** The files of the last try; empty when the chooser was closed without one. */
  readonly files?: readonly Got[];
  /** Why the newer file window failed. */
  readonly error?: string | undefined;
}

/** What inputs and a picker ask for, as said in an explanation. */
export function asks(variant: Variant): string {
  if (variant.picker === true) return "Uses showOpenFilePicker, several files.";
  const parts = [`accept="${variant.accept ?? ""}"`];
  if (variant.multiple === true) parts.push("multiple");
  if (variant.capture !== undefined) parts.push(`capture="${variant.capture}"`);
  return parts.join(" ");
}

const BROWSERS: readonly (readonly [RegExp, string])[] = [
  [/SamsungBrowser\/([\d.]+)/, "Samsung Internet"],
  [/EdgA?\/([\d.]+)|EdgiOS\/([\d.]+)/, "Edge"],
  [/OPR\/([\d.]+)/, "Opera"],
  [/Firefox\/([\d.]+)|FxiOS\/([\d.]+)/, "Firefox"],
  [/CriOS\/([\d.]+)|Chrome\/([\d.]+)/, "Chrome"],
  [/Version\/([\d.]+).*Safari/, "Safari"],
];

/** "Samsung Internet 31.0, Android", from the browser's own description of itself. */
export function browserName(userAgent: string): string {
  const system = /iPhone|iPad/.test(userAgent) ? "iOS" : /Android/.test(userAgent) ? "Android"
    : "not a phone or unknown";
  for (const [pattern, name] of BROWSERS) {
    const found = pattern.exec(userAgent);
    if (found !== null) return `${name} ${found.slice(1).find((part) => part !== undefined) ?? ""}, ${system}`;
  }
  return `Unknown browser, ${system}`;
}

/** The files as kind and count: their names are personal and stay on the screen. */
function kinds(files: readonly Got[]): string {
  if (files.length === 0) return "no file";
  const count = new Map<string, number>();
  for (const file of files) {
    const type = file.type === "" ? "unknown type" : file.type;
    count.set(type, (count.get(type) ?? 0) + 1);
  }
  return [...count].map(([type, n]) => `${n}x ${type}`).join(" ");
}

export function summary(browser: string, results: Readonly<Record<number, Result>>, recording: string): string {
  const parts = VARIANTS.flatMap((variant) => {
    const result = results[variant.n];
    if (result === undefined) return [];
    const said = [result.seen === "Other" && result.other ? `Other (${result.other})` : result.seen ?? "?",
      ...(result.files === undefined ? [] : [kinds(result.files)]),
      ...(result.error === undefined ? [] : [`error ${result.error}`])];
    return [`${variant.n}=${said.join(", ")}`];
  });
  return [`File test: ${browser}`, ...(parts.length === 0 ? ["nothing tried"] : parts), `record=${recording}`].join("; ");
}
