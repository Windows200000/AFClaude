// Step-up (docs/phase6b_plan.md §3.8 "Client"): "confirm it's you" before a high-impact change. A refused
// write asks `confirm`; writes that ask while the dialog is open wait for the same one. It only confirms:
// the caller sends its write again, once, and only after a yes. Nothing here is kept beyond the dialog.
import type { ApiResult, Client } from "../api/client.ts";
import type { AssertionCredential, MeResponse } from "../api/types.gen.ts";
import { failureOf, passkeyRefusal, providerRefusal, serverRefusal, staleSession } from "../session.ts";
import type { Failure, Refused } from "../views/forms.ts";
import { getPasskey, type CredentialSource } from "./webauthn.ts";

type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;
type CodeKind = "totp" | "recovery_code";

/** Two different factors the person can confirm with. */
export interface FactorPair {
  readonly password: boolean;
  readonly kind: CodeKind | null;
  readonly passkey: boolean;
}

/** `waiting`: the sign-in window is open. `silent`: the person is back here and it has said nothing.
 * `blocked`: the browser wouldn't open it. */
export type ProviderState = "idle" | "waiting" | "silent" | "blocked";

export interface StepUpView {
  /** A hardware passkey alone confirms it. */
  readonly passkey: boolean;
  readonly pairs: readonly FactorPair[];
  /** Which of `pairs` the form asks for. */
  readonly pair: number;
  readonly provider: { readonly label: string; readonly state: ProviderState } | null;
  /** The server offers a passkey way and this browser can't use passkeys. */
  readonly unsupported: boolean;
  readonly busy: boolean;
  /** The browser asks for a passkey; using another way ends that request. */
  readonly asking: boolean;
  readonly error: Failure | Refused | null;
}

/** An empty window opened by the person's own tap, then sent on to the provider. */
export interface ProviderWindow {
  go(url: string): void;
  close(): void;
}

export interface StepUpChannel {
  post(message: unknown): void;
  listen(listener: (data: unknown) => void): void;
  close(): void;
}

/** The parts of the browser this needs; a test and the preview pass their own. */
export interface StepUpEnv {
  /** Null: the browser blocked it. Must be called while the tap is being handled. */
  openWindow(): ProviderWindow | null;
  /** Goes to another site in this window. */
  leave(url: string): void;
  /** Between the pages of this site only (`/auth/done` and the dialog that waits). */
  channel(): StepUpChannel;
  onFocus(listener: () => void): () => void;
  later(run: () => void, ms: number): () => void;
  closeWindow(): void;
}

export function browserStepUpEnv(): StepUpEnv {
  return {
    openWindow: () => {
      const opened = window.open("", "_blank", "popup,width=520,height=680");
      if (opened === null) return null;
      opened.opener = null;
      return { go: (url) => opened.location.replace(url), close: () => opened.close() };
    },
    leave: (url) => window.location.assign(url),
    channel: () => {
      const channel = new BroadcastChannel("afclaude-step-up");
      return {
        post: (message) => channel.postMessage(message),
        listen: (listener) => {
          channel.onmessage = (event) => listener(event.data);
        },
        close: () => channel.close(),
      };
    },
    onFocus: (listener) => {
      window.addEventListener("focus", listener);
      return () => window.removeEventListener("focus", listener);
    },
    later: (run, ms) => {
      const timer = setTimeout(run, ms);
      return () => clearTimeout(timer);
    },
    closeWindow: () => window.close(),
  };
}

// The channel carries no secret: an outcome, which only makes the dialog ask the server.
const DONE = "step-up-done";
const HEARD = "step-up-heard";
/** How long `/auth/done` waits for a dialog to answer, and the dialog for a message once it has focus. */
export const HEARD_WITHIN_MS = 1500;

function record(data: unknown): Readonly<Record<string, unknown>> {
  return typeof data === "object" && data !== null ? data as Record<string, unknown> : {};
}

/** What `/auth/done` says to the dialog. */
export function stepUpDoneMessage(error: string): unknown {
  return { type: DONE, error: error === "" ? null : error };
}

/** `/auth/done`'s side. `error`: the address's code, "" after success. True: an open dialog heard it; false:
 * nobody is waiting (the provider was opened in place of the app, not beside it). */
export function announceStepUp(env: StepUpEnv, error: string): Promise<boolean> {
  return new Promise((done) => {
    const channel = env.channel();
    let stop = (): void => {};
    let settled = false;
    const finish = (heard: boolean): void => {
      if (settled) return;
      settled = true;
      stop();
      channel.close();
      done(heard);
    };
    channel.listen((data) => {
      if (record(data)["type"] === HEARD) finish(true);
    });
    stop = env.later(() => finish(false), HEARD_WITHIN_MS);
    channel.post(stepUpDoneMessage(error));
  });
}

const CODE_KINDS: readonly CodeKind[] = ["totp", "recovery_code"];

function names(value: unknown): readonly string[] {
  return Array.isArray(value) ? value.filter((item): item is string => typeof item === "string") : [];
}

/** The ways the server's refusal names, as far as this browser can go them (`auth/stepup/factor`: two of
 * password, code and passkey). */
export function stepUpWays(details: unknown, passkeys: boolean):
  { readonly passkey: boolean; readonly pairs: readonly FactorPair[]; readonly provider: boolean;
    readonly unsupported: boolean } {
  const methods = names(record(details)["methods"]);
  const factors = names(record(details)["factors"]);
  const codes = CODE_KINDS.filter((kind) => factors.includes(kind));
  const password = factors.includes("password");
  const synced = factors.includes("passkey_synced");
  const all: FactorPair[] = !methods.includes("factor") ? [] : [
    ...(password ? codes.map((kind) => ({ password: true, kind, passkey: false })) : []),
    ...(password && synced ? [{ password: true, kind: null, passkey: true }] : []),
    ...(synced ? codes.map((kind) => ({ password: false, kind, passkey: true })) : []),
  ];
  const pairs = passkeys ? all : all.filter((pair) => !pair.passkey);
  const alone = methods.includes("passkey");
  return { passkey: alone && passkeys, pairs, provider: methods.includes("oidc"),
    unsupported: !passkeys && (alone || pairs.length < all.length) };
}

interface Round {
  view: StepUpView;
  /** The writes that wait for this dialog. */
  waiting: number;
  /** The CSRF token of the session that was refused: a confirmed one has another. */
  readonly token: string | null;
  readonly answer: Promise<boolean>;
  readonly settle: (confirmed: boolean) => void;
}

export interface FactorValues {
  readonly password: string;
  readonly code: string;
}

/** The step-up of one signed-in person: at most one dialog at a time. */
export class StepUp {
  private round: Round | null = null;
  private readonly client: Client;
  private readonly userId: number;
  private readonly credentials: CredentialSource | null;
  private readonly env: StepUpEnv;
  private readonly onLeave: () => void;
  private readonly onMe: (me: MeResponse) => void;
  private readonly listeners = new Set<(view: StepUpView | null) => void>();
  private closed = false;
  /** The browser's passkey request that is open. */
  private asking: AbortController | null = null;
  private popup: ProviderWindow | null = null;
  /** Ends listening for the sign-in window. */
  private unlisten: (() => void) | null = null;

  /** `onLeave`: this person isn't signed in here any more. `onMe`: they still are, as this `me` says after a
   * sign-in at the provider (their role may be another one now). */
  constructor(client: Client, userId: number, credentials: CredentialSource | null, env: StepUpEnv,
              onLeave: () => void, onMe: (me: MeResponse) => void) {
    this.client = client;
    this.userId = userId;
    this.credentials = credentials;
    this.env = env;
    this.onLeave = onLeave;
    this.onMe = onMe;
  }

  /** Null: no dialog. */
  get view(): StepUpView | null {
    return this.round?.view ?? null;
  }

  subscribe(listener: (view: StepUpView | null) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** After a write was refused with `step_up_required`. True: it is confirmed, send the write again; false:
   * cancelled. `signal`: the caller's screen is gone. */
  confirm(refusal: Refusal, signal?: AbortSignal): Promise<boolean> {
    if (this.closed || signal?.aborted === true) return Promise.resolve(false);
    const round = this.round ?? this.open(refusal);
    round.waiting += 1;
    signal?.addEventListener("abort", () => {
      round.waiting -= 1;
      if (round === this.round && round.waiting === 0) this.finish(false);
    }, { once: true });
    return round.answer;
  }

  /** Nothing is changed; a running passkey request ends. */
  cancel(): void {
    this.finish(false);
  }

  /** The app closed, or another person took over. */
  close(): void {
    this.finish(false);
    this.closed = true;
    this.listeners.clear();
  }

  choosePair(pair: number): void {
    const round = this.round;
    if (round === null || round.view.busy || round.view.pairs[pair] === undefined) return;
    this.stopAsking();
    this.set(round, { pair, error: null, asking: false });
  }

  /** A hardware passkey alone. */
  async passkey(): Promise<void> {
    const round = this.round;
    if (round === null || round.view.busy || !round.view.passkey) return;
    const credential = await this.ask(round);
    if (credential === null) return;
    const result = await this.call(round, () => this.client.api.auth_stepup_passkey_finish({ credential }));
    if (result === null) return;
    if (!result.ok) return this.set(round, { busy: false, error: serverRefusal(result) });
    this.finish(true);
  }

  /** The chosen pair. `read` gives what is in the form at the time it is called; nothing keeps a copy. */
  async factors(read: () => FactorValues): Promise<void> {
    const round = this.round;
    const pair = round?.view.pairs[round.view.pair];
    if (round === null || pair === undefined || round.view.busy) return;
    let passkey: AssertionCredential | null = null;
    if (pair.passkey) {
      passkey = await this.ask(round);
      if (passkey === null) return;
    } else {
      this.stopAsking();
      this.set(round, { busy: true, asking: false, error: null });
    }
    const result = await this.call(round, () => {
      const { password, code } = read();
      return this.client.api.auth_stepup_factor({ password: pair.password ? password : null, kind: pair.kind,
        code: pair.kind === null ? null : code, ...(passkey === null ? {} : { passkey }) });
    });
    if (result === null) return;
    if (!result.ok) {
      // with a passkey the server says more than "wrong": it may just have been switched off
      const said = result.code === "conflict" || (pair.passkey && result.code === "validation");
      return this.set(round, { busy: false, error: said ? serverRefusal(result) : failureOf(result) });
    }
    this.finish(true);
  }

  /** Opens the provider in a window of its own; call it from the tap itself, or the browser blocks it. */
  provider(): void {
    const round = this.round;
    const provider = round?.view.provider ?? null;
    if (round === null || provider === null || round.view.busy) return;
    this.stopAsking();
    this.popup?.close();
    this.popup = this.env.openWindow();
    if (this.popup === null) {
      return this.set(round, { asking: false, error: null, provider: { ...provider, state: "blocked" } });
    }
    this.listen(round);
    this.set(round, { busy: true, asking: false, error: null, provider: { ...provider, state: "waiting" } });
    void this.sendPopup(round, this.popup);
  }

  /** In place of the window: this page goes to the provider, and the change is made again afterwards. */
  async fullPage(): Promise<void> {
    const round = this.round;
    if (round === null || round.view.provider === null || round.view.busy) return;
    this.stopAsking();
    this.set(round, { busy: true, asking: false, error: null });
    const begin = await this.call(round, () => this.client.api.auth_stepup_oidc_begin(null));
    if (begin === null) return;
    if (!begin.ok) return this.set(round, { busy: false, error: serverRefusal(begin) });
    this.env.leave(begin.value.url);
    this.set(round, { busy: false });
  }

  private async sendPopup(round: Round, popup: ProviderWindow): Promise<void> {
    const begin = await this.call(round, () => this.client.api.auth_stepup_oidc_begin(null));
    if (begin === null) return;
    if (!begin.ok) {
      popup.close();
      return this.set(round, { busy: false, error: serverRefusal(begin), provider: this.providerIn(round, "idle") });
    }
    popup.go(begin.value.url);
    this.set(round, { busy: false });
  }

  private providerIn(round: Round, state: ProviderState): StepUpView["provider"] {
    return round.view.provider === null ? null : { ...round.view.provider, state };
  }

  private listen(round: Round): void {
    if (this.unlisten !== null) return;
    const channel = this.env.channel();
    let quiet = (): void => {};
    channel.listen((data) => void this.heard(round, channel, data));
    // a closed window can't be seen from here (the opener policy cuts the two apart): coming back to this
    // page without a message is what there is
    const unfocus = this.env.onFocus(() => {
      quiet();
      quiet = this.env.later(() => {
        if (round === this.round && round.view.provider?.state === "waiting" && !round.view.busy) {
          this.set(round, { provider: this.providerIn(round, "silent") });
        }
      }, HEARD_WITHIN_MS);
    });
    this.unlisten = () => {
      quiet();
      unfocus();
      channel.close();
    };
  }

  /** A page of this site says how a sign-in at the provider ended. It may be another window's than the last one
   * opened here, or another tab's, so it only makes this ask the server, and a refusal ends no later success. */
  private async heard(round: Round, channel: StepUpChannel, data: unknown): Promise<void> {
    const message = record(data);
    if (round !== this.round || message["type"] !== DONE) return;
    channel.post({ type: HEARD });
    const error = message["error"];
    if (typeof error === "string") {
      const { busy, asking, provider } = round.view;
      // the person went another way by now, or no window of this dialog is open
      if (busy || asking || (provider?.state !== "waiting" && provider?.state !== "silent")) return;
      return this.set(round, { error: providerRefusal(error), provider: this.providerIn(round, "idle") });
    }
    const me = await this.client.api.me(null);
    if (round !== this.round) return;
    if (!me.ok) {
      if (round.view.busy) return;
      return this.set(round, { error: failureOf(me), provider: this.providerIn(round, "silent") });
    }
    if (me.value.user?.id !== this.userId) {
      this.leave();
      return;
    }
    // still the session that was refused: nothing was confirmed
    if (me.value.csrf_token === round.token) return;
    this.client.setCsrfToken(me.value.csrf_token);
    this.onMe(me.value);
    this.finish(true);
  }

  /** The browser's passkey request. Null: it failed (and says so), or the person went another way. */
  private async ask(round: Round): Promise<AssertionCredential | null> {
    const credentials = this.credentials;
    if (credentials === null) return null;
    this.stopAsking();
    this.set(round, { busy: true, asking: false, error: null });
    const begin = await this.call(round, () => this.client.api.auth_stepup_passkey_begin(null));
    if (begin === null) return null;
    if (!begin.ok) {
      this.set(round, { busy: false, error: serverRefusal(begin) });
      return null;
    }
    const asking = new AbortController();
    this.asking = asking;
    this.set(round, { busy: false, asking: true });
    const signed = await getPasskey(credentials, begin.value, asking.signal);
    if (this.asking !== asking) return null;
    this.asking = null;
    if (!signed.ok) {
      this.set(round, { asking: false, error: passkeyRefusal(signed) });
      return null;
    }
    this.set(round, { busy: true, asking: false });
    return signed.credential;
  }

  /** A step-up call as this person. Null: the dialog closed, or they aren't signed in any more. */
  private async call<T>(round: Round, send: () => Promise<ApiResult<T>>): Promise<ApiResult<T> | null> {
    if (round !== this.round) return null;
    let result = await send();
    const lost = (error: Refusal): boolean => error.code === "unauthenticated" || staleSession(error);
    if (round === this.round && !result.ok && lost(result)) {
      const me = await this.client.api.me(null);
      if (round !== this.round) return null;
      if (!me.ok) result = me;
      else if (me.value.user?.id !== this.userId) return this.leave();
      else {
        this.client.setCsrfToken(me.value.csrf_token);
        result = await send();
        if (round === this.round && !result.ok && lost(result)) return this.leave();
      }
    }
    return round === this.round ? result : null;
  }

  private leave(): null {
    this.finish(false);
    this.onLeave();
    return null;
  }

  private open(refusal: Refusal): Round {
    const ways = stepUpWays(refusal.details, this.credentials !== null);
    let settle: (confirmed: boolean) => void = () => {};
    const answer = new Promise<boolean>((done) => {
      settle = done;
    });
    const round: Round = {
      view: { passkey: ways.passkey, pairs: ways.pairs, pair: 0, unsupported: ways.unsupported,
        provider: ways.provider ? { label: "your sign-in provider", state: "idle" } : null,
        busy: false, asking: false, error: null },
      waiting: 0, token: this.client.csrfToken(), answer, settle,
    };
    this.round = round;
    this.emit();
    if (ways.provider) void this.nameProvider(round);
    return round;
  }

  private async nameProvider(round: Round): Promise<void> {
    const info = await this.client.api.auth_oidc_info(null);
    const provider = round.view.provider;
    // without an answer the plain words stay; the button itself says if the provider can't be reached
    if (round !== this.round || provider === null || !info.ok || !info.value.enabled) return;
    this.set(round, { provider: { ...provider, label: info.value.label } });
  }

  private finish(confirmed: boolean): void {
    const round = this.round;
    if (round === null) return;
    this.round = null;
    this.stopAsking();
    this.unlisten?.();
    this.unlisten = null;
    // also one that never got to the provider, when another way was quicker
    this.popup?.close();
    this.popup = null;
    this.emit();
    round.settle(confirmed);
  }

  private stopAsking(): void {
    this.asking?.abort();
    this.asking = null;
  }

  private set(round: Round, patch: Partial<StepUpView>): void {
    if (round !== this.round) return;
    round.view = { ...round.view, ...patch };
    this.emit();
  }

  private emit(): void {
    for (const listener of this.listeners) listener(this.view);
  }
}
