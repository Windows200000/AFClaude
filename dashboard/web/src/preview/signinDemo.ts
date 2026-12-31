// The preview of Settings, Sign-in: made-up data, no provider is asked.
import { h } from "preact";
import { useState } from "preact/hooks";
import { SignInPage, type SignInData } from "../views/signin.ts";
import { groupRow, type Change } from "../views/signinModel.ts";

export const SIGNIN_STATES = [
  { id: "normal", label: "set up" }, { id: "sso", label: "single sign-on only" },
  { id: "blocked", label: "not signed in through it" }, { id: "new", label: "nothing set up" },
] as const;
export type SignInDemoState = (typeof SIGNIN_STATES)[number]["id"];

function sample(state: SignInDemoState, projects: readonly string[]): SignInData {
  const none = state === "new";
  return {
    ways: state === "sso" ? "sso" : "all", enabled: !none, issuer: none ? "" : "https://login.example.test",
    clientId: none ? "" : "afclaude", secretSet: !none, scopes: "openid profile email groups", groupsClaim: "groups",
    groups: none ? [] : [{ group: "afclaude-admins", role: "owner", project: "" },
      { group: "everyone", role: "viewer", project: "" }, { group: "garden", role: "editor", project: projects[0] ?? "" }],
    blocked: none ? "switch the sign-in provider on first"
      : state === "blocked" ? "sign out and sign in through the sign-in provider first: that shows it works" : null,
    lost: state === "normal" ? 2 : 0, redirectUri: "https://afclaude.example.test/auth/oidc/callback", projects,
    tested: null, refused: null,
  };
}

export function SignInSettingsDemo(props: { readonly state: SignInDemoState; readonly projects: readonly string[] }) {
  const [data, setData] = useState(() => sample(props.state, props.projects));
  const [round, setRound] = useState(0);
  const save = (change: Change): void => {
    setData((now) => ({ ...now,
      ways: change.sign_in_ways ?? now.ways, enabled: change.enabled ?? now.enabled, issuer: change.issuer ?? now.issuer,
      clientId: change.client_id ?? now.clientId, secretSet: now.secretSet || change.client_secret !== undefined,
      scopes: change.scopes ?? now.scopes, groupsClaim: change.groups_claim ?? now.groupsClaim,
      groups: change.group_map?.map(groupRow) ?? now.groups, lost: change.sign_in_ways === "sso" ? 0 : now.lost }));
    setRound((count) => count + 1);
  };
  return h(SignInPage, { key: round, data, actions: { save, test: (issuer) => setData((now) => ({ ...now,
    tested: issuer.startsWith("https://") ? { ok: true, problem: null } : { ok: false, problem: "enter an https address" } })) } });
}
