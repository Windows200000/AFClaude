"""tools/memcap.py, with small limits only: every allocator here stops by itself at 600 MB."""

from __future__ import annotations

import os
import signal
import subprocess
import sys
import tempfile
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
MEMCAP = os.path.join(HERE, "tools", "memcap.py")

# grows by 10 MB steps up to 600 MB, then sleeps: a broken memcap cannot hurt the host
HOG = """
import time
held = []
for _ in range(60):
    held.append(b"x" * 10_000_000)
    time.sleep(0.02)
time.sleep(30)
"""


def run(*command: str, options: tuple[str, ...] = ()) -> subprocess.CompletedProcess[str]:
    return subprocess.run([sys.executable, MEMCAP, *options, "--", *command],
                          capture_output=True, text=True, timeout=30)


def py(code: str, *options: str) -> subprocess.CompletedProcess[str]:
    return run(sys.executable, "-c", code, options=options)


def alive(pid: int) -> bool:
    try:
        with open(f"/proc/{pid}/stat") as fh:
            return fh.read().rpartition(")")[2].split()[0] != "Z"
    except FileNotFoundError:
        return False


def pids(text: str) -> list[int]:
    return [int(line.split()[1]) for line in text.splitlines() if line.startswith("PID ")]


def spawner(child: str, *, setsid: bool, then: str) -> str:
    """Code that starts `child`, prints its pid and goes on with `then`."""
    return ("import subprocess, sys, time\n"
            f"p = subprocess.Popen([sys.executable, '-c', {child!r}], start_new_session={setsid})\n"
            "print('PID', p.pid, flush=True)\n" + then)


class MemcapTest(unittest.TestCase):
    def test_exit_code_and_output(self) -> None:
        result = py("import sys; print('out'); print('err', file=sys.stderr); sys.exit(7)")
        self.assertEqual((result.returncode, result.stdout, result.stderr), (7, "out\n", "err\n"))

    def test_ending_signal_is_passed_on(self) -> None:
        self.assertEqual(py("import os, signal; os.kill(os.getpid(), signal.SIGTERM)").returncode, -signal.SIGTERM)

    def test_missing_command(self) -> None:
        self.assertEqual(run("/no/such/command").returncode, 127)

    def test_memory_limit(self) -> None:
        result = py(HOG, "--mem", "200M")
        self.assertEqual(result.returncode, 97, result.stderr)
        self.assertIn("above the limit of 200 MB", result.stderr)
        self.assertIn("held.append", result.stderr)  # the big one's arguments

    def test_grandchild_in_its_own_session(self) -> None:
        for setsid in (False, True):
            with self.subTest(setsid=setsid):
                result = py(spawner(HOG, setsid=setsid, then="p.wait()"), "--mem", "200M")
                self.assertEqual(result.returncode, 97, result.stderr)
                self.assertFalse(any(map(alive, pids(result.stdout))))

    def test_orphan_is_still_watched(self) -> None:
        # the middle process exits at once, so the hog has lost its parent
        middle = spawner(HOG, setsid=True, then="")
        outer = f"import subprocess, sys, time\nsubprocess.run([sys.executable, '-c', {middle!r}])\ntime.sleep(30)"
        result = py(outer, "--mem", "200M")
        self.assertEqual(result.returncode, 97, result.stderr)
        self.assertFalse(any(map(alive, pids(result.stdout))))

    def test_leftovers_are_ended(self) -> None:
        result = py(spawner("import time; time.sleep(30)", setsid=True, then=""))
        self.assertEqual(result.returncode, 0, result.stderr)
        self.assertIn("left running", result.stderr)
        self.assertFalse(any(map(alive, pids(result.stdout))))

    def test_time_limit(self) -> None:
        result = py("import time; time.sleep(30)", "--time", "1")
        self.assertEqual(result.returncode, 98, result.stderr)
        self.assertIn("limit 1 s", result.stderr)

    def _started(self) -> tuple[subprocess.Popen[str], int]:
        code = spawner("import time; time.sleep(30)", setsid=True, then="time.sleep(30)")
        proc = subprocess.Popen([sys.executable, MEMCAP, "--", sys.executable, "-c", code],
                                stdout=subprocess.PIPE, text=True)
        self.addCleanup(proc.wait)
        assert proc.stdout is not None
        self.addCleanup(proc.stdout.close)
        return proc, pids(proc.stdout.readline())[0]

    def test_signal_is_forwarded(self) -> None:
        proc, child = self._started()
        proc.send_signal(signal.SIGTERM)
        self.assertEqual(proc.wait(timeout=20), -signal.SIGTERM)
        self.assertFalse(alive(child))

    def test_nothing_survives_a_sigkilled_memcap(self) -> None:
        proc, child = self._started()
        proc.send_signal(signal.SIGKILL)
        proc.wait(timeout=20)
        deadline = time.monotonic() + 10
        while alive(child) and time.monotonic() < deadline:
            time.sleep(0.1)
        self.assertFalse(alive(child))


class Sizes(unittest.TestCase):
    """RF-166: what counts as used memory, with real processes."""

    def run_it(self, code: str, mem: str) -> "subprocess.CompletedProcess[str]":
        return subprocess.run([sys.executable, MEMCAP, "--mem", mem, "--time", "60", "--", sys.executable, "-c", code],
                              capture_output=True, text=True, timeout=90)

    def test_a_mapped_file_is_no_used_memory(self) -> None:
        with tempfile.NamedTemporaryFile(dir=HERE, prefix=".memcap-test-") as fh:
            fh.write(b"x" * (200 << 20))
            fh.flush()
            r = self.run_it("import mmap, time\n"
                            f"f = open({fh.name!r}, 'rb'); m = mmap.mmap(f.fileno(), 0, prot=mmap.PROT_READ)\n"
                            "sum(m[i] for i in range(0, len(m), 4096)); time.sleep(1.5)", "100M")
        self.assertEqual(r.returncode, 0, r.stderr)

    FORKS = ("import os, time\nb = bytearray(b'x' * (60 << 20))\n"
             "for n in range(4):\n    if os.fork() == 0:\n        %s; time.sleep(%s); os._exit(0)\n"
             "time.sleep(%s)")

    def test_what_forks_share_counts_once(self) -> None:
        r = self.run_it(self.FORKS % ("sum(memoryview(b)[::4096])", 1.5, 2), "180M")
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_and_what_each_has_written_counts_for_each(self) -> None:
        r = self.run_it(self.FORKS % ("b[::4096] = b'y' * len(b[::4096])", 20, 20), "180M")
        self.assertEqual(r.returncode, 97, r.stderr)


if __name__ == "__main__":
    unittest.main()
