"""Sign-in through the owner's OpenID Connect provider (phase 6b P5, docs/phase6b_plan.md §3.6): the save of its
settings with the discovery check, the begin of a sign-in and its callback, and the provider's back-channel logout
(P6, §3.7). The protocol is dashboard/auth/oidc.py, the group map dashboard/auth/oidc_groups.py; every write goes
through actions.py.

Every call to the provider runs in a worker thread, at most PROVIDER_SLOTS at once: a provider that hangs holds
those threads until oidc's deadline, never the event loop or the rest of the pool; another call waits
SLOT_WAIT_S, then it is refused as busy. A refused callback gives no session and sends the browser to /login with
one of ERROR_CODES, never with the provider's own text.

A step-up at the provider (phase 6b P7, §3.8) is the same flow for a signed-in session: prompt=login and max_age=0,
accepted only with an `auth_time` not before the flow began and the identity of the signed-in user. It and its
refusals end on /auth/done."""
from __future__ import annotations

import asyncio
import logging
import sqlite3
import threading
import time
from collections.abc import Awaitable, Callable
from dataclasses import dataclass
from typing import TYPE_CHECKING, Any, TypeVar
from urllib.parse import parse_qsl

import httpx2
from starlette.concurrency import run_in_threadpool
from starlette.requests import Request
from starlette.responses import Response

import actions
import masterkey
import store
from dashboard import credentials, login
from dashboard.api_types import OidcGroupEntry, OidcSettingsResponse, OidcTestResponse
from dashboard.auth import oidc, oidc_groups, ratelimit
from dashboard.errors import ApiError
from dashboard.security import PublicUrl, read_body

if TYPE_CHECKING:
    from dashboard.routes import Session, SessionBackend
    # a step-up's rotation (stepup.rotate, bound by the route): -> (the new session, its Set-Cookie value)
    # `sid`: the provider's session id of the ID token
    # the last: whether this was a full authentication (restarts the re-auth window)
    Rotate = Callable[[Session, Callable[[sqlite3.Connection], None], str | None, bool],
                      Awaitable[tuple[Session, str]]]

log = logging.getLogger("dashboard")

CALLBACK_PATH = "/auth/oidc/callback"
LOGOUT_PATH = "/auth/oidc/backchannel-logout"
LOGOUT_PER_MINUTE = 60              # per address (§3.10)
LOGOUT_BODY_MAX = 16 * 1024         # a logout token is a KB or two
LOGOUT_FIELDS_MAX = 20
LOGOUT_SLOTS = 2                    # its own: a flood of made-up tokens can't take the sign-ins' slots
LOGOUT_PAUSE_S = 10.0               # after the provider failed, this long no token is checked (or keys fetched)
# what a logout token can be refused for by itself; any other code is the provider failing to give its keys
_TOKEN_CODES = frozenset({"logout_malformed", "logout_foreign", "logout_claims", "alg_not_allowed", "bad_signature",
                          "unknown_kid"})
PROVIDER_SLOTS = 4
TEST_SLOTS = 2                      # its own: a test of an address that hangs can't take the sign-ins' slots
SLOT_WAIT_S = 5.0
REQUESTS_PER_CALL = 4               # discovery, token, keys, userinfo: what one call waits for at most
PROVIDER_CACHE_S = 3600.0
SETTINGS_WAIT_S = 2.0               # the settings page waits this long for the provider, then says "not known"
SETTINGS_PAUSE_S = 60.0             # and doesn't ask it again for this long after it failed
BEGIN_PER_MINUTE = 30               # per address (§3.10)
BEGIN_KEYS_MAX = 10_000
PARAM_MAX = 4096                    # one query parameter of the callback
CLAIM_MAX = 200
# the request body's field -> the setting it writes; client_secret is handled apart (write-only)
FIELDS = {"enabled": "auth_oidc_enabled", "issuer": "auth_oidc_issuer", "client_id": "auth_oidc_client_id",
          "label": "auth_oidc_label", "scopes": "auth_oidc_scopes", "groups_claim": "auth_oidc_groups_claim",
          "group_map": "auth_oidc_group_map", "backchannel_logout": "auth_oidc_backchannel_logout"}
WAYS_FIELD = "sign_in_ways"         # -> auth_sign_in_ways, saved along with the provider's (not a provider setting)
# what /login?error=, /auth/done?error= and /account?error= may say; oidc_other_account only a step-up, the last two
# only linking an account (a step-up and a link say oidc_not_fresh too)
ERROR_CODES = ("oidc_expired", "oidc_provider", "oidc_rejected", "oidc_groups", "oidc_revoked", "oidc_setup",
               "oidc_disabled", "oidc_rate_limited", "oidc_failed", "oidc_not_fresh", "oidc_other_account",
               "oidc_in_use", "oidc_linked")
_PROVIDER_FAILURES = frozenset({"timeout", "http", "http_status", "too_large", "not_json"})
_STALE = frozenset({"auth_time_missing", "auth_time_too_old"})
_TEST_PROBLEMS = {"timeout": "it did not answer in time", "http": "it can't be reached",
                  "http_status": "it answered with an error", "too_large": "its answer is too large",
                  "not_json": "its answer is not a provider's document"}
# refusals nobody at the browser caused: audited, but not counted against the address (a provider that is down, or
# never asks again for a step-up, must not lock the password sign-in too)
_UNCOUNTED = frozenset({"oidc_provider", "oidc_expired", "oidc_disabled", "oidc_not_fresh", "oidc_in_use",
                        "oidc_linked"})
T = TypeVar("T")


class Refusal(Exception):
    """A sign-in refused: `code` goes to the browser (ERROR_CODES), `reason` (AFClaude's own) to the audit row."""
    def __init__(self, code: str, reason: str, user_id: int | None = None) -> None:
        if code not in ERROR_CODES:
            raise ValueError(f"unknown sign-in error code {code!r}")
        super().__init__(f"{code}: {reason}")
        self.code, self.reason, self.user_id = code, reason, user_id


def _refusal(e: oidc.OidcError) -> Refusal:
    if e.code in _STALE:
        return Refusal("oidc_not_fresh", e.code)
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


class SlotsBusy(oidc.OidcError):
    """Every slot for provider work was taken: says nothing about the provider having failed this time."""


class OidcService:
    """One per app: the provider's metadata and keys, the bound on calls to it, and the begin rate limit."""

    def __init__(self, transport: httpx2.BaseTransport | None = None, timeout: float = oidc.HTTP_TIMEOUT_S) -> None:
        self.transport, self.timeout = transport, timeout
        self.slots = threading.BoundedSemaphore(PROVIDER_SLOTS)
        self.logout_slots = threading.BoundedSemaphore(LOGOUT_SLOTS)
        self.test_slots = threading.BoundedSemaphore(TEST_SLOTS)
        self.logout_paused_until = 0.0
        self.settings_paused_until = 0.0                # time.monotonic()
        self._lock = threading.Lock()
        self._providers: dict[str, tuple[float, oidc.ProviderMetadata, oidc.JwksCache]] = {}
        self._asking: set[asyncio.Task[bool | None]] = set()
        self._working: set[asyncio.Future[Any]] = set()
        self._begins: dict[str, list[float]] = {}
        self._logouts: dict[str, list[float]] = {}

    async def call(self, work: Callable[[], T], slots: threading.BoundedSemaphore | None = None,
                   requests: int = REQUESTS_PER_CALL) -> T:
        """`work` (which talks to the provider) in a worker thread, once one of the slots is free. It is waited for
        as long as `requests` calls may take, headers included (oidc's own deadline starts only at the body); the
        thread keeps its slot until it ends, so there are never more of them than slots."""
        slots = slots or self.slots
        deadline = time.monotonic() + SLOT_WAIT_S
        while not slots.acquire(blocking=False):       # polled: no thread is held while waiting
            if time.monotonic() >= deadline:
                raise SlotsBusy("timeout", "the provider is not answering: every slot is busy")
            await asyncio.sleep(0.05)

        def run() -> T:
            try:
                return work()
            finally:
                slots.release()
        running = asyncio.ensure_future(run_in_threadpool(run))
        self._working.add(running)
        running.add_done_callback(self._ended)
        limit = requests * self.timeout
        done, _ = await asyncio.wait({running}, timeout=limit)
        if not done:
            raise oidc.OidcError("timeout", f"the provider's answers took more than {limit:g} s")
        return running.result()

    def _ended(self, running: asyncio.Future[Any]) -> None:
        self._working.discard(running)
        if not running.cancelled() and running.exception() is not None:    # read, also when nobody waited any more
            log.debug("a call to the provider failed: %s", running.exception())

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
        self.settings_paused_until = 0.0

    async def offers_logout(self, issuer: str) -> bool | None:
        """Whether the provider offers back-channel logout, for the settings page: None = not known, it is down or
        slow. The page never waits longer than SETTINGS_WAIT_S for it; a slow answer is there for the next look."""
        if self._asking or time.monotonic() < self.settings_paused_until:      # one question at a time
            return None

        async def ask() -> bool | None:
            try:
                return (await self.call(lambda: self.provider(issuer)))[0].backchannel_logout_supported
            except oidc.OidcError as e:    # the settings must stay readable (and changeable) while it is down
                log.warning("sign-in settings: the provider can't be asked: %s", e)
                self.settings_paused_until = time.monotonic() + SETTINGS_PAUSE_S
                return None
        asked = asyncio.ensure_future(ask())
        self._asking.add(asked)             # the loop keeps no strong reference of its own
        asked.add_done_callback(self._asking.discard)
        done, _ = await asyncio.wait({asked}, timeout=SETTINGS_WAIT_S)
        if done:
            return asked.result()
        log.warning("sign-in settings: no answer from the provider within %g s", SETTINGS_WAIT_S)
        return None

    def begin_wait(self, key: str, now: float) -> float:
        """0: this address may begin a sign-in (and it is counted); else the seconds to wait."""
        return self._wait(self._begins, BEGIN_PER_MINUTE, key, now)

    def logout_wait(self, key: str, now: float) -> float:
        """As begin_wait, for the back-channel logout."""
        return self._wait(self._logouts, LOGOUT_PER_MINUTE, key, now)

    def _wait(self, seen: dict[str, list[float]], per_minute: int, key: str, now: float) -> float:
        with self._lock:
            if len(seen) >= BEGIN_KEYS_MAX:
                for old in [k for k, v in seen.items() if v[-1] <= now - 60]:
                    del seen[old]
            times = [t for t in seen.get(key, []) if t > now - 60]
            if len(times) >= per_minute:
                return times[0] + 60 - now
            seen[key] = [*times, now]
        return 0


# ---- the settings -----------------------------------------------------------------------------

async def settings(service: OidcService, db_path: str | None, public: PublicUrl, user_id: int,
                   session_sha256: str) -> OidcSettingsResponse:
    """The settings page's answer, with what the saved provider says about back-channel logout (§3.7)."""
    issuer = (await login._db(db_path, read_config)).issuer
    supported = await service.offers_logout(issuer) if issuer else None
    return await login._db(db_path, lambda conn: settings_view(conn, public, supported, user_id, session_sha256))


def settings_view(conn: sqlite3.Connection, public: PublicUrl, logout_supported: bool | None, user_id: int,
                  session_sha256: str) -> OidcSettingsResponse:
    c = read_config(conn)
    blocked, lost = actions.sso_only_status(conn, user_id, session_sha256)
    return OidcSettingsResponse(
        sign_in_ways="sso" if actions.sso_only(conn) else "all", sso_only_blocked=blocked, accounts_without_sso=lost,
        enabled=c.enabled, issuer=c.issuer, client_id=c.client_id,
        client_secret_set=store.get_oidc_client_secret(conn) is not None, label=c.label, scopes=" ".join(c.scopes),
        groups_claim=c.groups_claim, group_map=[OidcGroupEntry(**e) for e in c.group_map],
        backchannel_logout=c.backchannel_logout, backchannel_logout_supported=logout_supported,
        redirect_uri=redirect_uri(public), backchannel_logout_uri=public.origin + LOGOUT_PATH,
        docs={field: actions.SETTINGS[key].doc for field, key in FIELDS.items()}
        | {"client_secret": actions.SETTINGS[actions.OIDC_SECRET_KEY].doc})


async def test_provider(service: OidcService, issuer: str) -> OidcTestResponse:
    """Discovery and the signing keys of the provider at `issuer`, as a save and a sign-in would read them, with the
    same rules for addresses, time and size. Stores nothing and sends no secret."""
    try:
        issuer = str(actions.SETTINGS["auth_oidc_issuer"].check(issuer, None))
    except ValueError as e:
        return OidcTestResponse(ok=False, problem=f"the address {e}")
    if not issuer:
        return OidcTestResponse(ok=False, problem="enter the provider's address first")

    def ask() -> None:
        meta = service.discover(issuer)
        oidc.JwksCache(meta.jwks_uri, transport=service.transport, timeout=service.timeout).check()
    try:
        await service.call(ask, service.test_slots, requests=2)
    except SlotsBusy:
        return OidcTestResponse(ok=False, problem="busy: try again in a moment")
    except oidc.OidcError as e:
        log.warning("sign-in settings: the test of a provider failed: %s", e)
        reason = _TEST_PROBLEMS.get(e.code, "its discovery document or keys are not usable")
        return OidcTestResponse(ok=False, problem=f"{reason} ({e.code})")
    return OidcTestResponse(ok=True, problem=None)


async def save(service: OidcService, db_path: str | None, user_id: int, session_sha256: str,
               changes: dict[str, Any]) -> None:
    """Save the settings the owner changed (request field -> value, None = the default; client_secret: None = remove
    it). With an issuer set, turning the sign-in on or changing the issuer first runs discovery against it: an
    unreachable or unusable provider is refused and nothing is saved. Any other change (above all taking a group's
    role away) works while the provider is down."""
    secret = changes.get("client_secret")
    values = {actions.SIGN_IN_WAYS_KEY if f == WAYS_FIELD else FIELDS[f]: v
              for f, v in changes.items() if f != "client_secret"}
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
            done = actions.perform(conn, "auth.oidc_configure",
                                   {"values": values, "client_secret": sealed, "session_sha256": session_sha256},
                                   actor=f"user:{user_id}", via="dashboard")
        except actions.Forbidden:
            raise
        except actions.LastWayIn as e:
            raise ApiError(409, "last_way_in", str(e)) from None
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
    """A new sign-in bound to this browser's pre-session. -> the provider's authorization URL."""
    if return_to not in actions.OIDC_RETURN_TO:
        raise ApiError(422, "validation", "return_to is not a page of the dashboard")
    return await _begin(service, db_path, public, request, session, return_to, None)


async def begin_step_up(service: OidcService, db_path: str | None, public: PublicUrl, request: Request,
                        session: Session) -> str:
    """A step-up of this signed-in session at the provider. -> the provider's authorization URL."""
    if session.principal is None:
        raise ValueError("a pre-session has no login to confirm")
    return await _begin(service, db_path, public, request, session, actions.OIDC_STEPUP_RETURN,
                        session.principal.user_id)


async def begin_link(service: OidcService, db_path: str | None, public: PublicUrl, request: Request,
                     session: Session) -> str:
    """Link this signed-in person's account to their own sign-in at the provider (the route asked for a fresh
    confirmation by the account's own password or passkey). -> the provider's authorization URL."""
    if session.principal is None:
        raise ValueError("a pre-session has no account to link")
    return await _begin(service, db_path, public, request, session, actions.OIDC_LINK_RETURN,
                        session.principal.user_id, "link")


async def _begin(service: OidcService, db_path: str | None, public: PublicUrl, request: Request, session: Session,
                 return_to: str, user_id: int | None, purpose: str = "stepup") -> str:
    """`user_id`: whose step-up or link it is (`purpose`); None for a sign-in."""
    def read(conn: sqlite3.Connection) -> tuple[Config, bool, str]:
        config = read_config(conn)
        if user_id is None:
            usable = store.has_person_owner(conn)
        elif purpose == "link":     # never a way around "single sign-on only": who isn't linked then stays so
            usable = not actions.sso_only(conn) and not store.has_identity(conn, user_id, config.issuer)
        else:
            usable = store.has_identity(conn, user_id, config.issuer)
        return config, usable, login.client_key(conn, request)
    config, usable, address = await login._db(db_path, read)
    unavailable = ApiError(409, "conflict", "sign-in through a provider is not available" if user_id is None
                           else "your account can't be linked to the provider now" if purpose == "link"
                           else "you can't confirm through a provider")
    if not config.enabled or not usable:
        raise unavailable
    wait = service.begin_wait(address, login._now())
    if wait:
        seconds = int(wait) + 1
        raise ApiError(429, "rate_limited", "too many tries: try again in a minute", {"retry_after_s": seconds},
                       {"Retry-After": str(seconds)})
    try:
        meta, _keys = await service.call(lambda: service.provider(config.issuer))
        auth = oidc.new_auth_request(meta, client_id=config.client_id, redirect_uri=redirect_uri(public),
                                     scopes=config.scopes, step_up=user_id is not None)
    except oidc.OidcError as e:
        log.warning("sign-in: the provider can't be used: %s", e)
        raise ApiError(503, "unavailable", "the sign-in provider can't be reached: try again") from None

    def write(conn: sqlite3.Connection) -> None:
        try:
            actions.perform(conn, "auth.oidc_begin",
                            {"state_sha256": oidc.state_digest(auth.state), "session_sha256": session.id_sha256,
                             "issuer": config.issuer, "nonce": auth.nonce, "code_verifier": auth.code_verifier,
                             "purpose": "login" if user_id is None else purpose, "return_to": return_to,
                             "user_id": user_id}, actor="login", via="dashboard")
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


def failed(code: str, page: str = "/login") -> Response:
    return _redirect(f"{page}?error={code}")


def failure_page(request: Request) -> str:
    """Where this callback's unexpected failure sends the browser: a step-up's or a link's own page once `callback`
    knows it is one (the dialog or the account page waits for that page's word), else /login."""
    page: str = getattr(request.state, "oidc_page", "/login")
    return page


async def callback(service: OidcService, db_path: str | None, public: PublicUrl, sessions: SessionBackend,
                   guard: login.LoginGuard, request: Request, rotate: Rotate) -> Response:
    """GET /auth/oidc/callback: finish the sign-in or step-up this browser began, or send it to /login (a
    step-up: /auth/done) with an error code. `rotate`: a passed step-up's new session id.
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

    def look(conn: sqlite3.Connection) -> tuple[str, str]:
        """-> (the flow's purpose, "" or why there is nothing to finish)."""
        purpose = store.oidc_flow_purpose(conn, state) or "login"
        if not read_config(conn).enabled:
            return purpose, "oidc_disabled"
        is_open = store.oidc_flow_open(conn, state, session.id_sha256, purpose)
        return purpose, "" if is_open else "oidc_expired"
    purpose, nothing = await login._db(db_path, look)
    page = request.state.oidc_page = {"stepup": actions.OIDC_STEPUP_RETURN,
                                      "link": actions.OIDC_LINK_RETURN}.get(purpose, "/login")
    if nothing:
        return failed(nothing, page)
    limits = await login.address_limits(db_path, request)
    try:
        async with guard.attempt(db_path, limits):
            try:
                return await _complete(service, db_path, public, sessions, request, session, params, state,
                                       purpose, rotate)
            except Refusal as r:
                log.warning("sign-in through the provider refused: %s", r)
                await login._db(db_path, lambda conn: _record(conn, guard, limits, r))
                return failed(r.code, page)
    except ApiError as e:
        if e.code != "rate_limited":
            raise
        return failed("oidc_rate_limited", page)


def _record(conn: sqlite3.Connection, guard: login.LoginGuard, limits: login.Limits, r: Refusal) -> None:
    """The audit row and the failure counts of a refused callback (the account's too, once it is known); an alert
    when a limit is reached, or when the provider failed."""
    actions.perform(conn, "auth.oidc_refused", {"code": r.code, "reason": r.reason, "user_id": r.user_id},
                    actor="login", via="dashboard")
    now = login._now()
    if r.code in _UNCOUNTED:
        if r.code == "oidc_provider" and guard.alert_due("oidc provider", now):
            back = ("Only single sign-on signs in here, so until it works again nobody new gets in; on the server, "
                    "`afclaude admin sso-only off` allows passwords and passkeys again." if actions.sso_only(conn)
                    else "Until it works again, only a password or passkey sign-in gets in.")
            login.send_alert("The dashboard's sign-in provider doesn't answer",
                             "A sign-in through your sign-in provider failed because the provider didn't answer or "
                             f"answered with an error. {back}")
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


def _began(flow: dict[str, Any]) -> float:
    began = store.parse_iso(flow["created_at"])
    if began is None:
        raise RuntimeError("a sign-in flow without a start time")
    return began.timestamp()


def _fresh(token: oidc.IdToken, flow: dict[str, Any]) -> bool:
    """Whether the person authenticated at the provider during this flow (its `auth_time`, compared as strictly as
    a step-up). A provider with a session of its own answers silently: such a sign-in is a login, but no proof that
    its owner sits at the browser, so it opens no re-auth window. Nor does one later than the token itself."""
    return token.auth_time is not None and int(_began(flow)) <= token.auth_time <= token.iat + oidc.LEEWAY_S


async def _complete(service: OidcService, db_path: str | None, public: PublicUrl, sessions: SessionBackend,
                    request: Request, session: Session, params: dict[str, str], state: str, purpose: str,
                    rotate: Rotate) -> Response:
    """`state`: the digest of the callback's. `purpose`: the open flow's."""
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
                                        "purpose": purpose}, actor="login", via="dashboard")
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
                                       nonce=flow["nonce"], access_token=tokens.access_token, now=now,
                                       auth_time_after=None if purpose == "login" else _began(flow))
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
                                      "display_name": _claim(claims, "name"), "email": _claim(claims, "email"),
                                      "sid": token.sid, "issued_at": token.iat},
                                     actor="login", via="dashboard")
        except actions.OidcSetupNeeded:
            raise Refusal("oidc_setup", "no_owner") from None
        except actions.OidcSignedOut:           # a logout came in between the ID token and this session
            raise Refusal("oidc_expired", "signed_out_meanwhile") from None
        except actions.OidcRevoked as e:
            raise Refusal("oidc_revoked", "revoked", e.user_id) from None
        uid = int(person["user_id"])
        synced = actions.perform(conn, "grant.sync_groups",
                                 {"user_id": uid, "groups": sorted(groups), "provider": config.label,
                                  "group_map": config.group_map}, actor=f"user:{uid}", via="dashboard")
        alerts.extend(synced.get("alerts") or [])
        return uid, token.sid, _fresh(token, flow)

    def link(conn: sqlite3.Connection) -> None:
        """In the rotation's transaction: the identity is added to the signed-in account and its roles are read."""
        alerts.clear()
        if read_config(conn) != config:
            raise Refusal("oidc_expired", "settings_changed", uid)
        try:
            done = actions.perform(conn, "auth.oidc_link",
                                   {"user_id": uid, "issuer": token.issuer, "subject": token.sub,
                                    "display_name": _claim(claims, "name"), "email": _claim(claims, "email"),
                                    "sid": token.sid, "issued_at": token.iat,
                                    "session_sha256": session.id_sha256}, actor=f"user:{uid}", via="dashboard")
        except actions.IdentityTaken:
            raise Refusal("oidc_in_use", "identity_has_an_account", uid) from None
        except actions.AlreadyLinked:
            raise Refusal("oidc_linked", "already_linked", uid) from None
        except (actions.OidcSignedOut, actions.SsoOnly):
            raise Refusal("oidc_expired", "signed_out_meanwhile", uid) from None
        synced = actions.perform(conn, "grant.sync_groups",
                                 {"user_id": uid, "groups": sorted(groups), "provider": config.label,
                                  "group_map": config.group_map}, actor=f"user:{uid}", via="dashboard")
        alerts.extend((done.get("alerts") or []) + (synced.get("alerts") or []))

    if purpose == "stepup":
        cookie = await _step_up(rotate, session, flow["user_id"], token, who)
    elif purpose == "link":
        uid = int(flow["user_id"])
        if session.principal is None or session.principal.user_id != uid:
            raise RuntimeError("a link flow of another session")
        try:    # the session keeps its factors and its re-auth window: linking proves nothing about either
            _new, cookie = await rotate(session, link, None, False)
        except ApiError as e:
            if e.code not in ("unauthenticated", "conflict"):
                raise
            raise Refusal("oidc_expired", "session_changed", uid) from None
    else:
        _new, cookie = await sessions.login_with(request, ("oidc",), who)
    _send(alerts)
    return _redirect(flow["return_to"], cookie)


async def _step_up(rotate: Rotate, session: Session, uid: int, token: oidc.IdToken,
                   who: Callable[[sqlite3.Connection], object]) -> str:
    """The session keeps its factors and one begun through the provider takes on the new provider session (one begun
    with a password stays the person's own, D-447), and only the signed-in user's own identity passes. -> the Set-Cookie value."""
    if session.principal is None or session.principal.user_id != uid:
        raise RuntimeError("a step-up flow of another session")

    def change(conn: sqlite3.Connection) -> None:
        identity = store.find_identity(conn, token.issuer, token.sub)     # before `who`: it makes new people
        if identity is None or identity["user_id"] != uid:
            raise Refusal("oidc_other_account", "other_account", uid)
        try:
            who(conn)
        except (store.NotFound, store.InvalidTransition) as e:    # not an ended session: the rotation reads them so
            raise RuntimeError("a step-up's writes were refused") from e
    try:
        _new, cookie = await rotate(session, change, token.sid, True)
    except ApiError as e:
        if e.code not in ("unauthenticated", "conflict"):
            raise
        raise Refusal("oidc_expired", "session_changed", uid) from None
    return cookie


# ---- back-channel logout (P6, §3.7) -----------------------------------------------------------

def _logout_answer(status: int, retry_after: int | None = None) -> Response:
    """No body: the caller learns only whether it worked (nothing that helps a guesser)."""
    headers = {"Cache-Control": "no-store"}
    if retry_after is not None:
        headers["Retry-After"] = str(retry_after)
    return Response(status_code=status, headers=headers)


def logout_failed(guard: login.LoginGuard) -> Response:
    """AFClaude itself failed (logged by the route): the provider gets "not done", the owner an alert."""
    if guard.alert_due("oidc logout error", login._now()):
        login.send_alert("A sign-out from your sign-in provider failed",
                         "AFClaude could not handle a back-channel logout because of an error of its own (see the "
                         "dashboard's log). The sessions it was about may still be signed in.")
    return _logout_answer(400)


async def _logout_token(request: Request) -> str | None:
    """The `logout_token` of a form post, or None when the request isn't one, or too large."""
    if request.headers.get("content-type", "").partition(";")[0].strip().lower() != "application/x-www-form-urlencoded":
        return None
    try:
        body = await read_body(request, LOGOUT_BODY_MAX)
        items = parse_qsl(body.decode("ascii"), strict_parsing=True, max_num_fields=LOGOUT_FIELDS_MAX)
    except (ApiError, ValueError):          # too large; not ASCII or not a form (ValueError)
        return None
    tokens = [v for k, v in items if k == "logout_token"]
    return tokens[0] if len(tokens) == 1 else None


async def backchannel_logout(service: OidcService, db_path: str | None, guard: login.LoginGuard,
                             request: Request) -> Response:
    """POST /auth/oidc/backchannel-logout: the provider, server to server, says that a session or a person signed
    out there. No cookie and no CSRF token: the signed token is the whole proof. 200 done, 400 not done, 429 slow
    down. Anyone can call this, so a refusal is only logged (never the token): no audit row, nothing counted against
    the address's sign-in tries, and no key fetch beyond oidc.JwksCache's own limit and LOGOUT_PAUSE_S."""
    def look(conn: sqlite3.Connection) -> tuple[Config, str]:
        return read_config(conn), login.client_key(conn, request)
    config, address = await login._db(db_path, look)
    now = login._now()
    wait = service.logout_wait(address, now)
    if wait:
        return _logout_answer(429, int(wait) + 1)

    def refused(why: object) -> Response:
        log.warning("back-channel logout refused: %s", why)
        return _logout_answer(400)
    if not (config.enabled and config.backchannel_logout):
        return refused("switched off")
    token = await _logout_token(request)
    if token is None:
        return refused("no readable logout_token form")
    if now < service.logout_paused_until:
        return refused("the provider failed a moment ago")

    def verify() -> oidc.LogoutToken:
        meta, keys = service.provider(config.issuer)
        return oidc.validate_logout_token(token, keys=keys, meta=meta, client_id=config.client_id, now=now)

    try:
        out = await service.call(verify, service.logout_slots)
    except SlotsBusy as e:          # a flood, or calls still hanging: no pause and no alert of its own
        return refused(e)
    except oidc.OidcError as e:
        if e.code not in _TOKEN_CODES:
            service.logout_paused_until = now + LOGOUT_PAUSE_S
            if guard.alert_due("oidc provider", now):
                login.send_alert("The dashboard's sign-in provider doesn't answer",
                                 "A request to sign someone out, sent as your sign-in provider would, could not be "
                                 "checked because the provider didn't give its keys. If it was a real one, that "
                                 "person may still be signed in to AFClaude.")
        elif e.code == "logout_claims" and guard.alert_due("oidc logout", now):
            # a logout token for AFClaude under the provider's signature: its real sign-outs may be failing. Anything
            # else it signed (logout_foreign) is only logged: each of its users holds such tokens
            login.send_alert("A sign-out from your sign-in provider was refused",
                             "Your sign-in provider signed a back-channel logout that AFClaude refused (the "
                             "dashboard's log says why). The sessions it was about may still be signed in.")
        return refused(e)

    def write(conn: sqlite3.Connection) -> dict[str, Any]:
        done: dict[str, Any] = actions.perform(
            conn, "auth.oidc_backchannel_logout",
            {"issuer": out.issuer, "jti": out.jti, "subject": out.sub, "sid": out.sid,
             "issued_at": out.iat}, actor="login", via="dashboard")
        return done
    try:
        done = await login._db(db_path, write)
    except store.InvalidTransition as e:        # used before, or switched off or changed meanwhile
        return refused(e)
    log.info("back-channel logout: %d session(s) ended", len(done["ended"]))
    return _logout_answer(200)
