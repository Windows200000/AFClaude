"""Sign-in through the owner's OpenID Connect provider (phase 6b P5, docs/phase6b_plan.md §3.6): the save of its
settings with the discovery check, the begin of a sign-in and its callback. The protocol is dashboard/auth/oidc.py,
the group map dashboard/auth/oidc_groups.py; every write goes through actions.py.

Every call to the provider runs in a worker thread, at most PROVIDER_SLOTS at once: a provider that hangs holds
those threads until oidc's deadline, never the event loop or the rest of the pool; another call waits
SLOT_WAIT_S, then it is refused as busy. A refused callback gives no session and sends the browser to /login with one of ERROR_CODES,
never with the provider's own text."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar

import httpx2
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

import actions
import masterkey
import store
from dashboard import credentials, login
from dashboard.api_types import OidcGroupEntry, OidcSettingsResponse
from dashboard.auth import oidc, oidc_groups, ratelimit
from dashboard.errors import ApiError
from dashboard.security import PublicUrl

if TYPE_CHECKING:
    from dashboard.routes import Session, SessionBackend

log = logging.getLogger("dashboard")

CALLBACK_PATH = "/auth/oidc/callback"
PROVIDER_SLOTS = 4
SLOT_WAIT_S = 5.0
PROVIDER_CACHE_S = 3600.0
BEGIN_PER_MINUTE = 30               # per address (§3.10)
BEGIN_KEYS_MAX = 10_000
PARAM_MAX = 4096                    # one query parameter of the callback
CLAIM_MAX = 200
# the request body's field -> the setting it writes; client_secret is handled apart (write-only)
FIELDS = {"enabled": "auth_oidc_enabled", "issuer": "auth_oidc_issuer", "client_id": "auth_oidc_client_id",
          "label": "auth_oidc_label", "scopes": "auth_oidc_scopes", "groups_claim": "auth_oidc_groups_claim",
          "group_map": "auth_oidc_group_map", "backchannel_logout": "auth_oidc_backchannel_logout"}
# what /login?error= may say
ERROR_CODES = ("oidc_expired", "oidc_provider", "oidc_rejected", "oidc_groups", "oidc_revoked", "oidc_setup",
               "oidc_disabled", "oidc_rate_limited", "oidc_failed")
_PROVIDER_FAILURES = frozenset({"timeout", "http", "http_status", "too_large", "not_json"})
# refusals nobody at the browser caused: audited, but not counted against the address (a provider that is down must
# not lock the password sign-in too)
_UNCOUNTED = frozenset({"oidc_provider", "oidc_expired", "oidc_disabled"})
T = TypeVar("T")


class Refusal(Exception):
    """A sign-in refused: `code` goes to the browser (ERROR_CODES), `reason` (AFClaude's own) to the audit row."""
    def __init__(self, code: str, reason: str, user_id: int | None = None) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown sign-in error code {code!r}")
        super().__init__(f"{code}: {reason}")
        self.code, self.reason, self.user_id = code, reason, user_id


def _refusal(e: oidc.OidcError) -> Refusal:
    return Refusal("oidc_provider" if e.code in _PROVIDER_FAILURES else "oidc_rejected", e.code)


@dataclass(frozen=True)
class Config:
    enabled: bool
    issuer: str
    client_id: str
    label: str
    scopes: tuple[str, ...]
    groups_claim: str
    group_map: list[dict[str, str]]
    backchannel_logout: bool


def read_config(conn: sqlite3.Connection) -> Config:
    """The auth_oidc_* settings; a saved value that fails its check raises (D-235)."""
    values: dict[str, Any] = {}
    for field, key in FIELDS.items():
        value, source = actions.effective_setting(conn, key)
        if source.startswith("invalid"):
            raise ValueError(f"setting {key} is {source}")
        values[field] = value
    values["scopes"] = tuple(str(values["scopes"]).split())
    return Config(**values)


def redirect_uri(public: PublicUrl) -> str:
    """What to register at the provider: built from AFCLAUDE_PUBLIC_URL, never from the request."""
    return public.origin + CALLBACK_PATH


class OidcService:
    """One per app: the provider's metadata and keys, the bound on calls to it, and the begin rate limit."""

    def __init__(self, transport: httpx2.BaseTransport | None = None, timeout: float = oidc.HTTP_TIMEOUT_S) -> None:
        self.transport, self.timeout = transport, timeout
        self.slots = threading.BoundedSemaphore(PROVIDER_SLOTS)
        self._lock = threading.Lock()
        self._providers: dict[str, tuple[float, oidc.ProviderMetadata, oidc.JwksCache]] = {}
        self._begins: dict[str, list[float]] = {}

    async def call(self, work: Callable[[], T]) -> T:
        """`work` (which talks to the provider) in a worker thread, once one of the slots is free."""
        deadline = time.monotonic() + SLOT_WAIT_S
        while not self.slots.acquire(blocking=False):       # polled: no thread is held while waiting
            if time.monotonic() >= deadline:
                raise oidc.OidcError("timeout", "the provider is not answering: every slot is busy")
            await asyncio.sleep(0.05)

        def run() -> T:
            try:
                return work()
            finally:
                self.slots.release()
        return await run_in_threadpool(run)

    def discover(self, issuer: str) -> oidc.ProviderMetadata:
        return oidc.discover(issuer, transport=self.transport, timeout=self.timeout)

    def provider(self, issuer: str) -> tuple[oidc.ProviderMetadata, oidc.JwksCache]:
        """Blocking (inside call()): the metadata and key cache, discovered again after PROVIDER_CACHE_S."""
        with self._lock:
            have = self._providers.get(issuer)
        if have is not None and time.monotonic() - have[0] < PROVIDER_CACHE_S:
            return have[1], have[2]
        meta = self.discover(issuer)
        keys = oidc.JwksCache(meta.jwks_uri, transport=self.transport, timeout=self.timeout)
        with self._lock:
            self._providers[issuer] = (time.monotonic(), meta, keys)
        return meta, keys

    def forget(self) -> None:
        with self._lock:
            self._providers.clear()

    def begin_wait(self, key: str, now: float) -> float:
        """0: this address may begin a sign-in (and it is counted); else the seconds to wait."""
        with self._lock:
            if len(self._begins) >= BEGIN_KEYS_MAX:
                self._begins = {k: v for k, v in self._begins.items() if v[-1] > now - 60}
            times = [t for t in self._begins.get(key, []) if t > now - 60]
            if len(times) >= BEGIN_PER_MINUTE:
                return times[0] + 60 - now
            self._begins[key] = [*times, now]
        return 0


# ---- the settings -----------------------------------------------------------------------------

def settings_view(conn: sqlite3.Connection, public: PublicUrl) -> OidcSettingsResponse:
    c = read_config(conn)
    return OidcSettingsResponse(
        enabled=c.enabled, issuer=c.issuer, client_id=c.client_id,
        client_secret_set=store.get_oidc_client_secret(conn) is not None, label=c.label, scopes=" ".join(c.scopes),
        groups_claim=c.groups_claim, group_map=[OidcGroupEntry(**e) for e in c.group_map],
        backchannel_logout=c.backchannel_logout, redirect_uri=redirect_uri(public),
        docs={field: actions.SETTINGS[key].doc for field, key in FIELDS.items()}
        | {"client_secret": actions.SETTINGS[actions.OIDC_SECRET_KEY].doc})


async def save(service: OidcService, db_path: str | None, user_id: int, changes: dict[str, Any]) -> None:
    """Save the settings the owner changed (request field -> value, None = the default; client_secret: None = remove
    it). With an issuer set, turning the sign-in on or changing the issuer first runs discovery against it: an
    unreachable or unusable provider is refused and nothing is saved. Any other change (above all taking a group's
    role away) works while the provider is down."""
    secret = changes.get("client_secret")
    values = {FIELDS[f]: v for f, v in changes.items() if f != "client_secret"}
    now = await login._db(db_path, read_config)
    issuer = values.get("auth_oidc_issuer", now.issuer) or ""
    if issuer and (values.get("auth_oidc_enabled") or issuer != now.issuer):
        try:
            await service.call(lambda: service.discover(issuer))
        except oidc.OidcError as e:
            log.warning("sign-in settings: the provider was refused: %s", e)
            raise ApiError(422, "validation", "the provider was refused: its discovery document could not be read "
                                              f"or is not usable ({e.code})", {"oidc_code": e.code}) from None
    sealed: str | bool | None = None
    if "client_secret" in changes:
        sealed = False if not secret else masterkey.seal(masterkey.OIDC_SECRET_PURPOSE, str(secret).encode())

    def write(conn: sqlite3.Connection) -> None:
        try:
            done = actions.perform(conn, "auth.oidc_configure", {"values": values, "client_secret": sealed},
                                   actor=f"user:{user_id}", via="dashboard")
        except actions.Forbidden:
            raise
        except ValueError as e:                     # the action's own words: field names, no secret
            raise ApiError(422, "validation", str(e)) from None
        _send(done.get("alerts") or [])
    await login._db(db_path, write)
    service.forget()


def _send(alerts: list[dict[str, str]]) -> None:
    for alert in alerts:
        login.send_alert(alert["subject"], alert["body"])


# ---- begin ------------------------------------------------------------------------------------

async def begin(service: OidcService, db_path: str | None, public: PublicUrl, request: Request, session: Session,
                return_to: str) -> str:
    """A new flow bound to this browser's pre-session. -> the provider's authorization URL."""
    if return_to not in actions.OIDC_RETURN_TO:
        raise ApiError(422, "validation", "return_to is not a page of the dashboard")

    def read(conn: sqlite3.Connection) -> tuple[Config, bool, str]:
        return read_config(conn), store.has_person_owner(conn), login.client_key(conn, request)
    config, owned, address = await login._db(db_path, read)
    unavailable = ApiError(409, "conflict", "sign-in through a provider is not available")
    if not config.enabled or not owned:
        raise unavailable
    wait = service.begin_wait(address, login._now())
    if wait:
        seconds = int(wait) + 1
        raise ApiError(429, "rate_limited", "too many tries: try again in a minute", {"retry_after_s": seconds},
                       {"Retry-After": str(seconds)})
    try:
        meta, _keys = await service.call(lambda: service.provider(config.issuer))
        auth = oidc.new_auth_request(meta, client_id=config.client_id, redirect_uri=redirect_uri(public),
                                     scopes=config.scopes)
    except oidc.OidcError as e:
        log.warning("sign-in: the provider can't be used: %s", e)
        raise ApiError(503, "unavailable", "the sign-in provider can't be reached: try again") from None

    def write(conn: sqlite3.Connection) -> None:
        try:
            actions.perform(conn, "auth.oidc_begin",
                            {"state_sha256": oidc.state_digest(auth.state), "session_sha256": session.id_sha256,
                             "issuer": config.issuer, "nonce": auth.nonce, "code_verifier": auth.code_verifier,
                             "purpose": "login", "return_to": return_to}, actor="login", via="dashboard")
        except store.InvalidTransition:             # switched off meanwhile
            raise unavailable from None
    await login._db(db_path, write)
    return auth.url


# ---- the callback -----------------------------------------------------------------------------

def _redirect(location: str, cookie: str | None = None) -> Response:
    response = Response(status_code=303, headers={"Location": location, "Cache-Control": "no-store"})
    if cookie is not None:
        response.headers.append("Set-Cookie", cookie)
    return response


def failed(code: str) -> Response:
    return _redirect(f"/login?error={code}")


async def callback(service: OidcService, db_path: str | None, public: PublicUrl, sessions: SessionBackend,
                   guard: login.LoginGuard, request: Request) -> Response:
    """GET /auth/oidc/callback: finish the sign-in this browser began, or send it to /login with an error code.
    Only a request that names an open sign-in of this browser is counted, recorded or gets a write lock: a foreign
    page can make a browser ask here (a link, a window, with the cookie), and must not be able to use up that
    address's tries or fill the audit log. There is nothing to guess either, a state is 256 random bits."""
    session = await sessions.authenticate(request)
    if session is None:
        return failed("oidc_expired")
    params = _params(request)
    if params is None:
        return failed("oidc_rejected")
    state = oidc.state_digest(params.get("state", ""))

    def look(conn: sqlite3.Connection) -> str | None:
        if not read_config(conn).enabled:
            return "oidc_disabled"
        return None if store.oidc_flow_open(conn, state, session.id_sha256, "login") else "oidc_expired"
    nothing = await login._db(db_path, look)
    if nothing is not None:
        return failed(nothing)
    limits = await login.address_limits(db_path, request)
    try:
        async with guard.attempt(db_path, limits):
            try:
                return await _complete(service, db_path, public, sessions, request, session, params, state)
            except Refusal as r:
                log.warning("sign-in through the provider refused: %s", r)
                await login._db(db_path, lambda conn: _record(conn, guard, limits, r))
                return failed(r.code)
    except ApiError as e:
        if e.code != "rate_limited":
            raise
        return failed("oidc_rate_limited")


def _record(conn: sqlite3.Connection, guard: login.LoginGuard, limits: login.Limits, r: Refusal) -> None:
    """The audit row and the failure counts of a refused callback (the account's too, once it is known); an alert
    when a limit is reached, or when the provider failed."""
    actions.perform(conn, "auth.oidc_refused", {"code": r.code, "reason": r.reason, "user_id": r.user_id},
                    actor="login", via="dashboard")
    now = login._now()
    if r.code in _UNCOUNTED:
        if r.code == "oidc_provider" and guard.alert_due("oidc provider", now):
            login.send_alert("The dashboard's sign-in provider doesn't answer",
                             "A sign-in through your sign-in provider failed because the provider didn't answer or "
                             "answered with an error. Until it works again, only a password sign-in gets in.")
        return
    address, rule = limits[0]
    keys = [address]
    if r.user_id is not None:
        person = store.get_person_login(conn, r.user_id)
        if person is not None:
            keys.insert(0, credentials.account_key(person["username"]))
    actions.perform(conn, "auth.record_failure", {"keys": keys}, actor="login", via="dashboard")
    if ratelimit.reached_limit(credentials.failure_times(conn, address), now, rule) and guard.alert_due("oidc", now):
        login.send_alert("Several failed sign-ins through the dashboard's provider",
                         "Several sign-ins through your sign-in provider failed in a row, from one address. Further "
                         "tries are slowed down. If that was you, check the provider's settings on the dashboard.")


def _params(request: Request) -> dict[str, str] | None:
    """The query, or None when a parameter comes twice or is oversized."""
    items = request.query_params.multi_items()
    params = dict(items)
    if len(params) != len(items) or any(len(v) > PARAM_MAX for v in params.values()):
        return None
    return params


def _claim(claims: dict[str, Any], name: str) -> str | None:
    value = claims.get(name)
    return value[:CLAIM_MAX] if isinstance(value, str) else None


def _fresh(token: oidc.IdToken, flow: dict[str, Any]) -> bool:
    """Whether the person authenticated at the provider during this flow (its `auth_time`, compared as strictly as
    a step-up). A provider with a session of its own answers silently: such a sign-in is a login, but no proof that
    its owner sits at the browser, so it opens no re-auth window."""
    began = store.parse_iso(flow["created_at"])
    if began is None:
        raise RuntimeError("a sign-in flow without a start time")
    return token.auth_time is not None and token.auth_time >= int(began.timestamp())


async def _complete(service: OidcService, db_path: str | None, public: PublicUrl, sessions: SessionBackend,
                    request: Request, session: Session, params: dict[str, str], state: str) -> Response:
    """`state`: the digest of the callback's."""
    def claim(conn: sqlite3.Connection) -> tuple[Config, dict[str, Any], str]:
        # the flow is used up whatever follows: a second request with this state finds nothing. One transaction with
        # the settings and the secret: a save in between can't pair one provider with the other's secret
        with store.transaction(conn):
            config = read_config(conn)
            if not config.enabled:
                raise Refusal("oidc_disabled", "disabled")
            try:
                flow = actions.perform(conn, "auth.oidc_claim_flow",
                                       {"state_sha256": state, "session_sha256": session.id_sha256,
                                        "purpose": "login"}, actor="login", via="dashboard")
            except store.NotFound:
                raise Refusal("oidc_expired", "no_flow") from None
            sealed = store.get_oidc_client_secret(conn)
            if sealed is None:
                raise RuntimeError("sign-in through the provider is on without a client secret")
            return config, flow, masterkey.open(masterkey.OIDC_SECRET_PURPOSE, sealed).decode()
    config, flow, secret = await login._db(db_path, lambda conn: store.retrying(lambda: claim(conn), conn))
    now = login._now()

    def exchange() -> tuple[oidc.IdToken, frozenset[str], dict[str, Any]]:
        meta, keys = service.provider(config.issuer)
        code = oidc.check_callback(params, state_sha256=state, meta=meta)
        tokens = oidc.exchange_code(meta, code=code, code_verifier=flow["code_verifier"], client_id=config.client_id,
                                    client_secret=secret, redirect_uri=redirect_uri(public),
                                    transport=service.transport, timeout=service.timeout)
        token = oidc.validate_id_token(tokens.id_token, keys=keys, meta=meta, client_id=config.client_id,
                                       nonce=flow["nonce"], access_token=tokens.access_token, now=now)
        groups = oidc.groups_claim(token.claims, config.groups_claim)
        claims, info_groups = dict(token.claims), None
        if (config.group_map and groups is None) or "preferred_username" not in claims:
            if meta.userinfo_endpoint:
                info = oidc.fetch_userinfo(meta, access_token=tokens.access_token, sub=token.sub,
                                           transport=service.transport, timeout=service.timeout)
                info_groups = oidc.groups_claim(info, config.groups_claim)
                claims = info | claims
        entries = oidc_groups.parse_group_map(config.group_map)
        return token, oidc_groups.require_groups(entries, groups, info_groups), claims

    try:
        token, groups, claims = await service.call(exchange)
    except oidc.OidcError as e:
        log.warning("sign-in through the provider: %s", e)       # the detail stays in the log
        raise _refusal(e) from None
    except oidc_groups.GroupsMissing:
        raise Refusal("oidc_groups", "no_groups_claim") from None

    alerts: list[dict[str, str]] = []

    def who(conn: sqlite3.Connection) -> tuple[int, str | None, bool]:
        """In the session's transaction: the person of this identity, their roles from the groups."""
        alerts.clear()                              # a retried transaction starts over
        if read_config(conn) != config:             # saved while the provider was asked: its answer may not count now
            raise Refusal("oidc_expired", "settings_changed")
        try:
            person = actions.perform(conn, "auth.oidc_identity",
                                     {"issuer": token.issuer, "subject": token.sub,
                                      "preferred_username": _claim(claims, "preferred_username"),
                                      "display_name": _claim(claims, "name"), "email": _claim(claims, "email")},
                                     actor="login", via="dashboard")
        except actions.OidcSetupNeeded:
            raise Refusal("oidc_setup", "no_owner") from None
        except actions.OidcRevoked as e:
            raise Refusal("oidc_revoked", "revoked", e.user_id) from None
        uid = int(person["user_id"])
        synced = actions.perform(conn, "grant.sync_groups",
                                 {"user_id": uid, "groups": sorted(groups), "provider": config.label,
                                  "group_map": config.group_map}, actor=f"user:{uid}", via="dashboard")
        alerts.extend(synced.get("alerts") or [])
        return uid, token.sid, _fresh(token, flow)

    _new, cookie = await sessions.login_with(request, ("oidc",), who)
    _send(alerts)
    return _redirect(flow["return_to"], cookie)
