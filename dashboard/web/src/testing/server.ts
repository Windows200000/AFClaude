// The sign-in API as the client meets it (dashboard/routes.py, login.py, security.py), faked: its
// sessions, its CSRF tokens and its refusals, so that the flow is tested against what the server does
// and not only against made-up answers. Only tests import it.
import { clientOver, RequestCore, type Client, type Transport } from "../api/client.ts";
import type { ErrorCode, JsonValue, MeUser, PasskeyView } from "../api/types.gen.ts";
import { CREATION, REQUEST } from "./passkeys.ts";

export const PASSWORD = "made up one";
export const TOTP = "123456";
export const RECOVERY = "ABCD-EFGH-2345-6723";
export const LINK = "made-up-link-token";
/** dashboard/auth/passwords.py's sentence. */
export const TOO_LONG = "The password can have at most 128 characters.";

type Factor = "totp" | "recovery_code";
type Who = { readonly kind: "pre" } | { readonly kind: "half" } | { readonly kind: "in" } | { readonly kind: "none" };

const answer = (status: number, body: unknown): Response =>
  new Response(JSON.stringify(body), { status, headers: { "content-type": "application/json" } });
export const refused = (status: number, code: ErrorCode, message = "no", details: JsonValue = null): Response =>
  answer(status, { error: { code, message, details } });
/** A proxy's own error page. */
export const page = (status: number): Response =>
  new Response("<html>bad gateway</html>", { status, headers: { "content-type": "text/html" } });

export class FakeServer {
  /** The browser's cookie, as the server reads it. */
  who: Who = { kind: "none" };
  owed: readonly Factor[] = ["totp", "recovery_code"];
  user: MeUser = { id: 1, role: "owner", name: "alex", time_zone_set: true,
    time_zone_moves_run_hours: false };
  time_zone = "Europe/Berlin";
  remember_days = 7;
  /** The set-up's guide was finished. */
  guided = true;
  /** The signed-in person's passkeys; a new one is of `passkeyKind`. */
  passkeys: PasskeyView[] = [];
  /** The outside sign-in's label; null: none is set up. */
  provider: string | null = null;
  /** What the passkey that signs in is (a synced one still owes a code). */
  passkeyKind: "hardware" | "synced" = "hardware";
  /** Another passkey may be the second step. */
  otherPasskey = false;
  /** The one setup link that exists; null: none does. */
  link: { readonly state: "open" | "expired"; readonly kind: "first_owner" | "reset"; readonly username: string | null }
    | null = { state: "open", kind: "first_owner", username: null };
  /** An owner exists. */
  owned = false;
  /** A setup begun and not yet confirmed. */
  begun = false;
  /** The setup was confirmed: a repeated confirmation gets the same answer (dashboard/registration.py). */
  confirmed = false;
  /** False: a server before the setup endpoints, which gives no `details.reason`. */
  reasons = true;
  /** Set: a reply of its own for the next calls of that path, or "offline"; "lost": done, but the answer
   * never arrives. */
  readonly override = new Map<string, Response | "offline" | "lost">();
  /** The sign-in is recent enough for the changes that ask for it (dashboard/account.py). */
  fresh = true;
  /** What a refused change offers to confirm with (dashboard/stepup.py methods()). */
  ways: { methods: string[]; factors: string[] } = { methods: ["factor"],
    factors: ["password", "totp", "recovery_code"] };
  /** A new app begun and not yet confirmed. */
  appBegun = false;
  /** The new recovery codes waiting to be confirmed, by their set's id. */
  pendingCodes: string | null = null;
  /** What was confirmed last can be confirmed again, until something newer is begun (dashboard/account.py). */
  appKept = false;
  codesKept: string | null = null;
  codesLeft = 3;
  hasPassword = true;
  app_added_at = "2026-10-01T08:00:00.000Z";
  sessions = [
    { id: 1, label: "Firefox on Linux", last_seen_at: "2026-10-02T08:00:00.000Z", current: true },
    { id: 2, label: "Safari on iPhone", last_seen_at: "2026-10-01T08:00:00.000Z", current: false },
    { id: 3, label: "Edge on Windows", last_seen_at: "2026-10-01T08:00:00.000Z", current: false },
  ];
  devices = [
    { id: 4, label: "Chrome on Windows", added_at: "2026-10-01T08:00:00.000Z",
      expires_at: "2026-10-08T08:00:00.000Z" },
    { id: 5, label: "Safari on iPad", added_at: "2026-10-01T08:00:00.000Z", expires_at: "2026-10-08T08:00:00.000Z" },
  ];
  /** Every call, as "METHOD path". */
  readonly calls: string[] = [];
  readonly bodies: unknown[] = [];
  private token = "";
  private made = 0;

  /** The session is gone: it ran out, or was ended elsewhere. */
  expire(): void {
    this.who = { kind: "none" };
  }

  /** Another tab of the same browser signed out, and this person in. */
  signInElsewhere(user: MeUser): void {
    this.user = user;
    this.renew({ kind: "in" });
  }

  count(call: string): number {
    return this.calls.filter((made) => made === call).length;
  }

  private renew(who: Who): string {
    this.who = who;
    this.made += 1;
    this.token = `token-${this.made}`;
    return this.token;
  }

  /** The provider's callback confirmed the step-up: a new session, whose token `me` gives. */
  provided(): void {
    this.fresh = true;
    this.renew({ kind: "in" });
  }

  private stale(): Response {
    return refused(403, "step_up_required", "confirm it's you", this.ways);
  }

  private rotated(): Response {
    return answer(200, { csrf_token: this.renew({ kind: "in" }) });
  }

  /** Adding, naming and removing passkeys (dashboard/webauthn.py); what changes them gives a new session. */
  private passkey(name: string, sent: Record<string, unknown>): Response {
    if (name !== "passkeys/rename" && !this.fresh) return this.stale();
    if (name === "register/begin") return answer(200, CREATION);
    if (name === "register/finish") {
      const synced = this.passkeyKind === "synced";
      const added: PasskeyView = { id: this.passkeys.length + 1, label: "New passkey", kind: this.passkeyKind,
        message: synced ? "made-up synced" : "made-up hardware", model: null, created_at: "2027-03-17T10:00:00Z",
        last_used_at: null, pending_until: synced ? "2027-03-17T10:05:00Z" : null, disabled_at: null,
        disabled_why: null };
      this.passkeys = [...this.passkeys, added];
      return answer(200, { csrf_token: this.renew({ kind: "in" }), passkey: added,
        warning: synced ? "made-up synced warning" : null });
    }
    if (!this.passkeys.some((item) => item.id === sent["id"])) {
      return refused(404, "not_found", "you have no such passkey");
    }
    if (name === "passkeys/rename") {
      this.passkeys = this.passkeys.map((item) => item.id === sent["id"]
        ? { ...item, label: String(sent["label"]) } : item);
      return answer(200, { passkeys: this.passkeys });
    }
    this.passkeys = name === "confirm"
      ? this.passkeys.map((item) => item.id === sent["id"] ? { ...item, pending_until: null } : item)
      : this.passkeys.filter((item) => item.id !== sent["id"]);
    return answer(200, { csrf_token: this.renew({ kind: "in" }), passkeys: this.passkeys });
  }

  /** The first step was right and a second one is owed. */
  private half(): Response {
    return answer(200, { signed_in: false, csrf_token: this.renew({ kind: "half" }), second_factors: this.owed,
      second_factor_passkey: this.otherPasskey, remember_days: this.remember_days });
  }

  /** The account signs in through the provider (when there is one). */
  linked = false;

  /** The account page's changes (dashboard/account.py). */
  private account(path: string, sent: Record<string, unknown>): Response {
    if (path === "/api/v1/auth/stepup/factor") {
      const password = sent["password"] === null ? null : sent["password"] === PASSWORD;
      const code = sent["code"] === null ? null : sent["code"] === (sent["kind"] === "totp" ? TOTP : RECOVERY);
      const passkey = sent["passkey"] === undefined ? null : true;
      const given = [password, code, passkey].filter((factor) => factor !== null);
      if (given.length !== 2 || given.includes(false)) {
        return refused(422, "validation", "password, code or passkey is wrong");
      }
      this.fresh = true;
      return this.rotated();
    }
    if (path === "/api/v1/auth/stepup/passkey/begin") return answer(200, REQUEST);
    if (path === "/api/v1/auth/stepup/passkey/finish") {
      if (this.passkeyKind === "synced") {
        return refused(422, "validation", "this passkey doesn't confirm it on its own: use it together with "
          + "your password or a code");
      }
      this.fresh = true;
      return this.rotated();
    }
    if (path === "/api/v1/auth/stepup/oidc/begin") {
      if (this.provider === null) return refused(409, "conflict", "there is no sign-in provider");
      return answer(200, { url: "https://provider.example/authorize?state=step-up" });
    }
    const name = path.slice("/api/v1/account/".length);
    const guarded = ["provider/link", "provider/unlink", "password", "app/begin", "app/confirm", "recovery-codes/begin", "recovery-codes/confirm"];
    if (guarded.includes(name) && !this.fresh) return this.stale();
    switch (name) {
      case "provider/link":
        if (this.linked) return refused(409, "conflict", "your account can't be linked to the provider now");
        return answer(200, { url: "https://provider.example/authorize?state=link" });
      case "provider/unlink":
        this.linked = false;
        return answer(200, this.overview());
      case "password": {
        if (sent["current_password"] !== PASSWORD) {
          return refused(422, "validation", "the password is wrong", { field: "current_password" });
        }
        if (String(sent["new_password"]).startsWith("password")) {
          return refused(422, "validation", "That password is too common.", { field: "new_password" });
        }
        if (String(sent["new_password"]).length > 128) return refused(422, "validation", TOO_LONG, { field: "new_password" });
        return this.rotated();
      }
      case "app/begin":
        this.appBegun = true;
        this.appKept = false;
        return answer(200, { provisioning_uri: "otpauth://totp/x", seed_base32: "NEWAPPKEY",
          qr_svg: "data:image/svg+xml,x" });
      case "app/confirm":
        if (this.appKept) return this.rotated();
        if (!this.appBegun) return refused(409, "conflict", "this has run out: start over");
        if (sent["code"] !== TOTP) return refused(422, "validation", "the code is wrong");
        this.appBegun = false;
        this.appKept = true;
        this.app_added_at = "2026-10-03T08:00:00.000Z";
        return this.rotated();
      case "recovery-codes/begin":
        this.pendingCodes = `set-${this.made}`;
        this.codesKept = null;
        return answer(200, { recovery_codes: ["NEW1-NEW1-NEW1-NEW1", "NEW2-NEW2-NEW2-NEW2"],
          set_id: this.pendingCodes });
      case "recovery-codes/confirm":
        if (this.codesKept !== null && sent["set_id"] === this.codesKept) return this.rotated();
        if (this.pendingCodes === null || sent["set_id"] !== this.pendingCodes) {
          return refused(409, "conflict", "this has run out: start over");
        }
        this.codesKept = this.pendingCodes;
        this.pendingCodes = null;
        this.codesLeft = 10;
        return this.rotated();
      case "sessions/end": {
        const found = this.sessions.find((item) => item.id === sent["id"]);
        if (found === undefined) return refused(404, "not_found", "no such session");
        if (found.current) return refused(409, "conflict", "sign out instead");
        this.sessions = this.sessions.filter((item) => item !== found);
        return answer(200, { removed: 1 });
      }
      case "sessions/end-others": {
        const before = this.sessions.length;
        this.sessions = this.sessions.filter((item) => item.current);
        return answer(200, { removed: before - this.sessions.length });
      }
      case "devices/forget": {
        const found = this.devices.find((item) => item.id === sent["id"]);
        if (found === undefined) return refused(404, "not_found", "no such device");
        this.devices = this.devices.filter((item) => item !== found);
        return answer(200, { removed: 1 });
      }
      case "devices/forget-all": {
        const before = this.devices.length;
        this.devices = [];
        return answer(200, { removed: before });
      }
      default:
        throw new Error(`no such call: ${path}`);
    }
  }

  private overview(): Record<string, unknown> {
    return { name: this.user.name, has_password: this.hasPassword, app_added_at: this.app_added_at,
      codes_left: this.codesLeft, sessions: this.sessions, devices: this.devices,
      provider: this.provider === null ? null : { label: "Authelia", linked: this.linked, only: false } };
  }

  private forbidden(reason: string): Response {
    return refused(403, "forbidden", "reload the page", this.reasons ? { reason } : null);
  }

  private handle(method: string, path: string, headers: Record<string, string>, body: unknown): Response {
    if (path === "/api/v1/me") {
      if (this.who.kind === "none") this.renew({ kind: "pre" });
      return answer(200, { user: this.who.kind === "in" ? this.user : null, csrf_token: this.token,
        time_zone: this.time_zone });
    }
    if (path === "/api/v1/account" && method === "GET") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      return answer(200, this.overview());
    }
    if (path === "/api/v1/account/passkeys" && method === "GET") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      return answer(200, { passkeys: this.passkeys });
    }
    if (path === "/api/v1/colors" && method === "GET") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      return answer(200, { projects: [], meanings: [], checks: null, version: 0, mine: { own_colors: false,
        meanings: [], projects: [], checks: null, ask: [], guide_done: this.guided } });
    }
    if (path === "/api/v1/setup/status") return answer(200, { status: this.owned ? "done" : "open" });
    if (path === "/api/v1/auth/oidc") {
      return answer(200, { enabled: this.provider !== null, label: this.provider ?? "" });
    }
    if (method !== "POST") throw new Error(`no such call: ${method} ${path}`);
    if (path === "/api/v1/auth/logout" && this.who.kind === "none") return refused(401, "unauthenticated");
    if (this.who.kind === "none") return this.forbidden("no_session");
    if (headers["x-csrf-token"] !== this.token) return this.forbidden("csrf_token");
    const sent = body as Record<string, unknown>;
    if (path === "/api/v1/setup/check") {
      const link = sent["token"] === LINK ? this.link : null;
      return answer(200, link === null ? { state: "unknown", kind: null, username: null } : link);
    }
    if (path === "/api/v1/setup/begin") {
      if (this.who.kind === "in") return refused(409, "conflict", "sign out first");
      if (sent["token"] !== LINK || this.link?.state !== "open") {
        return refused(404, "not_found", "this link no longer works");
      }
      if (String(sent["password"]).length < 12) {
        return refused(422, "validation", "The password needs at least 12 characters.");
      }
      if (String(sent["password"]).length > 128) return refused(422, "validation", TOO_LONG);
      this.begun = true;
      return answer(200, { username: this.link.username ?? sent["username"], kind: this.link.kind,
        provisioning_uri: "otpauth://totp/x", seed_base32: "ABCDEFGHJKMNPQRS", qr_svg: "data:image/svg+xml,x" });
    }
    if (path === "/api/v1/setup/confirm") {
      if (!this.begun && !this.confirmed) return refused(409, "conflict", "this setup has run out: start over");
      if (sent["code"] !== TOTP) return refused(422, "validation", "the code is wrong");
      this.begun = false;
      this.confirmed = true;
      this.link = null;
      this.owned = true;
      return answer(200, { username: "alex", recovery_codes: ["AAAA-BBBB-CCCC-DDDD", "EEEE-FFFF-GGGG-HHHH"] });
    }
    if (path === "/api/v1/setup/passkey/begin") {
      if (this.who.kind === "in") return refused(409, "conflict", "sign out first");
      if (sent["token"] !== LINK || this.link?.state !== "open") {
        return refused(404, "not_found", "this link no longer works");
      }
      this.begun = true;
      return answer(200, { username: this.link.username ?? sent["username"], kind: this.link.kind,
        options: CREATION });
    }
    if (path === "/api/v1/setup/passkey/finish") {
      if (!this.begun) return refused(409, "conflict", "this setup has run out: start over");
      if (this.passkeyKind === "synced") {
        return answer(200, { username: "alex", complete: false, warning: "made-up synced warning",
          provisioning_uri: "otpauth://totp/x", seed_base32: "ABCDEFGHJKMNPQRS", qr_svg: "data:image/svg+xml,x" });
      }
      this.begun = false;
      this.link = null;
      this.owned = true;
      return answer(200, { username: "alex", complete: true, warning: null, provisioning_uri: null,
        seed_base32: null, qr_svg: null });
    }
    if (path === "/api/v1/setup/passkey/confirm") {
      if (!this.begun) return refused(409, "conflict", "this setup has run out: start over");
      if (sent["code"] !== TOTP) return refused(422, "validation", "the code is wrong");
      this.begun = false;
      this.link = null;
      this.owned = true;
      return answer(200, { username: "alex", recovery_codes: ["AAAA-BBBB-CCCC-DDDD"] });
    }
    if (path === "/api/v1/auth/login") {
      if (sent["password"] !== PASSWORD) return refused(422, "validation", "name or password is wrong");
      if (this.owed.length === 0 && !this.otherPasskey) {
        return refused(403, "forbidden", "this account has no second sign-in step set up, so it can't sign in: "
          + "reset its sign-in on the server", this.reasons ? { reason: "no_second_factor" } : null);
      }
      return this.half();
    }
    if (path === "/api/v1/auth/oidc/begin") {
      if (this.provider === null) return refused(409, "conflict", "there is no sign-in provider");
      return answer(200, { url: "https://provider.example/authorize?state=made-up" });
    }
    if (path === "/api/v1/auth/passkeys/login/begin") return answer(200, REQUEST);
    if (path === "/api/v1/auth/passkeys/login/finish") {
      if (this.passkeyKind === "synced") return this.half();
      return answer(200, { signed_in: true, csrf_token: this.renew({ kind: "in" }), second_factors: [],
        second_factor_passkey: false, remember_days: this.remember_days });
    }
    if (path === "/api/v1/auth/passkeys/factor/begin") {
      if (this.who.kind !== "half") return refused(401, "unauthenticated", "sign in with name and password first");
      return answer(200, REQUEST);
    }
    if (path === "/api/v1/auth/passkeys/factor/finish") {
      return answer(200, { signed_in: true, csrf_token: this.renew({ kind: "in" }), second_factors: [],
        second_factor_passkey: false, remember_days: this.remember_days });
    }
    if (path === "/api/v1/auth/factor") {
      if (this.who.kind !== "half") return refused(401, "unauthenticated", "sign in with name and password first");
      const good = sent["kind"] === "totp" ? TOTP : RECOVERY;
      if (sent["code"] !== good) return refused(422, "validation", "that code is wrong");
      return answer(200, { signed_in: true, csrf_token: this.renew({ kind: "in" }), second_factors: [], second_factor_passkey: false,
        remember_days: this.remember_days });
    }
    if (path === "/api/v1/account/time-zone") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      this.time_zone = String(sent["time_zone"]);
      this.user = { ...this.user, time_zone_set: true, time_zone_moves_run_hours: false };
      return answer(200, { time_zone: this.time_zone });
    }
    if (path === "/api/v1/auth/logout") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      this.who = { kind: "none" };
      return answer(200, { signed_in: false });
    }
    const passkey = /^\/api\/v1\/(?:auth\/passkeys\/(register\/begin|register\/finish|confirm)|account\/(passkeys\/(?:rename|remove)))$/
      .exec(path);
    if (passkey !== null) {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      return this.passkey(passkey[1] ?? passkey[2] ?? "", sent);
    }
    if (path.startsWith("/api/v1/auth/stepup/") || path.startsWith("/api/v1/account/")) {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      return this.account(path, sent);
    }
    throw new Error(`no such call: ${method} ${path}`);
  }

  readonly transport: Transport = {
    fetch: async (path, init) => {
      const method = init.method ?? "GET";
      this.calls.push(`${method} ${path}`);
      const body: unknown = typeof init.body === "string" ? JSON.parse(init.body) : null;
      this.bodies.push(body);
      const other = this.override.get(path);
      if (other === "offline") throw new TypeError("offline");
      if (other !== undefined && other !== "lost") return other.clone();
      const reply = this.handle(method, path, init.headers as Record<string, string>, body);
      if (other === "lost") throw new TypeError("connection reset");
      return reply;
    },
  };

  client(): Client {
    const core = new RequestCore(this.transport);
    return clientOver(core);
  }
}
