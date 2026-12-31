// Signing in as the browser knows it (docs/phase6a_plan.md §3.4, §7): who is signed in, which step
// comes next and how a refusal reads, over the typed client. The CSRF token stays in the client's
// memory; nothing is kept anywhere else. Passkeys and the outside provider too (docs/phase6b_plan.md §3.11).
import { inServerWords, type ApiResult, type Client } from "./api/client.ts";
import type { AssertionCredential, FactorRequest, LoginResponse, MeResponse, MeUser, RequestOptions } from "./api/types.gen.ts";
import { getPasskey, type Ceremony, type CredentialSource } from "./auth/webauthn.ts";
import type { Failure, Refused } from "./views/forms.ts";

export type SecondFactor = FactorRequest["kind"];
type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;

export type SessionState =
  | { readonly step: "checking"; readonly error: Failure | null; readonly busy: boolean }
  /** `provider`: the outside sign-in's label, when there is one. `asking`: the browser asks for the passkey;
   * the rest of the step stays usable, and using it ends that request. */
  | { readonly step: "password"; readonly error: Failure | Refused | null; readonly busy: boolean;
      readonly provider?: string; readonly providerOnly?: boolean; readonly asking?: boolean }
  /** `passkey`: another passkey may be the second step (no code need be set up then). */
  | { readonly step: "code"; readonly second_factors: readonly SecondFactor[]; readonly passkey: boolean;
      readonly remember_days: number; readonly error: Failure | Refused | null; readonly busy: boolean;
      readonly asking?: boolean }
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

/** A refusal of a passkey or provider step: the server says why, in words meant for the person. */
export function serverRefusal(error: Refusal): Failure | Refused {
  if (!inServerWords(error) || error.code === "rate_limited" || error.code === "internal") return failureOf(error);
  if (forbiddenReason(error) !== null && staleSession(error)) return { kind: "expired" };
  return { kind: "refused", message: error.message };
}

/** The browser gave no passkey: closing its request is no error (`calm`). */
export function passkeyRefusal(failed: Extract<Ceremony<never>, { readonly ok: false }>): Refused {
  return { kind: "refused", message: failed.message, ...(failed.cancelled ? { calm: true as const } : {}) };
}

// why the provider sent the browser back to /login?error= (dashboard/oidc_login.py ERROR_CODES)
const PROVIDER_ERRORS: Readonly<Record<string, string>> = {
  oidc_expired: "the sign-in took too long, or another tab took it over: try again",
  oidc_provider: "the sign-in service didn't answer: try again",
  oidc_rejected: "the sign-in service's answer couldn't be accepted: try again",
  oidc_groups: "the sign-in service didn't say which groups you are in: the owner has to check its settings",
  oidc_revoked: "your access here was removed: ask the owner",
  oidc_setup: "AFClaude isn't set up yet: open the setup link first",
  oidc_disabled: "signing in with a sign-in service is switched off",
  oidc_rate_limited: "too many tries: try again later",
  // linking one's own account (`/account`)
  oidc_in_use: "the account you signed in with there already has an account here: nothing was linked",
  oidc_linked: "your account is linked already",
  // the step-up's own (`/auth/done`); a link says the first too
  oidc_not_fresh: "the sign-in service didn't ask you to sign in again, so it doesn't confirm it's you: "
    + "try again, or use another way",
  oidc_other_account: "you signed in there with a different account than the one linked here: "
    + "use the linked one",
};

export function providerRefusal(code: string): Refused {
  // own names only: the code comes from the address, where anyone can write "constructor"
  const known = Object.hasOwn(PROVIDER_ERRORS, code) ? PROVIDER_ERRORS[code] : undefined;
  const message = known ?? "signing in with the sign-in service didn't work: try again";
  return { kind: "refused", message };
}

export interface SessionOptions {
  /** `navigator.credentials`; absent or null: no passkeys here. */
  readonly credentials?: CredentialSource | null;
  /** The `error` code of the address the provider sent the browser back to; "" for none. */
  readonly providerError?: string;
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
  private readonly credentials: CredentialSource | null;
  /** The provider's refusal, until the password step has shown it. */
  private notice: Refused | null;
  private provider: string | null = null;
  /** No other way in is open (D-622). */
  private providerOnly = false;
  private askedProvider = false;
  /** The browser's passkey request that is open. */
  private asking: AbortController | null = null;

  constructor(client: Client, initial: SessionState = { step: "checking", error: null, busy: false },
    options: SessionOptions = {}) {
    this.client = client;
    this.current = initial;
    this.credentials = options.credentials ?? null;
    const code = options.providerError ?? "";
    this.notice = code === "" ? null : providerRefusal(code);
  }

  get passkeys(): boolean {
    return this.credentials !== null;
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
  /** Signed out after a change got no answer: the sign-in's page says that it may have been saved. */
  async loadAfterUnansweredChange(): Promise<void> {
    this.notice = { kind: "refused", message: "your change may have been saved: sign in again" };
    await this.load();
  }

  async load(): Promise<void> {
    if (this.current.busy) return;
    this.stopAsking();
    this.set({ ...this.current, busy: true });
    this.apply(await this.me());
  }

  async signIn(username: string, password: string): Promise<void> {
    if (this.current.step !== "password" || this.current.busy) return;
    this.stopAsking();
    const at = this.current;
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
    await this.firstStep(result.value);
  }

  /** Asked once, when the password step is first shown: is there an outside provider to offer? */
  async askProvider(): Promise<void> {
    if (this.askedProvider) return;
    this.askedProvider = true;
    const result = await this.client.api.auth_oidc_info(null);
    const at = this.current;
    if (result.ok) {
      this.provider = result.value.enabled ? result.value.label : null;
      this.providerOnly = result.value.only;
      this.set(at);
      return;
    }
    // said, not swallowed: without this the button would be missing for no visible reason
    this.askedProvider = false;
    if (at.step === "password" && at.error === null) {
      const message = "couldn't check for other ways to sign in: reload the page to see them";
      this.set({ ...at, error: { kind: "refused", message } });
    }
  }

  /** Sends the browser to the provider; `leave` is the way there. */
  async signInWithProvider(leave: (url: string) => void): Promise<void> {
    if (this.current.step !== "password" || this.current.busy) return;
    this.stopAsking();
    const at = this.current;
    this.set({ ...at, error: null, busy: true });
    let result = await this.client.api.auth_oidc_begin({ return_to: "/" });
    if (!result.ok && staleSession(result)) {
      const me = await this.me();
      result = me.ok ? await this.client.api.auth_oidc_begin({ return_to: "/" }) : me;
    }
    if (!result.ok) {
      this.set({ ...at, error: serverRefusal(result), busy: false });
      return;
    }
    leave(result.value.url);
    this.set({ ...at, error: null, busy: false });
  }

  async signInWithPasskey(): Promise<void> {
    const at = this.current;
    if (at.step !== "password" || at.busy || this.asking !== null || this.credentials === null) return;
    this.set({ ...at, error: null, busy: true });
    const failed = (error: Failure | Refused): void => this.set({ ...at, error, busy: false });
    let begin = await this.client.api.auth_passkey_login_begin(null);
    if (!begin.ok && staleSession(begin)) {
      const me = await this.me();
      begin = me.ok ? await this.client.api.auth_passkey_login_begin(null) : me;
    }
    if (!begin.ok) return failed(serverRefusal(begin));
    const signed = await this.ask(this.credentials, at, begin.value);
    if (signed === null) return;
    if (!signed.ok) return failed(passkeyRefusal(signed));
    // a device is remembered at the code step, where that is asked
    const result = await this.client.api.auth_passkey_login_finish({ credential: signed.credential,
      remember_device: false });
    if (!result.ok) return failed(serverRefusal(result));
    await this.firstStep(result.value);
  }

  /** The other passkey in place of a code. */
  async passkeyFactor(remember_device: boolean): Promise<void> {
    const at = this.current;
    if (at.step !== "code" || at.busy || this.asking !== null || !at.passkey || this.credentials === null) return;
    this.set({ ...at, error: null, busy: true });
    const failed = (error: Failure | Refused): void => this.set({ ...at, error, busy: false });
    const begin = await this.client.api.auth_passkey_factor_begin(null);
    if (!begin.ok) return failed(serverRefusal(begin));
    const signed = await this.ask(this.credentials, at, begin.value);
    if (signed === null) return;
    if (!signed.ok) return failed(passkeyRefusal(signed));
    const result = await this.client.api.auth_passkey_factor_finish({ credential: signed.credential,
      remember_device });
    if (!result.ok) return failed(serverRefusal(result));
    this.client.setCsrfToken(result.value.csrf_token);
    if (result.value.signed_in) await this.enter();
    else failed({ kind: "error" });
  }

  async sendCode(kind: SecondFactor, code: string, remember_device: boolean): Promise<void> {
    if (this.current.step !== "code" || this.current.busy) return;
    this.stopAsking();
    const at = this.current;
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

  /** `me` as another part of the page just read it: the role or the name may be others now. */
  read(me: MeResponse): void {
    this.apply({ ok: true, value: me });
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

  /** The browser's passkey request, over the step `at`. Null: the person went another way meanwhile. */
  private async ask(credentials: CredentialSource, at: Extract<SessionState, { readonly step: "password" | "code" }>,
    options: RequestOptions): Promise<Ceremony<AssertionCredential> | null> {
    const asking = new AbortController();
    this.asking = asking;
    this.set({ ...at, error: null, busy: false, asking: true });
    const signed = await getPasskey(credentials, options, asking.signal);
    if (this.asking !== asking) return null;
    this.asking = null;
    this.set({ ...at, error: null, busy: true });
    return signed;
  }

  /** Another way in was taken: the browser's request closes, and its answer counts for nothing. */
  private stopAsking(): void {
    this.asking?.abort();
    this.asking = null;
    if (this.current.step === "password" || this.current.step === "code") {
      const { asking: _, ...rest } = this.current;
      this.current = rest;
    }
  }

  /** What a name and password, or a passkey, led to. */
  private async firstStep(answer: LoginResponse): Promise<void> {
    const { signed_in, csrf_token, second_factors, second_factor_passkey, remember_days } = answer;
    this.client.setCsrfToken(csrf_token);
    if (signed_in) await this.enter();
    else if (second_factors.length === 0 && !second_factor_passkey) {
      this.set({ step: "password", error: { kind: "error" }, busy: false });
    } else {
      this.set({ step: "code", second_factors, passkey: second_factor_passkey === true, remember_days, error: null,
        busy: false });
    }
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
    else if (me.value.user === null) {
      this.set({ step: "password", error: this.notice, busy: false });
      this.notice = null;
    } else {
      this.notice = null;
      this.set({ step: "signed_in", user: me.value.user, time_zone: me.value.time_zone, problem: null, busy: false });
    }
  }

  private set(next: SessionState): void {
    this.current = next.step === "password" && this.provider !== null ? { ...next, provider: this.provider, ...(this.providerOnly ? { providerOnly: true } : {}) } : next;
    for (const listener of this.listeners) listener(this.current);
  }
}
