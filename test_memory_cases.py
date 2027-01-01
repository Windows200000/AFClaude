#!/usr/bin/env python3
"""The six cases of docs/memory_protection_plan.md, each small and real where that is possible here (D-659, D-667): a guard, a
"claude" with the marks and a tool command under session_limit.sh, in a PID namespace of their own, a session capped at 200 MB,
one process at 100 MB, everything below memcap.py. In each the owner has a process that does the same outside a session: it lives.
What needs a real docker, systemd or cron is a fake in test_memory_guard.py (Proofs) and test_tool_shim.py."""
from __future__ import annotations

import json
import os
import resource
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import Any, Dict

HERE = os.path.dirname(os.path.abspath(__file__))

STAGE = r"""
import json, os, subprocess, sys, time
here, work, command, guarded = sys.argv[1:5]
CLAUDE = '''
import os, subprocess, sys, time
env = dict(os.environ, CLAUDECODE="1", CLAUDE_PID=str(os.getpid()))
subprocess.Popen(["bash", "-c", sys.argv[1]], env=env, start_new_session=True)
print("on", flush=True)
time.sleep(90)
'''
def hogs(mark):
    found = {}
    for n in os.listdir("/proc"):
        if n.isdigit():
            try:
                line = open(f"/proc/{n}/cmdline").read().split("\0")
                text = open(f"/proc/{n}/status").read()
            except OSError:
                continue
            if mark in line and "VmRSS" in text:
                found[int(n)] = int(text.split("VmRSS:")[1].split()[0]) // 1024
    return found
own = {"PATH": os.environ["PATH"], "HOME": work}
if guarded == "yes":
    guard = subprocess.Popen([sys.executable, here + "/memory_guard.py", "--data", work + "/data", "--config-dir", work + "/config"], env=own)
    while not os.path.exists(work + "/data/memory_guard.json"):
        time.sleep(0.05)
subprocess.run([sys.executable, "-c", "import subprocess, sys; subprocess.Popen(sys.argv[1:], env={}, start_new_session=True)",
                sys.executable, work + "/hog.py", "owners-HOG", "heap", "230", "0"])
session = subprocess.Popen([work + "/claude", "-c", CLAUDE, command], stdout=subprocess.PIPE,
                           env={**own, "CLAUDE_CONFIG_DIR": work + "/config", "CLAUDE_GUARD_DISABLE": "1"})
session.stdout.readline()
began, peak, seen, gone = time.monotonic(), 0, False, None
while time.monotonic() - began < 14:
    now = hogs("sessions-HOG")
    peak = max(peak, sum(now.values()))
    seen = seen or bool(now)
    if seen and not now:
        gone = gone or time.monotonic() - began
        if time.monotonic() - began - gone > 1:
            break
    else:
        gone = None
    time.sleep(0.02)
print("RESULT", json.dumps({"seen": seen, "gone": gone, "peak": peak, "left": sum(hogs("sessions-HOG").values()), "owners": len(hogs("owners-HOG")), "session": session.poll()}), flush=True)
"""

HOG = """
import mmap, os, sys, time
mark, how, mb, wait = sys.argv[1], sys.argv[2], int(sys.argv[3]), float(sys.argv[4])
held = []
file = os.memfd_create("hog") if how == "file" else -1
if how == "shared":
    held.append(mmap.mmap(-1, mb << 20))
for n in range(mb // 10):
    if how == "heap":
        held.append(b"x" * (10 << 20))
    elif how == "shared":
        held[0].write(b"x" * (10 << 20))
    else:
        os.write(file, b"x" * (10 << 20))
    time.sleep(wait)
time.sleep(60)
"""


class Cases(unittest.TestCase):
    def setUp(self) -> None:
        if resource.getrlimit(resource.RLIMIT_DATA)[1] != resource.RLIM_INFINITY:
            self.skipTest("in a session's limited shell the owner's process of these cases would have the marks of a session's too")
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="cases-", dir="/tmp"))
        self.addCleanup(shutil.rmtree, self.work, True)
        for name in ("config", "data", "kit", "tmux"):
            os.mkdir(f"{self.work}/{name}")
        os.symlink(os.path.realpath(sys.executable), f"{self.work}/claude")
        shutil.copy(f"{HERE}/docker/host-kit/session_limit.sh", f"{self.work}/kit")
        with open(f"{self.work}/hog.py", "w") as fh:
            fh.write(HOG)
        with open(f"{self.work}/data/memory_guard_limits.json", "w") as fh:
            json.dump({"session_mb": 200, "floor_mb": 64}, fh)

    def hog(self, how: str = "heap", mb: int = 90, wait: float = 0) -> str:
        return f"{sys.executable} {self.work}/hog.py sessions-HOG {how} {mb} {wait}"

    def play(self, command: str, guarded: bool = True) -> Dict[str, Any]:
        line = f"_AFCLAUDE_LIMIT_KB={100 * 1024 + 659}; _AFCLAUDE_TMUX={self.work}/tmux; . {self.work}/kit/session_limit.sh; "
        r = subprocess.run([sys.executable, f"{HERE}/tools/memcap.py", "--mem", "1200M", "--time", "60", "--", "unshare", "-Urpf", "--mount-proc",
                            sys.executable, "-c", STAGE, HERE, self.work, line + command, "yes" if guarded else "no"],
                           capture_output=True, text=True, timeout=90)
        self.assertIn("RESULT", r.stdout, r.stderr)
        result = dict(json.loads(r.stdout.partition("RESULT")[2]))
        result["stderr"], result["events"] = r.stderr, []
        if guarded:
            with open(f"{self.work}/data/memory_guard_events.jsonl") as fh:
                result["events"] = [e for e in map(json.loads, fh) if e["kind"] != "started"]
        if os.environ.get("CASES_SHOW"):
            print(self.id().rpartition(".")[2], {k: result[k] for k in ("gone", "peak")}, [(e["limit"], e["measured_mb"]) for e in result["events"]])
        self.assertEqual((result["seen"], result["owners"], result["session"]), (True, 1, None), result)
        return result

    def ended(self, command: str) -> Dict[str, Any]:
        result = self.play(command)
        self.assertIsNotNone(result["gone"], result)
        self.assertEqual({(e["kind"], e["limit"]) for e in result["events"]}, {("ended", "session")}, result)
        return result

    def test_1_one_process_is_refused_by_the_kernel_without_a_guard(self) -> None:
        result = self.play(self.hog(mb=2000), guarded=False)
        self.assertIsNotNone(result["gone"])
        self.assertIn("MemoryError", result["stderr"])
        self.assertLess(result["peak"], 115)

    def test_1_shared_pages_are_no_data_and_left_to_the_guard(self) -> None:
        self.ended(self.hog("shared", 300, 0.03))

    def test_2_many_small_ones(self) -> None:
        self.ended(f"for n in 1 2 3 4; do {self.hog(mb=80, wait=0.1)} & done; wait")

    def test_2_many_at_full_speed(self) -> None:
        result = self.ended(f"for n in 1 2 3 4 5 6; do {self.hog(mb=80)} & done; wait")
        self.assertLess(result["gone"], 5)

    def test_3_setsid_and_an_empty_environment_at_once(self) -> None:
        result = self.play(f"for n in 1 2 3 4; do (setsid env -i {self.hog(mb=80, wait=0.1)} &) ; done")
        # no trace of their session is left: they count to the only one; each is a command of its own, ended until the rest is below the cap
        self.assertEqual({(e["kind"], e["limit"]) for e in result["events"]}, {("ended", "session")})
        self.assertGreater(min(e["session_pid"] for e in result["events"]), 1)
        self.assertTrue(80 < result["left"] < 200, result)

    def test_3_half_of_them_leave_and_the_cap_is_still_one(self) -> None:
        """RF-172: what has lost every mark is not a session of its own with a cap of its own."""
        half = f"for n in 1 2; do (setsid env -i {self.hog(mb=80, wait=0.1)} &) ; done"
        result = self.play(f"{half}; for n in 1 2; do {self.hog(mb=80, wait=0.1)} & done; wait")
        self.assertEqual({(e["kind"], e["limit"]) for e in result["events"]}, {("ended", "session")})
        self.assertLess(result["left"], 200)

    def test_3_a_tmux_server_of_its_own(self) -> None:
        for n, clean in enumerate(("", "env -i ")):
            with self.subTest(clean):
                many = f"for n in 1 2 3 4; do {self.hog(mb=80, wait=0.1)} & done; wait"
                self.ended(f"{clean}/usr/bin/tmux -S {self.work}/tmux/s{n} -f /dev/null new-session -d '{many}'")
                os.unlink(f"{self.work}/data/memory_guard.json")

    def test_5_a_file_in_shared_memory(self) -> None:
        result = self.ended(self.hog("file", 300, 0.03))
        self.assertLess(result["peak"], 60)                  # nearly nothing of it is the process's own


if __name__ == "__main__":
    unittest.main()
