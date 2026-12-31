// The account page as the browser knows it (docs/phase6a_plan.md §5 S7b, §7): the person's own sign-in,
// its changes (some ask for a step-up first, auth/stepup.ts), over the typed client. New secrets stay in memory
// only while their screen is open; a password is never kept: it is read from its form when sent. Whoever
// is signed out, or finds another person signed in, is handed back to the sign-in with nothing left here.
import type { ApiResult, Client } from "./api/client.ts";
import type { AccountResponse, PasskeyView } from "./api/types.gen.ts";
import { createPasskey, type CredentialSource } from "./auth/webauthn.ts";
import { failureOf, forbiddenReason, passkeyRefusal, providerRefusal, serverRefusal,
  staleSession } from "./session.ts";
import type { AppSecret } from "./views/auth.ts";
import type { Failure, Refused, Reply } from "./views/forms.ts";

type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;

/** The authenticator app being replaced, or how that ended. */
export type AppChange =
  | { readonly step: "adding"; readonly app: AppSecret; readonly error?: Failure }
  | { readonly step: "done" }
  | { readonly step: "failed"; readonly error: Failure };

/** New recovery codes waiting to be saved, or how that ended. */
export type CodesChange =
  | { readonly step: "saving"; readonly codes: readonly string[]; readonly set_id: string;
      readonly error?: Failure }
  | { readonly step: "done" }
  | { readonly step: "failed"; readonly error: Failure };

export interface AccountState {
  /** Null until it is loaded, and again when it couldn't be loaded. */
  readonly overview: AccountResponse | null;
  readonly busy: boolean;
  /** The last change without a form of its own (or the loading) failed. */
  readonly problem: Failure | Refused | null;
  /** The answer to the last password change. */
  readonly password?: Reply;
  readonly app?: AppChange;
  readonly codes?: CodesChange;
  /** Loaded with the overview. */
  readonly passkeys: readonly PasskeyView[];
  /** A synced passkey that is kept only once its warning is read (D-159). */
  readonly synced?: { readonly id: number; readonly warning: string };
}

type Patch = { readonly [K in keyof AccountState]?: AccountState[K] | undefined };

const EMPTY: AccountState = { overview: null, busy: false, problem: null, passkeys: [] };

export interface NewPasswordValues {
  readonly current: string;
  readonly next: string;
}

/** Asks the person to confirm it's them after `refusal` (auth/stepup.ts). True: send the change again. */
export type ConfirmStepUp = (refusal: Refusal, signal: AbortSignal) => Promise<boolean>;

// refusals whose words are written for the person
const SAID: readonly Refusal["code"][] = ["forbidden", "not_found", "conflict", "last_way_in", "passkey_limit"];

function explained(error: Refusal): Failure | Refused {
  return SAID.includes(error.code) ? { kind: "refused", message: error.message } : failureOf(error);
}

/** What linking the sign-in provider needs of the browser. */
export interface ProviderLink {
  /** Leaves the page for the provider's. */
  readonly go: (url: string) => void;
  /** Why the provider sent the browser back to `/account?error=`, once; "" for none. */
  readonly refusal: () => string;
}

/** One account page. Each change does nothing while another is under way. */
export class AccountPage {
  private current: AccountState = EMPTY;
  private readonly client: Client;
  private readonly user: { readonly id: number; readonly name: string };
  private readonly onLeave: (changeUnanswered: boolean) => void;
  private readonly confirm: ConfirmStepUp;
  private readonly credentials: CredentialSource | null;
  private readonly link: ProviderLink | null;
  private readonly listeners = new Set<(state: AccountState) => void>();
  /** Aborted when the screen closes: a step-up it waits for ends with it. */
  private readonly gone = new AbortController();
  /** A change that may replace the session got no answer, and the session hasn't answered since. */
  private unsure = false;
  private closed = false;
  /** The browser's passkey request that is open. */
  private asking: AbortController | null = null;

  /** `onLeave`: this person isn't signed in here any more; true: a change may have been saved all the same. */
  constructor(client: Client, user: { readonly id: number; readonly name: string },
              onLeave: (changeUnanswered: boolean) => void, confirm: ConfirmStepUp,
              credentials: CredentialSource | null = null, link: ProviderLink | null = null) {
    this.client = client;
    this.user = user;
    this.onLeave = onLeave;
    this.confirm = confirm;
    this.credentials = credentials;
    this.link = link;
  }

  get canPasskey(): boolean {
    return this.credentials !== null;
  }

  get state(): AccountState {
    return this.current;
  }

  subscribe(listener: (state: AccountState) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** The screen closed: codes and keys are dropped, and late answers change nothing. */
  close(): void {
    this.closed = true;
    this.asking?.abort();
    this.gone.abort();
    this.listeners.clear();
    this.current = EMPTY;
  }

  /** Also "Try again". */
  async load(): Promise<void> {
    if (this.current.busy) return;
    this.set({ busy: true, problem: null });
    await this.reload();
    const code = this.link?.refusal() ?? "";
    // never over the loading's own failure
    if (code !== "" && this.current.problem === null) this.set({ problem: providerRefusal(code) });
    this.set({ busy: false });
  }

  async changePassword(read: () => NewPasswordValues): Promise<void> {
    await this.change(() => {
      const { current, next } = read();
      return this.client.api.account_password({ current_password: current, new_password: next });
    }, async () => {
      this.set({ password: { kind: "changed" } });
      await this.reload();
    }, async (error) => {
      if (await this.unanswered(error)) return;
      if (error.code === "conflict" || error.details?.["field"] === "new_password") {
        this.set({ password: { kind: "refused", message: error.message } });
      } else this.set({ password: failureOf(error) });
    }, { password: undefined });
  }

  async replaceApp(): Promise<void> {
    await this.change(() => this.client.api.account_app_begin(null),
      (value) => this.set({ app: { step: "adding", app: { qr: value.qr_svg, secret: value.seed_base32 } } }),
      (error) => this.set({ problem: explained(error) }), { app: undefined });
  }

  async confirmApp(code: string): Promise<void> {
    const at = this.current.app;
    if (at?.step !== "adding") return;
    await this.change(() => this.client.api.account_app_confirm({ code }), async () => {
      this.set({ app: { step: "done" } });
      await this.reload();
    }, (error) => this.set({ app: error.code === "conflict"
      ? { step: "failed", error: { kind: "expired" } }
      : { step: "adding", app: at.app, error: failureOf(error) } }));
  }

  /** Keeps the old app. */
  cancelApp(): void {
    if (!this.current.busy) this.set({ app: undefined });
  }

  async newCodes(): Promise<void> {
    await this.change(() => this.client.api.account_recovery_codes_begin(null),
      (value) => this.set({ codes: { step: "saving", codes: value.recovery_codes, set_id: value.set_id } }),
      (error) => this.set({ problem: explained(error) }), { codes: undefined });
  }

  /** "I saved them": from now on they are the codes. */
  async codesSaved(): Promise<void> {
    const at = this.current.codes;
    if (at?.step !== "saving") return;
    const { codes, set_id } = at;
    await this.change(() => this.client.api.account_recovery_codes_confirm({ set_id }), async () => {
      this.set({ codes: { step: "done" } });
      await this.reload();
    }, (error) => this.set({ codes: error.code === "conflict"
      ? { step: "failed", error: { kind: "expired" } }
      : { step: "saving", codes, set_id, error: failureOf(error) } }));
  }

  /** Keeps the old codes. */
  cancelCodes(): void {
    if (!this.current.busy) this.set({ codes: undefined });
  }

  async addPasskey(): Promise<void> {
    const credentials = this.credentials;
    if (credentials === null) return;
    const failed = (error: Refusal): void => this.set({ problem: serverRefusal(error) });
    await this.change(() => this.client.api.auth_passkey_register_begin(null), async (options) => {
      this.asking = new AbortController();
      const made = await createPasskey(credentials, options, this.asking.signal);
      this.asking = null;
      if (this.closed) return;
      if (!made.ok) return this.set({ problem: passkeyRefusal(made) });
      await this.attempt(() => this.client.api.auth_passkey_register_finish({ credential: made.credential }),
        async (value) => {
          if (value.warning !== null) this.set({ synced: { id: value.passkey.id, warning: value.warning } });
          await this.reload();
        }, async (error) => {
          if (await this.unanswered(error)) return;
          failed(error);
          // whether it was stored isn't known without an answer
          await this.reload();
        });
    }, failed, { synced: undefined });
  }

  /** The warning again, for a synced passkey that is still waiting. */
  reviewPasskey(id: number): void {
    const passkey = this.current.passkeys.find((item) => item.id === id);
    if (this.current.busy || passkey === undefined || passkey.pending_until === null) return;
    // the list says only why it is a synced one; what that means belongs to the warning (D-159)
    const warning = `${passkey.message} When you sign in with it, you still need a second step, such as a code.`;
    this.set({ synced: { id, warning } });
  }

  /** The warning was read: the passkey counts from now on. */
  async keepPasskey(): Promise<void> {
    const at = this.current.synced;
    if (at === undefined) return;
    await this.remove(() => this.client.api.auth_passkey_confirm({ id: at.id }), { synced: undefined }, true);
  }

  async dropPasskey(): Promise<void> {
    const at = this.current.synced;
    if (at === undefined) return;
    await this.remove(() => this.client.api.account_passkey_remove({ id: at.id }), { synced: undefined }, true);
  }

  async renamePasskey(id: number, label: string): Promise<void> {
    await this.remove(() => this.client.api.account_passkey_rename({ id, label }));
  }

  async removePasskey(id: number): Promise<void> {
    await this.remove(() => this.client.api.account_passkey_remove({ id }), {}, true);
  }

  async endSession(id: number): Promise<void> {
    await this.remove(() => this.client.api.account_session_end({ id }));
  }

  async endOtherSessions(): Promise<void> {
    await this.remove(() => this.client.api.account_sessions_end_others(null));
  }

  async forgetDevice(id: number): Promise<void> {
    await this.remove(() => this.client.api.account_device_forget({ id }));
  }

  async forgetAllDevices(): Promise<void> {
    await this.remove(() => this.client.api.account_devices_forget_all(null));
  }

  /** Asks for the sign-in at the provider and leaves for it; the answer comes back to this page. */
  async linkProvider(): Promise<void> {
    await this.change(() => this.client.api.account_provider_link(null), (value) => this.link?.go(value.url),
      (error) => this.set({ problem: serverRefusal(error) }));
  }

  async unlinkProvider(): Promise<void> {
    await this.remove(() => this.client.api.account_provider_unlink(null));
  }

  /** `replaces`: the change gives the person a new session. */
  private async remove(send: () => Promise<ApiResult<unknown>>, clear: Patch = {}, replaces = false): Promise<void> {
    // the list is loaded again either way: what a failed call did isn't known
    await this.change(send, () => this.reload(), async (error) => {
      if (replaces && await this.unanswered(error)) return;
      this.set({ problem: explained(error) });
      await this.reload();
    }, clear);
  }

  private async change<T>(send: () => Promise<ApiResult<T>>, done: (value: T) => void | Promise<void>,
                          failed: (error: Refusal) => void | Promise<void>, clear: Patch = {}): Promise<void> {
    if (this.current.busy) return;
    this.set({ ...clear, problem: null });
    await this.attempt(send, done, failed);
  }

  private async attempt<T>(send: () => Promise<ApiResult<T>>, done: (value: T) => void | Promise<void>,
                           failed: (error: Refusal) => void | Promise<void>): Promise<void> {
    this.set({ busy: true });
    let result = await this.call(send);
    if (result === null) return;
    if (!result.ok && result.code === "step_up_required") {
      // once: after the step-up a second refusal is shown like any other
      const confirmed = await this.confirm(result, this.gone.signal);
      if (this.closed) return;
      if (!confirmed) return this.set({ busy: false });
      result = await this.call(send);
      if (result === null) return;
    }
    if (result.ok) await done(result.value);
    else await failed(result);
    this.set({ busy: false });
  }

  /** After a change that replaces the session: with no usable answer it may have been saved and the cookie
   * here be dead. True: it is, and this person was handed back to the sign-in. */
  private async unanswered(error: Refusal): Promise<boolean> {
    if (error.code !== "unavailable" && error.code !== "internal") return false;
    this.unsure = true;
    const me = await this.client.api.me(null);
    // no answer either: it stays unsure until something answers
    if (this.closed || !me.ok) return false;
    if (me.value.user?.id === this.user.id) {
      this.unsure = false;
      return false;
    }
    this.leave();
    return true;
  }

  /** A call as this person. Null: the screen closed, or they aren't signed in any more. A dead token or
   * cookie asks `me` who is there, and the same person's call is sent once more. */
  private async call<T>(send: () => Promise<ApiResult<T>>): Promise<ApiResult<T> | null> {
    let result = await send();
    const lost = (error: Refusal): boolean => error.code === "unauthenticated" || staleSession(error);
    if (!this.closed && !result.ok && lost(result)) {
      const me = await this.client.api.me(null);
      if (this.closed) return null;
      if (!me.ok) result = me;
      else if (me.value.user?.id !== this.user.id) return this.leave();
      else {
        result = await send();
        // still refused with a fresh token: a 403 naming no reason is about what this role may do, so say it
        if (!result.ok && lost(result) && (result.code === "unauthenticated" || forbiddenReason(result) !== null)) {
          return this.leave();
        }
      }
    }
    return this.closed ? null : result;
  }

  private async reload(): Promise<void> {
    const result = await this.call(() => this.client.api.account_overview(null));
    if (result === null) return;
    // never the list from before shown as today's
    if (!result.ok) return this.set({ overview: null, passkeys: [], problem: failureOf(result) });
    // reads need no token: another tab may have signed another person in
    if (result.value.name !== this.user.name) {
      const me = await this.client.api.me(null);
      if (!me.ok || me.value.user?.id !== this.user.id) {
        this.leave();
        return;
      }
    }
    // after the overview, not beside it: a change may give a new session in between
    const keys = await this.call(() => this.client.api.account_passkeys(null));
    if (keys === null) return;
    if (!keys.ok) return this.set({ overview: null, passkeys: [], problem: failureOf(keys) });
    // the session answers: a change that got no answer didn't end it
    this.unsure = false;
    this.set({ overview: result.value, passkeys: keys.value.passkeys });
  }

  private leave(): null {
    if (this.closed) return null;
    this.current = EMPTY;
    for (const listener of this.listeners) listener(this.current);
    this.onLeave(this.unsure);
    return null;
  }

  private set(patch: Patch): void {
    if (this.closed) return;
    const next: Record<string, unknown> = { ...this.current, ...patch };
    for (const [key, value] of Object.entries(next)) {
      if (value === undefined) delete next[key];
    }
    this.current = next as unknown as AccountState;
    for (const listener of this.listeners) listener(this.current);
  }
}
