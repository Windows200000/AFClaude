"""The client of POST /api/v1/machines/register (phase 6a S10): another computer, a checkout but no database,
spends a one-time code and gets its machine token. Stdlib only. `tasks.py machine register <URL> <code>` uses it
and writes the token file.

https only (plain http to localhost); no redirect is followed (http.client), a certificate error is an error, no
proxy from the environment, and the whole answer has TIMEOUT_S. The token and the code are in no error message.
mcp_command() is the line that adds the MCP server to Claude Code, without the token in it. connect_script.py
packs this file into the one the dashboard serves.
"""
from __future__ import annotations

import http.client
import ipaddress
import json
import re
import shlex
import socket
import ssl
import threading
from dataclasses import dataclass
from urllib.parse import urlsplit

import roles

PATH = "/api/v1/machines/register"
TIMEOUT_S = 30.0
ANSWER_MAX = 64 * 1024
LABEL_MAX = 128
LOCAL_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})
_HOST_RE = re.compile(r"[a-z0-9._-]+")
_HOSTNAME_RE = re.compile(r"[A-Za-z0-9._-]{1,128}")      # as api_types.MachineRegisterRequest.hostname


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
    if ":" in host:
        try:
            ipaddress.IPv6Address(host.replace("%", "x"))        # no zone: it names an interface of this computer
        except ValueError:
            raise RegisterError("the address must be https://host[:port]") from None
    elif not _HOST_RE.fullmatch(host):      # Python and browsers map some international names to different ones
        raise RegisterError("the host in the address may have only ASCII letters, digits, dots and dashes (write an "
                            "international name in its xn-- form)")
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
         "`afclaude machine code`, with `--user <id>` again if this code re-issued a machine's token); if a new "
         "machine was registered for this attempt, remove it there: `afclaude machine list`, then "
         "`afclaude machine revoke <id>`")


def register(server: Server, code: str, hostname: str, timeout: float = TIMEOUT_S) -> Registered:
    """timeout: for connecting, and then for the whole exchange (a server that trickles its answer included)."""
    if not _HOSTNAME_RE.fullmatch(hostname):
        raise RegisterError(f"this computer's host name can't be registered (letters, digits, dots, dashes and "
                            f"underscores only): change it first; {_UNUSED}")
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
        except (OSError, UnicodeError) as e:      # UnicodeError: a name DNS can't have
            raise RegisterError(f"can't connect to {server.origin} ({e}): {_UNUSED}") from e
        # shut down below TLS, from the timer's thread: the read ends at once, with an error or a cut-off answer
        deadline = threading.Timer(timeout, _cut, (conn.sock,))
        deadline.daemon = True
        deadline.start()
        try:
            conn.request("POST", PATH, json.dumps({"code": code, "hostname": hostname}).encode(),
                         {"Host": server.netloc, "Origin": server.origin, "Content-Type": "application/json"})
            response = conn.getresponse()
            status, raw = response.status, response.read(ANSWER_MAX)
        except (OSError, http.client.HTTPException) as e:
            raise RegisterError(f"no answer from {server.origin} ({type(e).__name__}): {_LOST}") from e
        finally:
            deadline.cancel()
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


def _cut(sock: socket.socket) -> None:
    try:
        socket.socket.shutdown(sock, socket.SHUT_RDWR)
    except OSError:          # closed meanwhile: the exchange is over
        pass


def _message(raw: bytes) -> str:
    """The server's error sentence, printable characters only (it goes to a terminal)."""
    try:
        text = str(json.loads(raw)["error"]["message"])
    except (ValueError, KeyError, TypeError, RecursionError):
        return "no error message"
    return "".join(c for c in text if c.isprintable())[:300]


def _registered(raw: bytes) -> Registered:
    try:
        d = json.loads(raw)
        token_id, secret = roles.parse_token(d["token"])
        if d["token"] != roles.format_token(token_id, secret):       # parse_token allows white space around it
            raise ValueError
        return Registered(d["token"], int(d["token_id"]), int(d["user_id"]),
                          "".join(c for c in str(d["label"]) if c.isprintable())[:LABEL_MAX], bool(d["reissued"]))
    except (ValueError, KeyError, TypeError, OverflowError, RecursionError):    # no `from`: a parse error could quote the answer, and the token in it
        raise RegisterError(f"the answer is not a registration (is this the AFClaude dashboard?): {_LOST}") from None


_HEADERS = ('import json,socket,sys; print(json.dumps({"Authorization": "Bearer " + json.load(open(sys.argv[1]))["token"], '
            '"X-AFClaude-Hostname": socket.gethostname()}))')


def mcp_config(server: Server, token_file: str) -> str:
    """The MCP server's entry for `claude mcp add-json`: Claude Code's `headersHelper` reads the token file at each
    connection, so the token is in no argument list and no Claude config, a re-issued token needs no new line, and a
    cloned computer sends its own name (D-198's alert)."""
    helper = f"python3 -c {shlex.quote(_HEADERS)} {shlex.quote(token_file)}"
    config = {"type": "http", "url": f"{server.origin}/mcp", "headersHelper": helper}
    return json.dumps(config)


def mcp_command(server: Server, token_file: str) -> str:
    """The shell line that adds the MCP server, without the token in it (mcp_config)."""
    return f"claude mcp add-json --scope user afclaude {shlex.quote(mcp_config(server, token_file))}"
