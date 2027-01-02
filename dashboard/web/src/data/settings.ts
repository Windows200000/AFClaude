// Settings, Config and the Settings board (docs/phase6c_plan.md §4.7, §4.8, §5 S9): views/general.ts over
// `settings`, views/settingsBoard.ts over what each tile's own page reads, so a tile can't show what the page
// would refuse. But for who may create a project (D-732), every press that would write says that it isn't built
// (phase 7b).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { AccountResponse, HistoryResponse, HoursResponse, PasskeyView, ProjectsResponse, PromptsResponse,
  ServerResponse, SettingsResponse } from "../api/types.gen.ts";
import { accountTiles, type AccountData } from "../views/account.ts";
import { GeneralSettings, type GeneralActions, type GeneralData } from "../views/general.ts";
import { changedByYou, onPage, type Held, type Setting } from "../views/generalModel.ts";
import { bars, clock, dayWord, everyDay, nextStart, type Week } from "../views/hoursModel.ts";
import { LoadState } from "../views/loadState.ts";
import { problems } from "../views/healthModel.ts";
import { visiblePeople } from "../views/peopleModel.ts";
import { SettingsBoard, type BoardData, type BoardPage, type TileName } from "../views/settingsBoard.ts";
import type { Role } from "../views/types.ts";
import { useLoaded } from "./load.ts";
import { write } from "./write.ts";
import { peopleState, readPeople, type Read as PeopleRead } from "./people.ts";
import { UNBUILT } from "./projects.ts";
import { serverState } from "./server.ts";
import type { BoardScreen, Screen, ScreenContext } from "./screen.ts";

export const BOARD_UNREAD = "What the tiles show could not be read.";
/** How many of the latest changes are looked through for today's. */
export const AUDIT_READ = 50;

export function settingOf(item: SettingsResponse["settings"][number]): Setting {
  return { key: item.key, section: item.section, type: item.type, important: item.important, default: item.default,
    value: item.value, doc: item.doc, byYou: item.by_you, readonly: item.readonly,
    ...(item.min === null ? {} : { min: item.min }), ...(item.max === null ? {} : { max: item.max }),
    ...(item.choices === null ? {} : { choices: item.choices }) };
}

export function generalData(read: SettingsResponse, problem: Held["problem"]): GeneralData {
  return { settings: read.settings.map(settingOf), done: null, problem, mayEdit: true };
}

// --- Config -------------------------------------------------------------------------------------------------

/** Who may create a project (D-732): the one setting written so far; the others come with phase 7b. */
const CREATE_BY = "project_create_by";
export const NOT_SET = "This couldn't be changed. Nothing was changed.";

function View(props: { readonly ctx: ScreenContext; readonly read: SettingsResponse; readonly reload: () => void }) {
  const { ctx } = props;
  const [problem, setProblem] = useState<Held["problem"]>(null);
  const no = (at: string): void => setProblem({ at, text: UNBUILT });
  const createBy = (value: "owners" | "managers", at: string): void => {
    setProblem(null);
    void write({ send: () => ctx.client.api.project_create_by({ value }), otherwise: NOT_SET,
      onSignedOut: ctx.onSignedOut, confirm: ctx.confirm, done: props.reload,
      failed: (line) => setProblem(line === null ? null : { at, text: line }) });
  };
  const actions: GeneralActions = {
    set: (key, value) => key === CREATE_BY ? createBy(value as "owners" | "managers", key) : no(key),
    reset: (keys, at) => keys.length === 1 && keys[0] === CREATE_BY ? createBy("owners", at) : no(at),
    undo: () => no("all"), dismiss: () => setProblem(null) };
  return h(GeneralSettings, { data: generalData(props.read, problem), actions, hours: props.ctx.link("/window") });
}

function ConfigScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => ctx.client.api.settings(null),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { ctx, read: loaded.value, reload }));
  return h(Fragment, null, h(LoadState, { load: loaded.load, what: "The settings", onRetry: reload }));
}

// --- the board ----------------------------------------------------------------------------------------------

export interface BoardRead {
  readonly projects: ProjectsResponse;
  readonly history: HistoryResponse;
  readonly account: AccountResponse;
  readonly passkeys: readonly PasskeyView[];
  /** Null: the reader has no tile that shows settings. */
  readonly settings: SettingsResponse | null;
  /** Null: the reader has no People tile. */
  readonly people: PeopleRead | null;
  /** Null: the reader has no Server tile. */
  readonly server: ServerResponse | null;
  /** Null: the reader has no Prompts tile. */
  readonly prompts: PromptsResponse | null;
  /** Null: the reader has no Hours tile. */
  readonly hours: HoursResponse | null;
}

const OF_SETTINGS: ReadonlySet<TileName> = new Set(["general", "signin"]);

/** Reads what the reader's tiles show, and nothing for a tile they don't have. */
export async function readBoard(api: Client["api"], tiles: readonly TileName[]): Promise<ApiResult<BoardRead>> {
  const [projects, history, account, passkeys, settings, people, server, prompts, hours] = await Promise.all([
    api.projects(null), api.history(null, { limit: AUDIT_READ }), api.account_overview(null), api.account_passkeys(null),
    tiles.some((name) => OF_SETTINGS.has(name)) ? api.settings(null) : null,
    tiles.includes("people") ? readPeople(api) : null,
    tiles.includes("host") ? api.server(null) : null,
    // the texts come whole with the first page; the projects after it aren't drawn here
    tiles.includes("prompts") ? api.prompts(null, {}) : null,
    tiles.includes("window") ? api.hours(null) : null]);
  if (!projects.ok) return projects;
  if (!history.ok) return history;
  if (!account.ok) return account;
  if (!passkeys.ok) return passkeys;
  if (settings !== null && !settings.ok) return settings;
  if (people !== null && !people.ok) return people;
  if (server !== null && !server.ok) return server;
  if (prompts !== null && !prompts.ok) return prompts;
  if (hours !== null && !hours.ok) return hours;
  return { ok: true, value: { server: server === null ? null : server.value,
    people: people === null ? null : people.value, projects: projects.value, history: history.value, account: account.value,
    passkeys: passkeys.value.passkeys, settings: settings === null ? null : settings.value,
    prompts: prompts === null ? null : prompts.value, hours: hours === null ? null : hours.value } };
}

function auditTile(read: BoardRead, now: string, timeZone: string): NonNullable<BoardData["audit"]> {
  const day = new Intl.DateTimeFormat("en-CA", { timeZone, dateStyle: "short" });
  const today = day.format(new Date(now));
  const found = read.history.items.filter((item) => day.format(new Date(item.at)) === today);
  const colors = new Map(read.projects.projects.map((project) => [project.id, project.color]));
  // every one read is of today and older ones wait: there may be more
  const more = found.length > 0 && found.length === read.history.items.length && read.history.next_before !== null;
  return { colors: found.map((item) => item.project === null ? null : colors.get(item.project.id) ?? null),
    state: `${found.length}${more ? "+" : ""} today` };
}

/** The week's bars and the next start, in the run hours' zone. Nothing where the Hours page says that it can't
 * draw every session: the bars would leave some out. */
function windowTile(read: HoursResponse, now: string): BoardData["window"] {
  if (read.off_page.length > 0) return undefined;
  const week = { ...everyDay(null), ...read.week } as Week;
  const next = nextStart(week, now, read.zone);
  const time = next === null ? "" : next.minute % 60 === 0 ? String(next.minute / 60).padStart(2, "0") : clock(next.minute);
  return { days: bars(week), state: read.paused ? "Paused" : next === null ? "Off" : `${dayWord(next)} ${time}` };
}

/** A line per text, changed ones filled (for managers and editors: changed by an owner). The board draws only the
 * first five, so the changed ones lead. */
function promptsTile(read: PromptsResponse): NonNullable<BoardData["prompts"]> {
  const changed = read.prompts.map((item) => item.override !== null || item.replaced).sort((a, b) => Number(b) - Number(a));
  const count = changed.filter(Boolean).length;
  return { changed, state: count === 0 ? "None changed" : `${count} changed` };
}

/** The account page's own tiles, as patches: amber where it says something needs a look. */
function accountTile(read: BoardRead, role: Role, now: string, timeZone: string): NonNullable<BoardData["account"]> {
  const { account } = read;
  const data: AccountData = { name: account.name, role, now, timeZone, hasPassword: account.has_password,
    appSince: account.app_added_at, codesLeft: account.codes_left, passkeys: read.passkeys, canPasskey: false,
    sessions: account.sessions.map((item) => ({ id: item.id, label: item.label, lastSeen: item.last_seen_at,
      current: item.current })),
    devices: account.devices.map((item) => ({ id: item.id, label: item.label, added: item.added_at })),
    ...(account.provider === null ? {} : { provider: account.provider }) };
  const tiles = accountTiles(data, { now, timeZone });
  const warn = tiles.find((tile) => tile.tone === "warn");
  const state = warn === undefined ? "All good"
    : warn.id === "app" ? "No second step" : String(warn.line);
  return { good: tiles.map((tile) => tile.tone !== "warn"), state };
}

/** Patches for name and password, passkeys and the provider: open or closed (D-622). */
function signinTile(settings: readonly Setting[]): NonNullable<BoardData["signin"]> {
  const value = (key: string): unknown => {
    const found = settings.find((setting) => setting.key === key);
    if (found === undefined) throw new Error(`the server sent no setting ${key}`);
    return found.value;
  };
  const own = value("auth_sign_in_ways") !== "sso";
  return { open: [own, own, value("auth_oidc_enabled") === true],
    state: own ? "Every way" : "Single sign-on only" };
}

function configTile(settings: readonly Setting[]): NonNullable<BoardData["general"]> {
  const shown = onPage(settings).filter((setting) => setting.important || changedByYou(setting));
  const changed = shown.map(changedByYou);
  const count = changed.filter(Boolean).length;
  return { changed, state: count === 0 ? "None changed" : `${count} changed` };
}

/** Who is in what, as the People page orders them: a patch per project, all of it for an owner. */
function peopleTile(read: PeopleRead): NonNullable<BoardData["people"]> {
  const state = peopleState(read);
  const colors = new Map(state.projects.map((project) => [project.id, project.color]));
  return visiblePeople(state).map((person) => ({ name: person.name,
    patches: person.owner ? [{ color: null, looks: false }]
      : person.grants.map((grant) => ({ color: colors.get(grant.project) ?? null, looks: grant.role === "viewer" })) }));
}

/** The Server page's verdict in a few words. */
function hostTile(read: ServerResponse, timeZone: string): NonNullable<BoardData["host"]> {
  const found = problems(serverState(read, timeZone).facts);
  const first = found[0];
  return { ok: first === undefined,
    state: first === undefined ? "All fine" : found.length === 1 ? first.title : `${found.length} things to look at` };
}

export function boardData(read: BoardRead, role: Role, now: string, timeZone: string): BoardData {
  const settings = read.settings === null ? null : read.settings.settings.map(settingOf);
  const window = read.hours === null ? undefined : windowTile(read.hours, now);
  return {
    ...(window === undefined ? {} : { window }),
    colors: read.projects.projects.map((project) => project.color),
    audit: auditTile(read, now, timeZone),
    account: accountTile(read, role, now, timeZone),
    ...(read.people === null ? {} : { people: peopleTile(read.people) }),
    ...(read.server === null ? {} : { host: hostTile(read.server, timeZone) }),
    ...(read.prompts === null ? {} : { prompts: promptsTile(read.prompts) }),
    ...(settings === null ? {} : { signin: signinTile(settings), general: configTile(settings) }),
  };
}

function Board(props: { readonly ctx: ScreenContext; readonly pages: readonly BoardPage[] }): VNode | null {
  const { ctx, pages } = props;
  const [loaded] = useLoaded(() => readBoard(ctx.client.api, pages.map((page) => page.name)),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  // until it is read, and when it can't be, the tiles are their names alone
  const data = loaded.load === "ok"
    ? boardData(loaded.value, ctx.role, new Date(ctx.live.now()).toISOString(), ctx.timeZone) : {};
  return h(Fragment, null, [
    loaded.load === "failed" ? h("p", { key: "unread", className: "unbuilt", role: "status" }, BOARD_UNREAD) : null,
    h(SettingsBoard, { key: "board", pages, data }),
  ]);
}

export const screen: Screen | null = ConfigScreen;
export const board: BoardScreen | null = Board;
