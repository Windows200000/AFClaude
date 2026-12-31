"""Passkey ceremonies (phase 6b §3.3-§3.5): registration, sign-in, second step and the setup link's variant,
over python-fido2's Fido2Server (exact origin and RP id from AFCLAUDE_PUBLIC_URL). What a passkey counts as is
decided by dashboard.auth.passkeys, what is stored by dashboard.passkey_store; this module holds the ceremony,
the limits of §3.10 and the answers.

Every finish claims its challenge first (one try per challenge) and only then looks at what the browser sent."""
from __future__ import annotations

import base64
import hmac
import json
import logging
import secrets
import sqlite3
import struct
import threading
import time
from collections.abc import Callable, Mapping
from dataclasses import dataclass, replace
from typing import TYPE_CHECKING, Any, NoReturn, cast
from urllib.parse import urlsplit

import segno
from cryptography import x509
from cryptography.exceptions import UnsupportedAlgorithm
from cryptography.hazmat.primitives.asymmetric import ec
from fido2 import cbor
from fido2.cose import ES256, CoseKey
from fido2.server import Fido2Server
from fido2.webauthn import (AttestedCredentialData, AuthenticationResponse, AuthenticatorData, CollectedClientData,
                            PublicKeyCredentialRpEntity, RegistrationResponse)
from starlette.requests import Request

import actions
import store
from dashboard import account, credentials, login, mds_cache, passkey_store, setup
from dashboard.api_types import (AssertionCredential, CreationOptions, PasskeyDescriptor, PasskeyExtensionsAsked,
                                 PasskeyParam, PasskeyRegisteredResponse, PasskeyRp, PasskeysChangedResponse,
                                 PasskeySelection, PasskeysResponse, PasskeyUser, PasskeyView,
                                 RegistrationCredential, RequestOptions, SetupPasskeyResponse)
from dashboard.auth import factors, mds, passkeys, totp
from dashboard.errors import ApiError
from dashboard.security import client_address

if TYPE_CHECKING:
    from dashboard.routes import HalfLogin, Session, SessionBackend

log = logging.getLogger(__name__)

RP_NAME = "AFClaude"
TIMEOUT_MS = 300_000                    # the challenge lives this long too (actions.CHALLENGE_TTL, §3.5)
ALGORITHMS = (-7, -8, -257)             # ES256, EdDSA, RS256
BEGIN_PER_ADDRESS = 30                  # challenges an address may ask for ...
BEGIN_WINDOW_S = 60.0                   # ... in this time (§3.10): a stranger can't grow the table
BEGIN_ADDRESSES_MAX = 10000             # addresses counted at once
SETUP_PENDING_TTL_S = 600
REPEAT_MISSES = 5                       # wrong codes after which a finished setup stops repeating its answer
# what an assertion for an unknown credential id is checked against, so it costs what a known one costs
_DUMMY_KEY = ES256.from_cryptography_key(     # type: ignore[no-untyped-call]  # fido2 leaves this one unannotated
    ec.generate_private_key(ec.SECP256R1()).public_key())
# what a parser may raise on bytes a client made up
_BAD_INPUT = (ValueError, TypeError, KeyError, IndexError, AttributeError, AssertionError, OverflowError,
              RecursionError, NotImplementedError, struct.error, UnsupportedAlgorithm, x509.InvalidVersion,
              x509.DuplicateExtension, x509.ExtensionNotFound)
FAILED = "the passkey sign-in didn't work: try again, or sign in with name and password"


def _b64(data: bytes) -> str:
    return base64.urlsafe_b64encode(data).decode("ascii").rstrip("=")


def _unb64(text: str) -> bytes:
    try:
        return base64.urlsafe_b64decode(text.rstrip("=") + "=" * (-len(text.rstrip("=")) % 4))
    except ValueError:
        raise ApiError(422, "validation", "a field isn't base64url") from None


@dataclass(frozen=True)
class _Verified:
    """A registration that passed the ceremony, ready to be stored."""
    found: passkeys.Classification
    credential_id: bytes
    public_key: bytes
    transports: tuple[str, ...]


@dataclass(frozen=True)
class SetupPending:
    """A setup with a passkey between its begin and its last step: in memory only, so an abandoned one leaves no
    account behind and the link stays usable."""
    code_hash: str
    link: setup.Link
    username: str
    handle: bytes                       # the WebAuthn user handle the options carried
    challenge: bytes
    expires_at: float
    verified: _Verified | None = None   # a synced passkey waiting for the authenticator app
    label: str | None = None
    seed: bytes = b""
    codes: tuple[str, ...] = ()         # set once written: the answer is repeated if it got lost
    misses: int = 0


class Passkeys:
    """What the web process keeps for the ceremonies."""
    def __init__(self, origin: str, keeper: mds_cache.Keeper | None = None) -> None:
        host = urlsplit(origin).hostname
        if not host:
            raise ValueError("the public URL names no host")
        self.rp_id = host
        self.server = Fido2Server(PublicKeyCredentialRpEntity(name=RP_NAME, id=host),
                                  verify_origin=lambda seen: seen == origin)
        self.keeper = keeper or mds_cache.Keeper()
        self._begins: dict[str, list[float]] = {}
        self._setups: dict[str, SetupPending] = {}
        self._lock = threading.Lock()

    def allow_begin(self, address_key: str, now: float) -> int:
        """0 and counted, or the seconds until this address may ask for another challenge."""
        with self._lock:
            times = [t for t in self._begins.pop(address_key, []) if t > now - BEGIN_WINDOW_S]
            while len(self._begins) >= BEGIN_ADDRESSES_MAX:
                del self._begins[next(iter(self._begins))]      # the one that asked longest ago
            if len(times) >= BEGIN_PER_ADDRESS:
                self._begins[address_key] = times
                return max(1, int(times[0] + BEGIN_WINDOW_S - now) + 1)
            self._begins[address_key] = [*times, now]
            return 0

    def get_setup(self, session_id: str, now: float) -> SetupPending | None:
        with self._lock:
            self._setups = {k: v for k, v in self._setups.items() if v.expires_at > now}
            return self._setups.get(session_id)

    def put_setup(self, session_id: str, pending: SetupPending) -> None:
        with self._lock:
            self._setups[session_id] = pending

    def drop_setup(self, session_id: str) -> None:
        with self._lock:
            self._setups.pop(session_id, None)


async def limit_begin(pk: Passkeys, db_path: str | None, request: Request) -> None:
    address = (await login.address_limits(db_path, request))[0][0]
    wait = pk.allow_begin(address, time.monotonic())
    if wait:
        raise ApiError(429, "rate_limited", "too many tries: wait a minute", {"retry_after_s": wait},
                       {"Retry-After": str(wait)})


def _registration_list(pk: Passkeys, guard: login.LoginGuard, conn: sqlite3.Connection) -> mds.MdsList:
    """The metadata list a registration is checked against, fetched first when there never was one (blocks: call
    it off the event loop). Without a current list no passkey can be added, and the person is told so."""
    found = pk.keeper.ensure(conn)
    if found is None:
        raise ApiError(503, "unavailable", passkeys.MESSAGES["mds_unavailable"])
    if found.registration_stale(store._utcnow()):
        if guard.alert_due("passkey:stale_list", time.monotonic()):
            login.send_alert("The list of security keys is out of date",
                             "Adding a passkey on the dashboard is refused until the FIDO list updates again. "
                             "Check that the server can reach it.")
        raise ApiError(503, "unavailable", passkeys.MESSAGES["mds_out_of_date"])
    return found


def _descriptors(rows: list[store.Row]) -> list[PasskeyDescriptor]:
    return [PasskeyDescriptor(type="public-key", id=_b64(bytes(r["credential_id"])),
                              transports=json.loads(r["transports"])) for r in rows]


def _creation_options(pk: Passkeys, handle: bytes, name: str, challenge: bytes,
                      existing: list[store.Row]) -> CreationOptions:
    return CreationOptions(
        rp=PasskeyRp(id=pk.rp_id, name=RP_NAME), user=PasskeyUser(id=_b64(handle), name=name, displayName=name),
        challenge=_b64(challenge), pubKeyCredParams=[PasskeyParam(type="public-key", alg=a) for a in ALGORITHMS],
        timeout=TIMEOUT_MS, excludeCredentials=_descriptors(existing),
        authenticatorSelection=PasskeySelection(residentKey="required", requireResidentKey=True,
                                                userVerification="required"),
        attestation="direct", extensions=PasskeyExtensionsAsked(credProps=True))


def _request_options(pk: Passkeys, challenge: bytes, rows: list[store.Row]) -> RequestOptions:
    return RequestOptions(challenge=_b64(challenge), rpId=pk.rp_id, timeout=TIMEOUT_MS,
                          userVerification="required", allowCredentials=_descriptors(rows))


def _claim(conn: sqlite3.Connection, session_id: str, purpose: str, user_id: int | None) -> passkey_store.Claimed:
    try:
        return passkey_store.claim_challenge(conn, session_id=session_id, purpose=purpose, user_id=user_id)
    except actions.Conflict:
        raise ApiError(409, "conflict", "that took too long, or was used already: start again") from None


def _state(claimed: passkey_store.Claimed) -> dict[str, str]:
    """fido2's state, rebuilt from the stored challenge."""
    return {"challenge": _b64(claimed.challenge), "user_verification": claimed.uv}


def _own_page(client_data: CollectedClientData) -> None:
    """Refuse an answer made inside another site's page (fido2 checks the origin alone, which is ours there too)."""
    if client_data.cross_origin is not False:
        raise ValueError("made in a cross-origin frame")


def _verify_registration(pk: Passkeys, claimed: passkey_store.Claimed, sent: RegistrationCredential,
                         conn: sqlite3.Connection, mds_list: mds.MdsList | None) -> _Verified:
    try:
        response = RegistrationResponse.from_dict({
            "id": sent.id, "rawId": sent.rawId, "type": sent.type, "clientExtensionResults": {},
            "response": {"clientDataJSON": sent.response.clientDataJSON,
                         "attestationObject": sent.response.attestationObject}})
        _own_page(response.response.client_data)
        auth_data = pk.server.register_complete(_state(claimed), response)
        made = auth_data.credential_data
        if made is None or made.credential_id != response.raw_id:
            raise ValueError("no credential, or another id than the one sent")
        if made.public_key.get(3) not in ALGORITHMS:        # 3: COSE's alg; fido2 doesn't hold it to the options
            raise ValueError("a key of an algorithm that wasn't offered")
        if len(made.credential_id) < actions.CREDENTIAL_ID_MIN:
            raise ValueError("a credential id that is too short")
        public_key = cbor.encode(made.public_key)
        props = sent.clientExtensionResults.credProps
        found = passkeys.classify(response.response.attestation_object, response.response.client_data.hash,
                                  mds_list, now=store._utcnow(), cred_props_rk=None if props is None else props.rk,
                                  credential_known=store.find_passkey(conn, made.credential_id) is not None)
    except _BAD_INPUT as e:             # the client made these bytes up: refused, whatever in them is wrong
        log.warning("a passkey registration didn't verify (%s)", type(e).__name__)
        raise ApiError(422, "validation", "the passkey's answer didn't check out: try again") from None
    if found.kind == "refused":
        raise ApiError(422, "validation", found.message, {"reason": found.reason})
    return _Verified(found, made.credential_id, public_key, tuple(sent.response.transports))


def _unsent(_subject: str, _body: str) -> None:
    """passkey_store's `send` inside a transaction: the alerts wait for _announce."""


def _announce(later: list[dict[str, Any]]) -> None:
    for result in later:
        actions.deliver_alerts(result, login.send_alert)


def _store(conn: sqlite3.Connection, user_id: int, verified: _Verified, label: str | None, *,
           setup_link: bool = False, keep: str | None = None) -> dict[str, Any]:
    """Inside the caller's transaction: _announce the result after its commit."""
    try:
        return passkey_store.register(conn, user_id, verified.found, credential_id=verified.credential_id,
                                      public_key=verified.public_key, transports=verified.transports, label=label,
                                      setup=setup_link, keep=keep, send=_unsent)
    except actions.PasskeyLimit:
        raise _too_many() from None
    except actions.Conflict:
        raise ApiError(409, "conflict", "this passkey is registered already") from None
    except (store.InvalidTransition, actions.Forbidden):        # ValueErrors too, but not about what was sent
        raise
    except ValueError as e:             # a label of spaces, an attestation format's name that is too long
        log.warning("a passkey registration can't be stored: %s", e)
        raise ApiError(422, "validation", "the passkey can't be saved like that: try another name") from None


def _too_many() -> ApiError:
    return ApiError(409, "passkey_limit",
                    f"you have {actions.PASSKEYS_MAX} passkeys, the most an account can have: remove one first")


def _view(row: store.Row) -> PasskeyView:
    return PasskeyView(id=row["id"], label=row["label"], kind=row["kind"], message=passkeys.MESSAGES[row["reason"]],
                       model=row["mds_description"], created_at=row["created_at"],
                       last_used_at=row["last_used_at"], pending_until=row["pending_until"],
                       disabled_at=row["disabled_at"], disabled_why=row["disabled_why"])


def _row_view(conn: sqlite3.Connection, passkey_id: int) -> PasskeyView:
    row = store.get_passkey(conn, passkey_id)
    if row is None:
        raise RuntimeError(f"the passkey {passkey_id} just written is gone")
    return _view(row)


# --- the account page ----------------------------------------------------------------------------------------

async def account_list(db_path: str | None, user_id: int) -> PasskeysResponse:
    rows = await login._db(db_path, lambda conn: store.list_passkeys(conn, user_id))
    return PasskeysResponse(passkeys=[_view(r) for r in rows])


async def register_begin(pk: Passkeys, guard: login.LoginGuard, db_path: str | None, request: Request,
                         session_id: str, user_id: int) -> CreationOptions:
    await limit_begin(pk, db_path, request)

    def work(conn: sqlite3.Connection) -> CreationOptions:
        _registration_list(pk, guard, conn)
        person = store.get_person_login(conn, user_id)
        if person is None:
            raise RuntimeError(f"the signed-in user {user_id} has no sign-in name")
        existing = store.list_passkeys(conn, user_id)
        if len(existing) >= actions.PASSKEYS_MAX:       # before the person touches a key for nothing
            raise _too_many()
        challenge = passkey_store.begin_challenge(conn, session_id=session_id, purpose="register", uv="required",
                                                  user_id=user_id)
        return _creation_options(pk, store.webauthn_handle(conn, user_id), person["username"], challenge, existing)

    return await login._db(db_path, work)


async def _change(sessions: SessionBackend, session: Session,
                  work: Callable[[sqlite3.Connection], dict[str, Any]]) -> tuple[Session, str]:
    """A change of the person's passkeys, `work`, in the transaction that renews this session's id, as a new
    password's (dashboard.account); it signs them out everywhere else. The alerts go out after the commit."""
    done: list[dict[str, Any]] = []

    def change(conn: sqlite3.Connection) -> None:
        done[:] = [work(conn)]          # replaced when the transaction is tried again

    rotated = await account._rotate(sessions, session, change=change)
    _announce(done)
    return rotated


async def register_finish(pk: Passkeys, sessions: SessionBackend, db_path: str | None, session: Session,
                          user_id: int, sent: RegistrationCredential, label: str | None
                          ) -> tuple[PasskeyRegisteredResponse, str]:
    """-> (the stored passkey, with the warning to confirm when it is a synced one, and the new cookie)."""
    def verify(conn: sqlite3.Connection) -> _Verified:
        claimed = _claim(conn, session.id_sha256, "register", user_id)
        return _verify_registration(pk, claimed, sent, conn, pk.keeper.current(conn))

    verified = await login._db(db_path, verify)
    views: list[PasskeyView] = []

    def work(conn: sqlite3.Connection) -> dict[str, Any]:
        out = _store(conn, user_id, verified, label, keep=session.id_sha256)
        views[:] = [_row_view(conn, out["passkey"]["id"])]
        return out

    renewed, cookie = await _change(sessions, session, work)
    return PasskeyRegisteredResponse(csrf_token=renewed.csrf_token, passkey=views[0],
                                     warning=verified.found.warning), cookie


def _mine(work: Callable[[], dict[str, Any]]) -> dict[str, Any]:
    try:
        return work()
    except store.NotFound:
        raise ApiError(404, "not_found", "you have no such passkey") from None


async def _changed_list(sessions: SessionBackend, db_path: str | None, session: Session, user_id: int,
                        work: Callable[[sqlite3.Connection], dict[str, Any]]) -> tuple[PasskeysChangedResponse, str]:
    renewed, cookie = await _change(sessions, session, work)
    listed = await account_list(db_path, user_id)
    return PasskeysChangedResponse(csrf_token=renewed.csrf_token, passkeys=listed.passkeys), cookie


async def confirm(sessions: SessionBackend, db_path: str | None, session: Session, user_id: int,
                  passkey_id: int) -> tuple[PasskeysChangedResponse, str]:
    def work(conn: sqlite3.Connection) -> dict[str, Any]:
        try:
            return _mine(lambda: passkey_store.confirm(conn, user_id, passkey_id, keep=session.id_sha256,
                                                       send=_unsent))
        except actions.Conflict:
            raise ApiError(409, "conflict", "this passkey isn't waiting for a confirmation any more") from None

    return await _changed_list(sessions, db_path, session, user_id, work)


async def rename(db_path: str | None, user_id: int, passkey_id: int, label: str) -> PasskeysResponse:
    if not label.strip():
        raise ApiError(422, "validation", "the name is empty")
    await login._db(db_path, lambda conn: _mine(lambda: passkey_store.rename(conn, user_id, passkey_id, label)))
    return await account_list(db_path, user_id)


async def remove(sessions: SessionBackend, db_path: str | None, session: Session, user_id: int,
                 passkey_id: int) -> tuple[PasskeysChangedResponse, str]:
    def work(conn: sqlite3.Connection) -> dict[str, Any]:
        try:
            return _mine(lambda: passkey_store.remove(conn, user_id, passkey_id, keep=session.id_sha256, send=_unsent))
        except actions.LastWayIn:
            raise ApiError(409, "last_way_in", "this is your only way to sign in: add another one (a password with "
                                               "an authenticator app, or a second security key) first") from None

    return await _changed_list(sessions, db_path, session, user_id, work)


# --- signing in ------------------------------------------------------------------------------------------------

def _assertion(sent: AssertionCredential) -> tuple[bytes, AuthenticationResponse | None]:
    """The credential id, and fido2's form of the answer (None: not readable)."""
    credential_id = _unb64(sent.rawId)
    try:
        response = AuthenticationResponse.from_dict({
            "id": sent.id, "rawId": sent.rawId, "type": sent.type, "clientExtensionResults": {},
            "response": {"clientDataJSON": sent.response.clientDataJSON,
                         "authenticatorData": sent.response.authenticatorData,
                         "signature": sent.response.signature, "userHandle": sent.response.userHandle}})
    except _BAD_INPUT as e:
        log.warning("a passkey answer can't be read (%s)", type(e).__name__)
        return credential_id, None
    return credential_id, response


def _signed(pk: Passkeys, claimed: passkey_store.Claimed, credential_id: bytes,
            response: AuthenticationResponse | None, row: store.Row | None,
            handle: bytes | None, *, handle_required: bool) -> AuthenticatorData | None:
    """fido2's checks (challenge, origin, RP ID, presence, verification, signature) and the user handle.
    -> the authenticator data, None when any of them fails. An unknown credential is checked against a dummy
    key: the same work, and it fails."""
    if response is None:
        return None
    key = _DUMMY_KEY if row is None else CoseKey.parse(
        cast("Mapping[int, Any]", cbor.decode(bytes(row["public_key"]))))
    try:
        _own_page(response.response.client_data)
        pk.server.authenticate_complete(_state(claimed),
                                        [AttestedCredentialData.create(bytes(16), credential_id, key)], response)
        sent = response.response.user_handle
        if sent is None:
            if handle_required:
                return None
        elif handle is None or not hmac.compare_digest(sent, handle):
            return None
        auth_data: AuthenticatorData = response.response.authenticator_data
    except _BAD_INPUT as e:
        log.warning("a passkey answer didn't verify (%s)", type(e).__name__)
        return None
    return None if row is None else auth_data


def _judge(pk: Passkeys, conn: sqlite3.Connection, row: store.Row,
           auth_data: AuthenticatorData) -> passkeys.AssertionCheck:
    """The counter, the backup flags and the model's standing (§3.4), recorded; 401 when they refuse."""
    check = passkeys.check_assertion(passkey_store.stored(row), auth_data, pk.keeper.current(conn),
                                     now=store._utcnow(), max_age_days=mds_cache.max_age_days(conn))
    try:
        passkey_store.assertion_checked(conn, row, check)
    except (actions.Conflict, store.NotFound):      # used, switched off or removed since it was looked at
        # the signature was right, so whoever reads this holds the key: say why
        raise ApiError(401, "unauthenticated", FAILED if check.ok else check.message) from None
    if not check.ok:
        raise ApiError(401, "unauthenticated", check.message)
    return check


def _refuse() -> NoReturn:
    raise ApiError(401, "unauthenticated", FAILED)


async def login_begin(pk: Passkeys, db_path: str | None, request: Request, session_id: str) -> RequestOptions:
    await login.require_way(db_path, "passkey")
    await limit_begin(pk, db_path, request)
    challenge = await login._db(db_path, lambda conn: passkey_store.begin_challenge(
        conn, session_id=session_id, purpose="login", uv="required"))
    return _request_options(pk, challenge, [])


@dataclass(frozen=True)
class _Looked:
    claimed: passkey_store.Claimed
    row: store.Row | None
    handle: bytes | None
    name: str | None
    account: str                # the failure counter's account key
    address: str
    limits: login.Limits
    remembered: bool


async def login_finish(pk: Passkeys, sessions: SessionBackend, guard: login.LoginGuard, db_path: str | None,
                       request: Request, session_id: str, sent: AssertionCredential, remember: bool,
                       device: str | None) -> tuple[login.SignIn, str | None]:
    """The passkey as the first step: a hardware one signs in alone, a synced one (or a hardware one while the
    FIDO list is too old) needs a remembered device or a code."""
    await login.require_way(db_path, "passkey")
    credential_id, response = _assertion(sent)

    def look(conn: sqlite3.Connection) -> _Looked:
        claimed = _claim(conn, session_id, "login", None)
        row = passkey_store.usable(conn, credential_id)
        config = login._config(conn)
        address = client_address(request, config.proxies)
        handle = name = None
        remembered = False
        account = credentials.passkey_key(credential_id)
        if row is not None:
            uid = row["user_id"]
            person = store.get_person_login(conn, uid)
            if person is None:
                raise RuntimeError(f"a usable passkey of user {uid} without a sign-in name")
            handle, name = store.webauthn_handle(conn, uid), person["username"]
            remembered = device is not None and credentials.device_remembered(conn, uid, device)
            if remembered and device is not None:
                account = credentials.device_key(device)
        return _Looked(claimed, row, handle, name, account, address, login._limits(config, account, address),
                       remembered)

    seen = await login._db(db_path, look)
    row = seen.row
    uid: int | None = None if row is None else row["user_id"]
    async with guard.attempt(db_path, seen.limits):
        auth_data = await login._db(db_path, lambda conn: _signed(
            pk, seen.claimed, credential_id, response, row, seen.handle, handle_required=True))
        if auth_data is None or row is None or uid is None:
            await login._db(db_path, lambda conn: guard.failed(conn, seen.limits, seen.name or seen.account,
                                                               seen.address, uid, seen.name))
            _refuse()
        check = await login._db(db_path, lambda conn: _judge(pk, conn, row, auth_data))
    config = await login._db(db_path, login._config)
    passkey_id: int = row["id"]
    first: factors.Factor = "passkey_hw" if check.counts_as == "hardware" else "passkey_synced"
    try:
        if factors.is_complete((first,), remembered_device=seen.remembered):
            session, cookie = await sessions.login(request, uid, (first,), None, passkey_id)
            return login.SignIn(session, (cookie,), (), config.remember_days), None
        owed = await login._db(db_path, lambda conn: login._second_factors(conn, uid))
        others = await login._db(db_path, lambda conn: any(
            r["id"] != passkey_id and r["kind"] == "hardware"
            for r in store.list_passkeys(conn, uid, usable=True)))
        if not owed and not others:
            raise ApiError(403, "forbidden", check.message + " This account has no second sign-in step set up: "
                                             "reset its sign-in on the server")
        session, cookie = await sessions.start_half(request, uid, None, passkey_id)
    except (actions.Conflict, store.NotFound):      # the passkey or the account changed since it was looked at
        _refuse()
    return login.SignIn(session, (cookie,), owed, config.remember_days, others), None


async def factor_begin(pk: Passkeys, db_path: str | None, request: Request, session_id: str,
                       half: HalfLogin) -> RequestOptions:
    await limit_begin(pk, db_path, request)
    await login.half_state(db_path, request, half)
    uid = half.user_id

    def work(conn: sqlite3.Connection) -> RequestOptions:
        rows = [r for r in store.list_passkeys(conn, uid, usable=True) if r["id"] != half.passkey_id]
        if not rows:
            raise ApiError(409, "conflict", "there is no other passkey to use for this step")
        challenge = passkey_store.begin_challenge(conn, session_id=session_id, purpose="factor", uv="required",
                                                  user_id=uid)
        return _request_options(pk, challenge, rows)

    return await login._db(db_path, work)


async def factor_finish(pk: Passkeys, sessions: SessionBackend, guard: login.LoginGuard, db_path: str | None,
                        request: Request, session_id: str, half: HalfLogin, sent: AssertionCredential,
                        remember: bool) -> tuple[login.SignIn, str | None]:
    """A passkey as the second step, after a password or a synced passkey."""
    state = await login.half_state(db_path, request, half)
    uid = half.user_id
    credential_id, response = _assertion(sent)

    def look(conn: sqlite3.Connection) -> tuple[passkey_store.Claimed, store.Row | None, bytes]:
        claimed = _claim(conn, session_id, "factor", uid)
        row = passkey_store.usable(conn, credential_id)
        if row is not None and (row["user_id"] != uid or row["id"] == half.passkey_id):
            row = None                  # someone else's, or the one the first step used
        return claimed, row, store.webauthn_handle(conn, uid)

    claimed, row, handle = await login._db(db_path, look)
    async with guard.attempt(db_path, state.limits):
        auth_data = await login._db(db_path, lambda conn: _signed(
            pk, claimed, credential_id, response, row, handle, handle_required=False))
        if auth_data is None or row is None:
            await login._db(db_path, lambda conn: guard.failed(conn, state.limits, state.name, state.address, uid,
                                                               state.name))
            _refuse()
        check = await login._db(db_path, lambda conn: _judge(pk, conn, row, auth_data))
    first: factors.Factor = "password" if half.password is not None else "passkey_synced"
    second: factors.Factor = "passkey_hw" if check.counts_as == "hardware" else "passkey_synced"
    if not factors.is_complete((first, second)):
        raise ApiError(401, "unauthenticated", "two synced passkeys don't make a sign-in: use a code instead")
    return await login.finish_second(sessions, db_path, request, half, state, second, remember, row["id"])


# --- the setup link --------------------------------------------------------------------------------------------

async def setup_begin(pk: Passkeys, guard: login.LoginGuard, db_path: str | None, request: Request,
                      session: Session, code_hash: str, link: setup.Link, name: str) -> CreationOptions:
    """The link is open and `name` is the account's name (dashboard.registration checked both). Nothing but the
    challenge is written."""
    await limit_begin(pk, db_path, request)
    session_id = session.id_sha256

    def work(conn: sqlite3.Connection) -> tuple[CreationOptions, bytes, bytes]:
        _registration_list(pk, guard, conn)
        uid = link.user_id
        handle = secrets.token_bytes(32) if uid is None else store.webauthn_handle(conn, uid)
        challenge = passkey_store.begin_challenge(conn, session_id=session_id, purpose="setup", uv="required",
                                                  user_id=uid)
        existing = [] if uid is None else store.list_passkeys(conn, uid)
        return _creation_options(pk, handle, name, challenge, existing), handle, challenge

    options, handle, challenge = await login._db(db_path, work)
    pk.put_setup(session_id, SetupPending(code_hash, link, name, handle, challenge,
                                          time.monotonic() + SETUP_PENDING_TTL_S))
    return options


def _pending(pk: Passkeys, session_id: str) -> SetupPending:
    pending = pk.get_setup(session_id, time.monotonic())
    if pending is None:
        raise ApiError(409, "conflict", "this setup has run out: start over")
    return pending


def _write_setup(conn: sqlite3.Connection, pending: SetupPending, verified: _Verified,
                 step: int | None) -> tuple[list[str], list[dict[str, Any]]]:
    """Spend the link and write the account in one transaction. step: the authenticator app's code, for a synced
    passkey. -> (the recovery codes, the results whose alerts are due after the commit)."""
    codes: list[str] = []
    later: list[dict[str, Any]] = []
    with store.transaction(conn):
        link = setup.find_link(conn, pending.code_hash)
        if link.state != "open" or (link.kind, link.user_id) != (pending.link.kind, pending.link.user_id):
            raise ApiError(404, "not_found", "this link isn't valid any more: make a new one")
        login.check_way(conn, "first_owner_link" if link.kind == "first_owner" else "reset_link")

        def act(name: str, **params: object) -> dict[str, Any]:
            result: dict[str, Any] = actions.perform(conn, name, params, actor="setup", via="dashboard")
            return result

        act("setup.claim_code", id=link.id, kind=link.kind, user_id=link.user_id)
        user_id: object = link.user_id
        if link.kind == "first_owner":
            if store.find_person_login(conn, pending.username) is not None:
                raise ApiError(409, "conflict", "that username is taken")
            user_id = act("user.create_person", label=pending.username, username=pending.username,
                          webauthn_handle=pending.handle.hex())["user_id"]
        if not isinstance(user_id, int):
            raise RuntimeError("the setup link names no user")
        out = _store(conn, user_id, verified, pending.label, setup_link=True)
        later.append(out)
        if step is not None:
            passkey_id = out["passkey"]["id"]
            later.append(passkey_store.confirm(conn, user_id, passkey_id, setup=True, send=_unsent))
            codes, sealed_pepper, hashes = credentials.make_recovery_codes(user_id)
            act("auth.set_totp", user_id=user_id, sealed=credentials.seal_seed(user_id, pending.seed), step=step,
                version=0)
            act("auth.set_recovery_codes", user_id=user_id, sealed_pepper=sealed_pepper, hashes=hashes, version=0)
        if link.kind == "first_owner":
            later.append(act("grant.set", user_id=user_id, scope="owner"))      # last: it closes the setup
        store.end_spending_link(conn)
    return codes, later


async def setup_finish(pk: Passkeys, db_path: str | None, session: Session, sent: RegistrationCredential,
                       label: str | None) -> SetupPasskeyResponse:
    session_id = session.id_sha256
    pending = _pending(pk, session_id)

    def work(conn: sqlite3.Connection) -> tuple[_Verified, list[dict[str, Any]] | None]:
        claimed = _claim(conn, session_id, "setup", pending.link.user_id)
        if claimed.challenge != pending.challenge:      # two begins at once: this answer is another account's
            raise ApiError(409, "conflict", "this setup was begun again: start over")
        verified = _verify_registration(pk, claimed, sent, conn, pk.keeper.current(conn))
        if verified.found.counts_alone:
            return verified, _write_setup(conn, replace(pending, label=label), verified, None)[1]
        return verified, None

    verified, written = await login._db(db_path, work)
    if written is not None:
        pk.drop_setup(session_id)
        _announce(written)
        return SetupPasskeyResponse(username=pending.username, complete=True)
    seed = totp.new_seed()
    pk.put_setup(session_id, replace(pending, verified=verified, label=label, seed=seed, codes=(), misses=0,
                                     expires_at=time.monotonic() + SETUP_PENDING_TTL_S))
    uri = totp.provisioning_uri(seed, pending.username)
    return SetupPasskeyResponse(username=pending.username, complete=False, warning=verified.found.warning,
                                provisioning_uri=uri, seed_base32=base64.b32encode(seed).decode("ascii"),
                                qr_svg=segno.make(uri, error="m").svg_data_uri(scale=4))


async def setup_confirm(pk: Passkeys, db_path: str | None, session: Session, code: str) -> tuple[str, list[str]]:
    """The code of the authenticator app that goes with a synced passkey. -> (the name, the recovery codes). As
    in dashboard.registration.confirm, the same pre-session gets the same answer again."""
    session_id = session.id_sha256
    pending = _pending(pk, session_id)
    verified = pending.verified
    if verified is None:
        raise ApiError(409, "conflict", "add the passkey first")
    step = totp.verify(pending.seed, code, login._now(), None)
    if step is None:
        if pending.codes:
            if pending.misses + 1 >= REPEAT_MISSES:
                pk.drop_setup(session_id)
            else:
                pk.put_setup(session_id, replace(pending, misses=pending.misses + 1))
        raise ApiError(422, "validation", "the code is wrong")
    if pending.codes:
        return pending.username, list(pending.codes)
    codes, later = await login._db(db_path, lambda conn: _write_setup(conn, pending, verified, step))
    pk.put_setup(session_id, replace(pending, codes=tuple(codes),
                                     expires_at=time.monotonic() + SETUP_PENDING_TTL_S))
    _announce(later)
    return pending.username, codes
