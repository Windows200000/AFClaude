"""The API schema (design §4, §8, D-209): every request and response body of /api/v1 as a pydantic
model, declared once here and checked by mypy --strict. `python -m dashboard.codegen` turns them
(through routes.ENDPOINTS) into dashboard/schema.json (OpenAPI 3.1) and the frontend's TS types.

Conventions: every model derives from `Model` (unknown request fields are rejected, §8; instances
are immutable); a model is either a request or a response, never both, so its schema is one;
times are ISO 8601 UTC strings. An endpoint's path and query parameters are one `Params` model;
lists page by `PageParams` (docs/phase6c_plan.md §0, §3.2). HTML in a response is a
`SanitizedHtml`, which only dashboard.markdown.render() makes. Each phase adds the models of the
endpoints it builds."""
from __future__ import annotations

import re
import types
from typing import Annotated, Any, ClassVar, Literal, Union, get_args, get_origin

from pydantic import BaseModel, ConfigDict, Field, JsonValue, RootModel, model_validator

# §8's codes plus the ones every API needs (§8 says "codes such as"; docs/phase6a_plan.md §0).
ErrorCode = Literal[
    "unauthenticated",      # 401: no (valid) session
    "step_up_required",     # 403: a high-impact write without a fresh authentication (auth/stepup/*)
    "forbidden",            # 403: the role doesn't allow it, or a CSRF / Host check failed
    "not_found",            # 404
    "gone",                 # 410: a one-time code that can't be used (machines/register)
    "method_not_allowed",   # 405
    "conflict",             # 409: version mismatch or state conflict; details carry the current row
    "last_way_in",          # 409: the change would leave the account, or every owner, without any way to sign in
    "passkey_limit",        # 409: the account has as many passkeys as it can have
    "validation",           # 400 / 422: malformed or invalid request
    "payload_too_large",    # 413
    "rate_limited",         # 429
    "maintenance",          # 503: writes fenced (restore, rollback)
    "unavailable",          # 503: the database is not usable (§7.8)
    "internal",             # 500: a bug; the detail is in the server log only
]


class Model(BaseModel):
    # json_schema_serialization_defaults_required: a response always carries every field, so the
    # generated TS type marks fields with a default as present (not optional).
    model_config = ConfigDict(extra="forbid", frozen=True, strict=True,
                              json_schema_serialization_defaults_required=True)


class BytesReply(Model):
    """The answer of an endpoint that sends bytes instead of JSON (docs/phase6c_plan.md §3.2): `mime` is the content
    type, one of the class's `media_types`, and at most `max_bytes` leave. It is not part of the JSON schema."""
    media_types: ClassVar[tuple[str, ...]] = ()
    max_bytes: ClassVar[int] = 0
    mime: str
    data: bytes


class FileReply(BytesReply):
    """A BytesReply sent from a file on the disk, in parts where asked (Range), so it has no size cap: `inline`
    is shown in place, else it is a download under `name`."""
    path: str
    name: str
    inline: bool
    data: bytes = b""


class ErrorBody(Model):
    code: ErrorCode
    message: str
    details: dict[str, JsonValue] | None = None


class ErrorResponse(Model):
    """Every error response (any 4xx/5xx) of every endpoint."""
    error: ErrorBody


# `error.details.reason` of the 403s a sign-in or setup screen has to tell apart. `no_session`: the cookie's
# session is missing or expired (call `me` for a new one); `csrf_token`: the token isn't this session's (call
# `me`); `no_second_factor`: the account can't sign in until its sign-in is reset on the server; `sso_only`: only
# the sign-in provider signs in here.
ForbiddenReason = Literal["no_session", "csrf_token", "no_second_factor", "sso_only"]


class ForbiddenDetails(Model):
    """`error.details` of a 403 with a reason."""
    reason: ForbiddenReason


class HealthResponse(Model):
    """GET /api/v1/health (public, no secrets): `db` is "ok" or the kind of the database problem
    (store.health(): missing, read_only, disk_full, corrupt, schema_too_new, ...)."""
    status: Literal["ok", "unavailable"]
    db: str


# 5a's grant levels and the owner (docs/phase5a_plan.md §3.2), lowest first.
Role = Literal["viewer", "editor", "manager", "owner"]


class MeUser(Model):
    id: int
    role: Role | None       # the highest role any grant gives (null = no grant yet)
    name: str               # the sign-in name (without one, the user's label)
    time_zone_set: bool     # false until the person chose a display time zone: the app asks once (D-148)
    time_zone_moves_run_hours: bool     # that choice also sets the run windows' zone (the first owner's, D-446)


class MeResponse(Model):
    """GET /api/v1/me (public): the signed-in user or null, the session's CSRF token (the client keeps
    it in memory only and sends it as X-CSRF-Token on every write) and the display time zone: the
    signed-in person's own, else the run windows'."""
    user: MeUser | None
    csrf_token: str
    time_zone: str


class TimeZoneRequest(Model):
    """POST /api/v1/account/time-zone: the zone to show times in (an IANA name); the first owner's first
    choice is also the run windows' (docs/phase6a_plan.md §S8, D-446)."""
    time_zone: str = Field(max_length=64)


class TimeZoneResponse(Model):
    time_zone: str


# What a sign-in field may hold before anything is hashed (a password is 128 characters after normalizing).
PASSWORD_INPUT_MAX = 512
SecondFactor = Literal["totp", "recovery_code"]


class LoginRequest(Model):
    """POST /api/v1/auth/login (public, with a pre-session's CSRF token)."""
    username: str = Field(max_length=64)
    password: str = Field(max_length=PASSWORD_INPUT_MAX)


class FactorRequest(Model):
    """POST /api/v1/auth/factor: the code after the password."""
    kind: SecondFactor
    code: str = Field(max_length=64)
    remember_device: bool = False       # this browser skips the code for auth_remember_device_days


class LoginResponse(Model):
    """What a sign-in step ends with. `csrf_token` replaces the one before (the session id changed);
    after `signed_in`, `me` says who. Else a second step is owed: one of `second_factors` (auth/factor), or,
    where `second_factor_passkey`, a passkey (auth/passkeys/factor).
    `remember_days`: how long "remember this device" lasts (0: not offered)."""
    signed_in: bool
    csrf_token: str
    second_factors: list[SecondFactor]
    remember_days: int
    second_factor_passkey: bool = False


class LogoutResponse(Model):
    """POST /api/v1/auth/logout: always false."""
    signed_in: bool


class OidcInfoResponse(Model):
    """GET /api/v1/auth/oidc: what the sign-in page needs to offer the provider."""
    enabled: bool
    label: str
    only: bool              # auth_sign_in_ways "sso": the provider is the only way in


class OidcBeginRequest(Model):
    return_to: str = "/"    # a page of the dashboard (actions.OIDC_RETURN_TO)


class OidcBeginResponse(Model):
    url: str                # send the browser here


class OidcGroupEntry(Model):
    """A group of the provider and what its members get: "owner", "all:<level>" (every project) or
    "project:<name>:<manager|editor|viewer>"."""
    group: str
    grant: str


class OidcSettingsResponse(Model):
    """GET /api/v1/auth/oidc/settings (owners). The client secret is never in an answer."""
    enabled: bool
    issuer: str
    client_id: str
    client_secret_set: bool
    label: str
    scopes: str
    groups_claim: str
    group_map: list[OidcGroupEntry]
    backchannel_logout: bool
    backchannel_logout_supported: bool | None   # the provider's discovery says so; None: not known right now
    sign_in_ways: Literal["all", "sso"]
    sso_only_blocked: str | None    # why this session can't switch "sso" on; None: it can
    accounts_without_sso: int       # accounts that sign in now and would have no way in with "sso"
    redirect_uri: str       # to register at the provider
    backchannel_logout_uri: str     # likewise
    docs: dict[str, str]    # field -> what the setting does


class OidcSettingsRequest(Model):
    """Only the fields present are changed; null sets the default again (client_secret: removes it)."""
    enabled: bool | None = None
    issuer: str | None = None
    client_id: str | None = None
    client_secret: str | None = None
    label: str | None = None
    scopes: str | None = None
    groups_claim: str | None = None
    group_map: list[OidcGroupEntry] | None = None
    backchannel_logout: bool | None = None
    sign_in_ways: Literal["all", "sso"] | None = None


class OidcTestRequest(Model):
    """The provider's address as typed on the page; nothing is stored."""
    issuer: str


class OidcTestResponse(Model):
    """Whether AFClaude can use this provider. It can't show that the client secret is right: a sign-in does."""
    ok: bool
    problem: str | None


class AccountSession(Model):
    """A browser signed in as this person."""
    id: int
    label: str              # from its user agent ("Firefox on Linux")
    last_seen_at: str
    current: bool


class AccountDevice(Model):
    """A browser that may skip the code."""
    id: int
    label: str
    added_at: str
    expires_at: str


class AccountProvider(Model):
    """The sign-in provider on one's own account."""
    label: str                  # its name on the sign-in page
    linked: bool                # this account signs in through it
    only: bool                  # only the provider signs in: nothing can be linked or unlinked now


class AccountResponse(Model):
    """GET /api/v1/account: the signed-in person's own sign-in."""
    name: str
    has_password: bool          # False: signs in with passkeys or the provider only, so there is none to change
    app_added_at: str | None    # when the authenticator app was set up
    codes_left: int             # unused recovery codes
    sessions: list[AccountSession]
    devices: list[AccountDevice]
    provider: AccountProvider | None    # null: sign-in through a provider is off


class PasswordChangeRequest(Model):
    """POST /api/v1/account/password."""
    current_password: str = Field(max_length=PASSWORD_INPUT_MAX)
    new_password: str = Field(max_length=PASSWORD_INPUT_MAX)


class AppConfirmRequest(Model):
    """POST /api/v1/account/app/confirm: a code of the new authenticator."""
    code: str = Field(max_length=64)


class RotatedResponse(Model):
    """The session has a new id: `csrf_token` replaces the one before."""
    csrf_token: str


class AppBeginResponse(Model):
    """The new authenticator to add; the old one works until a code of this one is confirmed."""
    provisioning_uri: str
    seed_base32: str
    qr_svg: str             # a data: image


class RecoveryCodesBeginResponse(Model):
    """A new set of recovery codes, only this once. The old ones work until this set is confirmed."""
    recovery_codes: list[str]
    set_id: str             # what the confirmation names


class RecoveryCodesConfirmRequest(Model):
    """POST /api/v1/account/recovery-codes/confirm: the codes of this set are saved."""
    set_id: str = Field(max_length=64)


class RemoveRequest(Model):
    """The session to end or the remembered device to forget, by the account page's id."""
    id: int = Field(ge=1, le=2**53)


class RemovedResponse(Model):
    removed: int


class ApiSchemaResponse(Model):
    """GET /api/v1/schema.json (session): the OpenAPI 3.1 document of this API (codegen.openapi())."""
    openapi: Literal["3.1.0"]
    info: dict[str, JsonValue]
    paths: dict[str, JsonValue]
    components: dict[str, JsonValue]


# --- path and query parameters (docs/phase6c_plan.md §3.2) -------------------------------------

ParamKind = Literal["str", "int", "bool"]
PARAM_NAME_RE = re.compile(r"[a-z][a-z0-9_]{0,63}")
_INT_RE = re.compile(r"-?[0-9]{1,18}")
_BOOLS = {"true": True, "false": False}


def _param_kind(annotation: Any) -> tuple[ParamKind, bool] | None:
    """(kind, optional) of a parameter field's type, None when it is not one a parameter can be:
    str, int, bool, a Literal of strings, or one of them | None."""
    optional = False
    if get_origin(annotation) in (Union, types.UnionType):
        args = [a for a in get_args(annotation) if a is not type(None)]
        if len(args) != 1:
            return None
        annotation, optional = args[0], True
    if get_origin(annotation) is Literal:
        values = get_args(annotation)
        return ("str", optional) if values and all(isinstance(v, str) for v in values) else None
    kinds: dict[Any, ParamKind] = {str: "str", int: "int", bool: "bool"}
    kind = kinds.get(annotation)
    return None if kind is None else (kind, optional)


class Params(Model):
    """An endpoint's path and query parameters, one model per endpoint (`Endpoint.params`): unknown
    keys are refused (extra="forbid") and every field is a str, int, bool, a Literal of strings or
    one of them | None. They arrive as strings, so only here a string is coerced: to an int when it
    is a plain decimal integer, to a bool when it is "true" or "false". Anything else stays a string
    and fails the strict check ("1.5" or "true" for an int, "1" for a bool), so the coercion can't
    weaken the strict models elsewhere."""
    _param_kinds: ClassVar[dict[str, ParamKind]] = {}

    @classmethod
    def __pydantic_init_subclass__(cls, **kwargs: Any) -> None:
        super().__pydantic_init_subclass__(**kwargs)
        kinds: dict[str, ParamKind] = {}
        for name, field in cls.model_fields.items():
            found = _param_kind(field.annotation)
            if found is None or not PARAM_NAME_RE.fullmatch(name) or field.alias not in (None, name):
                raise TypeError(f"{cls.__name__}.{name}: a parameter is a lower_snake_case field of type "
                                "str, int, bool or a Literal of strings (or one of them | None), without an alias")
            kinds[name] = found[0]
        cls._param_kinds = kinds

    @classmethod
    def param_kind(cls, name: str) -> ParamKind | None:
        return cls._param_kinds.get(name)

    @model_validator(mode="before")
    @classmethod
    def _from_strings(cls, data: Any) -> Any:
        if not isinstance(data, dict):
            return data
        out = dict(data)
        for name, value in data.items():
            if not isinstance(value, str):
                continue
            kind = cls._param_kinds.get(name)
            if kind == "int" and _INT_RE.fullmatch(value):
                out[name] = int(value)
            elif kind == "bool" and value in _BOOLS:
                out[name] = _BOOLS[value]
        return out


PAGE_LIMIT_DEFAULT = 50
PAGE_LIMIT_MAX = 200


class PageParams(Params):
    """The paging convention of every long list (docs/phase6c_plan.md §0): newest first, at most
    `limit` rows, and `before` an id cursor (only rows with a smaller id). The response carries
    `next_before`, the cursor of the next page (null: nothing left; routes.page() computes it).
    An endpoint with another cap redeclares `limit` with its own default and `le`."""
    limit: int = Field(default=PAGE_LIMIT_DEFAULT, ge=1, le=PAGE_LIMIT_MAX)
    before: int | None = Field(default=None, ge=1)


# --- HTML -------------------------------------------------------------------------------------

class SanitizedHtml(RootModel[str]):
    """HTML rendered from markdown on the server and allowlist-sanitised (dashboard.markdown.render(),
    docs/phase6c_plan.md §0, design §9.8): the only HTML a response may carry. Validation always
    refuses, so a handler can't pass a plain string where a response field is SanitizedHtml; render()
    is the only place that makes one (model_construct, checked by a test). The schema names it with
    `x-brand`, and the generated TS type is branded, so the frontend's one raw-HTML sink takes
    nothing else. Responses only: never a request field."""
    model_config = ConfigDict(frozen=True, strict=True, json_schema_extra={"x-brand": "SanitizedHtml"})

    @model_validator(mode="before")
    @classmethod
    def _only_from_render(cls, data: Any) -> Any:
        raise ValueError("SanitizedHtml comes only from dashboard.markdown.render()")


# --- rendered documents ------------------------------------------------------------------------

DocTag = Literal["a", "p", "br", "hr", "h1", "h2", "h3", "h4", "h5", "h6", "strong", "em", "s", "code", "pre",
                 "blockquote", "ul", "ol", "li", "table", "thead", "tbody", "tr", "th", "td"]


class DocNode(Model):
    """One element of a rendered document (dashboard.markdown.tree()): the sanitised HTML as data, so the page
    builds its elements one by one and never takes a string as HTML. A string child is text."""
    tag: DocTag
    children: tuple[str | DocNode, ...] = ()
    href: str | None = None             # `a` only: http(s), mailto, or "#doc-<name>" (another document)
    start: int | None = None            # `ol` only: its first number


# ---------------------------------------------------------------- setup links (§3.5, dashboard/registration.py)

LinkKind = Literal["first_owner", "reset"]
# unknown: never made, used, replaced or no longer usable (one answer for all of them)
LinkState = Literal["open", "expired", "unknown"]
TOKEN_INPUT_MAX = 64            # a link's token has 43 characters (dashboard.setup.TOKEN_RE)


class SetupStatusResponse(Model):
    """GET /api/v1/setup/status (public): `done` once a person is an owner. A reset link works either way."""
    status: Literal["open", "done"]


class SetupCheckRequest(Model):
    """POST /api/v1/setup/check: what the page's link is, before it shows a form. Spends nothing."""
    token: str = Field(max_length=TOKEN_INPUT_MAX)


class SetupCheckResponse(Model):
    """`kind`: set unless `unknown`. `username`: the account of an open reset link."""
    state: LinkState
    kind: LinkKind | None
    username: str | None


class SetupBeginRequest(Model):
    """POST /api/v1/setup/begin: the link's token, the sign-in name (a reset link has one already) and the
    password."""
    token: str = Field(max_length=TOKEN_INPUT_MAX)
    username: str | None = Field(default=None, max_length=64)
    password: str = Field(max_length=PASSWORD_INPUT_MAX)


class SetupBeginResponse(Model):
    """The authenticator to add: scan `qr_svg` (a data: image of `provisioning_uri`) or type the seed, then
    send a code to setup/confirm. Nothing is written yet; this lasts 10 minutes."""
    username: str
    kind: LinkKind
    provisioning_uri: str
    seed_base32: str
    qr_svg: str


class SetupConfirmRequest(Model):
    """POST /api/v1/setup/confirm: a code of the new authenticator."""
    code: str = Field(max_length=64)


class SetupConfirmResponse(Model):
    """The account is set up; sign in with it (auth/login). `recovery_codes` are shown this once
    (sent again within ten minutes, the same browser gets the same answer: the first may be lost)."""
    username: str
    recovery_codes: list[str]


class MachineRegisterRequest(Model):
    """POST /api/v1/machines/register: the one-time code of `machine code` and the computer's host name (the one
    its MCP registration will send)."""
    code: str = Field(max_length=64, pattern=r"^[A-Za-z0-9 -]*$")
    hostname: str = Field(min_length=1, max_length=128, pattern=r"^[A-Za-z0-9._-]+$")     # it reaches owners


class MachineRegisterResponse(Model):
    """The machine token, sent this once (only its hash is stored); `label` names the machine user."""
    token: str
    token_id: int
    user_id: int
    label: str
    reissued: bool


# --- passkeys (phase 6b §3.3-§3.5) ---------------------------------------------------------------------------
# The browser's own JSON forms (PublicKeyCredential.toJSON() / parse...OptionsFromJSON), hence camelCase;
# binary fields are base64url without padding.

B64URL = r"^[A-Za-z0-9_-]*={0,2}$"
CredentialId = Annotated[str, Field(min_length=1, max_length=1368, pattern=B64URL)]
Transport = Annotated[str, Field(max_length=32, pattern=r"^[a-z0-9-]+$")]
ClientData = Annotated[str, Field(min_length=1, max_length=8192, pattern=B64URL)]
PasskeyLabel = Annotated[str, Field(min_length=1, max_length=100, pattern=r"^[^\x00-\x1f]+$")]
PasskeyKind = Literal["hardware", "synced"]


class PasskeyAttestation(Model):
    clientDataJSON: ClientData
    attestationObject: str = Field(min_length=1, max_length=60000, pattern=B64URL)
    transports: list[Transport] = Field(default_factory=list, max_length=8)
    authenticatorData: str | None = Field(default=None, max_length=60000)      # sent by browsers, not used
    publicKey: str | None = Field(default=None, max_length=4096)
    publicKeyAlgorithm: int | None = None


class PasskeyCredProps(Model):
    rk: bool | None = None


class PasskeyExtensionResults(Model):
    credProps: PasskeyCredProps | None = None


class RegistrationCredential(Model):
    id: CredentialId
    rawId: CredentialId
    type: Literal["public-key"]
    response: PasskeyAttestation
    clientExtensionResults: PasskeyExtensionResults = PasskeyExtensionResults()
    authenticatorAttachment: str | None = Field(default=None, max_length=32)


class PasskeyAssertion(Model):
    clientDataJSON: ClientData
    authenticatorData: str = Field(min_length=1, max_length=4096, pattern=B64URL)
    signature: str = Field(min_length=1, max_length=2048, pattern=B64URL)
    userHandle: str | None = Field(default=None, max_length=128, pattern=B64URL)


class AssertionCredential(Model):
    id: CredentialId
    rawId: CredentialId
    type: Literal["public-key"]
    response: PasskeyAssertion
    clientExtensionResults: PasskeyExtensionResults = PasskeyExtensionResults()
    authenticatorAttachment: str | None = Field(default=None, max_length=32)


class PasskeyRp(Model):
    id: str
    name: str


class PasskeyUser(Model):
    id: str
    name: str
    displayName: str


class PasskeyParam(Model):
    type: Literal["public-key"]
    alg: int


class PasskeyDescriptor(Model):
    type: Literal["public-key"]
    id: str
    transports: list[str]


class PasskeySelection(Model):
    residentKey: Literal["required"]
    requireResidentKey: bool
    userVerification: Literal["required"]


class PasskeyExtensionsAsked(Model):
    credProps: bool


class CreationOptions(Model):
    rp: PasskeyRp
    user: PasskeyUser
    challenge: str
    pubKeyCredParams: list[PasskeyParam]
    timeout: int
    excludeCredentials: list[PasskeyDescriptor]
    authenticatorSelection: PasskeySelection
    attestation: Literal["direct"]
    extensions: PasskeyExtensionsAsked


class RequestOptions(Model):
    challenge: str
    rpId: str
    timeout: int
    userVerification: Literal["required"]
    allowCredentials: list[PasskeyDescriptor]


class PasskeyRegisterFinishRequest(Model):
    credential: RegistrationCredential
    label: PasskeyLabel | None = None


class PasskeySignInRequest(Model):
    """A signed challenge, as the only way in or as the second step."""
    credential: AssertionCredential
    remember_device: bool = False


class StepUpRequest(Model):
    """POST /api/v1/auth/stepup/factor: prove it's you again with two different factors, for the changes that
    ask for it. Exactly two of password, code (with its kind) and passkey (the answer to
    auth/stepup/passkey/begin); the unused of the first three is null."""
    password: str | None = Field(max_length=PASSWORD_INPUT_MAX)
    kind: SecondFactor | None
    code: str | None = Field(max_length=64)
    passkey: AssertionCredential | None = None


class PasskeyStepUpRequest(Model):
    """POST /api/v1/auth/stepup/passkey/finish: a hardware passkey's answer, which confirms it alone."""
    credential: AssertionCredential


class PasskeyRenameRequest(Model):
    id: int = Field(ge=1, le=2**53)
    label: PasskeyLabel


class PasskeyView(Model):
    id: int
    label: str
    kind: PasskeyKind
    message: str                        # why it counts as it does
    model: str | None                   # the authenticator's model, as the FIDO list names it
    created_at: str
    last_used_at: str | None
    pending_until: str | None           # a synced one not confirmed yet: it is gone after this time
    disabled_at: str | None
    disabled_why: str | None


class PasskeysResponse(Model):
    passkeys: list[PasskeyView]


class PasskeysChangedResponse(Model):
    """The passkeys after one was confirmed or removed. The session id changed with them, so the CSRF token did."""
    csrf_token: str
    passkeys: list[PasskeyView]


class PasskeyRegisteredResponse(Model):
    """`warning` set (a synced passkey): show it and send passkeys/confirm, or the passkey is dropped. The
    session id changed with it, so the CSRF token did."""
    csrf_token: str
    passkey: PasskeyView
    warning: str | None


class SetupPasskeyBeginRequest(Model):
    token: str = Field(max_length=TOKEN_INPUT_MAX)
    username: str | None = Field(default=None, max_length=64)


class SetupPasskeyBeginResponse(Model):
    username: str
    kind: LinkKind
    options: CreationOptions


class SetupPasskeyResponse(Model):
    """`complete`: a hardware passkey, the account is set up and signs in with it. Otherwise (synced) nothing is
    written yet: show `warning`, add the authenticator and send a code to setup/passkey/confirm."""
    username: str
    complete: bool
    warning: str | None = None
    provisioning_uri: str | None = None
    seed_base32: str | None = None
    qr_svg: str | None = None
