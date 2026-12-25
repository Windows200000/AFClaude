// Asking for the microphone, and what can be said when it does not come. A granted prompt can still end in
// NotAllowedError (the phone blocks the browser app), so a notice never says who refused.

export type PermissionSaid = "granted" | "denied" | "prompt" | "unknown";

export interface MicFailure {
  /** The error's name, or "unsupported" where the page has nothing to record with. */
  readonly name: string;
  readonly message: string;
  readonly before: PermissionSaid;
  readonly after: PermissionSaid;
  /** Until the error: at once means that no question was shown. */
  readonly ms: number;
  readonly secure: boolean;
  readonly framed: boolean;
  /** The page's permissions policy, where the browser tells. */
  readonly policy: "allowed" | "blocked" | "unknown";
}

export type MicAnswer =
  { readonly stream: MediaStream; readonly before: PermissionSaid; readonly after: PermissionSaid }
  | { readonly stream: null; readonly failure: MicFailure };

/** Faster than anyone answers a question. */
const AT_ONCE = 500;

export function canRecord(): boolean {
  return typeof navigator !== "undefined" && navigator.mediaDevices?.getUserMedia !== undefined
    && typeof MediaRecorder !== "undefined";
}

async function permissionState(): Promise<PermissionSaid> {
  try {
    const status = await navigator.permissions.query({ name: "microphone" as PermissionName });
    return status.state;
  } catch {
    // no such query here (it throws in some browsers): said as unknown
    return "unknown";
  }
}

interface Policy {
  readonly allowsFeature?: (feature: string) => boolean;
}

function pageFacts(): Pick<MicFailure, "secure" | "framed" | "policy"> {
  const page = (typeof document === "undefined" ? {} : document) as
    { readonly permissionsPolicy?: Policy; readonly featurePolicy?: Policy };
  const allowed = (page.permissionsPolicy ?? page.featurePolicy)?.allowsFeature?.("microphone");
  const view = typeof window === "undefined" ? undefined : window;
  return {
    secure: view?.isSecureContext !== false,
    framed: view?.top !== undefined && view.top !== view.self,
    policy: allowed === undefined ? "unknown" : allowed ? "allowed" : "blocked",
  };
}

export async function askMicrophone(now: () => number = () => performance.now()): Promise<MicAnswer> {
  if (!canRecord()) {
    return { stream: null, failure: { name: "unsupported", message: "", before: "unknown", after: "unknown",
      ms: 0, ...pageFacts() } };
  }
  const before = await permissionState();
  const asked = now();
  try {
    const stream = await navigator.mediaDevices.getUserMedia({ audio: true });
    return { stream, before, after: await permissionState() };
  } catch (error) {
    const ms = Math.round(now() - asked);
    return { stream: null, failure: {
      name: error instanceof Error ? error.name : String(error),
      message: error instanceof Error ? error.message : "",
      before, after: await permissionState(), ms, ...pageFacts(),
    } };
  }
}

/** What did not work and where to allow it, in plain words. */
export function micNotice(failure: MicFailure): string {
  if (failure.name === "unsupported") {
    return failure.secure ? "This browser can't record in the page."
      : "Recording needs a secure address (https).";
  }
  if (failure.policy === "blocked") {
    return failure.framed ? "The page around this one keeps the microphone from it."
      : "This site's own headers keep the microphone off.";
  }
  if (failure.name === "NotFoundError") return "No microphone was found on this device.";
  if (failure.name === "NotReadableError") {
    return "The microphone did not start: close other apps that use it, and check that the phone's settings "
      + "let this browser use it.";
  }
  if (failure.name !== "NotAllowedError" && failure.name !== "SecurityError") {
    return `The microphone failed (${failure.name}).`;
  }
  if (failure.after === "denied") {
    return "The microphone is blocked for this site. Allow it in the site's permissions (the icon beside the "
      + "address).";
  }
  if (failure.after === "granted") {
    return "The site may use the microphone, but the browser got none. Allow the microphone for the browser "
      + "app in the phone's settings.";
  }
  if (failure.ms < AT_ONCE) {
    return "The microphone is blocked, and no question was shown. Allow it for the browser app in the phone's "
      + "settings, and in this site's permissions.";
  }
  return "The microphone did not open. Try again and allow it; if you did, allow it for the browser app in the "
    + "phone's settings.";
}

/** The details on one line, without ";" (the File test's summary splits on it). */
export function micReport(failure: MicFailure): string {
  const message = failure.message.replace(/[;\s]+/g, " ").trim().slice(0, 80);
  return [failure.name, ...(message === "" ? [] : [`"${message}"`]), `${failure.ms} ms`,
    `permission ${failure.before} then ${failure.after}`, `secure ${failure.secure ? "yes" : "no"}`,
    `framed ${failure.framed ? "yes" : "no"}`, `policy ${failure.policy}`].join(", ");
}
