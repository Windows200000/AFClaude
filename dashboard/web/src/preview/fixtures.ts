// Typed sample data for the owner preview build (docs/phase6a_plan.md §3.9, D-211). The mapped
// type below requires exactly one fixture per entry of `EndpointTypes` (types.gen.ts), so a
// schema change that adds, removes or reshapes an endpoint fails this file's typecheck -- the
// build breaks loudly instead of the preview quietly showing a stale or missing response for a
// route it no longer (or not yet) matches. Dummy data only; never a real id, name or secret.
import type { EndpointName, EndpointTypes } from "../api/types.gen.ts";

const OIDC_SETTINGS: EndpointTypes["auth_oidc_settings"]["response"] = {
  enabled: false, issuer: "https://idp.example.test", client_id: "afclaude", client_secret_set: true,
  label: "Single sign-on", scopes: "openid profile email groups", groups_claim: "groups",
  group_map: [{ group: "afclaude-admins", grant: "owner" }], backchannel_logout: true,
  redirect_uri: "https://afc.example.test/auth/oidc/callback", docs: {},
};

export const FIXTURES: { readonly [N in EndpointName]: EndpointTypes[N]["response"] } = {
  health: { status: "ok", db: "ok" },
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
    remember_days: 7,
  },
  auth_factor: { signed_in: true, csrf_token: "preview-sample-csrf-token", second_factors: [], remember_days: 7 },
  auth_logout: { signed_in: false },
  account_time_zone: { time_zone: "Europe/Berlin" },
  account_overview: {
    name: "sample",
    app_added_at: "2026-10-01T08:00:00.000Z",
    codes_left: 10,
    sessions: [{ id: 1, label: "Firefox on Linux", last_seen_at: "2026-10-02T08:00:00.000Z", current: true }],
    devices: [{ id: 1, label: "Safari on iPhone", added_at: "2026-10-01T08:00:00.000Z",
      expires_at: "2026-10-08T08:00:00.000Z" }],
  },
  auth_stepup_factor: { csrf_token: "preview-sample-csrf-token" },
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
  machines_register: { token: "preview-sample-token", token_id: 1, user_id: 2, label: "sample", reissued: false },
  auth_oidc_info: { enabled: true, label: "Single sign-on" },
  auth_oidc_begin: { url: "https://idp.example.test/authorize" },
  auth_oidc_settings: OIDC_SETTINGS,
  auth_oidc_settings_save: OIDC_SETTINGS,
};
