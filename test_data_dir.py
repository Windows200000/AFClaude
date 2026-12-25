"""AFCLAUDE_DATA is required (phase 5c B7; D-180, D-187): the resolution rule (datadir.py, store.current_db), the
readers that used AFCLAUDE_DATA_DIR, compose, the image and the entrypoint, every host-side entry point, and the
data-folder part of `afclaude setup` (setup_cli.py) against stubs and one real restore."""
import contextlib
import io
import json
import os
import re
import shutil
import sqlite3
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (hermetic: before the AFClaude imports)
import datadir  # noqa: E402
import keepalive as ka  # noqa: E402
import service  # noqa: E402
import setup_cli  # noqa: E402
import store  # noqa: E402

PY = sys.executable
MESSAGE = "AFCLAUDE_DATA is not set"


def read(*parts):
    with open(os.path.join(HERE, *parts), encoding="utf-8") as fh:
        return fh.read()


class Rule(unittest.TestCase):
    """datadir.data_dir: the environment, else the setup's env file (a host process only), else an error."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="afc-dd-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.env_file = os.path.join(self.d, ".env")

    def write_env(self, text):
        with open(self.env_file, "w") as fh:
            fh.write(text)

    def test_the_environment_wins(self):
        self.write_env("AFCLAUDE_DATA=/from/file\n")
        self.assertEqual(datadir.data_dir({"AFCLAUDE_DATA": "/from/env/"}, self.env_file), "/from/env")

    def test_the_setups_env_file_is_read_when_the_environment_has_none(self):
        self.write_env("A=1\nAFCLAUDE_DATA='/old'\n# c\nAFCLAUDE_DATA=\"/srv/afc data\"\n")
        self.assertEqual(datadir.data_dir({}, self.env_file), "/srv/afc data")      # the last line, quotes off

    def test_unset_is_a_clear_error_with_the_fix(self):
        for env, f in (({}, self.env_file), ({"AFCLAUDE_DATA": "  "}, self.env_file)):
            with self.assertRaises(datadir.DataDirError) as cm:
                datadir.data_dir(env, f)
            self.assertIn(MESSAGE, str(cm.exception))
            self.assertIn("afclaude setup", str(cm.exception))
        self.write_env("OTHER=1\n")
        with self.assertRaises(datadir.DataDirError):
            datadir.data_dir({}, self.env_file)

    def test_a_relative_path_is_refused(self):
        with self.assertRaises(datadir.DataDirError) as cm:
            datadir.data_dir({"AFCLAUDE_DATA": "data"}, self.env_file)
        self.assertIn("absolute", str(cm.exception))

    def test_the_image_never_reads_a_file(self):
        self.write_env("AFCLAUDE_DATA=/host/path\n")
        with self.assertRaises(datadir.DataDirError):
            datadir.data_dir({"AFCLAUDE_IN_CONTAINER": "1"}, self.env_file)
        self.assertEqual(datadir.data_dir({"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_DATA": "/app/data"}, self.env_file),
                         "/app/data")

    def test_current_db(self):
        with mock.patch.object(store, "DB_PATH", ""), mock.patch.dict(os.environ, {"AFCLAUDE_DB": ""}), \
                mock.patch.dict(os.environ, {"AFCLAUDE_DATA": "/srv/x"}):
            self.assertEqual(store.current_db(), "/srv/x/afclaude.db")
            with mock.patch.dict(os.environ, {"AFCLAUDE_DB": "/o/other.db"}):
                self.assertEqual(store.current_db(), "/o/other.db")     # an explicit file is not a default
        with mock.patch.object(store, "DB_PATH", ""), mock.patch.dict(os.environ, {"AFCLAUDE_DB": "", "AFCLAUDE_DATA": ""}), \
                mock.patch.object(datadir, "ENV_FILE", self.env_file):
            with self.assertRaises(store.DataDirError):
                store.current_db()
            self.assertFalse(store._is_current_db("/x.db"))


def farm(test, env_line=True):
    """A copy of the code in a temp directory (a checkout of its own: datadir.py finds docker/.env next to itself)
    with a data folder holding an initialised database. -> (code dir, data dir)."""
    root = tempfile.mkdtemp(prefix="afc-farm-")
    test.addCleanup(shutil.rmtree, root, True)
    code, data = os.path.join(root, "code"), os.path.join(root, "data")
    os.makedirs(os.path.join(code, "docker"))
    os.makedirs(os.path.join(code, ".git"))      # a live checkout (.git is a directory)
    os.makedirs(data)
    for name in os.listdir(HERE):
        if name.endswith(".py") and not name.startswith("test"):
            shutil.copy(os.path.join(HERE, name), code)
    for sub in ("hooks", "prompts", "dashboard"):
        shutil.copytree(os.path.join(HERE, sub), os.path.join(code, sub), ignore=shutil.ignore_patterns("node_modules", "__pycache__"))
    if env_line:
        with open(os.path.join(code, "docker", ".env"), "w") as fh:
            fh.write(f"AFCLAUDE_DATA={data}\n")
    return code, data


def clean_env(**extra):
    env = {"PATH": os.environ.get("PATH", "/usr/bin"), "HOME": os.environ.get("HOME", "/"), "PYTHONDONTWRITEBYTECODE": "1"}
    env.update(extra)
    return env


class AtShim(unittest.TestCase):
    """The real at-shim, started with the environment its two callers use (the sampler's weekly-reset samples, the
    usage review's jobs): 24.12. it had no AFCLAUDE_DATA there, and AFClaude paused itself at the weekly reset."""

    def test_the_callers_environment_is_enough_to_store_a_job(self):
        d = tempfile.mkdtemp(prefix="afc-at-")
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.dict(os.environ, {"AFCLAUDE_DATA": d}):
            env = ka.at_env()
        self.assertEqual((env["AFCLAUDE_DATA"], env["TZ"]), (d, "UTC"))
        subprocess.run([PY, os.path.join(HERE, "store.py"), "init"], env=env, check=True, capture_output=True, timeout=60)
        shim = [PY, os.path.join(HERE, "docker", "at_shim.py")]
        r = subprocess.run(shim + ["--on-interrupt", "rerun", "-t", "203101021656"], input="echo x\n", text=True,
                           capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("at 2031-01-02 16:56 UTC", r.stderr)
        listed = subprocess.run(shim + ["-l"], text=True, capture_output=True, env=env, timeout=60)
        self.assertIn("echo x", listed.stdout)

    def test_a_job_is_stored_when_only_the_container_may_write(self):
        d = tempfile.mkdtemp(prefix="afc-at-")
        self.addCleanup(shutil.rmtree, d, True)
        with mock.patch.dict(os.environ, {"AFCLAUDE_DATA": d, "AFCLAUDE_IN_CONTAINER": "1"}):
            os.environ.pop("AFCLAUDE_DB", None)
            env = ka.at_env()
        subprocess.run([PY, os.path.join(HERE, "store.py"), "init"], env=env, check=True, capture_output=True, timeout=60)
        with contextlib.closing(sqlite3.connect(os.path.join(d, "afclaude.db"))) as conn, conn:
            conn.execute("INSERT OR REPLACE INTO meta (key, value) VALUES (?, 'container')", (store.WRITERS_KEY,))
        r = subprocess.run([PY, os.path.join(HERE, "docker", "at_shim.py"), "--on-interrupt", "rerun", "-t", "203101021656"],
                           input="echo x\n", text=True, capture_output=True, env=env, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_the_database_override_goes_along(self):
        with mock.patch.dict(os.environ, {"AFCLAUDE_DATA": "/d", "AFCLAUDE_DB": "/d/other.db"}):
            self.assertEqual(ka.at_env()["AFCLAUDE_DB"], "/d/other.db")

    def test_both_callers_use_it(self):
        for name in ("usage_sampler.py", "usage_review.py"):
            calls = re.findall(r'subprocess\.run\(\["at",.*?env=([^\n]*)\)\n', read(name), re.S)
            self.assertEqual(calls, ["ka.at_env()"], name)


class Readers(unittest.TestCase):
    """The modules that had `$AFCLAUDE_DATA_DIR` or `$DISPATCHER_DATA_DIR` with a default under the checkout."""

    def run_py(self, code, snippet, env):
        return subprocess.run([PY, "-c", "import sys; sys.path.insert(0, %r)\n%s" % (code, snippet)], cwd=code, env=env,
                              capture_output=True, text=True, timeout=120)

    def test_each_reader_follows_afclaude_data_and_fails_without(self):
        code, data = farm(self, env_line=False)
        for mod in ("pacing", "run_metrics", "stage_eta", "usage_model", "dispatcher", "web"):
            attr = "DATA" if mod == "web" else "DATA_DIR"
            snippet = f"import {mod}; print({mod}.{attr})"
            ok = self.run_py(code, snippet, clean_env(AFCLAUDE_DATA=data))
            self.assertEqual((ok.returncode, ok.stdout.strip()), (0, data), f"{mod}: {ok.stderr[-300:]}")
            bad = self.run_py(code, snippet, clean_env())
            self.assertNotEqual(bad.returncode, 0, mod)
            self.assertIn(MESSAGE, bad.stderr, mod)

    def test_the_old_overrides_are_gone(self):
        code, data = farm(self, env_line=False)
        r = self.run_py(code, "import pacing; print(pacing.DATA_DIR)",
                        clean_env(AFCLAUDE_DATA=data, AFCLAUDE_DATA_DIR="/elsewhere", DISPATCHER_DATA_DIR="/elsewhere"))
        self.assertEqual(r.stdout.strip(), data)

    def test_afclaude_config_looks_its_files_up_when_used_not_when_imported(self):
        code, data = farm(self, env_line=False)
        r = self.run_py(code, "import afclaude_config as c; print(c.user_model_file()); print(c.dispatcher_config_file())",
                        clean_env(AFCLAUDE_DATA=data))
        self.assertEqual(r.stdout.split(), [os.path.join(data, "user_model.json"), os.path.join(data, "dispatcher.json")])
        r = self.run_py(code, "import afclaude_config, store\ntry:\n    afclaude_config.user_model_file()\nexcept ValueError as e:\n    print(e)",
                        clean_env())
        self.assertIn(MESSAGE, r.stdout)           # importing is harmless, the use is not

    def test_importing_store_needs_no_data_dir_but_its_path_does(self):
        code, data = farm(self, env_line=False)
        r = self.run_py(code, "import store\ntry:\n    store.DB_PATH\nexcept store.DataDirError as e:\n    print('refused:', e)",
                        clean_env())
        self.assertIn("refused: " + MESSAGE, r.stdout)


class Packaging(unittest.TestCase):
    """compose, the image and the entrypoint."""

    def test_compose_requires_it_and_names_the_in_container_path(self):
        text = read("docker", "compose.services.yml")
        self.assertIn("${AFCLAUDE_DATA:?", text)
        self.assertIn("AFCLAUDE_DATA: /app/data", text)

    def test_compose_stops_before_any_container_when_unset(self):
        if shutil.which("docker") is None:
            self.skipTest("no docker")
        r = subprocess.run(["docker", "compose", "--env-file", os.devnull, "-f", os.path.join(HERE, "docker", "compose.services.yml"), "config"],
                           env=clean_env(AFCLAUDE_HOST_NAME="test-host", AFCLAUDE_HOST_REPO="/nonexistent/repo", AFCLAUDE_BRIDGE_USER="nobody",
                                         HOST_HOME="/nonexistent/home"), capture_output=True, text=True, timeout=60, cwd=HERE)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("AFCLAUDE_DATA is not set", r.stderr)

    def test_the_image_names_the_mount_point(self):
        self.assertRegex(read("docker", "Dockerfile"), r"AFCLAUDE_DATA=\$\{APP\}/data")

    def test_the_entrypoint_checks_the_mount_before_anything_else_runs(self):
        text = read("docker", "entrypoint.sh")
        first = text.index('python3 "$D/service.py" check-mount')
        for later in ('store.py" fence-status', 'store.py" migrate', "mkdir -p"):
            self.assertLess(first, text.index(later), later)

    def test_check_mount_refuses_when_unset_and_when_not_mounted(self):
        with mock.patch.object(store, "DB_PATH", ""), mock.patch.dict(os.environ, {"AFCLAUDE_DB": "", "AFCLAUDE_DATA": ""}), \
                mock.patch.object(datadir, "ENV_FILE", "/nonexistent/.env"), mock.patch.object(sys, "stderr", io.StringIO()) as err:
            self.assertEqual(service.main(["check-mount", "runner"]), service.EXIT_REFUSED)
        self.assertIn(MESSAGE, err.getvalue())
        with mock.patch.object(store, "DB_PATH", ""), mock.patch.dict(os.environ, {"AFCLAUDE_DB": "", "AFCLAUDE_DATA": "/app/data"}), \
                mock.patch.object(sys, "stderr", io.StringIO()) as err:
            with mock.patch.object(service, "MOUNTINFO", os.devnull):
                self.assertEqual(service.main(["check-mount", "web"]), service.EXIT_REFUSED)
        self.assertIn("not a mounted volume", err.getvalue())


# The host-side processes that open the install's data from the checkout (the repo's .claude/settings.json hooks and
# allowed commands, the user-level hook, the MCP registration, the operator CLIs). Each must find the data folder with
# the setup's env file alone (no AFCLAUDE_DATA in the process environment: the live hooks and the stdio registration
# have none) and fail with the setup's message when there is nothing to find.
SESSION = {"session_id": "abc", "cwd": "%(code)s", "source": "startup"}
HOST_ENTRIES = {
    "store.py": (["store.py", "fence-status"], None),
    "tasks.py": (["tasks.py", "project", "list"], None),
    "keepalive.py": (["keepalive.py", "--session-rules", "manager"], None),
    "permission_prompt.py": (["permission_prompt.py"], SESSION),
    "decisions.py": (["decisions.py", "hook", "--part", "1", "--of", "3"], SESSION),
    "usage_report.py": (["usage_report.py", "--help"], None),
    "backup.py": (["backup.py", "list"], None),
    "hooks/delegation_reminder.py": (["hooks/delegation_reminder.py"], SESSION),
    "mcp_server.py": (["-c", "import mcp_server; mcp_server.store.connect(None).close()"], None),
}
# named by the settings or the docs but never opening the data folder, or not run from a host checkout
NO_DATA_ENTRIES = {
    "identity_hook.py": "stamps the caller's identity from the hook payload; no database",
    "tools/write_docs.py": "writes the generated doc parts; reads no data",
    "tools/deploy.py": "reads AFCLAUDE_DATA itself (environment, else docker/.env) and refuses without it (test_deploy)",
}


class HostEntryPoints(unittest.TestCase):

    def settings_scripts(self):
        """Every script the checked-in settings name: hook commands and allowed `python3 X` commands."""
        import re
        d = json.loads(read(".claude", "settings.json"))
        cmds = [h["command"] for g in d["hooks"].values() for e in g for h in e["hooks"]]
        cmds += [a for a in d["permissions"]["allow"] if "python3 " in a]
        return {m for c in cmds for m in re.findall(r"([\w./]+\.py)", c.replace("$CLAUDE_PROJECT_DIR/", ""))}

    def test_every_script_the_settings_name_is_covered(self):
        named = self.settings_scripts() | {"hooks/delegation_reminder.py", "mcp_server.py"}
        self.assertTrue({"tasks.py", "keepalive.py", "decisions.py"} <= named, named)
        for script in sorted(named):
            self.assertTrue(script in HOST_ENTRIES or script in NO_DATA_ENTRIES,
                            f"{script} is named by .claude/settings.json or the MCP registration: add it to "
                            "HOST_ENTRIES (and prove it finds AFCLAUDE_DATA) or to NO_DATA_ENTRIES with a reason")

    def run_entry(self, code, argv, payload, env):
        stdin = json.dumps({k: (v % {"code": code} if isinstance(v, str) else v) for k, v in payload.items()}) if payload else ""
        return subprocess.run([PY, *argv], cwd=code, env=env, input=stdin, capture_output=True, text=True, timeout=120)

    def test_each_finds_the_data_folder_through_the_setups_env_file(self):
        code, data = farm(self)
        store_init = subprocess.run([PY, "store.py", "init"], cwd=code, env=clean_env(), capture_output=True, text=True)
        self.assertEqual(store_init.returncode, 0, store_init.stderr)
        self.assertTrue(os.path.isfile(os.path.join(data, "afclaude.db")))
        for name, (argv, payload) in HOST_ENTRIES.items():
            r = self.run_entry(code, argv, payload, clean_env(AFCLAUDE_DIRS=code))
            self.assertNotIn(MESSAGE, r.stdout + r.stderr, name)
            self.assertEqual(r.returncode, 0, f"{name}: {(r.stdout + r.stderr)[-300:]}")

    def test_each_fails_clearly_when_there_is_nothing_to_find(self):
        code, data = farm(self, env_line=False)
        for name, (argv, payload) in HOST_ENTRIES.items():
            r = self.run_entry(code, argv, payload, clean_env(AFCLAUDE_DIRS=code))
            self.assertIn(MESSAGE, r.stdout + r.stderr, name)

    def worktree(self):
        code, data = farm(self, env_line=False)
        os.rmdir(os.path.join(code, ".git"))
        with open(os.path.join(code, ".git"), "w") as fh:
            fh.write("gitdir: /main/.git/worktrees/wt\n")
        return code

    def test_the_settings_hooks_in_a_worktree_say_could_not_be_built_without_a_traceback(self):
        code = self.worktree()
        for argv, payload in (HOST_ENTRIES["keepalive.py"], HOST_ENTRIES["decisions.py"]):
            r = self.run_entry(code, argv, payload, clean_env())
            self.assertEqual(r.returncode, 0, r.stderr[-300:])
            self.assertIn("could not be built" if "keepalive" in argv[0] else "could NOT be built", r.stdout)
            self.assertNotIn("Traceback", r.stderr)

    def test_worker_wait_in_a_worktree_gets_its_own_exit_code(self):
        code = self.worktree()
        r = subprocess.run([PY, "tasks.py", "worker", "wait", "x"], cwd=code, env=clean_env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 4)
        self.assertIn("from the main checkout /main", r.stderr)

    def test_a_worktree_still_gets_its_local_answer(self):
        code, data = farm(self, env_line=False)
        os.rmdir(os.path.join(code, ".git"))
        with open(os.path.join(code, ".git"), "w") as fh:
            fh.write("gitdir: /main/.git/worktrees/wt\n")
        r = subprocess.run([PY, "tasks.py", "project", "list"], cwd=code, env=clean_env(), capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        self.assertIn("run tasks.py from the main checkout /main", r.stderr)
        self.assertNotIn("Traceback", r.stderr)


class Setup(unittest.TestCase):
    """setup_cli.run against stubs: the questions, the refusals, the saved line, the restore branch."""

    def setUp(self):
        self.d = tempfile.mkdtemp(prefix="afc-setup-")
        self.addCleanup(shutil.rmtree, self.d, True)
        self.env_file = os.path.join(self.d, "env")
        self.out = []

    def answers(self, *a):
        it = iter(a)
        self.asked = []

        def ask(prompt):
            self.asked.append(prompt)
            return next(it)
        return ask

    def run_setup(self, *answers, restore=None, environ=None):
        return setup_cli.run(self.answers(*answers), self.out.append, env_file=self.env_file,
                             environ={} if environ is None else environ, restore=restore)

    def test_an_interrupted_setup_says_what_is_true_for_the_part_it_was_in(self):
        for env, want, never in (({}, "python3 afclaude.py setup", "stay saved"),
                                 ({"AFCLAUDE_IN_CONTAINER": "1"}, "steps it had finished stay saved", "python3")):
            with self.subTest(env=env), mock.patch.dict(os.environ, env), mock.patch.object(setup_cli, "run", side_effect=KeyboardInterrupt), \
                    mock.patch("sys.stderr", new_callable=io.StringIO) as err:
                if not env:
                    os.environ.pop("AFCLAUDE_IN_CONTAINER", None)
                self.assertEqual(setup_cli.main([]), 1)
                self.assertIn(want, err.getvalue())
                self.assertNotIn(never, err.getvalue())

    def test_a_new_install_asks_for_the_folder_and_saves_it(self):
        folder = os.path.join(self.d, "afc-data")
        self.assertEqual(self.run_setup(folder, "new"), 0)
        self.assertTrue(os.path.isdir(folder))
        self.assertEqual(datadir.data_dir({}, self.env_file), folder)
        self.assertEqual(oct(os.stat(self.env_file).st_mode & 0o777), "0o600")
        self.assertIn("no default", self.asked[0])
        conn = store.connect(os.path.join(folder, "afclaude.db"))   # opens without create: the database is there
        self.addCleanup(conn.close)
        self.assertEqual(int(conn.execute("SELECT value FROM meta WHERE key='schema_version'").fetchone()[0]), store.SCHEMA_VERSION)

    def test_a_new_database_that_cannot_be_created_saves_nothing(self):
        folder = os.path.join(self.d, "afc-data")
        with mock.patch.object(store, "connect", side_effect=store.DBError("disk full", "io")):
            with self.assertRaises(setup_cli.SetupError) as cm:
                self.run_setup(folder, "new")
        self.assertIn("disk full", str(cm.exception))
        self.assertFalse(os.path.exists(self.env_file))

    def test_an_empty_or_relative_answer_is_refused_and_asked_again(self):
        folder = os.path.join(self.d, "afc-data")
        self.run_setup("", "data", folder, "new")
        self.assertEqual([o.startswith("refused") for o in self.out[:2]], [True, True])
        self.assertEqual(datadir.data_dir({}, self.env_file), folder)

    def test_no_valid_answer_changes_nothing(self):
        with self.assertRaises(setup_cli.SetupError):
            self.run_setup("", "", "")
        self.assertFalse(os.path.exists(self.env_file))

    def test_the_other_lines_of_the_env_file_stay(self):
        with open(self.env_file, "w") as fh:
            fh.write("AFCLAUDE_HOST_REPO=/r\nAFCLAUDE_SCHEDULER=runner\n")
        self.run_setup(os.path.join(self.d, "d"), "new")
        with open(self.env_file) as fh:
            text = fh.read().splitlines()
        self.assertEqual(text[:2], ["AFCLAUDE_HOST_REPO=/r", "AFCLAUDE_SCHEDULER=runner"])
        self.assertEqual(text[2], "AFCLAUDE_DATA=" + os.path.join(self.d, "d"))

    def test_a_chosen_folder_is_not_changed_and_a_finished_setup_is_done(self):
        folder = os.path.join(self.d, "chosen")
        os.makedirs(folder)
        open(os.path.join(folder, "afclaude.db"), "w").close()
        with open(self.env_file, "w") as fh:
            fh.write(f"AFCLAUDE_DATA={folder}\n")
        self.assertEqual(self.run_setup(), 0)
        self.assertEqual(self.asked, [])
        self.assertIn("done", self.out[-1])
        with self.assertRaises(setup_cli.SetupError):
            setup_cli.save_choice(self.env_file, os.path.join(self.d, "other"))

    def test_a_folder_that_holds_a_database_is_refused(self):
        folder = os.path.join(self.d, "has")
        os.makedirs(folder)
        open(os.path.join(folder, "afclaude.db"), "w").close()
        with self.assertRaises(setup_cli.SetupError) as cm:
            self.run_setup(folder)
        self.assertIn("already holds a database", str(cm.exception))
        self.assertFalse(os.path.exists(self.env_file))

    def test_refused_in_a_container_and_with_afclaude_db_set(self):
        for env in ({"AFCLAUDE_IN_CONTAINER": "1"}, {"AFCLAUDE_DB": "/x.db"}):
            with self.assertRaises(setup_cli.SetupError):
                self.run_setup(environ=env)
        self.assertEqual(self.asked, [])

    def test_restore_calls_the_bundle_restore_then_saves(self):
        folder, bundle = os.path.join(self.d, "r"), os.path.join(self.d, "b.tar")
        open(bundle, "w").close()
        calls = []

        def stub(b, into):
            calls.append((b, into, os.environ.get("AFCLAUDE_DATA")))
            return {"db": os.path.join(into, "afclaude.db"), "paused": True}
        self.assertEqual(self.run_setup(folder, "restore", bundle, restore=stub), 0)
        self.assertEqual(calls, [(bundle, folder, folder)])          # AFCLAUDE_DATA names the target while it runs
        self.assertNotEqual(os.environ.get("AFCLAUDE_DATA"), folder)
        self.assertEqual(datadir.data_dir({}, self.env_file), folder)
        self.assertTrue(any("paused" in o for o in self.out))

    def test_the_env_file_is_replaced_whole_and_keeps_its_mode(self):
        with open(self.env_file, "w") as fh:
            fh.write("A=1\n")
        os.chmod(self.env_file, 0o640)
        setup_cli.save_choice(self.env_file, os.path.join(self.d, "d"))
        self.assertEqual(oct(os.stat(self.env_file).st_mode & 0o777), "0o640")
        self.assertEqual(os.listdir(self.d), ["env"])                       # no temp file left
        with mock.patch.object(os, "replace", side_effect=OSError("disk")), self.assertRaises(OSError):
            setup_cli.save_choice(self.env_file, os.path.join(self.d, "d"))
        self.assertEqual(os.listdir(self.d), ["env"])
        with open(self.env_file) as fh:
            self.assertIn("A=1", fh.read())

    def test_a_failed_restore_saves_nothing_and_says_why(self):
        folder, bundle = os.path.join(self.d, "r"), os.path.join(self.d, "b.tar")
        open(bundle, "w").close()

        def boom(b, into):
            raise RuntimeError("bundle is damaged")
        with self.assertRaises(setup_cli.SetupError) as cm:
            self.run_setup(folder, "restore", bundle, restore=boom)
        self.assertIn("bundle is damaged", str(cm.exception))
        self.assertFalse(os.path.exists(self.env_file))
        with self.assertRaises(setup_cli.SetupError):                  # a missing bundle
            self.run_setup(folder, "restore", os.path.join(self.d, "none.tar"), restore=boom)

    def test_a_real_restore_from_a_bundle(self):
        import backup
        src = os.path.join(self.d, "src.db")
        store.connect(src, create=True).close()
        bundle = backup.create(os.path.join(self.d, "out"), src)["path"]
        folder = os.path.join(self.d, "restored")
        self.assertEqual(self.run_setup(folder, "restore", bundle), 0)
        self.assertTrue(os.path.isfile(os.path.join(folder, "afclaude.db")))
        self.assertEqual(datadir.data_dir({}, self.env_file), folder)


if __name__ == "__main__":
    unittest.main()
