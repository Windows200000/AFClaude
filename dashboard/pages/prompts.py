"""Prompts (docs/phase6c_plan.md §4.12, §5 S14). Reading only: saving and going back stay for phase 7.

An owner gets every text with its default and their own change of it. Prompts are system-wide (D-193), so a change
is the owner's alone: a project's manager or editor gets only the texts a project's own values go into (D-197),
only those values of projects they manage or edit, and of an owner's change only that there is one (`replaced`),
never its words. The route refuses viewers."""
from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Iterable, Mapping
from typing import Any

from pydantic import Field

import prompts
import roles
import store
from dashboard import login, read_views
from dashboard.api_types import Model, PageParams
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

# the projects' values of one answer, in characters; the rest comes with the next page
VALUES_BUDGET = 60_000


class OverrideOut(Model):
    body: str
    default_changed: bool
    fits: bool                      # False: it no longer has the text's placeholders, so nothing is sent
    updated_at: str


class PromptOut(Model):
    key: str
    moment: str
    name: str
    what: str
    system: tuple[str, ...]         # the placeholders AFClaude fills
    project: tuple[str, ...]        # the ones a project's values fill
    used_by: tuple[str, ...]
    text: str                       # AFClaude's own
    override: OverrideOut | None    # owners only
    replaced: bool                  # for others: the owner's words are in use and not shown


class VariableOut(Model):
    name: str
    prompt: str | None              # the one text in which the name means this; null: everywhere else
    what: str
    sample: str
    example: str | None


class ValueOut(Model):
    name: str
    value: str


class PromptProjectOut(Model):
    id: int
    rank: int                       # the place among the reader's projects
    name: str
    color: str
    highlighted: bool
    values: tuple[ValueOut, ...]


class PromptsResponse(Model):
    """GET /api/v1/prompts: the texts and placeholders (first page only) and a page of projects' values."""
    read_only: bool
    prompts: tuple[PromptOut, ...]
    variables: tuple[VariableOut, ...]
    projects: tuple[PromptProjectOut, ...]
    next_before: int | None


def _override(name: str, row: Mapping[str, Any]) -> OverrideOut:
    current = hashlib.sha256(prompts.default(name).encode()).hexdigest()
    return OverrideOut(body=row["body"], updated_at=row["updated_at"],
                       default_changed=row["base_sha256"] is not None and row["base_sha256"] != current,
                       fits=prompts.fits(name, prompts.placeholders(row["body"])))


def _texts(conn: sqlite3.Connection, owner: bool) -> tuple[PromptOut, ...]:
    changes = {r["name"][:-3]: r for r in store.list_prompt_overrides(conn) if r["name"].endswith(".md")}
    out: list[PromptOut] = []
    for name, spec in prompts.PROMPTS.items():
        if not (owner or spec.project):
            continue
        change = changes.get(name)
        out.append(PromptOut(
            key=name, moment=spec.moment, name=spec.name, what=spec.what, system=spec.system + spec.derived,
            project=spec.project, used_by=spec.gets, text=prompts.default(name),
            override=_override(name, change) if owner and change is not None else None,
            replaced=not owner and change is not None))
    return tuple(out)


def _variables(texts: Iterable[PromptOut]) -> tuple[VariableOut, ...]:
    used = {p.key: set(p.system + p.project) for p in texts}
    wanted = set().union(*used.values()) if used else set()
    out: list[VariableOut] = []
    for name, var in prompts.VARIABLES.items():
        if name not in wanted:
            continue
        out.append(VariableOut(name=name, prompt=None, what=var.what, sample=var.sample, example=var.example))
        out.extend(VariableOut(name=name, prompt=key, what=v.what, sample=v.sample, example=v.example)
                   for key, v in var.only_in.items() if name in used.get(key, ()))
    return tuple(out)


def _mine(reader: read_views.Reader, project_id: int) -> bool:
    role = reader.role_on(project_id)
    return role is not None and roles.ROLE_RANK[role] >= roles.ROLE_RANK["editor"]


def build(conn: sqlite3.Connection, reader: read_views.Reader, params: PageParams) -> PromptsResponse:
    owner = read_views.is_owner(reader)
    # by id for the pages, which a change of rank must not disturb; `rank` is the order shown
    ranked = [p for p in read_views.projects(conn, reader) if _mine(reader, p.id)]
    rest = sorted(((rank, p) for rank, p in enumerate(ranked)
                   if params.before is None or p.id < params.before), key=lambda item: -item[1].id)
    projects: list[PromptProjectOut] = []
    size = 0
    for rank, p in rest[:params.limit]:
        values = prompts.project_values(conn, p.id)
        size += sum(len(v) for v in values.values())
        if projects and size > VALUES_BUDGET:
            break
        projects.append(PromptProjectOut(
            id=p.id, rank=rank, name=p.name, color=p.color, highlighted=p.highlighted,
            values=tuple(ValueOut(name=k, value=v) for k, v in values.items())))
    texts = _texts(conn, owner) if params.before is None else ()
    return PromptsResponse(read_only=not owner, prompts=texts, variables=_variables(texts), projects=tuple(projects),
                           next_before=projects[-1].id if len(projects) < len(rest) else None)


class PromptsParams(PageParams):
    limit: int = Field(default=100, ge=1, le=100)


async def read(call: Call) -> Reply:
    visibility = await call.visible_projects()
    if read_views.is_owner(visibility):
        await call.require_project(None, "editor")
    else:
        mine = [p for p in visibility.levels if _mine(visibility, p)]
        if not mine:
            raise ApiError(403, "forbidden", "only owners, managers and editors see the texts")
        for project in mine:
            await call.require_project(project, "editor")
    params = call.typed_params(PromptsParams)
    return Reply(await login._db(call.ctx.db_path, lambda conn: build(conn, visibility, params)))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("prompts", "GET", "/api/v1/prompts", "session", None, PromptsResponse, read,
             "The texts AFClaude sends: all of them for an owner, the values of their own projects for a manager or editor.",
             params=PromptsParams, role="editor"),
)
