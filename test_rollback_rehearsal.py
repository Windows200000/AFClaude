"""tools/rollback_rehearsal.sh: syntax, the printed commands never aim --db/--into at the live data, and the whole script
against a fake `docker` (a pass, and each kind of failure stops at the right step). The real run (real containers, the
real rollback) is the owner's: the rollback tooling refuses agent sessions."""
import json
import os
import shutil
import stat
import subprocess
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SCRIPT = os.path.join(HERE, "tools", "rollback_rehearsal.sh")

# A fake `docker`: answers inspect/ps, and plays backup.py create/verify/restore/rollback/maintenance on the /scratch
# mount's host folder (state kept in <scratch>/.fake.json). FAKE_BREAK=<name> makes one command misbehave.
FAKE_DOCKER = r'''#!/usr/bin/env python3
import json, os, sys, time
a = sys.argv[1:]
live = os.environ["FAKE_LIVE"]
brk = os.environ.get("FAKE_BREAK", "")
if a[0] == "inspect":
    f = a[2]
    if "Mounts" in f:
        print(live)
    elif "Config.Image" in f:
        print("afclaude:fake")
    else:
        n = len(open(os.environ["FAKE_FLAG"]).read()) if os.path.exists(os.environ["FAKE_FLAG"]) else 0
        print("2026-12-10T09:09:09Z" if brk == "restart" and n >= 2 else "2026-12-10T00:00:00Z")
    sys.exit(0)
if a[0] == "ps":
    open(os.environ["FAKE_FLAG"], "a").write("p")      # counts the ps calls (before, after)
    print("afclaude-runner abc\nafclaude-web def")
    sys.exit(0)
assert a[0] == "run", a
mounts = {}
for i, x in enumerate(a):
    if x == "-v":
        host, rest = a[i + 1].split(":", 1)
        mounts[rest.split(":")[0]] = (host, a[i + 1].endswith(":ro"))
if "-c" in a:                                    # the window guard
    print("2026-12-10T10:00:00Z" if brk == "window" else "")
    sys.exit(0)
if "/app/data" in mounts:
    assert mounts["/app/data"][1], "the live data must be mounted read-only"
args = a[a.index("backup.py") + 1:]
S = mounts["/scratch"][0]
st_path = os.path.join(S, ".fake.json")
st = json.load(open(st_path)) if os.path.exists(st_path) else {"epoch": 5}
def save():
    json.dump(st, open(st_path, "w"))
for x in args:                                   # no command may aim at the live data
    assert not x.startswith("/app/data") or x == "/app/data/afclaude.db" and args[0] == "create", args
cmd = args[0]
if cmd == "create":
    name = "afclaude-backup-x.tar.gz"
    open(os.path.join(S, "out", name), "w").write("b")
    wal = {"files": 3, "oldest_restorable": "2026-12-03T10:00:00.000Z", "newest": "2026-12-10T10:00:00.000Z"}
    if brk == "nowal":
        wal = None
    print(json.dumps({"path": "/scratch/out/" + name, "manifest": {"wal_archive": wal}}))
elif cmd == "verify":
    if brk == "verify":
        print("error: bad bundle", file=sys.stderr); sys.exit(1)
    print("{}")
elif cmd == "restore":
    c = os.path.join(S, "copy")
    for n in ("afclaude.db", "master.key"):
        open(os.path.join(c, n), "w").write("x")
    os.makedirs(os.path.join(c, "wal-archive.restored-T"))
    st["epoch"] += 1; save()
    print(json.dumps({"install_epoch": st["epoch"], "paused": brk != "unpaused", "archive": "/scratch/copy/wal-archive.restored-T"}))
elif cmd == "rollback":
    if "--dry-run" in args:
        print(json.dumps({"dry_run": True, "at": args[args.index("--at") + 1], "archive": "wal-archive.restored-T",
                          "pending_again": 0, "row_counts_live_vs_restored": {}, "window_start_near": None}))
    else:
        if brk == "rollback":
            print("error: refused", file=sys.stderr); sys.exit(1)
        st["epoch"] += 1; save()
        before = "/scratch/copy/afclaude.db.before-%d" % st["epoch"]
        open(os.path.join(S, "copy", os.path.basename(before)), "w").write("x")
        print(json.dumps({"install_epoch": st["epoch"], "paused": True, "before": before}))
elif cmd == "maintenance":
    print(json.dumps({"fence": {"phase": "swapping"} if brk == "fence" else None, "file": "x"}))
else:
    sys.exit(3)
'''


class RollbackRehearsalTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="rehearsal-test-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.bin = os.path.join(self.tmp, "bin")
        os.makedirs(self.bin)
        fake = os.path.join(self.bin, "docker")
        with open(fake, "w") as fh:
            fh.write(FAKE_DOCKER)
        os.chmod(fake, os.stat(fake).st_mode | stat.S_IEXEC)
        self.live = os.path.join(self.tmp, "live")
        os.makedirs(self.live)
        with open(os.path.join(self.live, "afclaude.db"), "w") as fh:
            fh.write("db")

    def run_script(self, *args: str, brk: str = "") -> "subprocess.CompletedProcess[str]":
        if os.path.exists(os.path.join(self.tmp, "flag")):
            os.remove(os.path.join(self.tmp, "flag"))
        env = dict(os.environ, PATH=self.bin + os.pathsep + os.environ["PATH"], FAKE_LIVE=self.live, FAKE_BREAK=brk,
                   FAKE_FLAG=os.path.join(self.tmp, "flag"))
        return subprocess.run(["bash", SCRIPT, *args], env=env, capture_output=True, text=True, timeout=120)

    def test_syntax(self) -> None:
        subprocess.run(["bash", "-n", SCRIPT], check=True)

    def test_print_only_never_aims_at_the_live_data(self) -> None:
        r = subprocess.run(["bash", SCRIPT, "--print-only", "--scratch", "/some/scratch"], capture_output=True,
                           text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [ln for ln in r.stdout.splitlines() if ln.startswith("docker run")]
        self.assertGreaterEqual(len(lines), 9)
        for ln in lines:
            words = ln.split()
            for i, w in enumerate(words):
                if w in ("--db", "--into"):
                    target = words[i + 1]
                    if w == "--db" and "backup.py create" in ln:
                        self.assertEqual(target, "/app/data/afclaude.db")
                        self.assertIn("$LIVE_DATA:/app/data:ro", ln)      # only ever read-only
                    else:
                        self.assertTrue(target.startswith("/scratch/"), ln)
            if "/app/data" in ln:
                self.assertIn(":/app/data:ro", ln)

    def test_pass_removes_the_scratch_folder(self) -> None:
        s = os.path.join(self.tmp, "scratch")
        r = self.run_script("--scratch", s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("Rehearsal passed", r.stdout)
        self.assertFalse(os.path.exists(s))

    def test_refuses_an_existing_scratch_folder(self) -> None:
        s = os.path.join(self.tmp, "scratch")
        os.makedirs(s)
        r = self.run_script("--scratch", s)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("already exists", r.stdout)

    def test_refuses_a_foreign_folder_and_leaves_it_alone(self) -> None:
        for name, files in (("extra", ("log/rehearsal.log", "precious")), ("nolog", ("out/x",)),
                            ("badlog", ("log/rehearsal.log",))):
            with self.subTest(name=name):
                s = os.path.join(self.tmp, "scratch-" + name)
                for f in files:
                    os.makedirs(os.path.dirname(os.path.join(s, f)), exist_ok=True)
                    with open(os.path.join(s, f), "w") as fh:
                        fh.write("rollback rehearsal x\n" if f.endswith("rehearsal.log") and name == "extra" else "hello\n")
                r = self.run_script("--scratch", s)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("is not a scratch folder of an earlier rehearsal run", r.stdout)
                self.assertEqual(sorted(os.listdir(s)), sorted({f.split("/")[0] for f in files}))

    def test_a_leftover_of_a_failed_run_is_removed_by_the_next_run(self) -> None:
        s = os.path.join(self.tmp, "scratch")
        r = self.run_script("--scratch", s, brk="verify")
        self.assertIn("Rehearsal failed at step 3", r.stdout)
        os.remove(os.path.join(s, ".rollback-rehearsal-scratch"))      # the first version wrote no marker: layout + log
        r = self.run_script("--scratch", s)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("removing the leftover scratch folder", r.stdout)
        self.assertIn("Rehearsal passed", r.stdout)
        self.assertFalse(os.path.exists(s))

    def test_window_start_close_says_when_to_retry(self) -> None:
        s = os.path.join(self.tmp, "scratch")
        r = self.run_script("--scratch", s, brk="window")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("Try again after", r.stdout)
        self.assertFalse(os.path.exists(s))

    def test_failures_stop_at_their_step_and_keep_the_log(self) -> None:
        for brk, step in (("nowal", 2), ("verify", 3), ("unpaused", 4), ("rollback", 6), ("fence", 7), ("restart", 9)):
            with self.subTest(brk=brk):
                s = os.path.join(self.tmp, "scratch-" + brk)
                r = self.run_script("--scratch", s, brk=brk)
                self.assertNotEqual(r.returncode, 0)
                self.assertIn("Rehearsal failed at step %d" % step, r.stdout)
                log = os.path.join(s, "log", "rehearsal.log")
                self.assertIn("Send me the log file " + log, r.stdout)
                self.assertTrue(os.path.isfile(log))
                self.assertNotIn("Rehearsal passed", r.stdout)

    def test_keep_flag_keeps_the_folder(self) -> None:
        s = os.path.join(self.tmp, "scratch")
        r = self.run_script("--scratch", s, "--keep")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(os.path.isdir(s))
        with open(os.path.join(s, "log", "dry.json")) as fh:
            json.load(fh)


if __name__ == "__main__":
    unittest.main()
