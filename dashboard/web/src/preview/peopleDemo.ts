// The People page over made-up data.
import { Fragment, h } from "preact";
import { useEffect, useState } from "preact/hooks";
import type { StepUpView } from "../auth/stepup.ts";
import { PeoplePage, type Job, type PeopleData } from "../views/people.ts";
import { applied, needsStepUp, undoOf, type Change, type Grant, type Member, type PeopleProject, type PeopleState,
  type ProjectRole, type Secret } from "../views/peopleModel.ts";
import { StepUpDialog } from "../views/stepUp.ts";
import type { Role } from "../views/types.ts";

export const PEOPLE_STATES = [
  { id: "normal", label: "a usual team" },
  { id: "alone", label: "only you" },
  { id: "waiting", label: "someone waiting" },
  { id: "many", label: "twelve projects" },
  { id: "invited", label: "an invite just made" },
  { id: "manager", label: "as a manager of one project" },
  { id: "lastowner", label: "you, the last owner" },
  { id: "failed", label: "change failed" },
  { id: "conflict", label: "changed by someone else" },
  { id: "loading", label: "loading" },
  { id: "loadfail", label: "load failed" },
] as const;
export type PeopleDemoState = typeof PEOPLE_STATES[number]["id"];

export function peopleRole(state: PeopleDemoState): Role {
  return state === "manager" ? "manager" : "owner";
}

/** How long the made-up server takes. */
const WAIT_MS = 1200;

const MANY = [["Allotment plan", "#2f7d32"], ["Bicycle repair log", "#1565c0"], ["Choir sheet music archive", "#8e24aa"],
  ["Dinner rota", "#c62828"], ["Everything about the roof and the gutters", "#00838f"], ["Family photos", "#ef6c00"],
  ["Garden irrigation controller", "#558b2f"], ["Holiday bookings", "#ad1457"], ["Insurance paperwork", "#4527a0"],
  ["Jam recipes", "#f9a825"], ["Kitchen renovation", "#6d4c41"], ["Library-of-things-lending-desk", "#37474f"]]
  .map(([name, color], at) => ({ id: `many-${at}`, name: name!, color: color! }));

const after = (now: string, hours: number): string => new Date(Date.parse(now) + hours * 3_600_000).toISOString();

export function peopleSample(state: PeopleDemoState, now: string, projects: readonly PeopleProject[]): PeopleData {
  if (state === "loading") return { load: "loading" };
  if (state === "loadfail") return { load: "failed" };
  if (state === "many") projects = MANY;
  const grant = (at: number, role: ProjectRole, group: string | null = null): Grant =>
    ({ project: projects[at % projects.length]!.id, role, group });
  const member = (id: string, name: string, owner: boolean, grants: readonly Grant[], more: Partial<Member> = {}): Member =>
    ({ id, name, owner, ownerGroup: null, grants, version: 1, ...more });
  const manager = state === "manager";
  const you = member("you", "Alex", !manager, manager ? [grant(0, "manager")] : []);
  const team: Member[] = [you,
    member("sam", "Sam", manager || state !== "lastowner", []),
    member("kim", "Kim", false, [grant(0, "editor"), grant(1, "viewer")]),
    member("noa", "Noa", false, [grant(1, "manager")]),
    member("ren", "Ren", false, [grant(0, "viewer", "gardeners")]),
  ];
  if (state === "lastowner") {
    team.splice(1, 1, member("sam", "Sam", true, [], { ownerGroup: "afclaude-admins" }));
  }
  if (state === "many") {
    team.splice(2, 1, member("kim", "Kim Oyelaran-Castellanos de la Fuente", false,
      MANY.map((_, at) => grant(at, (["viewer", "editor", "manager"] as const)[at % 3]!))));
  }
  if (state === "waiting") team.push(member("mika", "Mika", false, []));
  const computers = state === "alone" ? [] : [
    member("laptop", "laptop", false, [grant(0, "editor")], { lastUsed: after(now, -3) }),
    member("build-box", "build-box", false, [], { lastUsed: null }),
  ];
  const invites = state === "alone" ? [] : [{ id: "invite-jo", name: "Jo", owner: false, grants: [grant(0, "viewer")],
    until: after(now, 48) }];
  const job: Job | null = state === "failed"
    ? { change: { kind: "grant", who: "kim", project: projects[0]!.id, to: "viewer" }, state: "failed",
      why: "The server did not answer." }
    : state === "conflict" ? { change: { kind: "grant", who: "kim", project: projects[0]!.id, to: "manager" },
      state: "conflict", why: "Sam" }
    : state === "invited" ? { change: { kind: "invite", name: "Jo", owner: false, grants: [grant(0, "viewer")] },
      state: "done", secret: secretFor("invite", now) }
    : null;
  return { load: "ok", job, you: "you", people: state === "alone" ? [you] : team, invites, computers,
    places: { offered: "both", usual: "server" },
    projects: projects.map((project, at) => at === 1 ? { ...project, place: "own" as const } : project),
    address: "https://afclaude.example.com" };
}

/** The made-up one-time code. */
export const DEMO_CODE = "K7QF-2M9X-DEMO";

export function secretFor(kind: Secret["kind"], now: string): Secret {
  return kind === "code"
    ? { kind, text: `python3 afclaude.py machine register https://afclaude.example.com ${DEMO_CODE}`, until: after(now, 0.25) }
    : { kind, text: `https://afclaude.example.com/setup#${kind}-demo-4hT9qLm2vXc8`, until: after(now, kind === "reset" ? 1 : 48) };
}

const SECRET_OF: Partial<Record<Change["kind"], Secret["kind"]>> =
  { invite: "invite", reset: "reset", token: "code", addComputer: "code" };

/** A change that went through: how things stand, and what is said about it. */
export function finished(data: Extract<PeopleData, { load: "ok" }>, change: Change, now: string): PeopleData {
  const state: PeopleState = data;
  const kind = SECRET_OF[change.kind];
  const job: Job = { change, state: "done", undo: undoOf(state, change),
    ...(kind === undefined ? {} : { secret: secretFor(kind, now) }) };
  return { ...data, ...applied(state, change, after(now, 48)), job };
}

const CONFIRM: StepUpView = { passkey: true, pairs: [], pair: 0, provider: null, unsupported: false, busy: false,
  asking: false, error: null };

/** The made-up People data and what pressing does to it: the People page and the computers on the Server page
 * each have their own. `dialog`: the check that it is you, while it stands. */
export function usePeopleDemo(state: PeopleDemoState, now: string, projects: readonly PeopleProject[]) {
  const [data, setData] = useState(() => peopleSample(state, now, projects));
  const [confirm, setConfirm] = useState<Change | null>(null);
  const [running, setRunning] = useState<Change | null>(null);
  const start = (change: Change): void => {
    setData((old) => old.load === "ok" ? { ...old, job: { change, state: "running" } } : old);
    setRunning(change);
  };
  useEffect(() => {
    if (running === null) return undefined;
    const timer = setTimeout(() => {
      setRunning(null);
      setData((old) => old.load !== "ok" ? old : state === "failed"
        ? { ...old, job: { change: running, state: "failed", why: "The server did not answer." } }
        : finished(old, running, now));
    }, WAIT_MS);
    return () => clearTimeout(timer);
  }, [running]);
  const answer = (yes: boolean): void => {
    if (yes && confirm !== null) start(confirm);
    setConfirm(null);
  };
  return { data, actions: {
    act: (change: Change): void => needsStepUp(change) ? setConfirm(change) : start(change),
    dismiss: (): void => setData((old) => old.load === "ok" ? { ...old, job: null } : old),
    reload: (): void => setData(peopleSample("normal", now, projects)),
  }, dialog: confirm === null ? null : h(StepUpDialog, { view: CONFIRM, name: "alex", actions: {
    passkey: () => answer(true), choosePair: () => {}, factors: () => answer(true), provider: () => answer(true),
    fullPage: () => answer(true), cancel: () => answer(false) } }) };
}

export function PeopleDemo(props: { readonly state: PeopleDemoState; readonly now: string; readonly timeZone: string;
  readonly projects: readonly PeopleProject[] }) {
  const demo = usePeopleDemo(props.state, props.now, props.projects);
  return h(Fragment, null, [
    h(PeoplePage, { data: demo.data, clock: { now: props.now, timeZone: props.timeZone }, actions: demo.actions }),
    demo.dialog,
  ]);
}
