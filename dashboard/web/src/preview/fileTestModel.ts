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

/** The ways the menu asks, under their numbers from the first round so that the answers can be compared
 * (2, 4, 5, 6 and 10 to 13 are not used by it any more). */
export const VARIANTS: readonly Variant[] = [
  { n: 1, label: "Pictures only, several", accept: "image/*", multiple: true },
  { n: 3, label: "Videos only, several", accept: "video/*", multiple: true },
  { n: 7, label: "Camera, photo", accept: "image/*", capture: "environment" },
  { n: 8, label: "Camera, video", accept: "video/*", capture: "environment" },
  { n: 9, label: "Sound files", accept: "audio/*", multiple: true },
  { n: 14, label: "Newer file window", multiple: true, picker: true },
  { n: 15, label: "Plain file input", multiple: true },
];

/** What can be noted as opened. A chooser offers several at once, so any number goes together; "nothing"
 * stands alone. */
export const CHOICES = [
  { id: "c-camera", group: "choose", label: "Camera", said: "camera" },
  { id: "c-camcorder", group: "choose", label: "Camcorder", said: "camcorder" },
  { id: "c-myfiles", group: "choose", label: "My Files", said: "my files" },
  { id: "c-files", group: "choose", label: "Files", said: "files" },
  { id: "d-camera", group: "direct", label: "Camera", said: "camera" },
  { id: "d-camcorder", group: "direct", label: "Camcorder", said: "camcorder" },
  { id: "d-files", group: "direct", label: "Files", said: "files" },
  { id: "nothing", group: "rest", label: "Nothing", said: "nothing" },
  { id: "else", group: "rest", label: "Something else", said: "else" },
] as const;
export type Choice = (typeof CHOICES)[number]["id"];

export function toggled(chosen: readonly Choice[], id: Choice): readonly Choice[] {
  if (chosen.includes(id)) return chosen.filter((other) => other !== id);
  return id === "nothing" ? [id] : [...chosen.filter((other) => other !== "nothing"), id];
}

export interface Got {
  readonly name: string;
  readonly type: string;
  readonly size: number;
}

export interface Result {
  readonly opened?: readonly Choice[];
  /** What the tester typed for "Something else". */
  readonly other?: string;
  /** The files of the last try; empty when the chooser was closed without one. */
  readonly files?: readonly Got[];
  /** Why the newer file window failed. */
  readonly error?: string | undefined;
}

/** What inputs and a picker ask for, as said in an explanation. */
export function asks(variant: Variant): string {
  if (variant.picker === true) return "Uses showOpenFilePicker, several files.";
  const parts = [variant.accept === undefined ? "no accept" : `accept="${variant.accept}"`];
  if (variant.multiple === true) parts.push("multiple");
  if (variant.capture !== undefined) parts.push(`capture="${variant.capture}"`);
  return parts.join(" ");
}

export const BROWSERS = ["Samsung Internet", "DuckDuckGo", "Firefox", "Chrome"] as const;
export type Browser = (typeof BROWSERS)[number];

const NAMES: readonly (readonly [RegExp, string])[] = [
  [/SamsungBrowser\/([\d.]+)/, "Samsung Internet"],
  [/(?:DuckDuckGo|Ddg)\/([\d.]+)/, "DuckDuckGo"],
  [/EdgA?\/([\d.]+)|EdgiOS\/([\d.]+)/, "Edge"],
  [/OPR\/([\d.]+)/, "Opera"],
  [/Firefox\/([\d.]+)|FxiOS\/([\d.]+)/, "Firefox"],
  [/CriOS\/([\d.]+)|Chrome\/([\d.]+)/, "Chrome"],
  [/Version\/([\d.]+).*Safari/, "Safari"],
];

export interface Detected {
  /** What the browser calls itself; others may pass for it. */
  readonly name: string;
  readonly version: string;
  readonly system: string;
  /** Preselected only where no other browser would say the same. */
  readonly sure: Browser | undefined;
}

/** `brands`: navigator.userAgentData's, where there is one. */
export function detect(userAgent: string, brands: readonly string[] = []): Detected {
  const system = /iPhone|iPad/.test(userAgent) ? "iOS" : /Android/.test(userAgent) ? "Android"
    : "not a phone or unknown";
  let name = "Unknown browser";
  let version = "";
  for (const [pattern, known] of NAMES) {
    const found = pattern.exec(userAgent);
    if (found !== null) {
      name = known;
      version = found.slice(1).find((part) => part !== undefined) ?? "";
      break;
    }
  }
  // many browsers pass for Chrome; only Chrome itself names the "Google Chrome" brand or is CriOS
  const sure = name === "Chrome" && !brands.includes("Google Chrome") && !/CriOS\//.test(userAgent) ? undefined
    : BROWSERS.find((browser) => browser === name);
  return { name, version, system, sure };
}

/** "Samsung Internet 31.0, Android"; a choice the browser doesn't confirm says what it calls itself. */
export function browserText(found: Detected, chosen: Browser | undefined): string {
  const own = `${found.name} ${found.version}`.trim();
  if (chosen === undefined) return `browser not chosen (says ${own}), ${found.system}`;
  return chosen === found.name ? `${own}, ${found.system}` : `${chosen} (says ${own}), ${found.system}`;
}

/** `menu`: what came of each entry of the new menu. */
export function summary(browser: string, results: Readonly<Record<number, Result>>, recording: string,
  menu: Readonly<Record<string, string>> = {}): string {
  const parts = VARIANTS.flatMap((variant) => {
    const result = results[variant.n];
    const chosen = CHOICES.filter((choice) => result?.opened?.includes(choice.id) === true);
    const of = (group: string): string => chosen.filter((choice) => choice.group === group)
      .map((choice) => choice.said).join("+");
    const said = [
      ...(of("choose") === "" ? [] : [`choose ${of("choose")}`]),
      ...(of("direct") === "" ? [] : [`direct ${of("direct")}`]),
      ...chosen.filter((choice) => choice.group === "rest").map((choice) =>
        choice.id === "else" && result?.other ? `else (${result.other})` : choice.said),
      ...(result?.error === undefined ? [] : [`error ${result.error}`]),
    ];
    return said.length === 0 ? [] : [`${variant.n}: ${said.join(", ")}`];
  });
  return [browser, ...(parts.length === 0 ? ["nothing noted"] : parts),
    ...(recording === NOT_TRIED ? [] : [`record: ${recording}`]),
    ...Object.entries(menu).map(([entry, outcome]) => `menu ${entry}: ${outcome.replace(/;/g, " ")}`)].join("; ");
}

export const NOT_TRIED = "not tried";

export interface Saved {
  readonly browser: Browser | undefined;
  /** Only what was noted: chosen files are not kept. */
  readonly results: Readonly<Record<number, Result>>;
  readonly recording: string;
  readonly menu?: Readonly<Record<string, string>>;
}

export function pack(saved: Saved): string {
  const results = Object.fromEntries(Object.entries(saved.results).map(([n, { opened, other }]) =>
    [n, { ...(opened === undefined ? {} : { opened }), ...(other === undefined ? {} : { other }) }]));
  return JSON.stringify({ ...saved, results });
}

/** What `pack` wrote; anything else in it is left out. */
export function unpack(text: string): Saved {
  const data = JSON.parse(text) as
    { browser?: unknown; results?: unknown; recording?: unknown; menu?: unknown } | null;
  const results: Record<number, Result> = {};
  for (const [n, value] of Object.entries((data?.results ?? {}) as Record<string, unknown>)) {
    const { opened, other } = (value ?? {}) as { opened?: unknown; other?: unknown };
    results[Number(n)] = {
      ...(Array.isArray(opened)
        ? { opened: CHOICES.map((choice) => choice.id).filter((id) => opened.includes(id)) } : {}),
      ...(typeof other === "string" ? { other } : {}),
    };
  }
  const menu = Object.fromEntries(Object.entries((data?.menu ?? {}) as Record<string, unknown>)
    .filter((entry): entry is [string, string] => typeof entry[1] === "string"));
  return { browser: BROWSERS.find((browser) => browser === data?.browser), results,
    recording: typeof data?.recording === "string" ? data.recording : NOT_TRIED,
    ...(Object.keys(menu).length === 0 ? {} : { menu }) };
}
