// Typed sample data for the owner preview build (docs/phase6a_plan.md §3.9, D-211). The mapped
// type below requires exactly one fixture per entry of `EndpointTypes` (types.gen.ts), so a
// schema change that adds, removes or reshapes an endpoint fails this file's typecheck -- the
// build breaks loudly instead of the preview quietly showing a stale or missing response for a
// route it no longer (or not yet) matches. Dummy data only; never a real id, name or secret.
import type { CreationOptions, EndpointName, EndpointTypes, PasskeyView, RequestOptions } from "../api/types.gen.ts";

const CREATION: CreationOptions = {
  rp: { id: "example.test", name: "AFClaude" },
  user: { id: "c2FtcGxl", name: "sample", displayName: "sample" },
  challenge: "c2FtcGxl",
  pubKeyCredParams: [{ type: "public-key", alg: -7 }],
  timeout: 300000,
  excludeCredentials: [],
  authenticatorSelection: { residentKey: "required", requireResidentKey: true, userVerification: "required" },
  attestation: "direct",
  extensions: { credProps: true },
};
const REQUEST: RequestOptions = {
  challenge: "c2FtcGxl",
  rpId: "example.test",
  timeout: 300000,
  userVerification: "required",
  allowCredentials: [],
};
const PASSKEY: PasskeyView = {
  id: 1, label: "Sample key", kind: "hardware", message: "A sample security key.", model: "Sample Key 5",
  created_at: "2026-10-01T08:00:00.000Z", last_used_at: null, pending_until: null, disabled_at: null,
  disabled_why: null,
};
const SIGNED_IN = { signed_in: true, csrf_token: "preview-sample-csrf-token", second_factors: [],
  second_factor_passkey: false, remember_days: 7 };

const OIDC_SETTINGS: EndpointTypes["auth_oidc_settings"]["response"] = {
  enabled: false, issuer: "https://idp.example.test", client_id: "afclaude", client_secret_set: true,
  label: "Single sign-on", scopes: "openid profile email groups", groups_claim: "groups",
  group_map: [{ group: "afclaude-admins", grant: "owner" }], backchannel_logout: true,
  backchannel_logout_supported: true,
  sign_in_ways: "all", sso_only_blocked: null, accounts_without_sso: 0, redirect_uri: "https://afc.example.test/auth/oidc/callback",
  backchannel_logout_uri: "https://afc.example.test/auth/oidc/backchannel-logout", docs: {},
};

export const FIXTURES: { readonly [N in EndpointName]: EndpointTypes[N]["response"] } = {
  health: { status: "ok", db: "ok" },
  topbar: { paused: false, runner: "idle", why: null, for_you: 0, can_pause: true, login_expired_since: null,
    backup_failing_since: null, state_at: null },
  decisions: {
    projects: [{ id: 1, name: "Garden planner", color: "#19838f", highlighted: false, can_write: true }],
    items: [{ id: "D-001", title: "Dates as words", project: 1, at: "2027-03-01T10:00:00Z", by: "sample", you: true,
      topics: ["look"], keywords: ["dates"], proposed: false, replaced: null, hits: [] }],
    total: 1, next_before: null,
  },
  decision: {
    id: "D-001", title: "Dates as words", words: "Write the month as a word.", also: [], rule: null, reading: null,
    scope: null, by: "sample", you: true, project: 1, keywords: ["dates"], topics: ["look"], source: null,
    status: null, supersedes: null, proposed: false, confirmed: null, before: null, changed: null,
    at: "2027-03-01T10:00:00Z", lines: [],
  },
  setup_status: { status: "open" },
  setup_check: { state: "open", kind: "first_owner", username: null },
  setup_begin: {
    username: "sample",
    kind: "first_owner",
    provisioning_uri: "otpauth://totp/AFClaude:sample?secret=SAMPLE",
    seed_base32: "SAMPLE",
    qr_svg: "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'/%3E",
  },
  setup_confirm: { username: "sample", recovery_codes: ["sample-code-1", "sample-code-2"] },
  api_schema: { openapi: "3.1.0", info: {}, paths: {}, components: {} },
  me: {
    user: { id: 1, role: "owner", name: "sample", time_zone_set: true, time_zone_moves_run_hours: false },
    csrf_token: "preview-sample-csrf-token",
    time_zone: "Europe/Berlin",
  },
  auth_login: {
    signed_in: false,
    csrf_token: "preview-sample-csrf-token",
    second_factors: ["totp", "recovery_code"],
    second_factor_passkey: false,
    remember_days: 7,
  },
  auth_factor: { signed_in: true, csrf_token: "preview-sample-csrf-token", second_factors: [], second_factor_passkey: false,
    remember_days: 7 },
  auth_logout: { signed_in: false },
  account_time_zone: { time_zone: "Europe/Berlin" },
  account_overview: {
    name: "sample",
    has_password: true,
    app_added_at: "2026-10-01T08:00:00.000Z",
    codes_left: 10,
    sessions: [{ id: 1, label: "Firefox on Linux", last_seen_at: "2026-10-02T08:00:00.000Z", current: true }],
    devices: [{ id: 1, label: "Safari on iPhone", added_at: "2026-10-01T08:00:00.000Z",
      expires_at: "2026-10-08T08:00:00.000Z" }],
    provider: { label: "Authelia", linked: false, only: false },
  },
  auth_stepup_factor: { csrf_token: "preview-sample-csrf-token" },
  auth_stepup_passkey_begin: REQUEST,
  auth_stepup_passkey_finish: { csrf_token: "preview-sample-csrf-token" },
  auth_stepup_oidc_begin: { url: "https://idp.example.test/authorize" },
  account_password: { csrf_token: "preview-sample-csrf-token" },
  account_app_begin: {
    provisioning_uri: "otpauth://totp/AFClaude:sample?secret=SAMPLE",
    seed_base32: "SAMPLE",
    qr_svg: "data:image/svg+xml,%3Csvg%20xmlns='http://www.w3.org/2000/svg'/%3E",
  },
  account_app_confirm: { csrf_token: "preview-sample-csrf-token" },
  account_recovery_codes_begin: { recovery_codes: ["sample-code-1", "sample-code-2"], set_id: "sample-set" },
  account_recovery_codes_confirm: { csrf_token: "preview-sample-csrf-token" },
  account_session_end: { removed: 1 },
  account_sessions_end_others: { removed: 1 },
  account_device_forget: { removed: 1 },
  account_devices_forget_all: { removed: 1 },
  account_provider_link: { url: "https://idp.example.test/authorize" },
  account_provider_unlink: { name: "sample", has_password: true, app_added_at: null, codes_left: 10, sessions: [],
    devices: [], provider: { label: "Authelia", linked: false, only: false } },
  auth_passkey_login_begin: REQUEST,
  auth_passkey_login_finish: SIGNED_IN,
  auth_passkey_factor_begin: REQUEST,
  auth_passkey_factor_finish: SIGNED_IN,
  auth_passkey_register_begin: CREATION,
  auth_passkey_register_finish: { csrf_token: "preview-sample-csrf-token", passkey: PASSKEY, warning: null },
  auth_passkey_confirm: { csrf_token: "preview-sample-csrf-token", passkeys: [PASSKEY] },
  account_passkeys: { passkeys: [PASSKEY] },
  account_passkey_rename: { passkeys: [PASSKEY] },
  account_passkey_remove: { csrf_token: "preview-sample-csrf-token", passkeys: [] },
  setup_passkey_begin: { username: "sample", kind: "first_owner", options: CREATION },
  setup_passkey_finish: { username: "sample", complete: true, warning: null, provisioning_uri: null,
    seed_base32: null, qr_svg: null },
  setup_passkey_confirm: { username: "sample", recovery_codes: ["sample-code-1", "sample-code-2"] },
  machines_register: { token: "preview-sample-token", token_id: 1, user_id: 2, label: "sample", reissued: false },
  auth_oidc_info: { enabled: true, label: "Single sign-on", only: false },
  auth_oidc_begin: { url: "https://idp.example.test/authorize" },
  auth_oidc_settings: OIDC_SETTINGS,
  auth_oidc_test: { ok: true, problem: null },
  auth_oidc_settings_save: OIDC_SETTINGS,
  history: { items: [{ id: 2, at: "2026-10-01T10:00:00.000Z", actor: { kind: "person", name: "Sam" },
    project: { id: 1, name: "Balcony" }, action: "task.finish", target_type: "task" }], next_before: null },
};
