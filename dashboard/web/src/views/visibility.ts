// Which setting applies with what is chosen (D-538): one table, "setting key -> what it needs", for every
// place that shows settings. A setting whose needs don't hold is not on the page; its value is kept. Each
// entry follows what the backend does with the setting (actions.py, keepalive.py, pacing.py, fillup.py,
// claudehome.py), not its name. A key not listed always applies.

/** One choice: the setting `key` is `is`, or is not `not`. */
export type Choice = { readonly key: string; readonly is: unknown } | { readonly key: string; readonly not: unknown };

/** Holds when one of `oneOf` does. */
export interface Need {
  readonly oneOf: readonly Choice[];
  /** One sentence: why the setting is not shown, and what to choose to get it. */
  readonly why: string;
  /** The setting to choose it at. */
  readonly to: string;
}

const need = (oneOf: readonly Choice[], to: string, why: string): Need => ({ oneOf, to, why });
const PACING: Choice = { key: "usage_model", is: "pacing" };
const TOPUP: Choice = { key: "fillup_enabled", is: true };

const FORECAST = need([PACING], "usage_model",
  "Only used when your use is guessed: choose “Guess your use” under “How your weekly limit is judged”.");
const SIMPLE = need([{ key: "usage_model", is: "linear" }], "usage_model",
  "Only used with today's pace: choose “Go by today's pace” under “How your weekly limit is judged”.");
/** Guessing your use and the one more go both wait while you are active. */
const WAITS = need([PACING, TOPUP], "usage_model", "With today's pace only the one more go waits for you: choose "
  + "“Guess your use” under “How your weekly limit is judged”, or switch on “One more go before the session end reset”.");
const FILLUP = need([TOPUP], "fillup_enabled", "The one more go is off: switch on “One more go before the session end reset”.");
const LAST_HOURS = need([{ key: "last_mile_hours", not: 0 }], "last_mile_hours",
  "There are no last hours before the weekly usage reset: set them on Hours to anything but 0.");
const SHORTEN = need([{ key: "compaction_enabled", is: true }], "compaction_enabled",
  "Long chats are not cleared: switch on “Clear long chats”.");
const PAUSED = need([{ key: "automation_paused", is: true }], "automation_paused",
  "AFClaude is not paused: the reason is shown while it is.");
const OWN_FOLDER = need([{ key: "claude_config_mode", is: "separate" }], "claude_config_mode",
  "AFClaude uses your own Claude folder: choose “Its own” under “Claude folder”.");
const PROVIDER = need([{ key: "auth_oidc_enabled", is: true }], "auth_oidc_enabled",
  "Sign-in through a sign-in service is off: it is switched on at the server.");

const BOTH_PLACES = need([{ key: "chat_places", is: "both" }], "chat_places",
  "There is nothing to choose with one place set up: choose “Both” under “Where chats may run”.");

export const CONDITIONS: Readonly<Record<string, readonly Need[]>> = {
  chat_place_default: [BOTH_PLACES],
  reserve_threshold: [FORECAST],
  pacing_session_cap: [FORECAST],
  pacing_idle_min: [WAITS],
  pacing_last_mile_yield: [WAITS, LAST_HOURS],
  projection_threshold: [SIMPLE],
  cutoff_after_window_hours: [SIMPLE],
  fillup_factor: [FILLUP],
  runner_timeout_fillup: [FILLUP],
  compaction_threshold_tokens: [SHORTEN],
  runner_timeout_compaction: [SHORTEN],
  runner_timeout_compaction_check: [SHORTEN],
  runner_timeout_last_stretch: [LAST_HOURS],
  automation_paused_reason: [PAUSED],
  claude_transcript_retention_days: [OWN_FOLDER],
  owner_session_continuation: [OWN_FOLDER],
  auth_oidc_issuer: [PROVIDER],
  auth_oidc_client_id: [PROVIDER],
  auth_oidc_client_secret: [PROVIDER],
  auth_oidc_label: [PROVIDER],
  auth_oidc_scopes: [PROVIDER],
  auth_oidc_groups_claim: [PROVIDER],
  auth_oidc_group_map: [PROVIDER],
  auth_oidc_backchannel_logout: [PROVIDER],
};

/** The first need of `key` that does not hold with these values, or null: it applies. Throws where a value
 * the table asks for is missing: a page must hand in every choice its settings depend on. */
export function unmet(key: string, values: Readonly<Record<string, unknown>>): Need | null {
  const holds = (choice: Choice): boolean => {
    if (!(choice.key in values)) throw new Error(`${key} depends on ${choice.key}, which was not given`);
    return "is" in choice ? values[choice.key] === choice.is : values[choice.key] !== choice.not;
  };
  return CONDITIONS[key]?.find((one) => !one.oneOf.some(holds)) ?? null;
}

export const visible = (key: string, values: Readonly<Record<string, unknown>>): boolean =>
  unmet(key, values) === null;
