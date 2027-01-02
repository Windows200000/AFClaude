# Sign-in options (D-622): design for review

## What exists
- Provider set-up: `auth.oidc_configure` (actions.py; owner, on the dashboard only; secret sealed by the master key, never returned or audited), `dashboard.oidc_login.save` (runs discovery first), `GET/POST /api/v1/auth/oidc/settings` (step-up on save), settings `auth_oidc_*`. No page.
- Group map: setting `auth_oidc_group_map`, a list of `{group, grant}`; grant = `owner` or `project:<name>:<viewer|editor|manager>` (`dashboard/auth/oidc_groups.py`). Applied at each sign-in (`grant.sync_groups`), dropped at once when the map stops giving it; D-183 owner stays.
- Sign-up: `auth.oidc_identity` makes a new person with no grant. No open password sign-up: passwords and passkeys come from setup/reset links.
- No role: `routes.check_access` refuses every endpoint above `signed_in` (403); the app shows "No access yet" (`views/auth.ts`, `NoAccess`).
- Lockout guard: `LastWayIn` in `auth.oidc_configure`; server recovery `afclaude admin reset-auth <user_id>`.

## Missing
1. A page (Settings > Sign-in, owners only; new, D-622 allows it, D-617 otherwise unchanged): "Ways to sign in" (every way / SSO only), the provider fields (secret write-only, "set" or "not set"), "Test connection", the group table (group, role, "all projects" or one project), Save (step-up).
2. Setting `auth_sign_in_ways` = `all` (default) | `sso`.
3. `POST /api/v1/auth/oidc/test` (owner): discovery and JWKS with the values on the page, answers ok or one plain reason; stores nothing, sends no secret. It cannot prove the client secret: only a real sign-in does.
4. The server command `afclaude admin sso-only off` (beside `reset-auth`, never from a Claude chat, D-439), audited, with an alert.
5. A grant for all projects below owner. Recommended: map grant `all:<level>`, stored as one project grant per project at sign-in (`oidc:<group>`), and filled in when a project is added. No schema change.

## Stored group -> role -> project
`auth_oidc_group_map`: `[{"group": "...", "grant": "owner" | "all:<level>" | "project:<name>:<level>"}]`. Page rows are these entries; `owner` shows as "Owner, all projects".

## Locking "SSO only"
- `auth.oidc_configure` accepts `sso` only when the provider is on, the acting session's factors include `oidc`, the actor is an owner, and no issuer or client id change is in the same save. So the owner has just signed in through this provider.
- Changing what decides a sign-in (issuer, client id, client secret, scopes, groups claim), switching the provider off, or giving an empty group map its first row sets it back to `all` in the same save; the page says so before saving. The lock wants a session begun after the last change of any of these or of the group map, and the map is not saved together with the lock.
- Resetting a person's sign-in under `sso` keeps their link to the provider: it is their one way back.
- While `sso`: password and passkey sign-in, their second step and setup links other than the server's `reset` link are refused in one function (`login.way_allowed`) used by all of them; `ways_in` counts only `oidc`, so `LastWayIn` stays true. Switching it on ends the other sessions that did not sign in through SSO.
- Off again: the page (an owner) or the server command.

## A person without a role
One place: `routes.check_access`. Every endpoint above `signed_in` already refuses; a test lists the `signed_in` endpoints (own account and sign-out only) and fails when one is added unlisted, and calls every other route as a role-less person. Writes on their own sign-in stay allowed (they create nothing in the project). They get the app's own frame with an empty Home that says "You're signed in. An owner has to give you access.", Home, Settings (the Account tile only) and no postbox, and the app asks for nothing else (`NO_ROLE_PAGES`, shell.ts).

## Where decisions pull apart (recommendation)
- D-622 "only sso" vs D-293 passkey-only logins: SSO only also switches passkeys off. Recommended: yes; the page says how many accounts lose their way in before saving, and refuses when no owner keeps one.
- D-183 (last owner not granted by a group stays) vs SSO only: that owner may have no provider link. Recommended: require a manually granted owner with a provider link before the lock, not just any owner.
- D-622 "it can sign up" vs passkey/password installs: nobody can sign up there without a link. Recommended: keep it so; open password sign-up is a new attack surface.
- D-622 "roles for what projects or globally" vs D-172 (global role is only owner): recommended `all:<level>` above.
- D-294 unchanged: the provider is trusted, no second factor asked.

## Linking one's own account
- Account page, tile "Sign-in provider": `POST /api/v1/account/provider/link` (step-up by the account's own password or passkey) begins a `link` flow bound to the session and the user; the provider is asked for a fresh sign-in (`prompt=login`, `auth_time` checked).
- The callback, in one transaction: refused when the identity has an account (never moved or merged, never matched by name or e-mail) or the account is linked already; else the link is added, the group roles are read, the session gets a new id (its factors unchanged, so it is no proof for the lock) and the person's other sessions end. Audited and alerted; a refusal returns to `/account?error=`.
- `POST /api/v1/account/provider/unlink` (step-up): refused when it would take the last way in. The roles from provider groups go with the link.
- Under `sso` neither can be used.
