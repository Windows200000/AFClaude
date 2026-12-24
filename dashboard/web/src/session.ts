// Signing in as the browser knows it (docs/phase6a_plan.md §3.4, §7): who is signed in, which step
// comes next and how a refusal reads, over the typed client. The CSRF token stays in the client's
// memory; nothing is kept anywhere else.
import type { ApiResult, Client } from "./api/client.ts";
import type { FactorRequest, MeResponse, MeUser } from "./api/types.gen.ts";
import type { Failure, Refused } from "./views/forms.ts";

export type SecondFactor = FactorRequest["kind"];
type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;

export type SessionState =
  | { readonly step: "checking"; readonly error: Failure | null; readonly busy: boolean }
  | { readonly step: "password"; readonly error: Failure | Refused | null; readonly busy: boolean }
  | { readonly step: "code"; readonly second_factors: readonly SecondFactor[]; readonly remember_days: number;
      readonly error: Failure | null; readonly busy: boolean }
  /** `problem`: the last sign-out failed. A role of null is "no access yet". */
  | { readonly step: "signed_in"; readonly user: MeUser; readonly time_zone: string; readonly problem: Failure | null;
      readonly busy: boolean;
      /** The last try to save the time zone failed. */
      readonly zone_error?: Failure };

/** `details.reason` of a 403, when the server gives one ("no_session", "csrf_token", "no_second_factor"). */
export function forbiddenReason(error: Refusal): string | null {
  const reason = error.details?.["reason"];
  return typeof reason === "string" ? reason : null;
}

/** A 403 that asking `me` again may cure: the cookie's session is gone, or the token isn't its own.
 * Without a reason it can't be told apart, so it counts too. */
export function staleSession(error: Refusal): boolean {
  const reason = forbiddenReason(error);
  return error.code === "forbidden" && (reason === null || reason === "no_session" || reason === "csrf_token");
}

export function failureOf(error: Refusal): Failure {
  switch (error.code) {
    case "validation": return { kind: "wrong" };
    case "rate_limited": {
      const seconds = error.details?.["retry_after_s"];
      return typeof seconds === "number" && seconds > 0
        ? { kind: "locked", minutes: Math.ceil(seconds / 60) } : { kind: "locked" };
    }
    case "unavailable":
    case "maintenance": return { kind: "away" };
    default: return { kind: "error" };
  }
}

function passwordFailure(error: Refusal): Failure | Refused {
  return forbiddenReason(error) === "no_second_factor"
    ? { kind: "refused", message: error.message } : failureOf(error);
}

/** In the code step a 401 or 403 means that the half login ran out: start over. */
function codeFailure(error: Refusal): Failure {
  return error.code === "unauthenticated" || error.code === "forbidden" ? { kind: "expired" } : failureOf(error);
}

/** One browser's way in and out. Each call does nothing while another is under way. */
export class SignInSession {
  private current: SessionState;
  private readonly client: Client;
  private readonly listeners = new Set<(state: SessionState) => void>();

  constructor(client: Client, initial: SessionState = { step: "checking", error: null, busy: false }) {
    this.client = client;
    this.current = initial;
  }

  get state(): SessionState {
    return this.current;
  }

  subscribe(listener: (state: SessionState) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** Asks `me` who is signed in, which also gets the token the next post needs (a new pre-session
   * after one ran out). Also "Try again" and "Start over". */
  async load(): Promise<void> {
    if (this.current.busy) return;
    this.set({ ...this.current, busy: true });
    this.apply(await this.me());
  }

  async signIn(username: string, password: string): Promise<void> {
    const at = this.current;
    if (at.step !== "password" || at.busy) return;
    this.set({ ...at, busy: true });
    let result = await this.client.api.auth_login({ username, password });
    // the page stayed open past its pre-session's life: a new one, and once more
    if (!result.ok && staleSession(result)) {
      const me = await this.me();
      result = me.ok ? await this.client.api.auth_login({ username, password }) : me;
    }
    if (!result.ok) {
      this.set({ step: "password", error: passwordFailure(result), busy: false });
      return;
    }
    const { signed_in, csrf_token, second_factors, remember_days } = result.value;
    this.client.setCsrfToken(csrf_token);
    if (signed_in) await this.enter();
    else if (second_factors.length === 0) this.set({ step: "password", error: { kind: "error" }, busy: false });
    else this.set({ step: "code", second_factors, remember_days, error: null, busy: false });
  }

  async sendCode(kind: SecondFactor, code: string, remember_device: boolean): Promise<void> {
    const at = this.current;
    if (at.step !== "code" || at.busy) return;
    this.set({ ...at, busy: true });
    const result = await this.client.api.auth_factor({ kind, code, remember_device });
    if (!result.ok) {
      this.set({ ...at, error: codeFailure(result), busy: false });
      return;
    }
    this.client.setCsrfToken(result.value.csrf_token);
    if (result.value.signed_in) await this.enter();
    else this.set({ ...at, error: { kind: "error" }, busy: false });
  }

  async signOut(): Promise<void> {
    const at = this.current;
    if (at.step !== "signed_in" || at.busy) return;
    this.set({ ...at, busy: true });
    let result = await this.client.api.auth_logout(null);
    if (!result.ok && (result.code === "unauthenticated" || staleSession(result))) {
      // the session may be gone already
      const me = await this.me();
      if (me.ok && me.value.user === null) {
        this.apply(me);
        return;
      }
      result = me.ok ? await this.client.api.auth_logout(null) : me;
    }
    if (!result.ok) {
      this.set({ ...at, problem: failureOf(result), busy: false });
      return;
    }
    this.client.setCsrfToken(null);
    this.apply(await this.me());
  }

  /** The display time zone, asked for once (D-148). */
  async saveTimeZone(time_zone: string): Promise<void> {
    const at = this.current;
    if (at.step !== "signed_in" || at.busy) return;
    this.set({ ...at, busy: true });
    let result = await this.client.api.account_time_zone({ time_zone });
    if (!result.ok && (result.code === "unauthenticated" || staleSession(result))) {
      const me = await this.me();
      // signed out, or someone else signed in in another tab: the choice wasn't theirs
      if (me.ok && me.value.user?.id !== at.user.id) return this.apply(me);
      result = me.ok ? await this.client.api.account_time_zone({ time_zone }) : me;
    }
    if (!result.ok) return this.set({ ...at, zone_error: failureOf(result), busy: false });
    this.apply(await this.me());
  }

  /** After the last step: `me` says who it is. */
  private async enter(): Promise<void> {
    const me = await this.me();
    // nobody, right after signing in: the browser did not keep the session
    if (me.ok && me.value.user === null) this.set({ step: "password", error: { kind: "error" }, busy: false });
    else this.apply(me);
  }

  private async me(): Promise<ApiResult<MeResponse>> {
    const result = await this.client.api.me(null);
    if (result.ok) this.client.setCsrfToken(result.value.csrf_token);
    return result;
  }

  private apply(me: ApiResult<MeResponse>): void {
    if (!me.ok) this.set({ step: "checking", error: failureOf(me), busy: false });
    else if (me.value.user === null) this.set({ step: "password", error: null, busy: false });
    else {
      this.set({ step: "signed_in", user: me.value.user, time_zone: me.value.time_zone, problem: null, busy: false });
    }
  }

  private set(next: SessionState): void {
    this.current = next;
    for (const listener of this.listeners) listener(next);
  }
}
