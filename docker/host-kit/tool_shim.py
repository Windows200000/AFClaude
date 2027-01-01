#!/usr/bin/env python3
"""`docker` and `systemd-run` as a tool command of an AFClaude session finds them (D-659, D-663, D-667;
docs/memory_protection_plan.md, stage 5). What these two start runs under a daemon, outside the session: neither the hard
limit of session_limit.sh nor the memory guard's marks reach it. So session_limit.sh puts the kit's folder in front of PATH,
where this file lies under both names, and the limit goes in here, in scripts and Makefiles as well.

docker        The real docker runs with DOCKER_HOST at a private socket of this very call; a small process beside it hands
              every request on to the real daemon and changes one kind only, "create a container" (run, create, compose, the
              container builder of buildx, the old image builder): memory at most the hard limit of a tool command, no swap
              on top, at most PIDS processes, an early victim for the kernel. What asks for less keeps it; what asks for
              more gets the limit and a warning. The container's id is written to <share>/afclaude/containers/, the proof for
              the memory guard that a session started it; without that note the container is removed again. The commands
              themselves are never read, so none can be misread: a request that can't be judged is refused.
              Image builds (BuildKit) have no such request: the guard counts their steps to the `docker build` that runs them.
              Commands that create nothing (DIRECT) and daemons on another host go straight to the real docker.
systemd-run   The unit gets the shell's own hard limits (-p LimitDATA ...), by which the guard knows it as a session's; a
              --scope needs nothing, it is a child of the shell.

Not covered: the program by its full path, a cleared PATH, a library that talks to docker's socket itself.
AFClaude's own containers (OWN) are left as they are; tools/deploy.py does not come through here at all.
Outside a limited shell (no hard RLIMIT_DATA) both are the plain programs. Exit code 125: refused, nothing was started.
Python 3.9, standard library only.
"""
from __future__ import annotations

import ctypes
import json
import os
import re
import resource
import shutil
import signal
import socket
import subprocess
import sys
import tempfile
import threading
from typing import Any, Dict, List, NoReturn, Optional, Sequence, Tuple
from urllib.parse import parse_qs, parse_qsl, urlencode, urlsplit

KIT_DIR = os.path.dirname(os.path.realpath(__file__))
NOTES = os.path.join(os.path.dirname(os.path.dirname(KIT_DIR)), "containers")      # <share>/afclaude: no container writes there
MB = 1024 ** 2
PIDS = 2048
OOM_SCORE = 500
REFUSED = 125                # docker's own code for "docker itself failed"
HEAD_MAX = 256 * 1024
BODY_MAX = 16 * MB
PR_SET_PDEATHSIG = 1
NOTES_KEPT = 200             # above this the notes of containers that are gone are removed

DIRECT = ("attach", "cp", "diff", "events", "exec", "export", "history", "images", "info", "inspect", "kill", "logs", "pause", "port",
          "ps", "rename", "rm", "rmi", "stats", "stop", "tag", "top", "unpause", "version", "wait")
OWN = ("afclaude", "afclaude-runner", "afclaude-mcp", "afclaude-web", "afclaude-quickview")
GLOBAL_VALUE = ("--config", "-c", "--context", "-H", "--host", "-l", "--log-level", "--tlscacert", "--tlscert", "--tlskey")
GLOBAL_PLAIN = ("-D", "--debug", "--tls", "--tlsverify", "-v", "--version", "-h", "--help")

RUN_VALUE = ("-H", "--host", "-M", "--machine", "--unit", "-u", "-p", "--property", "--description", "--slice", "--service-type", "--uid",
             "--gid", "--nice", "-E", "--setenv", "--path-property", "--socket-property", "--on-active", "--on-boot", "--on-startup",
             "--on-unit-active", "--on-unit-inactive", "--on-calendar", "--timer-property", "--working-directory")
RUN_PLAIN = ("-h", "--help", "--version", "--no-ask-password", "--user", "--system", "--scope", "--no-block", "-r", "--remain-after-exit",
             "--wait", "--send-sighup", "-t", "--pty", "-P", "--pipe", "-q", "--quiet", "-G", "--collect", "-d", "--same-dir", "-S", "--shell")

CREATE = re.compile(r"^(/v[0-9.]+)?/containers/create$")
OLD_BUILD = re.compile(r"^(/v[0-9.]+)?/build$")
SWARM = re.compile(r"^(/v[0-9.]+)?/services/(create|[^/]+/update)$")


class Refuse(Exception):
    """Why the command is not run, in one line."""


def limit_bytes() -> int:
    """What one tool command may use: the hard limit session_limit.sh has set; 0: this is no limited shell."""
    hard = resource.getrlimit(resource.RLIMIT_DATA)[1]
    return 0 if hard == resource.RLIM_INFINITY else hard


def real(name: str) -> str:
    """The program itself: the first on PATH that is not the kit's."""
    path = os.pathsep.join(d for d in os.environ.get("PATH", os.defpath).split(os.pathsep) if d and os.path.realpath(d) != KIT_DIR)
    found = shutil.which(name, path=path)
    if found is None:
        print(f"{name}: command not found", file=sys.stderr)
        sys.exit(127)
    return found


def split_options(args: Sequence[str], value: Sequence[str], plain: Sequence[str]) -> Tuple[List[Tuple[str, Optional[str]]], List[str]]:
    """(the options before the command with their values, the command and all after it); Refuse for an unknown option."""
    options: List[Tuple[str, Optional[str]]] = []
    rest = list(args)
    while rest and rest[0].startswith("-") and rest[0] != "-":
        word = rest.pop(0)
        if word == "--":
            break
        name, eq, given = word.partition("=")
        short = word[:2]
        if name in value:
            if not eq and not rest:
                raise Refuse(f"{word} has no value")
            options.append((name, given if eq else rest.pop(0)))
        elif name in plain:
            options.append((name, given if eq else None))
        elif not word.startswith("--") and short in value:            # -Htcp://..., -pX=Y
            options.append((short, word[2:]))
        elif not word.startswith("--") and short in plain:            # -tq
            options.append((short, None))
            rest.insert(0, "-" + word[2:])
        else:
            raise Refuse(f"the option {word} is not known here, so its memory limit can't be set")
    return options, rest


# --- systemd-run ---

def systemd_run(args: List[str], limit: int) -> List[str]:
    """The arguments for the real one."""
    options, _ = split_options(args, RUN_VALUE, RUN_PLAIN)
    names = [n for n, _ in options]
    if not limit or "--scope" in names or any(n in names for n in ("-H", "--host", "-h", "--help", "--version")):
        return args
    for name, value in options:
        if name in ("-p", "--property") and (value or "").split("=")[0] in ("LimitDATA", "LimitCORE", "OOMScoreAdjust"):
            raise Refuse(f"the property {value} is AFClaude's to set")
    return ["-p", f"LimitDATA={limit}", "-p", "LimitCORE=0", "-p", "OOMScoreAdjust=900", *args]


# --- docker: where the daemon is ---

def endpoint(docker: str, options: Sequence[Tuple[str, Optional[str]]]) -> str:
    """The daemon's address, as docker itself chooses it: -H, --context, DOCKER_HOST, DOCKER_CONTEXT, the saved context."""
    given = dict(options)
    host = given.get("-H") or given.get("--host")
    context = given.get("-c") or given.get("--context")
    if host:
        return host
    if not context and os.environ.get("DOCKER_HOST"):
        return os.environ["DOCKER_HOST"]
    folder = given.get("--config") or os.environ.get("DOCKER_CONFIG") or os.path.expanduser("~/.docker")
    if not context:
        context = os.environ.get("DOCKER_CONTEXT")
    if not context:
        try:
            with open(os.path.join(folder, "config.json"), encoding="utf-8") as fh:
                context = json.load(fh).get("currentContext")
        except FileNotFoundError:
            pass
        except (OSError, ValueError, AttributeError) as err:
            raise Refuse(f"docker's config.json can't be read: {err}")
    if not context or context == "default":
        return "unix:///var/run/docker.sock"
    r = subprocess.run([docker, "--config", folder, "context", "inspect", "--format", "{{.Endpoints.docker.Host}}", context],
                       capture_output=True, text=True, timeout=20)
    if r.returncode != 0 or not r.stdout.strip():
        raise Refuse(f"docker's context {context} can't be read: {r.stderr.strip()[:200]}")
    return r.stdout.strip()


def is_local(address: str) -> bool:
    """This host's daemon behind a unix socket: yes; another host's: no; anything between can't be judged."""
    if address.startswith("unix://"):
        return True
    host = urlsplit(address if "://" in address else "tcp://" + address).hostname or ""
    if host in ("", "localhost", "0.0.0.0", "::1", "::") or host.startswith("127.") or host == socket.gethostname():  # public-check: allow (loopback)
        raise Refuse(f"docker's daemon at {address} may be on this host: use its unix socket, so that a memory limit can be set")
    return False


# --- docker: the requests ---

def cap_container(body: Dict[str, Any], limit: int) -> List[str]:
    """Put the limits into a "create a container" request; -> what was made smaller."""
    host = body.get("HostConfig")
    if host is None:
        host = body["HostConfig"] = {}
    if not isinstance(host, dict):
        raise ValueError("HostConfig is no object")
    said = []
    memory = host.get("Memory") or 0
    if type(memory) is not int or memory < 0:
        raise ValueError(f"Memory is {memory!r}")
    if memory == 0 or memory > limit:
        if memory:
            said.append(f"AFClaude: memory limit set to {limit // MB} MB instead of {memory // MB} MB")
        memory = limit
    host["Memory"] = memory
    swap = host.get("MemorySwap") or 0
    host["MemorySwap"] = min(swap, limit) if type(swap) is int and swap >= memory else memory
    if (host.get("MemoryReservation") or 0) > memory:
        host["MemoryReservation"] = memory
    host["OomKillDisable"] = None
    if not host.get("OomScoreAdj"):
        host["OomScoreAdj"] = OOM_SCORE
    pids = host.get("PidsLimit") or 0
    host["PidsLimit"] = pids if 0 < pids <= PIDS else PIDS
    return said


def is_own(query: str, body: Dict[str, Any]) -> bool:
    """One of AFClaude's own containers, with a limit of its own (docker/compose*.yml). Compose makes the new one of a pair as
    <12 digits of the old one's id>_<name> and renames it."""
    host = body.get("HostConfig")
    name = re.sub("^[0-9a-f]{12}_", "", parse_qs(query).get("name", [""])[0])
    return name in OWN and isinstance(host, dict) and bool(host.get("Memory"))


def cap_build(target: str, limit: int) -> str:
    """The old image builder takes its limit in the address."""
    parts = urlsplit(target)
    query = parse_qsl(parts.query, keep_blank_values=True)
    given = dict(query).get("memory", "")
    memory = str(int(given) if given.isdigit() and 0 < int(given) <= limit else limit)
    query = [(k, v) for k, v in query if k not in ("memory", "memswap")] + [("memory", memory), ("memswap", memory)]
    return f"{parts.path}?{urlencode(query)}"


def recv_head(sock: socket.socket) -> bytes:
    """All that has come up to the end of the first request's head (and maybe some of its body); b"" when nothing came."""
    data = b""
    while b"\r\n\r\n" not in data:
        part = sock.recv(65536)
        if not part:
            return b""
        data += part
        if len(data) > HEAD_MAX:
            raise ValueError("the request's head is too long")
    return data


def read_body(sock: socket.socket, headers: Dict[str, str], data: bytes) -> bytes:
    """The whole body, `data` being its beginning."""
    def more() -> bytes:
        part = sock.recv(65536)
        if not part:
            raise ValueError("the request ended early")
        return part

    if "chunked" in headers.get("transfer-encoding", "").lower():
        body = b""
        while True:
            while b"\r\n" not in data:
                data += more()
            size_text, data = data.split(b"\r\n", 1)
            size = int(size_text.split(b";")[0], 16)
            if size < 0 or len(body) + size > BODY_MAX:
                raise ValueError("the request is too long")
            while len(data) < size + 2:
                data += more()
            if size == 0:
                return body
            body, data = body + data[:size], data[size + 2:]
    length = int(headers.get("content-length", "0"))
    if length > BODY_MAX:
        raise ValueError("the request is too long")
    while len(data) < length:
        data += more()
    return data[:length]


def answer(sock: socket.socket, code: int, text: str) -> None:
    body = json.dumps({"message": text}).encode()
    sock.sendall(b"HTTP/1.1 %d Refused\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % (code, len(body)) + body)


def pump(source: socket.socket, sink: socket.socket) -> None:
    """One direction, until its end; the end is handed on too (stdin of an attached container)."""
    try:
        while True:
            data = source.recv(65536)
            if not data:
                break
            sink.sendall(data)
    except OSError:
        pass
    try:
        sink.shutdown(socket.SHUT_WR)
    except OSError:
        pass


def ask(upstream: str, method: str, target: str, headers: Sequence[Tuple[str, str]] = (), body: bytes = b"") -> Tuple[int, bytes, bytes]:
    """One request of our own: (status, the answer as it came, its body)."""
    with socket.socket(socket.AF_UNIX) as sock:
        sock.connect(upstream)
        lines = [f"{method} {target} HTTP/1.1", *(f"{k}: {v}" for k, v in headers), "Connection: close", f"Content-Length: {len(body)}"]
        if not any(k.lower() == "host" for k, _ in headers):
            lines.append("Host: docker")
        sock.sendall("\r\n".join(lines).encode("latin-1") + b"\r\n\r\n" + body)
        raw = b""
        while True:
            part = sock.recv(65536)
            if not part:
                break
            raw += part
    head, _, rest = raw.partition(b"\r\n\r\n")
    if b"transfer-encoding: chunked" in head.lower():
        plain, left = b"", rest
        while left:
            size_text, _, left = left.partition(b"\r\n")
            size = int(size_text.split(b";")[0] or b"0", 16)
            plain, left = plain + left[:size], left[size + 2:]
            if size == 0:
                break
        rest = plain
    return int(head.split(b" ", 2)[1]), raw, rest


def note(container: str, upstream: str) -> None:
    """The proof for the guard: this id was started by a session. The file is there before the container runs."""
    if not re.match(r"^[0-9a-f]{64}$", container):
        raise ValueError(f"not a container id: {container[:80]!r}")
    os.makedirs(NOTES, mode=0o700, exist_ok=True)
    names = os.listdir(NOTES)
    if len(names) >= NOTES_KEPT:
        for old in names:
            if ask(upstream, "GET", f"/containers/{old}/json")[0] == 404:
                os.unlink(os.path.join(NOTES, old))
    claude = os.environ.get("CLAUDE_PID", "")
    start = 0
    if claude.isdigit():
        with open(f"/proc/{claude}/stat", encoding="utf-8", errors="replace") as fh:
            start = int(fh.read().rpartition(")")[2].split()[19])
    doc = {"session": int(claude) if start else 0, "start": start, "socket": upstream}
    path = os.path.join(NOTES, container)
    with open(path + ".new", "w", encoding="ascii") as fh:
        json.dump(doc, fh)
    os.replace(path + ".new", path)


def create(client: socket.socket, upstream: str, target: str, headers: List[Tuple[str, str]], body: Dict[str, Any], limit: int) -> None:
    said = cap_container(body, limit)
    skip = ("content-length", "transfer-encoding", "connection", "expect")
    status, raw, plain = ask(upstream, "POST", target, [(k, v) for k, v in headers if k.lower() not in skip], json.dumps(body).encode())
    if status != 201:
        client.sendall(raw)
        return
    made = json.loads(plain)
    try:
        note(str(made["Id"]), upstream)
    except Exception:
        ask(upstream, "DELETE", f"/containers/{made['Id']}?force=1")
        raise
    made["Warnings"] = [*(made.get("Warnings") or []), *said]
    out = json.dumps(made).encode()
    client.sendall(b"HTTP/1.1 201 Created\r\nContent-Type: application/json\r\nConnection: close\r\nContent-Length: %d\r\n\r\n" % len(out) + out)


def serve(client: socket.socket, upstream: str, limit: int) -> None:
    """One connection: its first request is looked at, and it gets no second one (Connection: close); one that turns into a
    stream of its own (attach, exec, BuildKit) is handed on as it is."""
    with client:
        try:
            data = recv_head(client)
            if not data:
                return
            head, _, rest = data.partition(b"\r\n\r\n")
            lines = head.decode("latin-1").split("\r\n")
            method, target, version = lines[0].split(" ")
            headers = [(k.strip(), v.strip()) for k, _, v in (line.partition(":") for line in lines[1:])]
            by_name = {k.lower(): v for k, v in headers}
            path = re.sub("/+", "/", urlsplit(target).path)
            if method == "POST" and SWARM.match(path):
                raise ValueError("a swarm service would run without a memory limit; use docker run or docker compose")
            if method == "POST" and CREATE.match(path):
                body = json.loads(read_body(client, by_name, rest))
                if not isinstance(body, dict):
                    raise ValueError("the request is no object")
                if not is_own(urlsplit(target).query, body):
                    create(client, upstream, target, headers, body, limit)
                    return
                rest = json.dumps(body).encode()
                headers = [(k, v) for k, v in headers if k.lower() not in ("content-length", "transfer-encoding", "expect")]
                headers.append(("Content-Length", str(len(rest))))
            if method == "POST" and OLD_BUILD.match(path):
                target = cap_build(target, limit)
            if "upgrade" not in by_name:
                headers = [(k, v) for k, v in headers if k.lower() != "connection"] + [("Connection", "close")]
            with socket.socket(socket.AF_UNIX) as daemon:
                daemon.connect(upstream)
                daemon.sendall("\r\n".join([f"{method} {target} {version}", *(f"{k}: {v}" for k, v in headers)]).encode("latin-1")
                               + b"\r\n\r\n" + rest)
                back = threading.Thread(target=pump, args=(daemon, client), daemon=True)
                there = threading.Thread(target=pump, args=(client, daemon), daemon=True)
                back.start()
                there.start()
                back.join()      # the daemon has said all: what the client may still send is of no use
        except Exception as err:
            try:
                answer(client, 500, f"AFClaude's memory limit for docker: {type(err).__name__}: {err}"[:500])
            except OSError:
                pass


def proxy(listener: socket.socket, folder: str, upstream: str, limit: int, parent: int) -> NoReturn:
    """The process beside docker: ends with it (its parent), and holds none of its pipes."""
    def end(_sig: int, _frame: object) -> None:
        shutil.rmtree(folder, ignore_errors=True)
        os._exit(0)

    for sig in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP, signal.SIGQUIT, signal.SIGTSTP):
        signal.signal(sig, signal.SIG_IGN)       # meant for docker, which still needs its daemon to end well
    signal.signal(signal.SIGUSR1, end)
    ctypes.CDLL(None).prctl(PR_SET_PDEATHSIG, signal.SIGUSR1, 0, 0, 0)
    null = os.open(os.devnull, os.O_RDWR)
    for fd in range(3):
        os.dup2(null, fd)
    kept = listener.fileno()
    for name in os.listdir("/proc/self/fd"):
        if int(name) > 2 and int(name) != kept:
            try:
                os.close(int(name))
            except OSError:
                pass
    if os.getppid() != parent:
        end(0, None)
    while True:
        client = listener.accept()[0]
        threading.Thread(target=serve, args=(client, upstream, limit), daemon=True).start()


def run_docker(args: List[str], limit: int) -> None:
    docker = real("docker")
    options, command = split_options(args, GLOBAL_VALUE, GLOBAL_PLAIN)
    if not limit or not command or command[0] in DIRECT:
        os.execv(docker, [docker, *args])
    address = endpoint(docker, options)
    if not is_local(address):
        os.execv(docker, [docker, *args])
    base = os.environ.get("XDG_RUNTIME_DIR", "")
    folder = tempfile.mkdtemp(prefix="afclaude-docker-", dir=base if os.path.isdir(base) and os.access(base, os.W_OK) else "/tmp")
    path = os.path.join(folder, "docker.sock")
    listener = socket.socket(socket.AF_UNIX)
    listener.bind(path)
    listener.listen(64)
    me = os.getpid()
    if os.fork() == 0:
        try:
            proxy(listener, folder, address[len("unix://"):], limit, me)
        finally:
            shutil.rmtree(folder, ignore_errors=True)
            os._exit(1)
    listener.close()
    env = {k: v for k, v in os.environ.items() if k != "DOCKER_CONTEXT"}
    env["DOCKER_HOST"] = "unix://" + path
    kept: List[str] = []
    for name, value in options:
        if name not in ("-H", "--host", "-c", "--context"):
            kept += [name] if value is None else [name, value] if name in GLOBAL_VALUE else [f"{name}={value}"]
    os.execve(docker, [docker, *kept, *command], env)


def main(argv: List[str]) -> int:
    name = os.path.basename(argv[0])
    try:
        if name == "docker":
            run_docker(argv[1:], limit_bytes())
        elif name == "systemd-run":
            program = real(name)
            os.execv(program, [program, *systemd_run(argv[1:], limit_bytes())])
        else:
            print("tool_shim: installed as docker and as systemd-run", file=sys.stderr)
            return 2
    except Refuse as err:
        print(f"AFClaude: {name} not run: {err} (D-235)", file=sys.stderr)
    except (OSError, ValueError, subprocess.SubprocessError) as err:
        print(f"AFClaude: {name} not run: its memory limit could not be set: {err} (D-235)", file=sys.stderr)
    return REFUSED


if __name__ == "__main__":
    sys.exit(main(sys.argv))
