// The setup link's page as the browser knows it (docs/phase6a_plan.md §3.5): what the link is, then its
// three steps, over the typed client. The link's token and the new secrets stay in memory, only as long
// as they are needed; the token is never put into a title, an address or a message.
import type { ApiResult, Client } from "./api/client.ts";
import type { MeResponse } from "./api/types.gen.ts";
import { failureOf, staleSession } from "./session.ts";
import type { SetupError, SetupState } from "./views/auth.ts";

type Refusal = Extract<ApiResult<never>, { readonly ok: false }>;
type AccountStep = Extract<SetupState, { readonly step: "account" }>;

export interface SetupView {
  readonly setup: SetupState;
  readonly busy: boolean;
}

/** A name or password the server turns down is explained by its own sentence. */
function accountError(error: Refusal): SetupError {
  return error.code === "validation" || error.code === "conflict"
    ? { kind: "refused", message: error.message } : failureOf(error);
}

export class SetupSession {
  private current: SetupView = { setup: { step: "checking" }, busy: true };
  private readonly client: Client;
  private readonly listeners = new Set<(view: SetupView) => void>();
  private token = "";
  /** The first step as the last check of the link left it. */
  private account: AccountStep = { step: "account", reset: false };
  /** Counts the checks of the link: the answer to anything sent before the last one is dropped. */
  private round = 0;

  constructor(client: Client) {
    this.client = client;
  }

  get state(): SetupView {
    return this.current;
  }

  subscribe(listener: (view: SetupView) => void): () => void {
    this.listeners.add(listener);
    return () => {
      this.listeners.delete(listener);
    };
  }

  /** The page was opened, or another link was put into its address; "" is an address without one. */
  async open(token: string): Promise<void> {
    // the recovery codes are shown only here, and only once: they stay until the reader goes on
    if (this.current.setup.step === "codes") return;
    if (token !== "") this.token = token;
    await this.check();
  }

  /** Asks what the link is before showing anything of it; also "Try again" and "Start over". */
  async check(): Promise<void> {
    const round = ++this.round;
    this.show({ step: "checking" }, true);
    // also gets the pre-session and its token that the writes need
    const me = await this.me();
    if (round !== this.round) return;
    if (!me.ok) return this.unchecked(me);
    if (me.value.user !== null) return this.show({ step: "signed_in" });
    if (this.token === "") return this.withoutLink(round, false);
    const result = await this.client.api.setup_check({ token: this.token });
    if (round !== this.round) return;
    if (!result.ok) {
      // not even the shape of a token
      if (result.code === "validation") return this.show({ step: "dead" });
      return this.unchecked(result);
    }
    const { state, kind, username } = result.value;
    if (state === "open") {
      this.account = { step: "account", reset: kind === "reset", ...(username === null ? {} : { name: username }) };
      return this.show(this.account);
    }
    this.token = "";
    if (state === "expired") return this.show({ step: "dead", expired: true });
    await this.withoutLink(round, true);
  }

  async begin(name: string, password: string): Promise<void> {
    const at = this.current.setup;
    if (at.step !== "account" || this.current.busy) return;
    const round = this.round;
    this.show(at, true);
    // a reset link's account has its name already
    const username = at.name === undefined ? name : null;
    const result = await this.post(() => this.client.api.setup_begin({ token: this.token, username, password }));
    if (round !== this.round) return;
    if (result.ok) return this.show({ step: "app", app: { qr: result.value.qr_svg, secret: result.value.seed_base32 } });
    if (result.code === "not_found") return this.check();
    if (result.code === "conflict" && await this.signedIn()) return this.show({ step: "signed_in" });
    if (round !== this.round) return;
    this.show({ ...at, error: accountError(result) });
  }

  async confirm(code: string): Promise<void> {
    const at = this.current.setup;
    if (at.step !== "app" || this.current.busy) return;
    const round = this.round;
    this.show(at, true);
    const result = await this.post(() => this.client.api.setup_confirm({ code }));
    if (result.ok) {
      // the account is written: whatever was pressed or opened meanwhile, the codes come first
      this.round += 1;
      this.token = "";
      return this.show({ step: "codes", codes: result.value.recovery_codes });
    }
    if (round !== this.round) return;
    if (result.code === "validation") return this.show({ ...at, error: { kind: "wrong" } });
    if (result.code === "not_found") return this.check();
    if (result.code === "conflict") {
      // the started setup ran out, or the name was taken meanwhile: from the first step again
      if (await this.signedIn()) return this.show({ step: "signed_in" });
      if (round !== this.round) return;
      return this.show({ ...this.account, error: accountError(result) });
    }
    this.show({ ...at, error: failureOf(result) });
  }

  async signOut(): Promise<void> {
    const at = this.current.setup;
    if (at.step !== "signed_in" || this.current.busy) return;
    this.show(at, true);
    const result = await this.post(() => this.client.api.auth_logout(null));
    if (!result.ok && result.code !== "unauthenticated") {
      return this.show({ step: "signed_in", error: failureOf(result) });
    }
    this.client.setCsrfToken(null);
    await this.check();
  }

  /** No link to use: whether an owner exists says what can be done instead. */
  private async withoutLink(round: number, used: boolean): Promise<void> {
    const status = await this.client.api.setup_status(null);
    if (round !== this.round) return;
    if (!status.ok) return this.unchecked(status);
    if (status.value.status === "done") return this.show({ step: "closed", link: used });
    this.show({ step: used ? "dead" : "no_link" });
  }

  private unchecked(error: Refusal): void {
    this.show({ step: "checking", error: failureOf(error) });
  }

  /** A write, once more with a new pre-session if the page stayed open past the old one's life. */
  private async post<T>(send: () => Promise<ApiResult<T>>): Promise<ApiResult<T>> {
    const result = await send();
    if (result.ok || !staleSession(result)) return result;
    const me = await this.me();
    return me.ok ? send() : me;
  }

  private async signedIn(): Promise<boolean> {
    const me = await this.me();
    return me.ok && me.value.user !== null;
  }

  private async me(): Promise<ApiResult<MeResponse>> {
    const result = await this.client.api.me(null);
    if (result.ok) this.client.setCsrfToken(result.value.csrf_token);
    return result;
  }

  private show(setup: SetupState, busy = false): void {
    this.current = { setup, busy };
    for (const listener of this.listeners) listener(this.current);
  }
}
