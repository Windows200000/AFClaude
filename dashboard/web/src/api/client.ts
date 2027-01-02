// The typed API client over types.gen.ts (docs/phase6a_plan.md §3.8). One function per
// endpoint name (ApiClient), the CSRF header on every write, an idempotency key per user
// action reused on retry (RequestCore), and error codes mapped to UI states.
import { ENDPOINTS, type EndpointName, type EndpointTypes, type ErrorCode, type ErrorResponse,
         type JsonValue } from "./types.gen.ts";

export interface Transport {
  fetch(input: string, init: RequestInit): Promise<Response>;
}

export type ApiResult<T> =
  | { readonly ok: true; readonly value: T }
  | { readonly ok: false; readonly code: ErrorCode; readonly message: string;
      readonly details: Readonly<Record<string, JsonValue>> | null };

/** The UI state an error code maps to (design §8; W5/6b add the states that need a session). */
export type ErrorUiState = "login" | "reauth" | "reload" | "error";

// refusals made up here (no connection, a proxy's page): their message is not one of the server's
const standIns = new WeakSet<object>();

function standIn<T extends object>(failure: T): T {
  standIns.add(failure);
  return failure;
}

/** Whether a refusal's `message` came from the server, which words some of them for the person to read. */
export function inServerWords(failure: object): boolean {
  return !standIns.has(failure);
}

export function stateForError(code: ErrorCode): ErrorUiState {
  if (code === "unauthenticated") return "login";
  if (code === "step_up_required") return "reauth";
  if (code === "conflict") return "reload";
  return "error";
}

/** What a status means when the answer carries no error of the API: a proxy in front of it (its own
 * pages aren't JSON), or `health`, whose 503 has a body of its own. */
const STATUS_CODES: Readonly<Partial<Record<number, ErrorCode>>> = {
  413: "payload_too_large",
  502: "unavailable",
  503: "unavailable",
  504: "unavailable",
};

/** The requests that give the browser another session. One sent beside them with the old cookie gets a new
 * pre-session's cookie back, which could overwrite the new one: each goes alone. */
const ALONE: ReadonlySet<EndpointName> = new Set<EndpointName>(["auth_login", "auth_factor", "auth_logout",
  "auth_stepup_factor", "account_password", "account_app_confirm", "account_recovery_codes_confirm",
  "auth_passkey_login_finish", "auth_passkey_factor_finish", "auth_passkey_register_finish", "auth_passkey_confirm",
  "account_passkey_remove", "auth_stepup_passkey_finish"]);

function isRecord(value: unknown): value is Readonly<Record<string, JsonValue>> {
  return typeof value === "object" && value !== null && !Array.isArray(value);
}

function newIdempotencyKey(): string {
  return crypto.randomUUID();
}

/**
 * One request's write-guard and idempotency-key handling (design §3.3, §3.8), kept independent
 * of the concrete endpoint table so it can be unit-tested without a generated write endpoint to
 * call against (W1/W2 only have GETs so far).
 */
export class RequestCore {
  private csrfToken: string | null;
  private readonly transport: Transport;
  private readonly retryKeys: Map<string, string>;
  /** Settles when the last request that goes alone is done. */
  private alone: Promise<unknown> = Promise.resolve();
  /** The others that are under way, or waiting. */
  private readonly others = new Set<Promise<unknown>>();

  constructor(transport: Transport) {
    this.transport = transport;
    this.csrfToken = null;
    this.retryKeys = new Map();
  }

  /** The session's CSRF token; kept in memory only, never in web storage. Every answer that carries one
   * replaces it here, before the next request leaves. */
  setCsrfToken(token: string | null): void {
    this.csrfToken = token;
  }

  /** Another one than before means another session id. */
  get token(): string | null {
    return this.csrfToken;
  }

  /** `alone`: after everything sent before it, and nothing beside it. */
  send<T>(method: string, path: string, body: JsonValue | null,
          options: { readonly idempotent: boolean; readonly retryKey?: string; readonly alone?: boolean }):
      Promise<ApiResult<T>> {
    const before = options.alone === true ? Promise.all([this.alone, ...this.others]) : this.alone;
    const result = before.then(() => this.exchange<T>(method, path, body, options));
    const settled: Promise<void> = result.then(() => undefined, () => undefined);
    if (options.alone === true) {
      this.alone = settled;
    } else {
      this.others.add(settled);
      void settled.then(() => this.others.delete(settled));
    }
    return result;
  }

  private async exchange<T>(method: string, path: string, body: JsonValue | null,
                            options: { readonly idempotent: boolean; readonly retryKey?: string }):
      Promise<ApiResult<T>> {
    // one key per press: what is sent, not only where to, so another text to the same place is another press
    let retry = options.retryKey ?? path;
    const headers: Record<string, string> = { accept: "application/json" };
    const init: RequestInit = { method, headers, credentials: "same-origin" };
    const isWrite = method !== "GET" && method !== "HEAD";
    if (isWrite) {
      headers["content-type"] = "application/json";
      if (this.csrfToken !== null) {
        headers["x-csrf-token"] = this.csrfToken;
      }
      const sent = JSON.stringify(body ?? {});
      init.body = sent;
      if (options.idempotent) {
        if (options.retryKey === undefined) retry = `${path}\n${sent}`;
        headers["idempotency-key"] = this.idempotencyKey(retry);
      }
    }
    let response: Response;
    try {
      response = await this.transport.fetch(path, init);
    } catch {
      return standIn({ ok: false, code: "unavailable", message: "network error", details: null });
    }
    let parsed: unknown;
    try {
      parsed = await response.json();
    } catch {
      return standIn({ ok: false, code: STATUS_CODES[response.status] ?? "internal",
        message: "the response body was not JSON", details: null });
    }
    if (!response.ok) {
      if (!isRecord(parsed) || !isRecord(parsed["error"])) {
        return standIn({ ok: false, code: STATUS_CODES[response.status] ?? "internal",
          message: `HTTP ${response.status} without an error body`, details: isRecord(parsed) ? parsed : null });
      }
      const error = (parsed as unknown as ErrorResponse).error;
      return { ok: false, code: error.code, message: error.message, details: error.details };
    }
    if (isWrite && options.idempotent) {
      // the action went through: a later retry under this key would be a *new* action
      this.retryKeys.delete(retry);
    }
    if (isRecord(parsed) && typeof parsed["csrf_token"] === "string") {
      this.csrfToken = parsed["csrf_token"];
    }
    return { ok: true, value: parsed as T };
  }

  private idempotencyKey(key: string): string {
    const existing = this.retryKeys.get(key);
    if (existing !== undefined) {
      return existing;
    }
    const made = newIdempotencyKey();
    this.retryKeys.set(key, made);
    return made;
  }
}

/** The path and query parameters of an endpoint that takes some (docs/phase6c_plan.md §3.2), after its body. */
type ParamsOf<N extends EndpointName> = EndpointTypes[N]["params"] extends null ? []
  : [params: EndpointTypes[N]["params"]];

export type ApiClient = {
  readonly [N in EndpointName]: (request: EndpointTypes[N]["request"], ...params: ParamsOf<N>) =>
    Promise<ApiResult<EndpointTypes[N]["response"]>>;
};

/** `path` with its placeholders filled from `params` and the other ones as its query; left out or null:
 * not sent. A placeholder without a value is a bug. */
export function address(path: string, params: object): string {
  const query = new URLSearchParams();
  let out = path;
  for (const [name, value] of Object.entries(params)) {
    if (value === null || value === undefined) continue;
    if (out.includes(`{${name}}`)) out = out.replace(`{${name}}`, encodeURIComponent(String(value)));
    else query.set(name, String(value));
  }
  if (out.includes("{")) throw new Error(`no value for a part of ${path}`);
  const asked = query.toString();
  return asked === "" ? out : `${out}?${asked}`;
}

export interface Client {
  readonly api: ApiClient;
  setCsrfToken(token: string | null): void;
  /** The token in use: a new one means that the session got a new id. */
  csrfToken(): string | null;
}

/**
 * Builds the typed `ApiClient` (one function per endpoint) over an already-constructed
 * `RequestCore`. Split out from `createClient` so a caller that never wants the real browser
 * `fetch` in its dependency graph -- the preview build (preview/main.ts, D-211, §3.9) -- can
 * import this and `RequestCore` without pulling in `browserFetch` below: esbuild then has no
 * reachable reference to the real `fetch` to include in that bundle (checked by
 * test_dashboard_web.py's preview build test).
 */
export function clientFromCore(core: RequestCore): ApiClient {
  const entries = (Object.keys(ENDPOINTS) as EndpointName[]).map((name) => {
    const endpoint = ENDPOINTS[name];
    const call = (request: EndpointTypes[typeof name]["request"], params: object = {}):
        Promise<ApiResult<EndpointTypes[typeof name]["response"]>> =>
      core.send(endpoint.method, address(endpoint.path, params), request as JsonValue | null,
        { idempotent: endpoint.idempotent, alone: ALONE.has(name) });
    return [name, call] as const;
  });
  return Object.fromEntries(entries) as ApiClient;
}

/** `core` as the pages use it. */
export function clientOver(core: RequestCore): Client {
  return { api: clientFromCore(core), setCsrfToken: (token) => core.setCsrfToken(token), csrfToken: () => core.token };
}

export const browserFetch: Transport = { fetch: (input, init) => fetch(input, init) };

export function createClient(transport: Transport = browserFetch): Client {
  return clientOver(new RequestCore(transport));
}
