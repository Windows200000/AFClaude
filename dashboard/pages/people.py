"""People (docs/phase6c_plan.md §4.11, §5 S12). Reading only: every change of rights stays for phase 7b.

An owner gets every person who isn't removed, one without any right too (D-622). A project's manager gets only the
people with a right in a project they manage, and of such a person only those rights: no other project, no owner
role, nothing that would tell there is more (D-192). The route refuses editors and viewers.

Nothing of how a person signs in is read: a name, the rights and the row's version are all that leaves. Machine
users are computers and belong to the Server page (D-574), so they are not in here. Invites and pictures of people
are stored nowhere."""
from __future__ import annotations

import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import Field

import roles
import store
from dashboard import login, read_views
from dashboard.api_types import Model, PageParams
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply


class MemberGrantOut(Model):
    project: int
    role: roles.Level
    group: str | None                   # the sign-in provider's group the right comes from; null: given here


class MemberOut(Model):
    id: int
    name: str
    owner: bool                         # false for a manager's reading: not theirs to know
    owner_group: str | None             # the group an owner role comes from, where none was given here
    grants: tuple[MemberGrantOut, ...]
    version: int


class PeopleProjectOut(Model):
    id: int
    name: str
    color: str
    highlighted: bool


class PeopleResponse(Model):
    """GET /api/v1/people: a page of people, latest added first, with the projects their rights are shown in."""
    you: int
    people: tuple[MemberOut, ...]
    projects: tuple[PeopleProjectOut, ...]
    next_before: int | None


class PeopleParams(PageParams):
    limit: int = Field(default=100, ge=1, le=100)


def _group(source: str) -> str | None:
    return source.removeprefix(roles.OIDC_PREFIX) if source.startswith(roles.OIDC_PREFIX) else None


def _grants(rows: Iterable[Mapping[str, Any]], shown: frozenset[int]) -> tuple[MemberGrantOut, ...]:
    """One right per project in `shown`: the highest. It is a group's where a group gives that much, since taking
    back what was given here would change nothing then."""
    best: dict[int, Mapping[str, Any]] = {}
    for row in rows:
        project = row["project_id"]
        if row["scope"] != "project" or project not in shown:
            continue
        held = best.get(project)
        rank = (roles.ROLE_RANK[row["level"]], _group(row["source"]) is not None)
        if held is None or rank > (roles.ROLE_RANK[held["level"]], _group(held["source"]) is not None):
            best[project] = row
    return tuple(MemberGrantOut(project=p, role=best[p]["level"], group=_group(best[p]["source"]))
                 for p in sorted(best))


def _member(user: Mapping[str, Any], rows: list[store.Row], shown: frozenset[int], owner_view: bool) -> MemberOut:
    sources = [str(r["source"]) for r in rows if r["scope"] == "owner"] if owner_view else []
    group = None if roles.MANUAL in sources else next((g for s in sources if (g := _group(s)) is not None), None)
    return MemberOut(id=int(user["id"]), name=str(user["label"]), owner=bool(sources), owner_group=group,
                     grants=_grants(rows, shown), version=int(user["version"]))


def build(conn: sqlite3.Connection, reader: read_views.Reader, you: int, params: PeopleParams) -> PeopleResponse:
    owner = read_views.is_owner(reader)
    refs = [p for p in read_views.projects(conn, reader) if owner or reader.role_on(p.id) == "manager"]
    shown = frozenset(p.id for p in refs)
    held: dict[int, list[store.Row]] = {}
    for row in store.list_grants(conn):
        held.setdefault(int(row["user_id"]), []).append(row)
    found = [user for user in reversed(store.list_users(conn, "person"))
             if user["revoked_at"] is None
             and (owner or any(r["project_id"] in shown for r in held.get(int(user["id"]), ())))
             and (params.before is None or user["id"] < params.before)]
    people = found[:params.limit]
    return PeopleResponse(
        you=you,
        people=tuple(_member(u, held.get(int(u["id"]), []), shown, owner) for u in people),
        projects=tuple(PeopleProjectOut(id=p.id, name=p.name, color=p.color, highlighted=p.highlighted) for p in refs),
        next_before=int(people[-1]["id"]) if len(found) > len(people) else None)


async def people(call: Call) -> Reply:
    visibility = await call.visible_projects()
    if read_views.is_owner(visibility):
        await call.require_project(None, "manager")
    else:
        managed = [p for p, role in visibility.levels.items() if role == "manager"]
        if not managed:
            raise ApiError(403, "forbidden", "only owners and project managers see who has access")
        for project in managed:
            await call.require_project(project, "manager")
    assert call.principal is not None       # a session endpoint always has one
    you, params = call.principal.user_id, call.typed_params(PeopleParams)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, visibility, you, params)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("people", "GET", "/api/v1/people", "session", None, PeopleResponse, people,
             "Who has which right: everyone for an owner, a manager's own projects' people for a manager.",
             params=PeopleParams, role="manager"),
)
