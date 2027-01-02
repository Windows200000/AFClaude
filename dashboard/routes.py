"""The endpoint table and its dispatcher (design §8, §9.4; docs/phase6a_plan.md §3.2, §3.3).

ENDPOINTS is the only list of API routes: the Starlette routes (app.py), the schema's `paths`
(codegen.py), the route-table test and (W5) the role matrix are all derived from it, so a route
can't exist outside it. Each endpoint is closed by default: `access="session"` unless it is one of
PUBLIC_ALLOWED (§9.4: health, `me`, and later the login, setup and OIDC endpoints and
machines/register), and a session endpoint needs the role it declares (`role`, default "owner"; W5,
the route × role matrix of W9 checks it).

A request runs, in this order: the write guard (writes only: JSON, same Origin, Sec-Fetch-Site),
the session (the SessionBackend create_app was given: dashboard.sessions.SessionStore), the CSRF
token (writes only: X-CSRF-Token equal to the session's; a public write such as the login needs a
pre-session, from `me`), the principal and its role (session endpoints: 401 without a signed-in
user, 403 for a machine user or a role below the endpoint's on every project), the path and query
parameters (the endpoint's Params model, docs/phase6c_plan.md §3.2; an endpoint without one takes no
query parameter), the body (writes: at most BODY_MAX bytes, JSON without duplicate keys, the
endpoint's request model with unknown fields rejected), the Idempotency-Key (idempotent writes), the
role on the declared project (`Endpoint.project`: 404 without a grant there, 403 below the role),
then the handler. A handler returns a Reply whose model is exactly the endpoint's response model and
whose status is one it declares, at most RESPONSE_MAX bytes; anything else is a 500, so no response
can leave outside the schema. Lists page (api_types.PageParams, page()).

Which projects a principal may see, and its role on each, is a hook (`visible_projects`, filled by
dashboard.access from 5a's users and grants); handlers check one project with Call.require_project()
or filter a list by Call.visible_projects(). An endpoint for viewers, editors or managers can't
forget it: a write declares `project` (checked before the handler, so nothing is written) or
`no_project_data=True`, else the table refuses to build; a read that answers without a check of at
least its role is a 500, unless it declares `no_project_data=True`.
"""
from __future__ import annotations

import json
import logging
import re
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable, Mapping, Sequence
from dataclasses import dataclass, field
from typing import TYPE_CHECKING, Any, Literal, Protocol, TypeVar

from pydantic import JsonValue, ValidationError
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import FileResponse, Response

import actions
import store
from dashboard import account, login, machines, oidc_login, registration, setup, stepup, webauthn, writes
from dashboard.api_types import (PARAM_NAME_RE, AccountResponse, ApiSchemaResponse, AppBeginResponse,
                                 AppConfirmRequest, BytesReply, FactorRequest, FileReply, HealthResponse, LoginRequest, LoginResponse,
                                 LogoutResponse, MachineRegisterRequest, MachineRegisterResponse, MeResponse,
                                 MeUser, Model, OidcBeginRequest, OidcBeginResponse, OidcInfoResponse,
                                 OidcSettingsRequest, OidcSettingsResponse, OidcTestRequest, OidcTestResponse, Params, PasswordChangeRequest, RecoveryCodesBeginResponse,
                                 RecoveryCodesConfirmRequest, RemovedResponse, RemoveRequest, Role,
                                 RotatedResponse, SetupBeginRequest, SetupBeginResponse, SetupCheckRequest,
                                 SetupCheckResponse, SetupConfirmRequest, SetupConfirmResponse,
                                 SetupStatusResponse, StepUpRequest, TimeZoneRequest, TimeZoneResponse)
from dashboard.api_types import (CreationOptions, PasskeyRegisteredResponse, PasskeyRegisterFinishRequest,
                                 PasskeyStepUpRequest,
                                 PasskeyRenameRequest, PasskeysChangedResponse, PasskeySignInRequest,
                                 PasskeysResponse, RequestOptions,
                                 SetupPasskeyBeginRequest, SetupPasskeyBeginResponse, SetupPasskeyResponse)
from dashboard.errors import ApiError, error_response, internal
from dashboard.security import CACHE_PRIVATE, WRITE_METHODS, PublicUrl, csrf_guard, pre_session_ok, read_body, write_guard

if TYPE_CHECKING:
    from dashboard.credentials import PasswordRef

log = logging.getLogger("afclaude.web")

Method = Literal["GET", "POST", "PUT", "PATCH", "DELETE"]
Access = Literal["public", "session"]
API_PREFIX = "/api/v1/"
# §9.4: the only endpoints reachable without a session (W6/W7/6b/5a add theirs by name). `me` answers
# an anonymous browser too: it starts the pre-session whose CSRF token the login and setup posts carry.
PUBLIC_ALLOWED = frozenset({"health", "me", "auth_login", "auth_factor", "setup_status", "setup_check",
                            "setup_begin", "setup_confirm", "machines_register", "auth_passkey_login_begin",
                            "auth_passkey_login_finish", "auth_passkey_factor_begin", "auth_passkey_factor_finish",
                            "setup_passkey_begin", "setup_passkey_finish", "setup_passkey_confirm",
                            "auth_oidc_info", "auth_oidc_begin"})
# Files outside /api that anyone may GET, no session and no write, each with why (D-730).
PUBLIC_FILES = {"/connect.py": "a computer that is being set up has no sign-in yet; the file holds no secret, no "
                               "address and nothing of this install (connect_script.py)"}
# The least a session endpoint needs: "signed_in" = any signed-in person, a grant or not (the "no
# access yet" view, sign out); then 5a's roles, each including the ones before it.
MinRole = Literal["signed_in", "viewer", "editor", "manager", "owner"]
ROLE_RANK: dict[str, int] = {"signed_in": 0, "viewer": 1, "editor": 2, "manager": 3, "owner": 4}
# the roles held per project: an endpoint asking for one of them also has to check the project
PROJECT_ROLES = frozenset({"viewer", "editor", "manager"})
# The database problems that answer 503 "unavailable" (store.classify's kinds and the refusals of the
# DB error path). Every other database error (a constraint, a wrong query) is our bug: 500, traceback.
UNAVAILABLE_KINDS = frozenset({"locked", "io", "read_only", "disk_full", "corrupt", "missing", "schema",
                               "writers", "fence"})
M = TypeVar("M", bound=Model)
P = TypeVar("P", bound=Params)
T = TypeVar("T")
QUERY_MAX = 2048                # bytes of the raw query string
RESPONSE_MAX = 256 * 1024       # docs/phase6c_plan.md §0: a longer list or doc pages instead
PATH_PARAM_RE = re.compile(r"\{([^{}]*)\}")
FIELD_NAME_RE = re.compile(r"[A-Za-z_][A-Za-z0-9_]{0,63}")
DEVICE_COOKIE = "__Host-afc_device"    # a remembered device (D-179): skips the second factor, never a step-up
DEVICE_RE = re.compile(r"[A-Za-z0-9_-]{43}")
REPORT_EVERY_S = 300.0                # _report_db_error
UUID_RE = re.compile(r"^[0-9a-fA-F]{8}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{4}-[0-9a-fA-F]{12}$")


@dataclass(frozen=True)
class Principal:
    """The signed-in user of a request, as 5a's users and grants describe it: a person or a machine
    user (refused: no dashboard login, §9.4), and the highest role any grant gives it (None = no
    grant). The dispatcher gates an endpoint by this; the role on one project is
    Call.require_project's."""
    user_id: int
    kind: Literal["person", "machine"] = "person"
    role: Role | None = None


def role_allows(role: Role | None, needed: MinRole) -> bool:
    return needed == "signed_in" or (role is not None and ROLE_RANK[role] >= ROLE_RANK[needed])


@dataclass(frozen=True)
class HalfLogin:
    """A first factor checked, the second still owed (docs/phase6a_plan.md §3.4, phase6b_plan.md §3.4): a
    password, or a passkey that doesn't count alone."""
    user_id: int
    password: PasswordRef | None    # the one checked: a change ends this half login
    passkey_id: int | None = None   # the passkey checked instead (password None): its removal ends it


@dataclass(frozen=True)
class Session:
    """The browser session of a request (dashboard.sessions): its stored id hash, its CSRF token
    (derived from the cookie's id, returned only by `me`) and its user (None = a pre-session)."""
    id_sha256: str
    csrf_token: str
    principal: Principal | None
    factors: tuple[str, ...] = ()
    authenticated_at: str | None = None     # the last full authentication (the step-up window)
    half: HalfLogin | None = None           # set on a half login only (principal None)


class SessionBackend(Protocol):
    async def authenticate(self, request: Request) -> Session | None:
        """The request's live session (None: no cookie, an unknown, ended or expired one)."""
        ...

    async def start_pre(self, request: Request) -> tuple[Session, str]:
        """A new pre-session for an anonymous browser and its Set-Cookie value."""
        ...

    async def start_half(self, request: Request, user_id: int, password: PasswordRef | None,
                         passkey_id: int | None = None) -> tuple[Session, str]:
        """A half login after the password step, or after a passkey that doesn't count alone, and its
        Set-Cookie value."""
        ...

    async def login(self, request: Request, user_id: int, done: Sequence[str],
                    password: PasswordRef | None = None, passkey_id: int | None = None) -> tuple[Session, str]:
        """A completed login: a new full session and its Set-Cookie value."""
        ...

    async def login_with(self, request: Request, done: Sequence[str],
                         who: Callable[[sqlite3.Connection], tuple[int, str | None, bool]]) -> tuple[Session, str]:
        """login() whose user is what `who` writes and returns (user id, OIDC sid, freshly
        authenticated at the provider), in one transaction."""
        ...

    async def rotate(self, session: Session, done: Sequence[str] | None = None, *, step_up: bool = False,
                     change: Callable[[sqlite3.Connection], None] | None = None,
                     oidc_sid: str | None = None) -> tuple[Session, str]:
        """A new id for the session (a step-up or a factor change, whose writes are `change`, in the same
        transaction) and its Set-Cookie value."""
        ...

    async def logout(self, session: Session) -> str:
        """End the session. -> the Set-Cookie value that clears the cookie."""
        ...


class NoSessions:
    """The backend without sessions (tests of the skeleton): nobody is signed in, every session
    endpoint answers 401; starting a session fails (500, logged), never silently (D-235)."""
    async def authenticate(self, request: Request) -> Session | None:
        return None

    async def start_pre(self, request: Request) -> tuple[Session, str]:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")

    async def start_half(self, request: Request, user_id: int, password: PasswordRef | None,
                         passkey_id: int | None = None) -> tuple[Session, str]:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")

    async def login(self, request: Request, user_id: int, done: Sequence[str],
                    password: PasswordRef | None = None, passkey_id: int | None = None) -> tuple[Session, str]:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")

    async def login_with(self, request: Request, done: Sequence[str],
                         who: Callable[[sqlite3.Connection], tuple[int, str | None, bool]]) -> tuple[Session, str]:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")

    async def rotate(self, session: Session, done: Sequence[str] | None = None, *, step_up: bool = False,
                     change: Callable[[sqlite3.Connection], None] | None = None,
                     oidc_sid: str | None = None) -> tuple[Session, str]:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")

    async def logout(self, session: Session) -> str:
        raise NotImplementedError("no session store (dashboard.sessions.SessionStore)")


no_sessions = NoSessions()


@dataclass(frozen=True)
class Visibility:
    """The projects a principal may see (5a's roles.visible_projects): every project (owners) or
    the listed project ids, each with the role held there (`levels`, from the same read)."""
    all_projects: bool
    project_ids: frozenset[int] = frozenset()
    levels: Mapping[int, Role] = field(default_factory=dict)
    # the person's own project colours, empty while own colours are off (D-472): read_views.project_color
    colors: Mapping[int, str] = field(default_factory=dict)

    def allows(self, project_id: int) -> bool:
        """Any grant there (enough to see it); a level is role_on's."""
        return self.all_projects or project_id in self.project_ids

    def own_color(self, project_id: int) -> str | None:
        return self.colors.get(project_id)

    def role_on(self, project_id: int | None) -> Role | None:
        """None = no access. `project_id` None (a row that belongs to no project): owners only."""
        if self.all_projects:
            return "owner"
        return None if project_id is None else self.levels.get(project_id)


VisibleProjects = Callable[[Principal], Awaitable[Visibility]]


@dataclass(frozen=True)
class AppContext:
    public: PublicUrl
    db_path: str | None                 # None = store.DB_PATH
    schema: Mapping[str, Any]           # the OpenAPI document (codegen.openapi)
    visible_projects: VisibleProjects
    sessions: SessionBackend = no_sessions
    logins: login.LoginGuard = field(default_factory=login.LoginGuard)
    writes: writes.Limit = field(default_factory=writes.Limit)
    registrations: registration.Registrations = field(default_factory=registration.Registrations)
    apps: account.Pending[account.PendingApp] = field(default_factory=account.Pending[account.PendingApp])
    codes: account.Pending[account.PendingCodes] = field(default_factory=account.Pending[account.PendingCodes])
    reported: dict[tuple[str, str], float] = field(default_factory=dict)     # _report_db_error
    passkeys: webauthn.Passkeys = field(init=False)                          # bound to the public origin

    def __post_init__(self) -> None:
        object.__setattr__(self, "passkeys", webauthn.Passkeys(self.public.origin))
    oidc: oidc_login.OidcService = field(default_factory=oidc_login.OidcService)


@dataclass(frozen=True)
class Call:
    """What a handler gets."""
    request: Request
    ctx: AppContext
    session: Session | None
    principal: Principal | None
    params: Params | None
    body: Model | None
    idempotency_key: str | None
    checked_ranks: list[int] = field(default_factory=list)  # the ROLE_RANK of each project check made

    def json_body(self, model: type[M]) -> M:
        if not isinstance(self.body, model):
            raise TypeError(f"expected a {model.__name__} body, got {type(self.body).__name__}")
        return self.body

    def typed_params(self, model: type[P]) -> P:
        if not isinstance(self.params, model):
            raise TypeError(f"expected {model.__name__} parameters, got {type(self.params).__name__}")
        return self.params

    async def visible_projects(self) -> Visibility:
        """The projects the signed-in principal may see (the hook create_app was given), to filter a
        list by. It counts as the check of a viewer endpoint only."""
        visibility = await self._visibility()
        self.checked_ranks.append(ROLE_RANK["viewer"])
        return visibility

    @property
    def user_id(self) -> int:
        """The signed-in user's id."""
        if self.principal is None:
            raise RuntimeError("a session endpoint without a principal")
        return self.principal.user_id

    async def require_project(self, project_id: int | None, needed: MinRole) -> None:
        """404 without a grant on the project (its existence isn't told), 403 with a role below
        `needed`. `project_id` None: a row without a project, owners only."""
        role = (await self._visibility()).role_on(project_id)
        if role is None:
            raise ApiError(404, "not_found", "not found")
        if not role_allows(role, needed):
            raise ApiError(403, "forbidden", "your role in this project doesn't allow this")
        self.checked_ranks.append(ROLE_RANK[needed])

    async def _visibility(self) -> Visibility:
        if self.principal is None:
            raise RuntimeError("visible_projects needs a signed-in principal")
        return await self.ctx.visible_projects(self.principal)


@dataclass(frozen=True)
class Reply:
    model: Model
    status: int = 200
    cookies: tuple[str, ...] = ()       # Set-Cookie values (dashboard.sessions makes the session's)


Handler = Callable[[Call], Awaitable[Reply]]
# the project of the item a request names (None = the item has no project: owners only)
ProjectOf = Callable[[Call], Awaitable[int | None]]


@dataclass(frozen=True)
class Endpoint:
    name: str                           # unique; the operationId and the TS client's function name
    method: Method
    path: str                           # Starlette path syntax, under /api/v1/
    access: Access
    request: type[Model] | None         # the body model of a write; None = no body
    response: type[Model]
    handler: Handler
    summary: str
    statuses: tuple[int, ...] = (200,)  # the non-error statuses the handler may return
    idempotent: bool = False            # a write that needs an Idempotency-Key (§8)
    params: type[Params] | None = None  # the path and query parameters; None = none (§3.2)
    role: MinRole = "owner"             # session endpoints: the least role (deny by default); public: unused
    # viewer/editor/manager only: the project the dispatcher checks `role` on before the handler (the
    # name of a required int field of `params` or `request`, or a ProjectOf resolving an item's id)
    project: str | ProjectOf | None = None
    no_project_data: bool = False       # viewer/editor/manager only: nothing of any project is read or written
    # a write whose body is a file's bytes (application/octet-stream), not JSON: the handler reads Call.request
    # itself, after every check of a write
    upload: bool = False
    step_up: bool = False               # session only: needs a full sign-in within auth_reauth_window_min
    # public writes of a program, not a browser: no session or CSRF token is read or set; the body carries
    # the credential. The write guard still applies.
    no_session: bool = False

    def __post_init__(self) -> None:
        if not re.fullmatch(r"[a-z][a-z0-9_]*", self.name):
            raise ValueError(f"endpoint name {self.name!r}: lower_snake_case")
        if not self.path.startswith(API_PREFIX):
            raise ValueError(f"{self.name}: the path must start with {API_PREFIX}")
        if self.role not in ROLE_RANK:
            raise ValueError(f"{self.name}: unknown role {self.role!r}")
        is_write = self.method in WRITE_METHODS
        if self.step_up and self.access != "session":
            raise ValueError(f"{self.name}: step_up needs a session")
        if self.no_session and not (self.access == "public" and is_write):
            raise ValueError(f"{self.name}: no_session is for a public write")
        self._check_project(is_write)
        if self.upload and not (self.method == "POST" and self.access == "session" and self.request is None):
            raise ValueError(f"{self.name}: an upload is a session POST without a JSON request model")
        if not is_write and (self.request is not None or self.idempotent):
            raise ValueError(f"{self.name}: a {self.method} takes no body and no idempotency key")
        if not self.statuses or any(not 200 <= s <= 299 and s != 503 for s in self.statuses):
            raise ValueError(f"{self.name}: statuses must be 2xx (or 503 for health-like reads)")
        if issubclass(self.response, BytesReply) and not (self.method == "GET" and self.access == "session"
                                                          and self.response.media_types
                                                          and self.response.max_bytes > 0):
            raise ValueError(f"{self.name}: bytes are answered by a session GET only, with its media types and cap")
        fields = self.params.model_fields if self.params is not None else {}
        for name in PATH_PARAM_RE.findall(self.path):
            if not PARAM_NAME_RE.fullmatch(name):
                raise ValueError(f"{self.name}: path parameter {{{name}}}: a lower_snake_case name without "
                                 "a convertor (the params model coerces)")
            field = fields.get(name)
            if (self.params is None or field is None or not field.is_required()
                    or self.params.param_kind(name) == "bool"):
                raise ValueError(f"{self.name}: path parameter {name} needs a required str or int field in params")

    def _check_project(self, is_write: bool) -> None:
        scoped = self.access == "session" and self.role in PROJECT_ROLES
        if self.project is None and not self.no_project_data:
            if scoped and is_write:
                raise ValueError(f"{self.name}: a write for {self.role}s declares `project` (checked before the "
                                 "handler writes) or no_project_data=True")
            return
        if not scoped or (self.project is not None and self.no_project_data):
            raise ValueError(f"{self.name}: `project` or no_project_data, not both, and only for "
                             f"{'/'.join(sorted(PROJECT_ROLES))} session endpoints")
        if not isinstance(self.project, str):
            return
        found = [m for m in (self.params, self.request) if m is not None and self.project in m.model_fields]
        if (len(found) != 1 or not found[0].model_fields[self.project].is_required()
                or found[0].model_fields[self.project].annotation is not int):
            raise ValueError(f"{self.name}: project={self.project!r} needs one required int field of that name "
                             "in params or request")


def check_table(endpoints: tuple[Endpoint, ...]) -> None:
    """The table's invariants (create_app refuses to start without them): unique names and
    (method, path) pairs, and no public endpoint outside PUBLIC_ALLOWED (deny by default, §9.4)."""
    names = [e.name for e in endpoints]
    if len(set(names)) != len(names):
        raise ValueError(f"duplicate endpoint names: {sorted(n for n in set(names) if names.count(n) > 1)}")
    pairs = [(e.method, e.path) for e in endpoints]
    if len(set(pairs)) != len(pairs):
        raise ValueError("two endpoints share a method and path")
    public = sorted(e.name for e in endpoints if e.access == "public" and e.name not in PUBLIC_ALLOWED)
    if public:
        raise ValueError(f"public endpoints outside PUBLIC_ALLOWED (§9.4): {public}")


def _no_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(set(keys)) != len(keys):
        raise ValueError("duplicate key")
    return dict(pairs)


def _no_constant(name: str) -> Any:
    raise ValueError(f"{name} is not JSON")


def _fields(e: ValidationError) -> list[JsonValue]:
    """A validation error's field paths and messages, never the input. An unknown key is the
    client's text: it is named only when it looks like a field name."""
    out: list[JsonValue] = []
    for err in e.errors(include_url=False, include_input=False, include_context=False):
        parts = [str(p) for p in err["loc"]]
        if err["type"] == "extra_forbidden" and parts and not FIELD_NAME_RE.fullmatch(parts[-1]):
            parts[-1] = "?"
        out.append({"loc": ".".join(parts), "msg": err["msg"], "type": err["type"]})
    return out


def parse_params(ep: Endpoint, request: Request) -> Params | None:
    """The path and query parameters of a request as `ep.params` (§3.2): a query string of at most
    QUERY_MAX bytes, no key twice (in the query, or in the query and the path), then the model
    (unknown keys refused; 422 with field paths, never the values). An endpoint without a params
    model takes no query parameter (400, as in 6a)."""
    if len(request.scope.get("query_string", b"")) > QUERY_MAX:
        raise ApiError(400, "validation", "the query string is too long")
    items = request.query_params.multi_items()
    if ep.params is None:
        if items:
            raise ApiError(400, "validation", "this endpoint takes no query parameters")
        return None
    data: dict[str, str] = {k: str(v) for k, v in request.path_params.items()}
    repeated: list[str] = []
    for key, value in items:
        if key in data:
            repeated.append(key)
        data[key] = value
    if repeated:
        fields: list[JsonValue] = [{"loc": k if FIELD_NAME_RE.fullmatch(k) else "?", "msg": "given more than once",
                                    "type": "repeated"} for k in dict.fromkeys(repeated)]
        raise ApiError(422, "validation", "a parameter is given more than once", {"fields": fields})
    try:
        return ep.params.model_validate(data)
    except ValidationError as e:
        raise ApiError(422, "validation", "the parameters are invalid", {"fields": _fields(e)}) from None


def page(rows: Sequence[T], limit: int, row_id: Callable[[T], int]) -> tuple[list[T], int | None]:
    """The response side of the paging convention (api_types.PageParams): `rows` fetched newest first
    with LIMIT limit + 1. Returns the page (the first `limit` rows) and its `next_before` (the id of
    the page's last row when a row is left beyond it, else None)."""
    if limit < 1 or len(rows) > limit + 1:
        raise ValueError(f"page(): limit {limit} with {len(rows)} rows (fetch at most limit + 1)")
    shown = list(rows[:limit])
    return shown, (row_id(shown[-1]) if len(rows) > limit else None)


def parse_body(model: type[Model] | None, raw: bytes) -> Model | None:
    """The body of a write as `model` (None: the endpoint takes no body; empty or {} accepted)."""
    try:
        text = raw.decode("utf-8")
        data = json.loads(text, object_pairs_hook=_no_duplicates, parse_constant=_no_constant) if text.strip() else None
    except (ValueError, RecursionError):      # UnicodeDecodeError and JSONDecodeError are ValueErrors; nested too deep
        raise ApiError(400, "validation", "the body is not valid JSON (UTF-8, no duplicate keys)") from None
    if model is None:
        if data not in (None, {}):
            raise ApiError(422, "validation", "this endpoint takes no body")
        return None
    if not isinstance(data, dict):
        raise ApiError(422, "validation", "the body must be a JSON object")
    try:
        return model.model_validate_json(raw)
    except ValidationError as e:
        raise ApiError(422, "validation", "the request is invalid", {"fields": _fields(e)}) from None


def _idempotency_key(request: Request) -> str:
    keys = request.headers.getlist("idempotency-key")
    if len(keys) != 1 or not UUID_RE.match(keys[0]):
        raise ApiError(400, "validation", "this write needs one Idempotency-Key header (a UUID)")
    return keys[0].lower()


def check_access(ep: Endpoint, principal: Principal | None) -> None:
    """A session endpoint's principal check: 401 without a signed-in user, 403 for a machine user
    (no dashboard login, §9.4) or a role below the endpoint's."""
    if ep.access != "session":
        return
    if principal is None:
        raise ApiError(401, "unauthenticated", "sign in first")
    if principal.kind != "person":
        raise ApiError(403, "forbidden", "machine users can't sign in to the dashboard")
    if not role_allows(principal.role, ep.role):
        raise ApiError(403, "forbidden", "your role doesn't allow this")


async def _declared_project(project: str | ProjectOf, call: Call) -> int | None:
    if not isinstance(project, str):
        return await project(call)
    source = call.params if call.params is not None and project in type(call.params).model_fields else call.body
    value: int = getattr(source, project)
    return value


async def _dispatch(ep: Endpoint, ctx: AppContext, request: Request) -> Response:
    is_write = ep.method in WRITE_METHODS
    if is_write:
        write_guard(request, ctx.public, "application/octet-stream" if ep.upload else "application/json")
    session = None if ep.no_session else await ctx.sessions.authenticate(request)
    if is_write and not ep.no_session and (session is not None or ep.access == "public"):
        csrf_guard(request, session.csrf_token if session is not None else None)
    principal = session.principal if session is not None else None
    check_access(ep, principal)
    if ep.step_up and session is not None:      # check_access: a session endpoint has one by now
        await stepup.require_fresh(ctx.passkeys, ctx.db_path, session)
    params = parse_params(ep, request)
    body = parse_body(ep.request, await read_body(request)) if is_write and not ep.upload else None
    key = _idempotency_key(request) if ep.idempotent else None
    call = Call(request, ctx, session, principal, params, body, key)
    if ep.project is not None:
        await call.require_project(await _declared_project(ep.project, call), ep.role)
    reply = await ep.handler(call)
    if (ep.access == "session" and ep.role in PROJECT_ROLES and not ep.no_project_data
            and max(call.checked_ranks, default=0) < ROLE_RANK[ep.role]):
        raise RuntimeError(f"{ep.name} answered without checking the caller's {ep.role} role on a project "
                           "(Call.require_project; Call.visible_projects for viewers)")
    if type(reply.model) is not ep.response or reply.status not in ep.statuses:
        raise RuntimeError(f"{ep.name} returned a {type(reply.model).__name__} with status {reply.status}, "
                           f"declared {ep.response.__name__} with {ep.statuses}")
    if isinstance(reply.model, BytesReply):
        return _bytes_response(ep, reply, reply.model)
    out = reply.model.model_dump_json().encode("utf-8")
    if len(out) > RESPONSE_MAX:
        raise RuntimeError(f"{ep.name} answered {len(out)} bytes, over RESPONSE_MAX: it must page")
    response = Response(out, status_code=reply.status, media_type="application/json")
    for cookie in reply.cookies:
        response.headers.append("Set-Cookie", cookie)
    return response


def _bytes_response(ep: Endpoint, reply: Reply, body: BytesReply) -> Response:
    """Not JSON: the type the handler names (one of the model's; nosniff is on every response), kept by the
    reader's browser only, and only for the session that fetched it."""
    if body.mime not in body.media_types or len(body.data) > body.max_bytes or reply.cookies:
        raise RuntimeError(f"{ep.name} answered {len(body.data)} bytes of {body.mime!r}: not a type or size "
                           f"of {type(body).__name__}, or with a cookie")
    if isinstance(body, FileReply):     # from the disk; not kept by the browser: who may read it is asked each time
        return FileResponse(body.path, status_code=reply.status, media_type=body.mime, filename=body.name,
                            content_disposition_type="inline" if body.inline else "attachment",
                            headers={"vary": "Cookie"})
    return Response(body.data, status_code=reply.status, media_type=body.mime,
                    headers={"cache-control": CACHE_PRIVATE.decode(), "vary": "Cookie"})


def _report_db_error(name: str, ctx: AppContext, e: store.DBError) -> None:
    """A database error no write path has reported goes the escalation's way (store.report_db_error: fallback
    record, an alert when it repeats), at most one per endpoint and kind every REPORT_EVERY_S. In a thread:
    the alert's push takes up to minutes."""
    if e.escalation is not None:
        return
    now, key = time.monotonic(), (name, e.kind)
    last = ctx.reported.get(key)
    if last is not None and now - last < REPORT_EVERY_S:
        return
    ctx.reported[key] = now
    threading.Thread(target=store.report_db_error, args=(e,), name="db-error-report", daemon=True,
                     kwargs={"actor": "dashboard", "action": f"dashboard.{name}", "write": False,
                             "db_path": ctx.db_path}).start()


def endpoint_app(ep: Endpoint, ctx: AppContext) -> Callable[[Request], Awaitable[Response]]:
    """The Starlette endpoint of `ep`: every outcome is a JSON response (§8's error shape for errors), but a
    BytesReply's bytes."""
    async def run(request: Request) -> Response:
        try:
            return await _dispatch(ep, ctx, request)
        except ApiError as e:
            return error_response(e)
        except actions.Forbidden as e:      # the permission matrix refused a write (perform recorded it)
            log.warning("refused in %s: %s", ep.name, e)
            return error_response(ApiError(403, "forbidden", "your role doesn't allow this"))
        except Exception as e:
            if isinstance(e, (store.DBError, sqlite3.DatabaseError)):  # sqlite3: a plain read (session, grants)
                error = store.as_db_error(e)
                kind = error.kind
                _report_db_error(ep.name, ctx, error)
                if kind in UNAVAILABLE_KINDS:
                    log.error("database error in %s: %s", ep.name, e)
                    return error_response(ApiError(503, "unavailable", "the database is unavailable", {"kind": kind}))
            log.exception("internal error in %s", ep.name)
            return error_response(internal())
    return run


# --- browser routes ---------------------------------------------------------------------------
# What a browser opens itself (a redirect back from the sign-in provider) or the provider posts to us, so not part of
# the JSON API: no CSRF token or Origin to check, the route's own secret (OIDC: the single-use state; the logout
# token's signature) stands for both. Every one is public.

@dataclass(frozen=True)
class BrowserRoute:
    name: str
    path: str                                                   # outside /api
    handler: Callable[[Request, AppContext], Awaitable[Response]]
    summary: str
    method: str = "GET"                                         # the only one it answers
    # after an error
    failed: Callable[[AppContext, Request], Response] = lambda _ctx, request: oidc_login.failed(
        "oidc_failed", oidc_login.failure_page(request))


def browser_endpoint(route: BrowserRoute, ctx: AppContext) -> Callable[[Request], Awaitable[Response]]:
    """The Starlette endpoint of `route`: an unexpected failure is logged (a database error reported) and answered
    by route.failed (a browser lands on /login, a step-up on /auth/done), never with an error text."""
    async def run(request: Request) -> Response:
        if request.method != route.method:                      # Starlette lets HEAD through with GET
            return error_response(ApiError(405, "method_not_allowed", f"use {route.method}",
                                           headers={"Allow": route.method}))
        try:
            return await route.handler(request, ctx)
        except Exception as e:
            if isinstance(e, (sqlite3.Error, store.DBError)):
                _report_db_error(route.name, ctx, store.as_db_error(e))
            log.exception("internal error in %s", route.name)
            return route.failed(ctx, request)
    return run


async def _oidc_callback(request: Request, ctx: AppContext) -> Response:
    return await oidc_login.callback(
        ctx.oidc, ctx.db_path, ctx.public, ctx.sessions, ctx.logins, request,
        lambda session, change, sid, fresh: stepup.rotate(ctx.sessions, ctx.apps, ctx.codes, session, change=change,
                                                          oidc_sid=sid, fresh=fresh))


async def _oidc_logout(request: Request, ctx: AppContext) -> Response:
    return await oidc_login.backchannel_logout(ctx.oidc, ctx.db_path, ctx.logins, request)


BROWSER_ROUTES = (
    BrowserRoute("auth_oidc_callback", oidc_login.CALLBACK_PATH, _oidc_callback,
                 "the sign-in provider's answer: a session, or /login?error= (a step-up: /auth/done)"),
    BrowserRoute("auth_oidc_backchannel_logout", oidc_login.LOGOUT_PATH, _oidc_logout,
                 "the sign-in provider ends sessions (form post of a logout_token): 200, or 400", "POST",
                 lambda ctx, _request: oidc_login.logout_failed(ctx.logins)),
)


# --- handlers ---------------------------------------------------------------------------------

async def health(call: Call) -> Reply:
    problem = await run_in_threadpool(store.health, call.ctx.db_path)
    if problem is None:
        return Reply(HealthResponse(status="ok", db="ok"))
    log.error("health: %s", problem)
    return Reply(HealthResponse(status="unavailable", db=problem.kind), 503)


async def api_schema(call: Call) -> Reply:
    return Reply(ApiSchemaResponse.model_validate(dict(call.ctx.schema), strict=False))


def _window_tz(conn: sqlite3.Connection) -> str:
    value, source = actions.effective_setting(conn, "window_tz")
    if source.startswith("invalid") or not isinstance(value, str):
        raise ValueError(f"setting window_tz is {source}")
    return value


def _moves_run_hours(conn: sqlite3.Connection, user_id: int, chosen: str | None) -> bool:
    """Whether this person's choice of a zone also sets the run windows': only the first owner's, and only
    the one made at the first sign-in (D-446, D-148). Every other choice is the person's own display, also that
    of a first owner who isn't one any more."""
    return (chosen is None and any(g["scope"] == "owner" for g in store.list_grants(conn, user_id))
            and store.first_person_owner(conn) == user_id)


def _me(db_path: str | None, user_id: int | None, role: Role | None) -> tuple[str, MeUser | None]:
    """The display time zone and, for a signed-in person, who they are."""
    conn = store.connect(db_path)
    try:
        if user_id is None:
            return _window_tz(conn), None
        row = store.get_person_login(conn, user_id)
        if row is None:     # no sign-in of its own: nowhere to keep a zone, so none is asked for
            user = store.get_user(conn, user_id)
            if user is None:
                raise RuntimeError(f"the session's user {user_id} is gone")
            return _window_tz(conn), MeUser(id=user_id, role=role, name=user["label"], time_zone_set=True,
                                              time_zone_moves_run_hours=False)
        chosen = row["display_tz"]
        return chosen or _window_tz(conn), MeUser(id=user_id, role=role, name=row["username"],
                                                  time_zone_set=chosen is not None,
                                                  time_zone_moves_run_hours=_moves_run_hours(conn, user_id, chosen))
    finally:
        conn.close()


def _set_time_zone(db_path: str | None, user_id: int, zone: str) -> None:
    conn = store.connect(db_path)
    try:
        with store.transaction(conn):
            def act(name: str, **params: object) -> None:
                actions.perform(conn, name, params, actor=f"user:{user_id}", via="dashboard")

            # read under the write lock, before the choice is stored: two requests can't both be the first
            login = store.get_person_login(conn, user_id)
            moves = login is not None and _moves_run_hours(conn, user_id, login["display_tz"])
            act("user.set_display_tz", user_id=user_id, tz=zone)
            if moves and zone != _window_tz(conn):
                act("setting.set", key="window_tz", value=zone)
    finally:
        conn.close()


async def account_time_zone(call: Call) -> Reply:
    body = call.json_body(TimeZoneRequest)
    p = call.principal
    if p is None:
        raise RuntimeError("a signed-in write without a principal")
    try:
        actions.SETTINGS["window_tz"].check(body.time_zone, None)
    except ValueError:
        raise ApiError(422, "validation", "unknown time zone") from None
    await run_in_threadpool(_set_time_zone, call.ctx.db_path, p.user_id, body.time_zone)
    return Reply(TimeZoneResponse(time_zone=body.time_zone))


async def me(call: Call) -> Reply:
    """Who is signed in (or nobody), this session's CSRF token and the display time zone. An
    anonymous browser gets a new pre-session (its cookie and token) for the login and setup posts,
    unless Sec-Fetch-Site marks the request as triggered by another site (dashboard.security.
    pre_session_ok, finding 1 of the W5 review): refused outright, so nothing is even signed for it."""
    session, cookie = call.session, None
    if session is None:
        if not pre_session_ok(call.request):
            raise ApiError(403, "forbidden", "cross-site request refused")
        session, cookie = await call.ctx.sessions.start_pre(call.request)
    p = session.principal
    if p is not None and p.kind != "person":
        raise ApiError(403, "forbidden", "machine users can't sign in to the dashboard")
    tz, user = await run_in_threadpool(_me, call.ctx.db_path, p.user_id if p is not None else None,
                                       p.role if p is not None else None)
    return Reply(MeResponse(user=user, csrf_token=session.csrf_token, time_zone=tz),
                 cookies=(cookie,) if cookie is not None else ())


def _sign_in_reply(done: login.SignIn, *more: str) -> Reply:
    return Reply(LoginResponse(signed_in=done.session.half is None, csrf_token=done.session.csrf_token,
                               second_factors=list(done.second_factors), remember_days=done.remember_days,
                               second_factor_passkey=done.passkey),
                 cookies=(*done.cookies, *more))


def _device_cookie(call: Call) -> str | None:
    device = call.request.cookies.get(DEVICE_COOKIE)
    return device if device is not None and DEVICE_RE.fullmatch(device) else None


async def auth_login(call: Call) -> Reply:
    body = call.json_body(LoginRequest)
    device = _device_cookie(call)
    done = await login.password_step(call.ctx.sessions, call.ctx.logins, call.ctx.db_path, call.request,
                                     body.username, body.password, device)
    if done.second_factors and call.session is not None and call.principal is not None:
        # the half login's cookie takes the place of a signed-in session's: end that one, nobody holds it any more
        await call.ctx.sessions.logout(call.session)
    return _sign_in_reply(done)


async def auth_factor(call: Call) -> Reply:
    body = call.json_body(FactorRequest)
    half = call.session.half if call.session is not None else None
    if half is None:
        raise ApiError(401, "unauthenticated", "sign in with name and password first")
    done, device = await login.factor_step(call.ctx.sessions, call.ctx.logins, call.ctx.db_path, call.request,
                                           half, body.kind, body.code, body.remember_device)
    if device is None:
        return _sign_in_reply(done)
    return _sign_in_reply(done, f"{DEVICE_COOKIE}={device}; Path=/; Max-Age={done.remember_days * 86400}; "
                                "Secure; HttpOnly; SameSite=Strict")


async def machine_register(call: Call) -> Reply:
    body = call.json_body(MachineRegisterRequest)
    done = await machines.register(call.ctx.logins, call.ctx.db_path, call.request, body.code, body.hostname)
    return Reply(MachineRegisterResponse(token=done["token"], token_id=done["token_id"], user_id=done["user_id"],
                                         label=done["label"], reissued=done["reissued"]))


# --- passkeys (phase 6b §3.3-§3.5) ---------------------------------------------------------------------------

def _any_session(call: Call) -> Session:
    """The session or pre-session a challenge is bound to."""
    if call.session is None:
        raise RuntimeError("a passkey write without a session")
    return call.session


def _half(call: Call) -> HalfLogin:
    half = call.session.half if call.session is not None else None
    if half is None:
        raise ApiError(401, "unauthenticated", "sign in with name and password first")
    return half


def _passkey_reply(done: login.SignIn, device: str | None) -> Reply:
    if device is None:
        return _sign_in_reply(done)
    return _sign_in_reply(done, f"{DEVICE_COOKIE}={device}; Path=/; Max-Age={done.remember_days * 86400}; "
                                "Secure; HttpOnly; SameSite=Strict")


async def auth_passkey_login_begin(call: Call) -> Reply:
    ctx = call.ctx
    return Reply(await webauthn.login_begin(ctx.passkeys, ctx.db_path, call.request, _any_session(call).id_sha256))


async def auth_passkey_login_finish(call: Call) -> Reply:
    body = call.json_body(PasskeySignInRequest)
    ctx = call.ctx
    done, device = await webauthn.login_finish(ctx.passkeys, ctx.sessions, ctx.logins, ctx.db_path, call.request,
                                               _any_session(call).id_sha256, body.credential, body.remember_device,
                                               _device_cookie(call))
    if done.session.half is not None and call.session is not None and call.principal is not None:
        await ctx.sessions.logout(call.session)          # as auth_login does: its cookie is taken over
    return _passkey_reply(done, device)


async def auth_passkey_factor_begin(call: Call) -> Reply:
    ctx = call.ctx
    half = _half(call)
    return Reply(await webauthn.factor_begin(ctx.passkeys, ctx.db_path, call.request,
                                             _any_session(call).id_sha256, half))


async def auth_passkey_factor_finish(call: Call) -> Reply:
    body = call.json_body(PasskeySignInRequest)
    ctx = call.ctx
    half = _half(call)
    done, device = await webauthn.factor_finish(ctx.passkeys, ctx.sessions, ctx.logins, ctx.db_path, call.request,
                                                _any_session(call).id_sha256, half, body.credential,
                                                body.remember_device)
    return _passkey_reply(done, device)


async def auth_passkey_register_begin(call: Call) -> Reply:
    session, uid = _signed_in(call)
    ctx = call.ctx
    return Reply(await webauthn.register_begin(ctx.passkeys, ctx.logins, ctx.db_path, call.request,
                                               session.id_sha256, uid))


async def auth_passkey_register_finish(call: Call) -> Reply:
    body = call.json_body(PasskeyRegisterFinishRequest)
    session, uid = _signed_in(call)
    reply, cookie = await webauthn.register_finish(call.ctx.passkeys, call.ctx.sessions, call.ctx.db_path, session,
                                                   uid, body.credential, body.label)
    return Reply(reply, cookies=(cookie,))


async def auth_passkey_confirm(call: Call) -> Reply:
    body = call.json_body(RemoveRequest)
    session, uid = _signed_in(call)
    reply, cookie = await webauthn.confirm(call.ctx.sessions, call.ctx.db_path, session, uid, body.id)
    return Reply(reply, cookies=(cookie,))


async def account_passkeys(call: Call) -> Reply:
    _, uid = _signed_in(call)
    return Reply(await webauthn.account_list(call.ctx.db_path, uid))


async def account_passkey_rename(call: Call) -> Reply:
    body = call.json_body(PasskeyRenameRequest)
    _, uid = _signed_in(call)
    return Reply(await webauthn.rename(call.ctx.db_path, uid, body.id, body.label))


async def account_passkey_remove(call: Call) -> Reply:
    body = call.json_body(RemoveRequest)
    session, uid = _signed_in(call)
    reply, cookie = await webauthn.remove(call.ctx.sessions, call.ctx.db_path, session, uid, body.id)
    return Reply(reply, cookies=(cookie,))


async def setup_passkey_begin(call: Call) -> Reply:
    body = call.json_body(SetupPasskeyBeginRequest)
    session = _setup_session(call)
    ctx = call.ctx
    link, name = await registration.open_link(ctx.logins, ctx.db_path, call.request, body.token, body.username)
    if link.kind is None:
        raise RuntimeError("an open setup link without a kind")
    options = await webauthn.setup_begin(ctx.passkeys, ctx.logins, ctx.db_path, call.request, session,
                                         setup.hash_token(body.token), link, name)
    return Reply(SetupPasskeyBeginResponse(username=name, kind=link.kind, options=options))


async def setup_passkey_finish(call: Call) -> Reply:
    body = call.json_body(PasskeyRegisterFinishRequest)
    session = _setup_session(call)
    return Reply(await webauthn.setup_finish(call.ctx.passkeys, call.ctx.db_path, session, body.credential,
                                             body.label))


async def setup_passkey_confirm(call: Call) -> Reply:
    body = call.json_body(SetupConfirmRequest)
    session = _setup_session(call)
    username, codes = await webauthn.setup_confirm(call.ctx.passkeys, call.ctx.db_path, session, body.code)
    return Reply(SetupConfirmResponse(username=username, recovery_codes=codes))


async def setup_status(call: Call) -> Reply:
    done = await registration.status(call.ctx.db_path)
    return Reply(SetupStatusResponse(status="done" if done else "open"))


async def setup_check(call: Call) -> Reply:
    body = call.json_body(SetupCheckRequest)
    link = await registration.check(call.ctx.logins, call.ctx.db_path, call.request, body.token)
    return Reply(SetupCheckResponse(state=link.state, kind=link.kind, username=link.username))


def _setup_session(call: Call) -> Session:
    """The pre-session a registration is kept under."""
    if call.session is None:
        raise RuntimeError("a setup write without a session")
    if call.principal is not None:
        raise ApiError(409, "conflict", "sign out first")
    return call.session


async def setup_begin(call: Call) -> Reply:
    body = call.json_body(SetupBeginRequest)
    session = _setup_session(call)
    begun = await registration.begin(call.ctx.registrations, call.ctx.logins, call.ctx.db_path, call.request,
                                     session.id_sha256, body.token, body.username, body.password)
    return Reply(SetupBeginResponse(username=begun.username, kind=begun.kind,
                                    provisioning_uri=begun.provisioning_uri, seed_base32=begun.seed_base32,
                                    qr_svg=begun.qr_svg))


async def setup_confirm(call: Call) -> Reply:
    body = call.json_body(SetupConfirmRequest)
    session = _setup_session(call)
    username, codes = await registration.confirm(call.ctx.registrations, call.ctx.db_path, session.id_sha256,
                                                 body.code)
    return Reply(SetupConfirmResponse(username=username, recovery_codes=codes))


async def auth_logout(call: Call) -> Reply:
    if call.session is None:
        raise RuntimeError("auth_logout without a session")
    cookie = await call.ctx.sessions.logout(call.session)
    # what this session began and never confirmed goes with it
    call.ctx.apps.drop(call.session.id_sha256)
    call.ctx.codes.drop(call.session.id_sha256)
    return Reply(LogoutResponse(signed_in=False), cookies=(cookie,))


async def auth_oidc_info(call: Call) -> Reply:
    def read(conn: sqlite3.Connection) -> OidcInfoResponse:
        config = oidc_login.read_config(conn)
        return OidcInfoResponse(enabled=config.enabled and store.has_person_owner(conn), label=config.label,
                                only=actions.sso_only(conn))
    return Reply(await login._db(call.ctx.db_path, read))


async def auth_oidc_begin(call: Call) -> Reply:
    body = call.json_body(OidcBeginRequest)
    if call.session is None:
        raise RuntimeError("auth_oidc_begin without a pre-session")
    url = await oidc_login.begin(call.ctx.oidc, call.ctx.db_path, call.ctx.public, call.request, call.session,
                                 body.return_to)
    return Reply(OidcBeginResponse(url=url))


async def auth_oidc_settings(call: Call) -> Reply:
    session, uid = _signed_in(call)
    return Reply(await oidc_login.settings(call.ctx.oidc, call.ctx.db_path, call.ctx.public, uid, session.id_sha256))


async def auth_oidc_test(call: Call) -> Reply:
    return Reply(await oidc_login.test_provider(call.ctx.oidc, call.json_body(OidcTestRequest).issuer))


async def auth_oidc_settings_save(call: Call) -> Reply:
    body = call.json_body(OidcSettingsRequest)
    session, uid = _signed_in(call)
    changes = body.model_dump(include=body.model_fields_set)
    await oidc_login.save(call.ctx.oidc, call.ctx.db_path, uid, session.id_sha256, changes)
    return Reply(await oidc_login.settings(call.ctx.oidc, call.ctx.db_path, call.ctx.public, uid, session.id_sha256))


def _signed_in(call: Call) -> tuple[Session, int]:
    if call.session is None or call.principal is None:
        raise RuntimeError("an account endpoint without a signed-in session")
    return call.session, call.principal.user_id


def _rotated(rotated: tuple[Session, str]) -> Reply:
    session, cookie = rotated
    return Reply(RotatedResponse(csrf_token=session.csrf_token), cookies=(cookie,))


async def account_overview(call: Call) -> Reply:
    session, uid = _signed_in(call)
    return Reply(await login._db(call.ctx.db_path, lambda conn: account.overview(conn, uid, session.id_sha256)))


async def account_provider_link(call: Call) -> Reply:
    session, _ = _signed_in(call)
    url = await oidc_login.begin_link(call.ctx.oidc, call.ctx.db_path, call.ctx.public, call.request, session)
    return Reply(OidcBeginResponse(url=url))


async def account_provider_unlink(call: Call) -> Reply:
    session, uid = _signed_in(call)
    alerts = await login._db(call.ctx.db_path,
                             lambda conn: account.unlink_provider(conn, uid, session.id_sha256))
    for alert in alerts:
        login.send_alert(alert["subject"], alert["body"])
    return await account_overview(call)


async def auth_stepup_factor(call: Call) -> Reply:
    body = call.json_body(StepUpRequest)
    session, _ = _signed_in(call)
    return _rotated(await stepup.factor(
        call.ctx.passkeys, call.ctx.sessions, call.ctx.logins, call.ctx.apps, call.ctx.codes, call.ctx.db_path,
        call.request, session, body.password, body.kind, body.code, body.passkey, _device_cookie(call)))


async def auth_stepup_oidc_begin(call: Call) -> Reply:
    session, _ = _signed_in(call)
    url = await oidc_login.begin_step_up(call.ctx.oidc, call.ctx.db_path, call.ctx.public, call.request, session)
    return Reply(OidcBeginResponse(url=url))

async def auth_stepup_passkey_begin(call: Call) -> Reply:
    session, _ = _signed_in(call)
    return Reply(await stepup.passkey_begin(call.ctx.passkeys, call.ctx.db_path, call.request, session))


async def auth_stepup_passkey_finish(call: Call) -> Reply:
    body = call.json_body(PasskeyStepUpRequest)
    session, _ = _signed_in(call)
    return _rotated(await stepup.passkey_finish(
        call.ctx.passkeys, call.ctx.sessions, call.ctx.logins, call.ctx.apps, call.ctx.codes, call.ctx.db_path,
        call.request, session, body.credential, _device_cookie(call)))


async def account_password(call: Call) -> Reply:
    body = call.json_body(PasswordChangeRequest)
    session, _ = _signed_in(call)
    return _rotated(await account.change_password(call.ctx.sessions, call.ctx.logins, call.ctx.db_path,
                                                  call.request, session, body.current_password,
                                                  body.new_password, _device_cookie(call)))


async def account_app_begin(call: Call) -> Reply:
    session, _ = _signed_in(call)
    uri, seed, qr = await account.app_begin(call.ctx.apps, call.ctx.db_path, session)
    return Reply(AppBeginResponse(provisioning_uri=uri, seed_base32=seed, qr_svg=qr))


async def account_app_confirm(call: Call) -> Reply:
    body = call.json_body(AppConfirmRequest)
    session, _ = _signed_in(call)
    return _rotated(await account.app_confirm(call.ctx.sessions, call.ctx.apps, call.ctx.db_path, session,
                                              body.code))


async def account_recovery_codes_begin(call: Call) -> Reply:
    session, _ = _signed_in(call)
    codes, set_id = await account.codes_begin(call.ctx.codes, call.ctx.db_path, session)
    return Reply(RecoveryCodesBeginResponse(recovery_codes=codes, set_id=set_id))


async def account_recovery_codes_confirm(call: Call) -> Reply:
    body = call.json_body(RecoveryCodesConfirmRequest)
    session, _ = _signed_in(call)
    return _rotated(await account.codes_confirm(call.ctx.sessions, call.ctx.codes, session, body.set_id))


async def account_session_end(call: Call) -> Reply:
    body = call.json_body(RemoveRequest)
    session, uid = _signed_in(call)
    return Reply(RemovedResponse(removed=await login._db(
        call.ctx.db_path, lambda conn: account.end_session(conn, uid, session.id_sha256, body.id))))


async def account_sessions_end_others(call: Call) -> Reply:
    session, uid = _signed_in(call)
    return Reply(RemovedResponse(removed=await login._db(
        call.ctx.db_path, lambda conn: account.end_other_sessions(conn, uid, session.id_sha256))))


async def account_device_forget(call: Call) -> Reply:
    body = call.json_body(RemoveRequest)
    _, uid = _signed_in(call)
    return Reply(RemovedResponse(removed=await login._db(
        call.ctx.db_path, lambda conn: account.forget_device(conn, uid, body.id))))


async def account_devices_forget_all(call: Call) -> Reply:
    _, uid = _signed_in(call)
    return Reply(RemovedResponse(removed=await login._db(
        call.ctx.db_path, lambda conn: account.forget_device(conn, uid, None))))


ENDPOINTS: tuple[Endpoint, ...] = (
    Endpoint("health", "GET", "/api/v1/health", "public", None, HealthResponse, health,
             "Is the backend usable (the database writable and intact)? 503 when not.", statuses=(200, 503)),
    Endpoint("api_schema", "GET", "/api/v1/schema.json", "session", None, ApiSchemaResponse, api_schema,
             "This API's OpenAPI 3.1 document.", role="viewer", no_project_data=True),
    Endpoint("me", "GET", "/api/v1/me", "public", None, MeResponse, me,
             "The signed-in user (null when nobody is), this session's CSRF token (send it as X-CSRF-Token "
             "on every write; keep it in memory only) and the display time zone. Starts a pre-session for "
             "an anonymous browser."),
    Endpoint("auth_login", "POST", "/api/v1/auth/login", "public", LoginRequest, LoginResponse, auth_login,
             "Sign in with name and password. Signed in on a remembered device; else the codes owed. 422 wrong "
             "name or password, 429 too many tries (Retry-After), 503 busy."),
    Endpoint("auth_oidc_info", "GET", "/api/v1/auth/oidc", "public", None, OidcInfoResponse, auth_oidc_info,
             "Whether sign-in through the provider is offered, and its button label."),
    Endpoint("auth_oidc_begin", "POST", "/api/v1/auth/oidc/begin", "public", OidcBeginRequest, OidcBeginResponse,
             auth_oidc_begin, "Start a sign-in at the provider: go to the returned URL. 409 not available, 422 "
             "return_to, 429 too many tries, 503 the provider can't be reached."),
    Endpoint("auth_oidc_settings", "GET", "/api/v1/auth/oidc/settings", "session", None, OidcSettingsResponse,
             auth_oidc_settings, "The sign-in provider's settings (never the client secret)."),
    Endpoint("auth_oidc_settings_save", "POST", "/api/v1/auth/oidc/settings", "session", OidcSettingsRequest,
             OidcSettingsResponse, auth_oidc_settings_save, "Change the sign-in provider's settings; a new or "
             "enabled provider is checked first. 403 step_up_required, 409 last_way_in (no owner could sign in any "
             "more), 422 a value or the provider refused.",
             step_up=True),
    Endpoint("auth_oidc_test", "POST", "/api/v1/auth/oidc/test", "session", OidcTestRequest, OidcTestResponse,
             auth_oidc_test, "Whether the provider at an address answers as one: stores nothing, sends no secret. 403 "
             "step_up_required.", step_up=True),
    Endpoint("setup_status", "GET", "/api/v1/setup/status", "public", None, SetupStatusResponse, setup_status,
             "Whether the first owner is still to be set up."),
    Endpoint("setup_check", "POST", "/api/v1/setup/check", "public", SetupCheckRequest, SetupCheckResponse,
             setup_check, "What a setup or reset link is: state, kind, a reset's account. Spends nothing. 429 too "
             "many tries."),
    Endpoint("setup_begin", "POST", "/api/v1/setup/begin", "public", SetupBeginRequest, SetupBeginResponse,
             setup_begin, "The link's token, name and password; answers the authenticator to add. 404 dead link, "
             "409 name taken, 422 name or password rule, 429 too many tries, 503 busy."),
    Endpoint("setup_confirm", "POST", "/api/v1/setup/confirm", "public", SetupConfirmRequest,
             SetupConfirmResponse, setup_confirm,
             "A code of the new authenticator: the account is written and the recovery codes shown once. 404 dead "
             "link, 409 start over, 422 wrong code."),
    Endpoint("machines_register", "POST", "/api/v1/machines/register", "public", MachineRegisterRequest,
             MachineRegisterResponse, machine_register,
             "Another computer spends a one-time code (machine code) and gets its machine token, once. No session, "
             "no cookie. 410 the code can't be used, 429 too many refused codes from this address.",
             no_session=True),
    Endpoint("auth_factor", "POST", "/api/v1/auth/factor", "public", FactorRequest, LoginResponse, auth_factor,
             "The code after the password (authenticator or recovery code). 401: start over, 422: wrong code, "
             "429 too many tries."),
    Endpoint("auth_passkey_login_begin", "POST", "/api/v1/auth/passkeys/login/begin", "public", None,
             RequestOptions, auth_passkey_login_begin,
             "A challenge to sign in with a passkey. 429 too many from this address."),
    Endpoint("auth_passkey_login_finish", "POST", "/api/v1/auth/passkeys/login/finish", "public",
             PasskeySignInRequest, LoginResponse, auth_passkey_login_finish,
             "Sign in with a passkey: a hardware one alone, a synced one then needs a code unless the device is "
             "remembered. 401: refused, 409: start again, 429 too many tries."),
    Endpoint("auth_passkey_factor_begin", "POST", "/api/v1/auth/passkeys/factor/begin", "public", None,
             RequestOptions, auth_passkey_factor_begin,
             "A challenge to use a passkey as the second step. 401: start over, 409: no passkey for it."),
    Endpoint("auth_passkey_factor_finish", "POST", "/api/v1/auth/passkeys/factor/finish", "public",
             PasskeySignInRequest, LoginResponse, auth_passkey_factor_finish,
             "The passkey as the second step. 401: refused or start over, 409: start again, 429 too many tries."),
    Endpoint("auth_passkey_register_begin", "POST", "/api/v1/auth/passkeys/register/begin", "session", None,
             CreationOptions, auth_passkey_register_begin,
             "The options to make a passkey with. 503: the list of security keys is missing or out of date.",
             role="signed_in", step_up=True),
    Endpoint("auth_passkey_register_finish", "POST", "/api/v1/auth/passkeys/register/finish", "session",
             PasskeyRegisterFinishRequest, PasskeyRegisteredResponse, auth_passkey_register_finish,
             "Save the new passkey: a new cookie and CSRF token, and a usable one ends the other sessions. 409: start "
             "again or registered already, 422: refused.",
             role="signed_in", step_up=True),
    Endpoint("auth_passkey_confirm", "POST", "/api/v1/auth/passkeys/confirm", "session", RemoveRequest,
             PasskeysChangedResponse, auth_passkey_confirm,
             "Keep a synced passkey after its warning: a new cookie and CSRF token, the other sessions end.",
             role="signed_in", step_up=True),
    Endpoint("account_passkeys", "GET", "/api/v1/account/passkeys", "session", None, PasskeysResponse,
             account_passkeys, "Your passkeys.", role="signed_in"),
    Endpoint("account_passkey_rename", "POST", "/api/v1/account/passkeys/rename", "session", PasskeyRenameRequest,
             PasskeysResponse, account_passkey_rename, "Name one of your passkeys.", role="signed_in"),
    Endpoint("account_passkey_remove", "POST", "/api/v1/account/passkeys/remove", "session", RemoveRequest,
             PasskeysChangedResponse, account_passkey_remove,
             "Remove one of your passkeys: a new cookie and CSRF token, the other sessions end.",
             role="signed_in", step_up=True),
    Endpoint("setup_passkey_begin", "POST", "/api/v1/setup/passkey/begin", "public", SetupPasskeyBeginRequest,
             SetupPasskeyBeginResponse, setup_passkey_begin,
             "Set up the link's account with a passkey instead of a password. 404 dead link, 503: no current list "
             "of security keys."),
    Endpoint("setup_passkey_finish", "POST", "/api/v1/setup/passkey/finish", "public",
             PasskeyRegisterFinishRequest, SetupPasskeyResponse, setup_passkey_finish,
             "The new passkey: a hardware one completes the setup, a synced one needs setup/passkey/confirm. 409 "
             "start over, 422 refused."),
    Endpoint("setup_passkey_confirm", "POST", "/api/v1/setup/passkey/confirm", "public", SetupConfirmRequest,
             SetupConfirmResponse, setup_passkey_confirm,
             "A code of the authenticator app that goes with a synced passkey: the account is written and the "
             "recovery codes shown once."),
    Endpoint("auth_logout", "POST", "/api/v1/auth/logout", "session", None, LogoutResponse, auth_logout,
             "Sign out: ends this session.", role="signed_in"),
    Endpoint("account_time_zone", "POST", "/api/v1/account/time-zone", "session", TimeZoneRequest,
             TimeZoneResponse, account_time_zone, "Set your display time zone; the first owner's first choice "
             "also sets the run windows'. 422: unknown zone.", role="signed_in"),
    Endpoint("account_overview", "GET", "/api/v1/account", "session", None, AccountResponse, account_overview,
             "Your own sign-in: name, authenticator, recovery codes left, sessions, remembered devices.",
             role="signed_in"),
    Endpoint("account_provider_link", "POST", "/api/v1/account/provider/link", "session", None, OidcBeginResponse,
             account_provider_link, "Link your account to your sign-in at the provider: open the returned URL, the "
             "answer returns to /account (?error= when refused). 403 step_up_required, 409 off, linked already or "
             "only single sign-on, 429, 503.", role="signed_in", step_up=True),
    Endpoint("account_provider_unlink", "POST", "/api/v1/account/provider/unlink", "session", None, AccountResponse,
             account_provider_unlink, "Remove the provider from your account. 403 step_up_required, 404 not linked, "
             "409 last_way_in.", role="signed_in", step_up=True),
    Endpoint("auth_stepup_factor", "POST", "/api/v1/auth/stepup/factor", "session", StepUpRequest,
             RotatedResponse, auth_stepup_factor, "Two factors again (of password, code, passkey), for the changes "
             "that answer step_up_required. 409 the passkey challenge is gone, 422 wrong or not two, 429 too many "
             "tries, 503 busy.", role="signed_in"),
    Endpoint("auth_stepup_passkey_begin", "POST", "/api/v1/auth/stepup/passkey/begin", "session", None,
             RequestOptions, auth_stepup_passkey_begin, "A challenge for your passkeys, to confirm it's you. "
             "409 no usable passkey, 429.", role="signed_in"),
    Endpoint("auth_stepup_passkey_finish", "POST", "/api/v1/auth/stepup/passkey/finish", "session",
             PasskeyStepUpRequest, RotatedResponse, auth_stepup_passkey_finish, "A hardware passkey confirms it's "
             "you, alone. 409 the challenge is gone, 422 refused (a synced one goes to auth/stepup/factor), 429.",
             role="signed_in"),
    Endpoint("auth_stepup_oidc_begin", "POST", "/api/v1/auth/stepup/oidc/begin", "session", None, OidcBeginResponse,
             auth_stepup_oidc_begin, "Confirm it's you at the provider: open the returned URL, the answer returns to "
             "/auth/done (?error= when refused). 409 no linked provider account, 429, 503.", role="signed_in"),
    Endpoint("account_password", "POST", "/api/v1/account/password", "session", PasswordChangeRequest,
             RotatedResponse, account_password, "Change your password; ends your other sessions and remembered "
             "devices. 403 step_up_required, 422 wrong current password or password rule (details.field), 429, "
             "503.", role="signed_in", step_up=True),
    Endpoint("account_app_begin", "POST", "/api/v1/account/app/begin", "session", None, AppBeginResponse,
             account_app_begin, "A new authenticator to add; nothing changes yet. 403 step_up_required.",
             role="signed_in", step_up=True),
    Endpoint("account_app_confirm", "POST", "/api/v1/account/app/confirm", "session", AppConfirmRequest,
             RotatedResponse, account_app_confirm, "A code of the new authenticator: it replaces the old one; ends "
             "your other sessions and remembered devices. 403 step_up_required, 409 start over, 422 wrong code.",
             role="signed_in", step_up=True),
    Endpoint("account_recovery_codes_begin", "POST", "/api/v1/account/recovery-codes/begin", "session", None,
             RecoveryCodesBeginResponse, account_recovery_codes_begin, "New recovery codes to save, shown once; "
             "nothing changes yet. 403 step_up_required.", role="signed_in", step_up=True),
    Endpoint("account_recovery_codes_confirm", "POST", "/api/v1/account/recovery-codes/confirm", "session",
             RecoveryCodesConfirmRequest, RotatedResponse, account_recovery_codes_confirm, "The codes are saved: "
             "they replace the old ones; ends your other sessions and remembered devices. 403 step_up_required, "
             "409 start over.", role="signed_in", step_up=True),
    Endpoint("account_session_end", "POST", "/api/v1/account/sessions/end", "session", RemoveRequest,
             RemovedResponse, account_session_end, "End one of your other sessions. 403 step_up_required, 404 "
             "unknown, 409 this one.", role="signed_in", step_up=True),
    Endpoint("account_sessions_end_others", "POST", "/api/v1/account/sessions/end-others", "session", None,
             RemovedResponse, account_sessions_end_others, "End all your other sessions. 403 step_up_required.",
             role="signed_in", step_up=True),
    Endpoint("account_device_forget", "POST", "/api/v1/account/devices/forget", "session", RemoveRequest,
             RemovedResponse, account_device_forget, "Forget one remembered device. 404 unknown.",
             role="signed_in"),
    Endpoint("account_devices_forget_all", "POST", "/api/v1/account/devices/forget-all", "session", None,
             RemovedResponse, account_devices_forget_all, "Forget all your remembered devices.", role="signed_in"),
)

# last: the pages (docs/phase6c_plan.md §3.4) use the names above
from dashboard.pages.table import ENDPOINTS as _PAGE_ENDPOINTS  # noqa: E402

ENDPOINTS += _PAGE_ENDPOINTS
