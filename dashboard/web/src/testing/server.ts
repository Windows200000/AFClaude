// The sign-in API as the client meets it (dashboard/routes.py, login.py, security.py), faked: its
// sessions, its CSRF tokens and its refusals, so that the flow is tested against what the server does
// and not only against made-up answers. Only tests import it.
import { clientFromCore, RequestCore, type Client, type Transport } from "../api/client.ts";
import type { ErrorCode, JsonValue, MeUser } from "../api/types.gen.ts";

export const PASSWORD = "made up one";
export const TOTP = "123456";
export const RECOVERY = "ABCD-EFGH-2345-6723";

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
  user: MeUser = { id: 1, role: "owner" };
  remember_days = 7;
  /** False: a server before the setup endpoints, which gives no `details.reason`. */
  reasons = true;
  /** Set: a reply of its own for the next calls of that path, or "offline". */
  readonly override = new Map<string, Response | "offline">();
  /** Every call, as "METHOD path". */
  readonly calls: string[] = [];
  readonly bodies: unknown[] = [];
  private token = "";
  private made = 0;

  /** The session is gone: it ran out, or was ended elsewhere. */
  expire(): void {
    this.who = { kind: "none" };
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

  private forbidden(reason: string): Response {
    return refused(403, "forbidden", "reload the page", this.reasons ? { reason } : null);
  }

  private handle(method: string, path: string, headers: Record<string, string>, body: unknown): Response {
    if (path === "/api/v1/me") {
      if (this.who.kind === "none") this.renew({ kind: "pre" });
      return answer(200, { user: this.who.kind === "in" ? this.user : null, csrf_token: this.token,
        time_zone: "Europe/Berlin" });
    }
    if (method !== "POST") throw new Error(`no such call: ${method} ${path}`);
    if (path === "/api/v1/auth/logout" && this.who.kind === "none") return refused(401, "unauthenticated");
    if (this.who.kind === "none") return this.forbidden("no_session");
    if (headers["x-csrf-token"] !== this.token) return this.forbidden("csrf_token");
    const sent = body as Record<string, unknown>;
    if (path === "/api/v1/auth/login") {
      if (sent["password"] !== PASSWORD) return refused(422, "validation", "name or password is wrong");
      if (this.owed.length === 0) {
        return refused(403, "forbidden", "this account has no second sign-in step set up, so it can't sign in: "
          + "reset its sign-in on the server", this.reasons ? { reason: "no_second_factor" } : null);
      }
      return answer(200, { signed_in: false, csrf_token: this.renew({ kind: "half" }), second_factors: this.owed,
        remember_days: this.remember_days });
    }
    if (path === "/api/v1/auth/factor") {
      if (this.who.kind !== "half") return refused(401, "unauthenticated", "sign in with name and password first");
      const good = sent["kind"] === "totp" ? TOTP : RECOVERY;
      if (sent["code"] !== good) return refused(422, "validation", "that code is wrong");
      return answer(200, { signed_in: true, csrf_token: this.renew({ kind: "in" }), second_factors: [],
        remember_days: this.remember_days });
    }
    if (path === "/api/v1/auth/logout") {
      if (this.who.kind !== "in") return refused(401, "unauthenticated");
      this.who = { kind: "none" };
      return answer(200, { signed_in: false });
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
      if (other !== undefined) return other.clone();
      return this.handle(method, path, init.headers as Record<string, string>, body);
    },
  };

  client(): Client {
    const core = new RequestCore(this.transport);
    return { api: clientFromCore(core), setCsrfToken: (token) => core.setCsrfToken(token) };
  }
}
