// People (docs/phase6c_plan.md §4.11, §5 S12): views/people.ts over the pages of `people`. Reading only: every
// change says that it isn't built (phase 7b). The server decides who and what is in them; invites and pictures
// are stored nowhere, and computers are the Server page's (D-574).
import { Fragment, h, type VNode } from "preact";
import { useState } from "preact/hooks";
import type { ApiResult, Client } from "../api/client.ts";
import type { MemberOut, PeopleResponse } from "../api/types.gen.ts";
import { PeoplePage, type Job, type PeopleActions } from "../views/people.ts";
import { readerOf, type Member, type PeopleState } from "../views/peopleModel.ts";
import { useLoaded } from "./load.ts";
import { UNBUILT } from "./projects.ts";
import type { Screen, ScreenContext } from "./screen.ts";

export const NO_COMPUTERS = "Computers are not shown here: they move to the Server page, which doesn't list them yet.";

export interface Read {
  readonly you: number;
  readonly people: readonly MemberOut[];
  readonly projects: PeopleResponse["projects"];
}

/** Every page of the people; the first refusal is the answer. */
export async function readPeople(api: Client["api"]): Promise<ApiResult<Read>> {
  const people: MemberOut[] = [];
  let before: number | null = null;
  for (;;) {
    const result: ApiResult<PeopleResponse> = await api.people(null, { before });
    if (!result.ok) return result;
    const page: PeopleResponse = result.value;
    people.push(...page.people);
    if (page.next_before === null) return { ok: true, value: { you: page.you, people, projects: page.projects } };
    before = page.next_before;
  }
}

function member(item: MemberOut): Member {
  return { id: String(item.id), name: item.name, owner: item.owner, ownerGroup: item.owner_group,
    version: item.version,
    grants: item.grants.map((grant) => ({ project: String(grant.project), role: grant.role, group: grant.group })) };
}

export function peopleState(read: Read): PeopleState {
  return { you: String(read.you), people: read.people.map(member), invites: [], computers: [],
    computersElsewhere: true,
    projects: read.projects.map((project) => ({ id: String(project.id), name: project.name, color: project.color,
      highlighted: project.highlighted })),
    // every chat runs on the server itself: there is no other place yet
    places: { offered: "server", usual: "server" },
    // only the command for a new computer names it
    address: "" };
}

function View(props: { readonly ctx: ScreenContext; readonly read: Read; readonly reload: () => void }) {
  const { ctx, read, reload } = props;
  const [job, setJob] = useState<Job | null>(null);
  const state = peopleState(read);
  const actions: PeopleActions = { act: (change) => setJob({ change, state: "failed", why: UNBUILT }),
    dismiss: () => setJob(null), reload };
  return h(Fragment, null, [
    readerOf(state).kind === "owner"
      ? h("p", { key: "computers", className: "unbuilt", role: "status" }, NO_COMPUTERS) : null,
    h(PeoplePage, { key: "people", data: { load: "ok", job, ...state }, actions,
      clock: { now: new Date(ctx.live.now()).toISOString(), timeZone: ctx.timeZone } }),
  ]);
}

function PeopleScreen(props: { readonly ctx: ScreenContext }): VNode | null {
  const { ctx } = props;
  const [loaded, reload] = useLoaded(() => readPeople(ctx.client.api),
    { env: ctx.live, onSignedOut: ctx.onSignedOut });
  if (loaded.load === "ok") return h(Fragment, null, h(View, { ctx, read: loaded.value, reload }));
  // the page draws its own loading and failed states
  return h(Fragment, null, h(PeoplePage, { data: { load: loaded.load },
    actions: { act: () => undefined, dismiss: () => undefined, reload },
    clock: { now: new Date(ctx.live.now()).toISOString(), timeZone: ctx.timeZone } }));
}

export const screen: Screen | null = PeopleScreen;
