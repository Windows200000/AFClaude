// The one way a page writes (docs/phase7_plan.md §3.1): send, ask for the fresh sign-in where the server wants
// it, then `done` (read the page again) or `failed` (bring the block back and say why). What a person typed is
// part of that line, whatever failed, so it is never lost (D-235).
import type { ConfirmStepUp } from "../accountPage.ts";
import { inServerWords, type ApiResult } from "../api/client.ts";
import type { ErrorCode } from "../api/types.gen.ts";

export interface Press {
  readonly send: () => Promise<ApiResult<unknown>>;
  /** Said when the server has no words for the person. */
  readonly otherwise: string;
  /** Said when the item left in the meantime. */
  readonly gone?: string;
  readonly onSignedOut: () => void;
  readonly confirm?: ConfirmStepUp | undefined;
  /** Ends the wait for the fresh sign-in: the page is gone. */
  readonly signal?: AbortSignal;
  /** What the person typed for this press, and who they are. */
  readonly typed?: { readonly user: number; readonly text: string };
  readonly done?: () => void;
  /** `line` null: nothing of its own to say (signed out, or the sign-in was called off). `code`: why the server
   * refused, when it did. */
  readonly failed?: (line: string | null, code?: ErrorCode) => void;
}

// refusals whose words the server wrote for the person
const SERVER_WORDS: ReadonlySet<ErrorCode> = new Set<ErrorCode>(["conflict", "validation", "rate_limited"]);
/** Lines that have to outlast the page, per person: signing in again takes it away. In memory only: nothing
 * typed goes into web storage, so a full load of the site (a sign-in provider's redirect) drops them. */
const kept = new Map<number, string>();

/** The line kept for this person since they were signed out, once. */
export function takeKept(user: number): string | null {
  const line = kept.get(user) ?? null;
  kept.delete(user);
  return line;
}

export async function write(press: Press): Promise<void> {
  const withTyped = (said: string): string =>
    press.typed === undefined ? said : `${said} What you wrote: “${press.typed.text}”`;
  const fail = (said: string | null, code?: ErrorCode): void =>
    press.failed?.(said === null ? null : withTyped(said), code);
  let result: ApiResult<unknown>;
  try {
    result = await press.send();
    if (!result.ok && result.code === "step_up_required" && press.confirm !== undefined) {
      if (!await press.confirm(result, press.signal ?? new AbortController().signal)) {
        fail(press.typed === undefined ? null : "Not sent.");
        return;
      }
      result = await press.send();
    }
  } catch (error) {
    fail(press.otherwise);
    throw error;
  }
  if (result.ok) {
    press.done?.();
    return;
  }
  if (result.code === "unauthenticated") {
    if (press.typed !== undefined) kept.set(press.typed.user, withTyped("You were signed out before this was sent."));
    press.onSignedOut();
    fail(press.typed === undefined ? null : "You are signed out.");
    return;
  }
  if (result.code === "not_found" && press.gone !== undefined) fail(press.gone, result.code);
  else {
    fail(SERVER_WORDS.has(result.code) && inServerWords(result) ? result.message : press.otherwise, result.code);
  }
}
