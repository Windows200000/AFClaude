// The part of AFClaude installed on the server itself and its memory protection, as two lines of the Server
// page: the word in its status colour, the sentence, what can be pressed or typed (docs/host_part_update_plan.md
// §3 and §4).
import { formatWhen } from "../format.ts";

export type PartState =
  | { readonly state: "current"; readonly version: number }
  | { readonly state: "ready"; readonly version: number; readonly installed: number }
  | { readonly state: "installing"; readonly since: string }
  | { readonly state: "failed"; readonly at: string; readonly reason: string; readonly installed: number }
  | { readonly state: "old" }
  | { readonly state: "newer"; readonly command: string }
  | { readonly state: "silent"; readonly reason: string; readonly lastAt: string }
  | { readonly state: "cannot"; readonly reason: string; readonly command: string }
  /** Kubernetes: nothing on a server is AFClaude's to renew from here. */
  | { readonly state: "unmanaged" };

export type GuardState =
  | { readonly state: "on"; readonly lastAt: string; readonly limitGb: number }
  | { readonly state: "idle" }
  | { readonly state: "down"; readonly reason: string }
  | { readonly state: "needsUpdate" }
  | { readonly state: "unmanaged" };

export interface HostPart {
  /** Where AFClaude runs, which changes what can be done from the page. */
  readonly platform: "docker" | "coolify" | "kubernetes";
  readonly part: PartState;
  readonly guard: GuardState;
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

/** Coolify: as any server, but the update is typed on the server, not pressed (D-720). */
export const UPDATE_LINE = "cd /srv/example/afclaude && docker/install_host_bridge.sh --renew 19 9c2a71e4";

export function partLine(host: HostPart, clock: Clock): Line {
  const { part } = host;
  const coolify = host.platform === "coolify";
  const untested = coolify ? " Not yet tested under Coolify." : "";
  switch (part.state) {
    case "current":
      return { word: "Up to date", tone: "ok", text: `Version ${part.version} is installed.${untested}` };
    case "ready": {
      const ready = `Version ${part.version} is ready, version ${part.installed} is installed.`;
      return coolify
        ? { word: "Update ready", tone: "wait", command: UPDATE_LINE,
          text: `${ready} Type this line on the server.${untested}` }
        : { word: "Update ready", tone: "wait", press: "Install now",
          text: `${ready} AFClaude keeps running and installs it when no session is working.` };
    }
    case "installing":
      return { word: "Installing", tone: "wait", text: `Being installed since ${clockTime(part.since, clock)}.` };
    case "failed":
      return { word: "Update failed", tone: "error", press: "Try again",
        text: `At ${clockTime(part.at, clock)}: ${part.reason}. Version ${part.installed} is still running.` };
    case "old":
      return { word: "Too old", tone: "error", press: "Install now",
        text: "It is too old for this AFClaude, so no new sessions start." };
    case "newer":
      return { word: "Newer than AFClaude", tone: "error", command: part.command,
        text: "No new sessions start. Update AFClaude by typing this line on the server." };
    case "silent":
      return { word: "No answer", tone: "error",
        text: `The server doesn't answer: ${part.reason}. Last answer ${clockTime(part.lastAt, clock)}.` };
    case "cannot":
      return { word: "Can't install here", tone: "error", command: part.command,
        text: `${part.reason}. Type this line on the server instead.` };
    case "unmanaged":
      return { word: "Not managed here", tone: "plain", text: "AFClaude can't update it from Kubernetes." };
  }
}

export function guardLine(host: HostPart, clock: Clock): Line {
  const { guard } = host;
  switch (guard.state) {
    case "on":
      return { word: "On", tone: "ok",
        text: `Claude's commands can use up to ${guard.limitGb} GB together. Last sign of life ${since(guard.lastAt, clock.now)}.` };
    case "idle":
      return { word: "Waiting", tone: "plain", text: "It starts with the next session." };
    case "down":
      return { word: "Not running", tone: "error", text: `${guard.reason}. No new sessions start.` };
    case "needsUpdate":
      return { word: "Off", tone: "wait", text: "It needs the update above." };
    case "unmanaged":
      return { word: "Not managed here", tone: "plain", text: "AFClaude can't manage memory in Kubernetes. Set "
        + "resources.limits.memory for its containers there. Claude sessions need a server of their own." };
  }
}
