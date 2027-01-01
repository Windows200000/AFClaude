#!/usr/bin/env python3
"""docker/host-kit/tool_shim.py (D-659, D-663, D-667): `docker` and `systemd-run` of a session's tool command, run as a session
runs them (session_limit.sh in a real bash), with programs of our own in place of the real ones and a daemon that only answers.
No container, image or unit is made."""
from __future__ import annotations

import json
import os
import resource
import shutil
import socket
import socketserver
import subprocess
import sys
import tempfile
import threading
import time
import unittest
from typing import Any, Dict, List, Tuple
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.join(HERE, "docker", "host-kit"))

import host  # noqa: E402
import tool_shim  # noqa: E402

LIMIT_KB = 400 * 1024 + 659
LIMIT = LIMIT_KB * 1024
ID = "c" * 64

# The docker of these tests: says how it was called; "send" makes the requests of its arguments, as docker's client would.
DOCKER = r"""#!%s
import json, os, socket, sys
args = sys.argv[1:]
if "context" in args and "inspect" in args:
    print("unix://" + os.environ["DAEMON"]); sys.exit(0)
if "send" not in args:
    print(json.dumps({"args": args, "host": os.environ.get("DOCKER_HOST"), "context": os.environ.get("DOCKER_CONTEXT")})); sys.exit(7)
for item in args[args.index("send") + 1:]:
    with socket.socket(socket.AF_UNIX) as s:
        s.connect(os.environ["DOCKER_HOST"][len("unix://"):])
        s.sendall(item.encode("latin-1").decode("unicode_escape").encode("latin-1"))
        if "Upgrade" in item:
            s.shutdown(socket.SHUT_WR)
        got = b""
        while True:
            part = s.recv(65536)
            if not part: break
            got += part
    print(got.decode("latin-1"))
sys.exit(7)
""" % sys.executable


class Daemon(socketserver.ThreadingUnixStreamServer):
    daemon_threads = True

    def __init__(self, path: str) -> None:
        self.got: List[Tuple[str, Dict[str, str], bytes]] = []
        self.create = (201, {"Id": ID, "Warnings": None})
        super().__init__(path, Answer)


class Answer(socketserver.StreamRequestHandler):
    def handle(self) -> None:
        server = self.server
        assert isinstance(server, Daemon)
        line = self.rfile.readline().decode().strip()
        headers: Dict[str, str] = {}
        while True:
            text = self.rfile.readline().decode().strip()
            if not text:
                break
            name, _, value = text.partition(":")
            headers[name.lower()] = value.strip()
        if "upgrade" in headers:       # a stream: sends back what it gets, to its end
            self.wfile.write(b"HTTP/1.1 101 UPGRADED\r\n\r\n")
            data = self.rfile.read()
            server.got.append((line, headers, data))
            self.wfile.write(data.upper())
            return
        body = self.rfile.read(int(headers.get("content-length", 0)))
        server.got.append((line, headers, body))
        status, doc = server.create if "/create" in line else (200, {"Warnings": None} if "/update" in line else {"ok": 1})
        text = json.dumps(doc)
        self.wfile.write(f"HTTP/1.1 {status} X\r\nTransfer-Encoding: chunked\r\n\r\n{len(text):x}\r\n{text}\r\n0\r\n\r\n".encode())


def request(target: str, body: Any = None, method: str = "POST", extra: str = "") -> str:
    text = "" if body is None else body if isinstance(body, str) else json.dumps(body)
    return f"{method} {target} HTTP/1.1\\r\\nHost: x\\r\\nContent-Length: {len(text)}\\r\\n{extra}\\r\\n{text}"


class Shim(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = os.path.realpath(tempfile.mkdtemp(prefix="shim-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.dir)
        self.base, self.bin, self.run_dir = (os.path.join(self.dir, n) for n in ("afclaude", "bin", "run"))
        self.kit = os.path.join(self.base, "host-kit", "16")
        for d in (self.kit, self.bin, self.run_dir, os.path.join(self.dir, "home")):
            os.makedirs(d)
        for name, rel in host.KIT_FILES:
            shutil.copy(os.path.join(HERE, rel), os.path.join(self.kit, name))
            os.chmod(os.path.join(self.kit, name), 0o755)
        self.program("docker", DOCKER)
        self.program("systemd-run", '#!/bin/sh\nprintf "%s\\n" "$@"\n')
        self.daemon = Daemon(os.path.join(self.dir, "daemon.sock"))
        threading.Thread(target=self.daemon.serve_forever, args=(0.05,), daemon=True).start()
        self.addCleanup(self.daemon.server_close)
        self.addCleanup(self.daemon.shutdown)
        self.notes = os.path.join(self.base, "containers")

    def program(self, name: str, text: str) -> None:
        with open(os.path.join(self.bin, name), "w") as fh:
            fh.write(text)
        os.chmod(os.path.join(self.bin, name), 0o755)

    def bash(self, command: str, limited: bool = True, **env: str) -> "subprocess.CompletedProcess[str]":
        env = {"PATH": f"{self.bin}:{os.environ['PATH']}", "HOME": os.path.join(self.dir, "home"), "XDG_RUNTIME_DIR": self.run_dir,
               "CLAUDE_PID": str(os.getpid()), "DAEMON": self.daemon.server_address, "DOCKER_HOST": f"unix://{self.daemon.server_address}",  # type: ignore[dict-item]
               **({"CLAUDE_GUARD_DISABLE": "1", "CLAUDE_CONFIG_DIR": "/x"} if limited else {}), **env}
        return subprocess.run(["bash", "-c", f"_AFCLAUDE_LIMIT_KB={LIMIT_KB}; . '{self.kit}/session_limit.sh'\n{command}"],
                              env={k: v for k, v in env.items() if v}, capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)

    def send(self, *requests: str, code: int = 7) -> str:
        r = self.bash("docker run send " + " ".join(f"'{x}'" for x in requests))
        self.assertEqual((r.returncode, r.stderr), (code, ""))
        return r.stdout

    def sent(self) -> Dict[str, Any]:
        (_, headers, body) = self.daemon.got[0]
        self.assertEqual(int(headers["content-length"]), len(body))
        return dict(json.loads(body))


class Containers(Shim):
    def test_one_without_a_limit_gets_it_and_a_note(self) -> None:
        out = self.send(request("/v1.45/containers/create?name=x", {"Image": "a", "HostConfig": {"Binds": ["/a:/b"]}}))
        self.assertIn("201 Created", out)
        self.assertEqual(json.loads(out.partition("\n\n")[2] or out.rpartition("\r\n\r\n")[2]), {"Id": ID, "Warnings": []})
        self.assertEqual(self.sent(), {"Image": "a", "HostConfig": {
            "Binds": ["/a:/b"], "Memory": LIMIT, "MemorySwap": LIMIT, "OomKillDisable": None, "OomScoreAdj": 500, "PidsLimit": tool_shim.PIDS}})
        with open("/proc/self/stat") as fh:
            start = int(fh.read().rpartition(")")[2].split()[19])
        with open(f"{self.notes}/{ID}") as fh:
            self.assertEqual(json.load(fh), {"session": os.getpid(), "start": start, "socket": self.daemon.server_address, "name": "x"})

    def test_in_a_script_a_script_starts(self) -> None:
        self.program("deploy.sh", "#!/bin/sh\nsh -c \"docker compose up send '" + request("/containers/create", "{}") + "'\"\n")
        self.assertEqual(self.bash("deploy.sh").returncode, 7)
        self.assertEqual(self.sent()["HostConfig"]["Memory"], LIMIT)

    def test_more_is_made_smaller_and_said_less_is_kept(self) -> None:
        out = self.send(request("/containers/create", {"HostConfig": {"Memory": LIMIT * 4, "MemorySwap": -1, "PidsLimit": -1, "OomKillDisable": True}}))
        self.assertIn("memory limit set to 400 MB instead of 1602 MB", out)
        got = self.sent()["HostConfig"]
        self.assertEqual((got["Memory"], got["MemorySwap"], got["PidsLimit"], got["OomKillDisable"]), (LIMIT, LIMIT, tool_shim.PIDS, None))
        self.daemon.got.clear()
        self.send(request("/containers/create", {"HostConfig": {"Memory": 50 << 20, "MemorySwap": 90 << 20, "PidsLimit": 9, "OomScoreAdj": -5}}))
        got = self.sent()["HostConfig"]
        self.assertEqual((got["Memory"], got["MemorySwap"], got["PidsLimit"], got["OomScoreAdj"]), (50 << 20, 90 << 20, 9, -5))

    def test_a_body_in_chunks(self) -> None:
        self.send('POST /containers/create HTTP/1.1\\r\\nTransfer-Encoding: chunked\\r\\n\\r\\n7\\r\\n{"Image\\r\\n5\\r\\n":"a"\\r\\n1\\r\\n}\\r\\n0\\r\\n\\r\\n')
        self.assertEqual((self.sent()["Image"], self.sent()["HostConfig"]["Memory"]), ("a", LIMIT))

    def test_what_cannot_be_judged_is_refused(self) -> None:
        for body in ("{", "[]", '{"HostConfig": 5}', '{"HostConfig": {"Memory": "9g"}}', '{"HostConfig": {"Memory": -1}}'):
            self.assertRegex(self.send(request("/containers/create", body)), "^HTTP/1.1 500 [^{]*{\"message\": \"AFClaude's memory limit for docker")
        for target in ("/v1.45/services/create", "/services/abc/update?version=1"):
            self.assertIn("a swarm service would run without a memory limit", self.send(request(target, {})))
        self.assertEqual(self.daemon.got, [])

    def test_the_daemons_own_error(self) -> None:
        self.daemon.create = (404, {"message": "No such image"})
        self.assertRegex(self.send(request("/containers/create", {})), "(?s)^HTTP/1.1 404 .*No such image")
        self.assertFalse(os.path.exists(self.notes))

    def test_without_its_note_no_container_stays(self) -> None:
        with open(self.notes, "w"):
            pass
        self.assertIn("500 Refused", self.send(request("/containers/create", {})))
        self.assertEqual([g[0] for g in self.daemon.got][1:], [f"DELETE /containers/{ID}?force=1 HTTP/1.1"])

    def test_afclaudes_own_container_is_left_as_it_is(self) -> None:
        body = {"HostConfig": {"Memory": LIMIT * 4, "MemorySwap": LIMIT * 4}}
        for name in ("afclaude-runner", "0123456789ab_afclaude-mcp"):
            self.send(request(f"/containers/create?name={name}", body))
            self.assertEqual(self.sent(), body)
            self.assertFalse(os.path.exists(self.notes))
            self.daemon.got.clear()
        self.send(request("/containers/create?name=afclaude-runner", {}))      # the name alone is no way around
        self.assertEqual(self.sent()["HostConfig"]["Memory"], LIMIT)

    def test_old_notes_go_when_there_are_many(self) -> None:
        os.mkdir(self.notes)
        for n in range(tool_shim.NOTES_KEPT):
            with open(f"{self.notes}/{n:064x}", "w"):
                pass
        self.send(request("/containers/create", {}))
        self.assertEqual(len(os.listdir(self.notes)), tool_shim.NOTES_KEPT + 1)       # the daemon still knows them all


    def test_a_session_that_cannot_be_seen_from_here(self) -> None:
        """RF-163: inside `unshare --mount-proc` the number of the session's claude is nobody's: a container without a session, not none."""
        out = self.bash("docker run send '" + request("/containers/create", {}) + "'", CLAUDE_PID="4194304").stdout      # no pid is that high
        self.assertIn("201 Created", out)
        with open(f"{self.notes}/{ID}") as fh:
            doc = json.load(fh)
        self.assertEqual((doc["session"], doc["start"]), (0, 0))

    def test_many_calls_at_once_take_the_same_old_notes_away(self) -> None:
        """RF-164: each call removes the notes of containers that are gone, and so does the one beside it."""
        os.mkdir(self.notes)
        for n in range(tool_shim.NOTES_KEPT + 20):
            with open(f"{self.notes}/{n:064x}", "w"):
                pass
        with open(f"{self.notes}/{'d' * 64}.new", "w"):                                  # another call is writing this one
            pass
        both = threading.Barrier(2, timeout=20)

        def ask(upstream: str, method: str, target: str) -> Tuple[int, bytes, bytes]:
            self.assertNotIn(".new", target)
            if target.startswith("/containers/" + "0" * 64):
                both.wait()                          # both have read the folder's names, both are about to remove the first
            return 404, b"", b""
        failed: List[BaseException] = []

        def call(container: str) -> None:
            try:
                tool_shim.note(container, "/s", "")
            except BaseException as err:
                failed.append(err)
        with mock.patch.object(tool_shim, "NOTES", self.notes), mock.patch.object(tool_shim, "ask", ask):
            calls = [threading.Thread(target=call, args=(c * 64,)) for c in "ef"]
            for c in calls:
                c.start()
            for c in calls:
                c.join()
        self.assertEqual(failed, [])
        self.assertEqual(sorted(os.listdir(self.notes)), ["d" * 64 + ".new", "e" * 64, "f" * 64])

    def test_an_update_gives_no_more_than_a_create(self) -> None:
        """RF-169. What the request doesn't ask for stays: the container may be one the owner started, with other limits."""
        update = "/v1.45/containers/web/update"
        out = self.send(request(update, {"Memory": LIMIT * 9, "MemorySwap": -1, "PidsLimit": -1, "OomKillDisable": True, "CpuShares": 5}))
        self.assertIn("200 ", out)
        self.assertIn("memory limit set to 400 MB instead of", out)
        self.assertEqual(self.sent(), {"Memory": LIMIT, "MemorySwap": LIMIT, "PidsLimit": tool_shim.PIDS, "OomKillDisable": None, "CpuShares": 5})
        self.assertFalse(os.path.exists(self.notes))
        for body in ({"RestartPolicy": {"Name": "no"}, "Memory": 0, "MemorySwap": 0, "PidsLimit": None}, {"Memory": 50 << 20, "MemorySwap": 90 << 20, "PidsLimit": 9}):
            self.daemon.got.clear()
            self.send(request(update, body))
            self.assertEqual(self.sent(), body)
        self.daemon.got.clear()
        self.send(request(update, {"MemorySwap": -1, "MemoryReservation": LIMIT * 2}))
        self.assertEqual(self.sent(), {"MemorySwap": LIMIT, "MemoryReservation": LIMIT})
        for wrong in ("[]", '{"Memory": "9g"}', '{"Memory": -1}'):
            self.daemon.got.clear()
            self.assertIn("500 Refused", self.send(request(update, wrong)))
            self.assertEqual(self.daemon.got, [])


class Requests(Shim):
    def test_all_else_goes_through_as_it_is(self) -> None:
        out = self.send(request("/v1.45/containers/x/start", "abc", extra="X-Y: z\\r\\n"), request("/containers/json", None, "GET"))
        self.assertEqual(out.count('{"ok": 1}'), 2)
        (line, headers, body), second = self.daemon.got
        self.assertEqual((line, headers["x-y"], headers["connection"], body), ("POST /v1.45/containers/x/start HTTP/1.1", "z", "close", b"abc"))
        self.assertEqual(second[0], "GET /containers/json HTTP/1.1")

    def test_a_stream_with_its_end(self) -> None:
        self.assertIn("HELLO", self.send("POST /containers/x/attach HTTP/1.1\\r\\nConnection: Upgrade\\r\\nUpgrade: tcp\\r\\n\\r\\nhello"))
        self.assertEqual(self.daemon.got[0][1]["connection"], "Upgrade")

    def test_the_old_image_builder(self) -> None:
        self.send(request("/v1.45/build?t=a%3Ab&t=c&memory=99999999999&memswap=-1", "tar"), request("/build?memory=1000&memswap=0", "tar"))
        self.assertEqual([g[0] for g in self.daemon.got], [f"POST /v1.45/build?t=a%3Ab&t=c&memory={LIMIT}&memswap={LIMIT} HTTP/1.1",
                                                           "POST /build?memory=1000&memswap=1000 HTTP/1.1"])
        self.assertEqual(self.daemon.got[0][2], b"tar")

    def test_nothing_is_left_behind_and_no_pipe_is_held(self) -> None:
        began = time.monotonic()
        self.send(request("/containers/json", None, "GET"))
        self.assertLess(time.monotonic() - began, 10)
        end = time.monotonic() + 5
        while os.listdir(self.run_dir) and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(os.listdir(self.run_dir), [])

    def test_what_a_killed_helper_left_goes_with_the_next_call(self) -> None:
        """RF-171: nobody listens at the socket any more. One that is new, in use, or not a folder of ours stays."""
        old = time.time() - 300
        for name in ("dead", "empty", "alive", "new"):
            os.mkdir(f"{self.run_dir}/afclaude-docker-{name}")
        for name in ("dead", "alive", "new"):
            sock = socket.socket(socket.AF_UNIX)
            self.addCleanup(sock.close)
            sock.bind(f"{self.run_dir}/afclaude-docker-{name}/docker.sock")
            if name == "alive":
                sock.listen(1)
        os.mkdir(f"{self.run_dir}/other")
        os.symlink(self.bin, f"{self.run_dir}/afclaude-docker-link")
        for name in ("afclaude-docker-dead", "afclaude-docker-empty", "afclaude-docker-alive", "other", "afclaude-docker-link"):
            os.utime(f"{self.run_dir}/{name}", (old, old), follow_symlinks=False)
        self.send(request("/containers/json", None, "GET"))
        end = time.monotonic() + 5
        while len(os.listdir(self.run_dir)) > 4 and time.monotonic() < end:
            time.sleep(0.02)
        self.assertEqual(sorted(os.listdir(self.run_dir)), ["afclaude-docker-alive", "afclaude-docker-link", "afclaude-docker-new", "other"])
        self.assertIn("docker", os.listdir(self.bin))

    def test_a_daemon_that_is_not_there(self) -> None:
        r = self.bash("docker run send '" + request("/containers/create", {}) + "'", DOCKER_HOST=f"unix://{self.dir}/none")
        self.assertIn("FileNotFoundError", r.stdout)


class Which(Shim):
    def called(self, command: str, **env: str) -> Dict[str, Any]:
        r = self.bash(command, **env)
        self.assertEqual((r.returncode, r.stderr), (7, ""), r.stdout)
        return dict(json.loads(r.stdout))

    def test_commands_that_create_nothing_go_straight_to_docker(self) -> None:
        real = f"unix://{self.daemon.server_address}"
        self.assertEqual(self.called("docker ps -a"), {"args": ["ps", "-a"], "host": real, "context": None})
        self.assertEqual(self.called("docker --log-level error exec x docker run y")["host"], real)
        self.assertNotEqual(self.called("docker run -it x ps")["host"], real)

    def test_two_kits_on_the_path(self) -> None:
        """RF-165: after an upgrade a session's shell can have both, and another install's as well; each must find the real docker."""
        other, apart = os.path.join(self.base, "host-kit", "17"), os.path.join(self.dir, "other", "afclaude", "host-kit", "16")
        for kit in (other, apart):
            shutil.copytree(self.kit, kit)
        path = f"{self.kit}:{other}:{apart}:{self.bin}:{os.environ['PATH']}"
        for command in ("docker ps", "docker run x", f"{sys.executable} {self.kit}/afclaude tasks list"):
            r = self.bash(f"PATH={path}; export PATH; timeout -k 1 10 {command}")
            self.assertEqual((r.returncode, r.stderr), (7, ""), command)
        self.assertEqual(self.bash(f"PATH={path}; timeout -k 1 10 systemd-run --scope x").stdout, "--scope\nx\n")

    def test_docker_compose_as_a_program(self) -> None:
        """RF-169: the same program as `docker compose`; on a host without it the kit's name stands for that."""
        upstream = f"unix://{self.daemon.server_address}"
        call = f"docker-compose -H {upstream} -f a.yml --project-name=p up -d"
        got = self.called(call, DOCKER_HOST="unix:///none")
        self.assertEqual(got["args"], ["compose", "-f", "a.yml", "--project-name", "p", "up", "-d"])
        self.assertTrue(got["host"].startswith(f"unix://{self.run_dir}/afclaude-docker-"))
        self.assertEqual(self.called("docker-compose --version")["args"], ["compose", "--version"])
        self.program("docker-compose", DOCKER)
        got = self.called(call, DOCKER_HOST="unix:///none")
        self.assertEqual(got["args"], ["-f", "a.yml", "--project-name", "p", "up", "-d"])
        self.assertTrue(got["host"].startswith(f"unix://{self.run_dir}/afclaude-docker-"))
        r = self.bash(f"docker-compose -p x run send '{request('/containers/create', {})}'")
        self.assertEqual((r.returncode, r.stderr), (7, ""))
        self.assertEqual(self.sent()["HostConfig"]["Memory"], LIMIT)
        self.assertEqual(self.bash("docker-compose --new-option up").returncode, 125)

    def test_not_in_a_limited_shell(self) -> None:
        if resource.getrlimit(resource.RLIMIT_DATA)[1] != resource.RLIM_INFINITY:
            self.skipTest("this shell is a limited one itself")
        r = self.bash("docker run x", limited=False)
        self.assertEqual(json.loads(r.stdout)["host"], f"unix://{self.daemon.server_address}")
        r = self.bash(f"PATH={self.kit}:$PATH; docker run x", limited=False)
        self.assertEqual(json.loads(r.stdout)["host"], f"unix://{self.daemon.server_address}")

    def test_the_address_and_the_other_options(self) -> None:
        got = self.called(f"docker -D -H unix://{self.daemon.server_address} --log-level=error run -H x", DOCKER_HOST="unix:///none")
        self.assertEqual(got["args"], ["-D", "--log-level", "error", "run", "-H", "x"])
        self.assertTrue(got["host"].startswith(f"unix://{self.run_dir}/afclaude-docker-"))
        for command, env in (("docker --context c run send", {}), ("docker run send", {"DOCKER_CONTEXT": "c"})):
            r = self.bash(f"{command} '{request('/containers/create', {})}'", DOCKER_HOST="", **env)
            self.assertEqual((r.returncode, r.stderr), (7, ""))
            self.assertEqual(self.sent()["HostConfig"]["Memory"], LIMIT)
            self.daemon.got.clear()

    def test_another_hosts_daemon_is_not_this_hosts_memory(self) -> None:
        self.assertEqual(self.called("docker run x", DOCKER_HOST="tcp://build.example:2375")["host"], "tcp://build.example:2375")
        self.assertEqual(self.called("docker -H ssh://build.example run x")["args"], ["-H", "ssh://build.example", "run", "x"])

    def test_refused(self) -> None:
        for command in ("docker --new-option x run y", "docker -H tcp://localhost:2375 run y", f"docker -H tcp://{socket.gethostname()}:1 run y",
                        "systemd-run --user --new-option x y", "systemd-run --user -p LimitDATA=infinity x"):
            r = self.bash(command)
            self.assertEqual((r.returncode, r.stdout), (125, ""), command)
            self.assertRegex(r.stderr, "^AFClaude: (docker|systemd-run) not run: .* \\(D-235\\)\n$")

    def test_no_docker_at_all(self) -> None:
        os.unlink(os.path.join(self.bin, "docker"))
        r = self.bash(f"PATH={self.kit}:{self.bin}; {sys.executable} {self.kit}/docker run x")
        self.assertEqual((r.returncode, r.stderr), (127, "docker: command not found\n"))

    def test_the_afclaude_command_takes_the_real_one(self) -> None:
        self.assertEqual(self.called(f"{sys.executable} {self.kit}/afclaude tasks list")["host"], f"unix://{self.daemon.server_address}")

    def test_the_deploy_takes_the_real_one(self) -> None:
        sys.path.insert(0, os.path.join(HERE, "tools"))
        import deploy
        self.assertEqual(deploy.plain_path(f"/a:{self.kit}:/usr/bin"), "/a:/usr/bin")

    def test_systemd_run(self) -> None:
        limits = ["-p", f"LimitDATA={LIMIT}", "-p", "LimitCORE=0", "-p", "OOMScoreAdjust=900"]
        for args, front in ((["--user", "x", "--scope"], limits), (["--user", "-tq", "--unit=a", "-pNice=3", "x"], limits),
                            (["--on-active", "5", "x"], limits), (["--user", "--scope", "x"], []), (["-H", "other", "x"], [])):
            r = self.bash("systemd-run " + " ".join(args))
            self.assertEqual((r.returncode, r.stdout.split("\n")[:-1]), (0, front + args), r.stderr)

    def test_tmux_has_a_folder_of_its_own(self) -> None:
        r = self.bash(f"_AFCLAUDE_LIMIT_KB={LIMIT_KB}; _AFCLAUDE_TMUX=/a/b; . {self.kit}/session_limit.sh; echo $TMUX_TMPDIR; echo $PATH")
        self.assertEqual(r.stdout.split("\n")[0], "/a/b")
        self.assertEqual(r.stdout.count(self.kit), 1)


if __name__ == "__main__":
    unittest.main()
