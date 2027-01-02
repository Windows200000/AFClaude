"""The Personalisation page's reads and writes (docs/phase7_plan.md §3.4b): the colours for everyone, and the
signed-in person's own with whether the set-up's guide was finished. Own settings are read and written only by
that person: the id is the session's, never one the request names."""
from __future__ import annotations

import sqlite3

from pydantic import Field, StrictBool, StrictStr

import colors
import store
from dashboard import login, read_views, writes
from dashboard.api_types import Model
from dashboard.errors import ApiError
from dashboard.routes import Call, Endpoint, Reply

CHANGED = ("Someone else changed the colours for everyone meanwhile. Yours is still on your screen; choose it "
           "again to save it.")
_COLOR = "^#[0-9A-Fa-f]{6}$"
_MANY = 2000        # projects named in one press: far above what an install holds


class Painted(Model):
    id: str
    color: str


class SharedProject(Model):
    id: int
    name: str
    color: str                          # for everyone
    default_color: str                  # what it has while nobody chose one
    highlighted: bool
    can_write: bool


class OwnProject(Model):
    id: int
    color: str


class Mine(Model):
    """The reader's own; nobody else is given it."""
    own_colors: bool
    meanings: tuple[Painted, ...]
    projects: tuple[OwnProject, ...]    # the ones chosen
    checks: tuple[str, ...] | None      # None: those for everyone
    ask: tuple[int, ...]                # own colours on: projects not asked about yet (D-557)
    guide_done: bool


class ColorsResponse(Model):
    projects: tuple[SharedProject, ...]
    meanings: tuple[Painted, ...]       # those no longer the default
    checks: tuple[str, ...] | None      # None: all of them (D-528)
    version: int
    mine: Mine


def build_colors(conn: sqlite3.Connection, reader: read_views.Reader, user_id: int) -> ColorsResponse:
    rows = {int(r["id"]): r for r in store.list_projects(conn)}
    # a project the reader doesn't see (any more) is left out, with their entry for it
    refs = read_views.projects(conn, reader)
    shared = colors.shared(conn)
    prefs = store.preferences(conn, user_id)
    own = colors.project_entries(prefs)
    on = prefs.get(colors.OWN_ON) is True
    checks = prefs.get(colors.CHECKS_KEY)
    return ColorsResponse(
        projects=tuple(SharedProject(
            id=ref.id, name=ref.name, color=read_views.project_color(rows[ref.id]),
            default_color=read_views.PALETTE[ref.id % len(read_views.PALETTE)], highlighted=ref.highlighted,
            can_write=ref.can_write) for ref in refs),
        meanings=tuple(Painted(id=i, color=c) for i, c in shared["roles"].items()),
        checks=None if shared["checks"] is None else tuple(shared["checks"]),
        version=shared["version"],
        mine=Mine(
            own_colors=on,
            meanings=tuple(Painted(id=i, color=str(prefs[colors.ROLE_PREFIX + i])) for i in colors.ROLE_IDS
                           if colors.ROLE_PREFIX + i in prefs),
            projects=tuple(OwnProject(id=ref.id, color=own[ref.id]) for ref in refs
                           if colors.is_color(own.get(ref.id))),
            checks=None if checks is None else tuple(checks),
            ask=tuple(ref.id for ref in refs if ref.id not in own) if on else (),
            guide_done=prefs.get(colors.GUIDE_DONE) is True))


async def read_colors(call: Call) -> Reply:
    reader = await call.visible_projects()
    user = call.user_id
    return Reply(await login._db(call.ctx.db_path, lambda conn: build_colors(conn, reader, user)))


class ProjectPaint(Model):
    id: int = Field(ge=1, le=2**63 - 1)
    color: str | None = Field(max_length=7, pattern=_COLOR)


class MeaningPaint(Model):
    id: str = Field(max_length=16)
    color: str | None = Field(max_length=7, pattern=_COLOR)


class ShareRequest(Model):
    """Only what is named changes; a colour null: back to its default."""
    version: int = Field(ge=0, le=2**63 - 1)
    projects: tuple[ProjectPaint, ...] = Field(max_length=_MANY)
    meanings: tuple[MeaningPaint, ...] = Field(max_length=len(colors.ROLE_IDS))
    checks: tuple[str, ...] | None = Field(max_length=len(colors.CHECK_IDS))


class Shared(Model):
    version: int


async def share(call: Call) -> Reply:
    body = call.json_body(ShareRequest)
    params: dict[str, object] = {"version": body.version,
                                 "projects": {str(p.id): p.color for p in body.projects},
                                 "meanings": {m.id: m.color for m in body.meanings}}
    if body.checks is not None:
        params["checks"] = list(body.checks)
    done = await writes.perform(call, "colors.share", params, says={409: CHANGED})
    return Reply(Shared(version=done["version"]))


class PreferenceRequest(Model):
    """`key`: one of colors.py's; `value` null: removed."""
    key: str = Field(min_length=1, max_length=40)
    value: StrictBool | StrictStr | tuple[StrictStr, ...] | None


class Saved(Model):
    id: int


async def set_preference(call: Call) -> Reply:
    body = call.json_body(PreferenceRequest)
    if body.key.startswith(colors.PROJECT_PREFIX):
        number = body.key[len(colors.PROJECT_PREFIX):]
        if not (number.isascii() and number.isdigit() and len(number) < 19):
            raise ApiError(422, "validation", "no such setting")
        reader = await call.visible_projects()
        await login._db(call.ctx.db_path, lambda conn: read_views.project_ref(conn, reader, int(number)))   # 404
    value = list(body.value) if isinstance(body.value, tuple) else body.value
    await writes.perform(call, "user.set_preference", {"user_id": call.user_id, "key": body.key, "value": value})
    return Reply(Saved(id=call.user_id))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("colors", "GET", "/api/v1/colors", "session", None, ColorsResponse, read_colors,
             "The colours for everyone and the reader's own, and whether the set-up's guide was finished.",
             role="viewer"),
    Endpoint("colors_share", "POST", "/api/v1/colors", "session", ShareRequest, Shared, share,
             "Change the colours everyone sees (D-473). 409: changed since `version`.", role="owner",
             idempotent=True),
    Endpoint("preference", "POST", "/api/v1/me/preferences", "session", PreferenceRequest, Saved, set_preference,
             "One of the reader's own settings. 404: a project that isn't theirs to see.", role="viewer",
             no_project_data=True, idempotent=True),
)
