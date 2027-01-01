// The part of AFClaude installed on the server itself and its memory protection, as two lines of the Server
// page: the word in its status colour, the sentence, what can be pressed or typed (docs/host_part_update_plan.md
// §3 and §4).
import { formatWhen } from "../format.ts";

/** Where an update has to be made that AFClaude can't make itself. */
export type Environment = "coolify" | "kubernetes" | "other";

export type PartState =
  | { readonly state: "current"; readonly version: number }
  | { readonly state: "ready"; readonly version: number; readonly installed: number }
  | { readonly state: "available"; readonly environment: Environment; readonly version: number;
    readonly installed: number; readonly command?: string }
  | { readonly state: "installing"; readonly since: string | null }
  /** `command` instead of the button where the page can't try again; `lost`: the old version is not running either. */
  | { readonly state: "failed"; readonly at: string | null; readonly reason: string; readonly installed: number;
    readonly command?: string; readonly lost?: boolean }
  /** Without a command the button installs it. */
  | { readonly state: "old"; readonly command?: string }
  | { readonly state: "newer"; readonly command: string }
  | { readonly state: "silent"; readonly reason: string; readonly lastAt: string | null }
  | { readonly state: "cannot"; readonly reason: string; readonly command: string }
  | { readonly state: "broken" }
  /** Nothing recent is known: never an old state as if new. */
  | { readonly state: "unknown"; readonly lastAt: string | null }
  /** Kubernetes: nothing on a server is AFClaude's to renew from here. */
  | { readonly state: "unmanaged" };

export type GuardState =
  | { readonly state: "on"; readonly lastAt: string; readonly limitGb?: number }
  | { readonly state: "idle" }
  | { readonly state: "down"; readonly reason: string }
  | { readonly state: "needsUpdate" }
  | { readonly state: "unknown" }
  | { readonly state: "unmanaged" };

export interface HostPart {
  /** Where AFClaude runs, which changes what can be done from the page. */
  readonly platform: "docker" | "coolify" | "kubernetes";
  readonly part: PartState;
  readonly guard: GuardState;
  /** The button was pressed and the runner has not answered yet. */
  readonly asked?: boolean;
  /** The runner's answer to a press it did not carry out, in its words. */
  readonly said?: string;
}

export interface Line {
  /** The word on the status patch. */
  readonly word: string;
  readonly tone: "ok" | "wait" | "error" | "plain";
  readonly text: string;
  /** A line to type on the server. */
  readonly command?: string;
  readonly press?: "Install now" | "Try again";
}

interface Clock {
  readonly now: string;
  readonly timeZone: string;
}

function clockTime(at: string, clock: Clock): string {
  const when = formatWhen(at, clock.now, clock.timeZone);
  const time = `${when.hour}:${when.minutes ?? "00"}`;
  return when.day === "today" ? time : `${when.day} ${time}`;
}

function since(at: string, now: string): string {
  const seconds = Math.max(0, Math.floor((Date.parse(now) - Date.parse(at)) / 1000));
  const [count, unit] = seconds < 60 ? [seconds, "second"] : [Math.floor(seconds / 60), "minute"];
  return `${count} ${unit}${count === 1 ? "" : "s"} ago`;
}

const WHERE: Readonly<Record<Environment, string>> = {
  coolify: "in Coolify, where AFClaude runs", kubernetes: "in Kubernetes, where AFClaude runs",
  other: "in the environment AFClaude runs in",
};

/** A reason as a sentence of its own. */
const sentence = (text: string): string => /[.!?…]$/.test(text) ? text : `${text}.`;

function stateLine(host: HostPart, clock: Clock): Line {
  const { part } = host;
  const untested = host.platform === "coolify" ? " Not yet tested under Coolify." : "";
  switch (part.state) {
    case "current":
      return { word: "Up to date", tone: "ok", text: `Version ${part.version} is installed.${untested}` };
    case "ready":
      return { word: "Update ready", tone: "wait", press: "Install now",
        text: `Version ${part.version} is ready, version ${part.installed} is installed. AFClaude keeps running and `
          + "installs it when no session is working." };
    case "available":
      return { word: "Update available", tone: "wait", ...(part.command === undefined ? {} : { command: part.command }),
        text: `Version ${part.version} is ready, version ${part.installed} is installed. It has to be updated ${
          WHERE[part.environment]}${part.command === undefined ? "." : ": type this line on the server."}${untested}` };
    case "installing":
      return { word: "Installing", tone: "wait", text: part.since === null ? "Being installed."
        : `Being installed since ${clockTime(part.since, clock)}.` };
    case "failed": {
      const at = part.at === null ? "" : `At ${clockTime(part.at, clock)}: `;
      const still = part.lost === true ? "The old version could not be put back. Type this line on the server to repair it."
        : `Version ${part.installed} is still running.${part.command === undefined ? "" : " To try again, type this line on the server."}`;
      return { word: "Update failed", tone: "error", text: `${at}${sentence(part.reason)} ${still}`,
        ...(part.command === undefined ? { press: "Try again" as const } : { command: part.command }) };
    }
    case "old":
      return { word: "Too old", tone: "error",
        ...(part.command === undefined ? { press: "Install now" as const,
          text: "It is too old for this AFClaude, so no new sessions start." }
          : { command: part.command,
            text: "It is too old for this AFClaude, so no new sessions start. Type this line on the server." }) };
    case "newer":
      return { word: "Newer than AFClaude", tone: "error", command: part.command,
        text: "No new sessions start. Update AFClaude by typing this line on the server." };
    case "silent":
      return { word: "No answer", tone: "error", text: `The server doesn't answer: ${sentence(part.reason)}${
        part.lastAt === null ? "" : ` Last answer ${clockTime(part.lastAt, clock)}.`}` };
    case "cannot":
      return { word: "Can't install here", tone: "error", command: part.command,
        text: `${sentence(part.reason)} Type this line on the server instead.` };
    case "broken":
      return { word: "Not right", tone: "error", text: "The last check of the installed part failed." };
    case "unknown":
      return { word: "Not known", tone: "plain", text: part.lastAt === null ? "Nothing has been heard about it yet."
        : `Nothing recent is known. Last looked at ${clockTime(part.lastAt, clock)}.` };
    case "unmanaged":
      return { word: "Not managed here", tone: "plain", text: "AFClaude can't update it from Kubernetes." };
  }
}

/** The state, and what became of a press. */
export function partLine(host: HostPart, clock: Clock): Line {
  const line = stateLine(host, clock);
  if (host.asked === true) {
    const { press: _, ...rest } = line;
    return { ...rest, text: `${line.text} Asked for: the answer comes within a minute.` };
  }
  return host.said === undefined ? line : { ...line, text: `${line.text} The answer to your press: ${sentence(host.said)}` };
}

export function guardLine(host: HostPart, clock: Clock): Line {
  const { guard } = host;
  switch (guard.state) {
    case "on":
      return { word: "On", tone: "ok", text: `${guard.limitGb === undefined ? ""
        : `Claude's commands can use up to ${guard.limitGb} GB together. `}Last sign of life ${since(guard.lastAt, clock.now)}.` };
    case "idle":
      return { word: "Waiting", tone: "plain", text: "It starts with the next session." };
    case "down":
      return { word: "Not running", tone: "error", text: `${sentence(guard.reason)} No new sessions start.` };
    case "unknown":
      return { word: "Not known", tone: "plain", text: "Nothing recent is known about it." };
    case "needsUpdate":
      return { word: "Off", tone: "wait", text: "It needs the update above." };
    case "unmanaged":
      return { word: "Not managed here", tone: "plain", text: "AFClaude can't manage memory in Kubernetes. Set "
        + "resources.limits.memory for its containers there. Claude sessions need a server of their own." };
  }
}
