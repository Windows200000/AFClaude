"""The client of POST /api/v1/machines/register (phase 6a S10): another computer, a checkout but no database,
spends a one-time code and gets its machine token. Stdlib only. `tasks.py machine register <URL> <code>` uses it
and writes the token file.

https only (plain http to localhost); no redirect is followed (http.client), a certificate error is an error, no
proxy from the environment. The token and the code are in no error message.
"""
from __future__ import annotations

import http.client
import json
import ssl
from dataclasses import dataclass
from urllib.parse import urlsplit

import roles

PATH = "/api/v1/machines/register"
TIMEOUT_S = 30.0
ANSWER_MAX = 64 * 1024
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})


class RegisterError(ValueError):
    """The registration did not happen, or its answer is lost: the message says which and what to do."""


@dataclass(frozen=True)
class Server:
    scheme: str
    host: str
    port: int
    netloc: str         # host[:port] without a default port: what the Host header and the Origin carry

    @property
    def origin(self) -> str:
        return f"{self.scheme}://{self.netloc}"


def parse_url(url: str) -> Server:
    parts = urlsplit(url)
    host = (parts.hostname or "").lower()
    if parts.scheme not in ("https", "http") or not host:
        raise RegisterError("the address must be https://host[:port]")
    if parts.path not in ("", "/") or parts.query or parts.fragment or parts.username or parts.password:
        raise RegisterError("the address must be only https://host[:port]")
    if parts.scheme == "http" and host not in LOCAL_HOSTS:
        raise RegisterError("plain http would send the code and the token in the clear: use https (http only for "
                            "localhost, e.g. your own tunnel)")
    default = 443 if parts.scheme == "https" else 80
    port = default if parts.port is None else parts.port
    netloc = f"[{host}]" if ":" in host else host
    return Server(parts.scheme, host, port, netloc if port == default else f"{netloc}:{port}")


@dataclass(frozen=True)
class Registered:
    token: str
    token_id: int
    user_id: int
    label: str
    reissued: bool


_UNUSED = "nothing was registered and the code is not used"
_LOST = ("the answer is lost and the code may be used up. Ask for a new code (on the AFClaude host: "
         "`afclaude machine code`); if a machine was registered for this attempt, remove it there: "
         "`afclaude machine list`, then `afclaude machine revoke <id>`")


def register(server: Server, code: str, hostname: str, timeout: float = TIMEOUT_S) -> Registered:
    conn: http.client.HTTPConnection
    if server.scheme == "https":
        conn = http.client.HTTPSConnection(server.host, server.port, timeout=timeout,
                                           context=ssl.create_default_context())
    else:
        conn = http.client.HTTPConnection(server.host, server.port, timeout=timeout)
    try:
        try:
            conn.connect()
        except ssl.SSLCertVerificationError as e:
            raise RegisterError(f"the server's certificate is not valid ({e.verify_message}): {_UNUSED}") from e
        except OSError as e:
            raise RegisterError(f"can't connect to {server.origin} ({e}): {_UNUSED}") from e
        try:
            conn.request("POST", PATH, json.dumps({"code": code, "hostname": hostname}).encode(),
                         {"Host": server.netloc, "Origin": server.origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            status, raw = response.status, response.read(ANSWER_MAX)
        except (OSError, http.client.HTTPException) as e:
            raise RegisterError(f"no answer from {server.origin} ({type(e).__name__}): {_LOST}") from e
    finally:
        conn.close()
    if status == 200:
        return _registered(raw)
    if 300 <= status < 400:
        raise RegisterError(f"{server.origin} redirects ({status}), which is not followed: give the dashboard's own "
                            f"address; {_UNUSED}")
    if status == 410:
        raise RegisterError("the code can't be used (unknown, already used or expired): ask for a new one (on the "
                            "AFClaude host: `afclaude machine code`)")
    said = _message(raw)
    if status == 429:
        raise RegisterError(f"the server refuses more tries for now ({said}): {_UNUSED}")
    if 400 <= status < 500:
        hint = ". Give the dashboard's public address exactly (AFCLAUDE_PUBLIC_URL there)" if status == 403 else ""
        raise RegisterError(f"the server refused the request ({status}: {said}): {_UNUSED}{hint}")
    raise RegisterError(f"the server failed ({status}: {said}): {_LOST}")


def _message(raw: bytes) -> str:
    """The server's error sentence, printable characters only (it goes to a terminal)."""
    try:
        text = str(json.loads(raw)["error"]["message"])
    except (ValueError, KeyError, TypeError):
        return "no error message"
    return "".join(c for c in text if c.isprintable())[:300]


def _registered(raw: bytes) -> Registered:
    try:
        d = json.loads(raw)
        roles.parse_token(d["token"])
        return Registered(d["token"], int(d["token_id"]), int(d["user_id"]),
                          "".join(c for c in str(d["label"]) if c.isprintable()), bool(d["reissued"]))
    except (ValueError, KeyError, TypeError):    # no `from`: a parse error could quote the answer, and the token in it
        raise RegisterError(f"the answer is not a registration (is this the AFClaude dashboard?): {_LOST}") from None
