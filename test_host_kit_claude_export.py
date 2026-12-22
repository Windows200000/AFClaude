#!/usr/bin/env python3
"""Offline tests for the host kit's export commands (phase 5d X4, kit version 10): docker/host-kit/host_exec.py's
`claude-export list|tar|version` and `claude-purge-dry-run`: path validation (inside the allowed config dir or root, no
symlink anywhere in a path), the listing (links listed, never followed), the tar with a sha256 per file, a file that changes
during its read (re-read once, then the call fails), the data directory refused, and the purge dry-run's fixed shape and
config dir. Temporary directories and a stub `claude` script only; nothing is signalled."""
import testenv  # noqa: F401  (first: hermetic env)

import hashlib
import io
import json
import os
import stat
import subprocess
import sys
import tarfile
import unittest
from unittest import mock

from test_host_kit import TempDir, load_he, run_exec, shared_until, write_json, HERE  # noqa: E402

CLAUDE_STUB = '#!/bin/sh\nif [ "$1" = "--version" ]; then echo "9.9.9 (Claude Code)"; exit 0; fi\necho "args: $*"\necho "cfg: ${CLAUDE_CONFIG_DIR:-unset}"\n'


def put(path, data=b"x"):
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as fh:
        fh.write(data if isinstance(data, bytes) else data.encode())


class Export(TempDir):
    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "home")
        self.cfgdir = os.path.join(self.tmp, "cfg")             # a config dir listed in host.json as `afc`
        self.claude = os.path.join(self.tmp, "claude-stub")
        put(self.claude, CLAUDE_STUB)
        os.chmod(self.claude, 0o755)
        os.makedirs(os.path.join(self.home, ".claude"))
        os.makedirs(self.cfgdir)
        write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir}, claude=self.claude, claude_config_mode="shared",
                                        claude_config_shared_until=shared_until()))

    def run_cmd(self, command, stdin=b""):
        return run_exec(command, self.hj, stdin=stdin, home=self.home)

    def listing(self, command):
        r = self.run_cmd(command)
        self.assertEqual(r.returncode, 0, r.stderr)
        lines = [json.loads(x) for x in r.stdout.decode().splitlines()]
        self.assertEqual(lines[-1], {"end": len(lines) - 2})
        return lines[0], {e["p"]: e for e in lines[1:-1]}

    def tar(self, scope, ident, paths):
        r = self.run_cmd(f"claude-export tar {scope} {ident}", json.dumps(paths).encode())
        if r.returncode != 0:
            return r, None
        with tarfile.open(fileobj=io.BytesIO(r.stdout), mode="r:") as tar:
            return r, {m.name: (tar.extractfile(m).read(), m.pax_headers.get("AFCLAUDE.sha256"), m.mtime) for m in tar.getmembers()}


class List(Export):
    def test_a_config_dir_is_listed_with_kinds_and_links_are_not_followed(self):
        put(f"{self.cfgdir}/projects/p/a.jsonl", "abc")
        put(f"{self.cfgdir}/settings.json", "{}")
        outside = os.path.join(self.tmp, "outside")
        put(f"{outside}/secret", "s3cret")
        os.symlink(outside, f"{self.cfgdir}/linkdir")
        os.symlink("settings.json", f"{self.cfgdir}/linkfile")
        base, ents = self.listing("claude-export list config afc")
        self.assertEqual(base, {"base": os.path.realpath(self.cfgdir)})
        self.assertEqual({p: e["t"] for p, e in ents.items()},
                         {"projects": "d", "projects/p": "d", "projects/p/a.jsonl": "f", "settings.json": "f",
                          "linkdir": "l", "linkfile": "l"})
        self.assertEqual(ents["linkdir"]["to"], outside)
        self.assertEqual(ents["projects/p/a.jsonl"]["s"], 3)
        self.assertNotIn("linkdir/secret", ents)

    def test_default_is_the_home_claude_dir_and_roots_are_by_index(self):
        put(f"{self.home}/.claude/settings.json", "{}")
        put(f"{self.root}/CLAUDE.md", "rules")
        put(f"{self.root}/repo/big", "x")
        put(f"{self.root}/.claude/settings.json", "{}")
        put(f"{self.root}/.claude/settings.local.json", "owner local")
        put(f"{self.root}/.claude/hooks/guard.sh", "g")
        put(f"{self.root}/.env", "SECRET")
        _b, ents = self.listing("claude-export list config default")
        self.assertEqual(set(ents), {"settings.json"})
        _b, ents = self.listing("claude-export list root 0 CLAUDE.md .claude")
        self.assertEqual(set(ents), {"CLAUDE.md", ".claude", ".claude/settings.json", ".claude/hooks", ".claude/hooks/guard.sh"})
        self.assertNotIn(".claude/settings.local.json", ents)          # only what the root scope may read
        self.assertEqual(self.run_cmd("claude-export list root 0").returncode, 126)          # a root listing needs prefixes

    def test_a_projects_local_files_are_listed_and_nothing_else_of_it(self):
        """Phase 5e G2: BACKLOG.md and backlog/ of a project directory below the root; the same names as
        project_docs.PROJECT_LOCAL_*, and no hidden component, no repo file, no file of the root itself."""
        put(f"{self.root}/work/proj/BACKLOG.md", "b")
        put(f"{self.root}/work/proj/backlog/note.md", "n")
        put(f"{self.root}/work/proj/backlog/deep/more.md", "m")
        put(f"{self.root}/work/proj/docker/.env", "SECRET")
        put(f"{self.root}/work/proj/.git/config", "g")
        put(f"{self.root}/BACKLOG.md", "the root has none: no project there")
        put(f"{self.root}/work/proj/sub/BACKLOG.md", "too deep")
        put(f"{self.root}/proj2/BACKLOG.md", "a project one level below the root")
        _b, ents = self.listing("claude-export list root 0 work/proj/BACKLOG.md work/proj/backlog")
        self.assertEqual(set(ents), {"work/proj/BACKLOG.md", "work/proj/backlog", "work/proj/backlog/note.md",
                                     "work/proj/backlog/deep", "work/proj/backlog/deep/more.md"})
        self.assertEqual(set(self.listing("claude-export list root 0 proj2/BACKLOG.md")[1]), {"proj2/BACKLOG.md"})
        # D-401: only *.md of a project's backlog/ is listed and carried: pytest imports a conftest.py it finds in the clone
        for bad in ("conftest.py", "__init__.py", "x.py", "n/run.sh", "x.txt", "CLAUDE.md", "n/agents.md"):
            put(f"{self.root}/work/proj/backlog/{bad}", "import os")
        _b, ents = self.listing("claude-export list root 0 work/proj/backlog")
        self.assertEqual(set(ents), {"work/proj/backlog", "work/proj/backlog/note.md", "work/proj/backlog/deep",
                                     "work/proj/backlog/deep/more.md", "work/proj/backlog/n"})
        r = self.run_cmd("claude-export tar root 0", json.dumps(["work/proj/backlog/conftest.py"]).encode())
        self.assertEqual(r.returncode, 126)
        r = self.run_cmd("claude-export tar root 0", json.dumps(["work/proj/backlog/note.md"]).encode())
        self.assertEqual(r.returncode, 0, r.stderr)
        for cmd in ("claude-export list root 0 work/proj/docker/.env", "claude-export list root 0 work/proj/.git",
                    "claude-export list root 0 work/proj", "claude-export list root 0 BACKLOG.md",
                    "claude-export list root 0 work/proj/.hidden/backlog", "claude-export list root 0 work/proj/sub/BACKLOG.md"):
            self.assertEqual(self.run_cmd(cmd).returncode, 126, cmd)

    def test_the_json_scope_is_the_one_file_and_default_lives_in_home(self):
        put(f"{self.home}/.claude.json", "{}")
        put(f"{self.cfgdir}/.claude.json", "{}")
        put(f"{self.home}/.claude/other", "x")
        base, ents = self.listing("claude-export list json default")
        self.assertEqual((base["base"], set(ents)), (os.path.realpath(self.home), {".claude.json"}))
        base, ents = self.listing("claude-export list json afc")
        self.assertEqual((base["base"], set(ents)), (os.path.realpath(self.cfgdir), {".claude.json"}))
        self.assertEqual(self.run_cmd("claude-export list json afc settings.json").returncode, 126)
        os.unlink(f"{self.home}/.claude.json")
        self.assertEqual(self.listing("claude-export list json default")[1], {})

    def test_the_root_scope_reads_nothing_but_the_claude_files(self):
        put(f"{self.root}/.env", "SECRET")
        put(f"{self.root}/repo/big", "x")
        put(f"{self.root}/.claude/settings.local.json", "owner local")
        put(f"{self.root}/.claude/hooks/guard.sh", "g")
        put(f"{self.root}/CLAUDE.md", "rules")
        for cmd in ("claude-export list root 0 .env", "claude-export list root 0 repo", "claude-export list root 0 .claude/settings.local.json",
                    "claude-export list root 0 .claude/other", "claude-export list root 0 .."):
            self.assertEqual(self.run_cmd(cmd).returncode, 126, cmd)
        for paths in ([".env"], ["repo/big"], [".claude/settings.local.json"], [".claude"], [".claude/hooks"], ["CLAUDE.md", ".env"]):
            r, got = self.tar("root", "0", paths)
            self.assertEqual(r.returncode, 126, paths)
            self.assertNotIn(b"SECRET", r.stdout)
        r, got = self.tar("root", "0", ["CLAUDE.md", ".claude/hooks/guard.sh"])
        self.assertEqual((r.returncode, sorted(got)), (0, [".claude/hooks/guard.sh", "CLAUDE.md"]))

    def test_the_default_config_dir_is_open_only_while_host_json_says_shared(self):
        put(f"{self.home}/.claude/settings.json", "{}")
        put(f"{self.home}/.claude.json", "{}")
        write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir}, claude=self.claude))             # no mode: separate
        for cmd in ("claude-export list config default", "claude-export list json default"):
            r = self.run_cmd(cmd)
            self.assertEqual(r.returncode, 126, cmd)
            self.assertIn(b"claude_config_mode shared", r.stderr)
        self.assertEqual(self.run_cmd("claude-export tar json default", b'[".claude.json"]').returncode, 126)
        r = self.run_cmd(f"claude-purge-dry-run default {self.root}")                # the purge call is gated too
        self.assertEqual(r.returncode, 126, r.stderr)
        # a config_dirs entry that points at ~/.claude opens it under another id: refused too
        write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir, "sneaky": os.path.join(self.home, ".claude")}, claude=self.claude))
        for cmd in ("claude-export list config sneaky", f"claude-purge-dry-run sneaky {self.root}"):
            self.assertEqual(self.run_cmd(cmd).returncode, 126, cmd)
        write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir}, claude=self.claude))
        self.assertEqual(self.run_cmd("claude-export list config afc").returncode, 0)                      # a listed dir is fine
        write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir}, claude=self.claude, claude_config_mode="shared",
                                        claude_config_shared_until=shared_until()))
        self.assertEqual(self.run_cmd("claude-export list config default").returncode, 0)
        write_json(self.hj, self.config(claude=self.claude, claude_config_mode="both"))
        self.assertEqual(self.run_cmd("kit-version").returncode, 126)                                      # a bad mode refuses everything

    def test_shared_is_closed_after_its_end_date_and_with_a_missing_or_broken_one(self):
        """D-416: the date only ever closes the default folder; everything else of the kit goes on."""
        put(f"{self.home}/.claude/settings.json", "{}")
        put(f"{self.home}/.claude.json", "{}")
        gated = ("claude-export list config default", "claude-export list json default", "claude-export list config sneaky",
                 f"claude-purge-dry-run default {self.root}")

        def conf(**kw):
            write_json(self.hj, self.config(config_dirs={"afc": self.cfgdir, "sneaky": os.path.join(self.home, ".claude")},
                                            claude=self.claude, claude_config_mode="shared", **kw))
            answer = self.run_cmd("host-config get")
            self.assertEqual(answer.returncode, 0, kw)
            self.assertEqual(self.run_cmd("claude-export list config afc").returncode, 0, kw)
            return json.loads(answer.stdout)
        for days in (0.01, 14, 59.9):
            self.assertEqual(conf(claude_config_shared_until=shared_until(days))["claude_config_shared"], {"open": True, "why": ""})
            for cmd in gated[:3]:
                self.assertEqual(self.run_cmd(cmd).returncode, 0, cmd)
        good = shared_until()
        for why, kw in (("no end date", {}), ("no end date", {"claude_config_shared_until": None}),
                        ("ended at", {"claude_config_shared_until": shared_until(-0.001)}),
                        ("ended at", {"claude_config_shared_until": "0001-01-01T00:00:00Z"}),
                        ("days ahead", {"claude_config_shared_until": shared_until(61)}),
                        ("days ahead", {"claude_config_shared_until": "9999-12-31T23:59:59Z"}),
                        *(("malformed", {"claude_config_shared_until": v}) for v in
                          ("", "soon", good[:10], good[:-1], good + "\n", good[:-1] + "+09:00", "2027-13-01T00:00:00Z", 4102444800, True, [good], {}))):
            state = conf(**kw)["claude_config_shared"]
            self.assertFalse(state["open"], kw)
            self.assertIn(why, state["why"])
            for cmd in gated:
                r = self.run_cmd(cmd)
                self.assertEqual(r.returncode, 126, (cmd, kw))
                self.assertIn(why.encode(), r.stderr)
                self.assertIn(b"claude_config_mode", r.stderr)

    def test_refusals(self):
        for cmd in ("claude-export list config nope", "claude-export list root 7", "claude-export list etc x",
                    "claude-export list config afc ../x", "claude-export list config afc /abs", "claude-export list root x",
                    "claude-export list config", "claude-export", "claude-export tar config afc extra",
                    "claude-export version extra"):
            r = self.run_cmd(cmd)
            self.assertEqual(r.returncode, 126, (cmd, r.stderr))
            self.assertIn(b"denied", r.stderr)

    def test_a_link_in_the_way_of_a_prefix_is_refused_and_a_link_as_the_prefix_is_listed(self):
        outside = os.path.join(self.tmp, "outside")
        put(f"{outside}/x", "x")
        os.symlink(outside, f"{self.cfgdir}/projects")
        self.assertEqual(self.run_cmd("claude-export list config afc projects/x").returncode, 126)
        _b, ents = self.listing("claude-export list config afc projects")
        self.assertEqual({p: e["t"] for p, e in ents.items()}, {"projects": "l"})

    def test_a_config_dir_inside_the_data_dir_is_refused(self):
        os.symlink(self.data, f"{self.tmp}/viadata")
        cfg = self.config(config_dirs={"afc": self.cfgdir}, claude=self.claude)
        write_json(self.hj, cfg)
        put(f"{self.data}/f", "x")
        # a root that merely contains the data dir is fine, but exporting the data dir itself as a scope is not
        he = load_he(self.hj, home=self.home)
        he.cfg().roots.append(os.path.join(self.tmp, "viadata"))
        with self.assertRaises(SystemExit):
            he.export_base("root", str(len(he.cfg().roots) - 1))


class Tar(Export):
    def test_the_files_come_with_their_sha256_and_mtime(self):
        put(f"{self.cfgdir}/projects/p/a.jsonl", "abc")
        put(f"{self.cfgdir}/b", b"\x00\xffbinary")
        os.utime(f"{self.cfgdir}/b", (1_700_000_000, 1_700_000_000))
        r, got = self.tar("config", "afc", ["projects/p/a.jsonl", "b"])
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(got["projects/p/a.jsonl"][:2], (b"abc", hashlib.sha256(b"abc").hexdigest()))
        self.assertEqual(got["b"], (b"\x00\xffbinary", hashlib.sha256(b"\x00\xffbinary").hexdigest(), 1_700_000_000))

    def test_json_and_root_scopes(self):
        put(f"{self.home}/.claude.json", '{"a": 1}')
        put(f"{self.root}/CLAUDE.md", "rules")
        _r, got = self.tar("json", "default", [".claude.json"])
        self.assertEqual(got[".claude.json"][0], b'{"a": 1}')
        _r, got = self.tar("root", "0", ["CLAUDE.md"])
        self.assertEqual(got["CLAUDE.md"][0], b"rules")
        r, _ = self.tar("json", "default", ["other.json"])
        self.assertEqual(r.returncode, 126)

    def test_paths_outside_or_through_links_are_refused(self):
        outside = os.path.join(self.tmp, "outside")
        put(f"{outside}/secret", "s3cret")
        os.symlink(outside, f"{self.cfgdir}/projects")
        os.symlink(f"{outside}/secret", f"{self.cfgdir}/leak")
        put(f"{self.cfgdir}/ok", "ok")
        for paths in (["projects/secret"], ["leak"], ["../outside/secret"], ["/etc/passwd"], ["a//b"], ["./ok"], [""], [1]):
            r, got = self.tar("config", "afc", paths)
            self.assertEqual(r.returncode, 126, paths)
            self.assertNotIn(b"s3cret", r.stdout, paths)
        self.assertEqual(self.tar("config", "afc", ["ok", "ok"])[0].returncode, 126)          # twice
        self.assertEqual(self.tar("config", "afc", [])[0].returncode, 126)
        self.assertEqual(self.run_cmd("claude-export tar config afc", b"not json").returncode, 126)
        self.assertEqual(self.tar("config", "afc", ["missing"])[0].returncode, 126)
        os.mkdir(f"{self.cfgdir}/adir")
        self.assertEqual(self.tar("config", "afc", ["adir"])[0].returncode, 126)             # not a regular file
        os.mkfifo(f"{self.cfgdir}/fifo")
        self.assertEqual(self.tar("config", "afc", ["fifo"])[0].returncode, 126)             # opened without blocking

    def test_a_file_that_changes_during_its_read_is_read_again_then_the_call_fails(self):
        put(f"{self.cfgdir}/t.jsonl", "one")
        he = load_he(self.hj, home=self.home)
        base = os.path.realpath(self.cfgdir)
        calls = []

        def grow_once(b, rel):
            calls.append(rel)
            if len(calls) == 1:
                with open(os.path.join(b, rel), "ab") as fh:
                    fh.write(b" more")
        he.EXPORT_AFTER_READ = grow_once
        spool, st, digest = he.export_read(base, "t.jsonl")
        self.addCleanup(spool.close)
        self.assertEqual((spool.read(), len(calls)), (b"one more", 2))
        self.assertEqual(digest, hashlib.sha256(b"one more").hexdigest())

        def grow_always(b, rel):
            with open(os.path.join(b, rel), "ab") as fh:
                fh.write(b"+")
        he.EXPORT_AFTER_READ = grow_always
        with self.assertRaises(SystemExit) as cm:
            he.export_read(base, "t.jsonl")
        self.assertEqual(cm.exception.code, 126)

    def test_a_file_changing_through_the_real_command_fails_with_the_reason(self):
        put(f"{self.cfgdir}/t.jsonl", "one")
        # the hook cannot be set across a process: this runs the command with a module that appends on every read
        wrapper = os.path.join(self.tmp, "wrap.py")
        put(wrapper, f"import importlib.util, os, sys\nspec = importlib.util.spec_from_file_location('he', {os.path.join(HERE, 'docker', 'host-kit', 'host_exec.py')!r})\n"
                     "he = importlib.util.module_from_spec(spec); spec.loader.exec_module(he)\n"
                     "def grow(b, rel):\n    open(os.path.join(b, rel), 'ab').write(b'+')\n"
                     "he.EXPORT_AFTER_READ = grow\n"
                     "os.environ['SSH_ORIGINAL_COMMAND'] = 'claude-export tar config afc'\n"
                     "sys.exit(he.main())\n")
        import subprocess
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env.update(AFCLAUDE_HOST_JSON=self.hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, HOME=self.home)
        r = subprocess.run([sys.executable, wrapper], input=json.dumps(["t.jsonl"]).encode(), env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 126)
        self.assertIn(b"changed during the read", r.stderr)

    def test_the_stream_is_not_a_partial_success(self):
        put(f"{self.cfgdir}/ok", "ok")
        r, _ = self.tar("config", "afc", ["ok", "missing"])
        self.assertEqual(r.returncode, 126)             # the caller sees the rc and discards the partial stream


class Purge(Export):
    def test_the_dry_run_has_a_fixed_shape_and_the_config_dir_of_the_id(self):
        proj = os.path.join(self.root, "proj")
        os.makedirs(proj)
        r = self.run_cmd(f"claude-purge-dry-run afc {proj}")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout.decode().splitlines(), [f"args: purge --dry-run {os.path.realpath(proj)}", f"cfg: {self.cfgdir}"])
        link = os.path.join(self.root, "link")
        os.symlink(proj, link)                                    # the resolved path is what claude gets (no swap after the check)
        r = self.run_cmd(f"claude-purge-dry-run afc {link}")
        self.assertEqual(r.stdout.decode().splitlines()[0], f"args: purge --dry-run {os.path.realpath(proj)}")
        r = self.run_cmd(f"claude-purge-dry-run default {proj}")
        self.assertIn(b"cfg: unset", r.stdout)

    def test_refusals(self):
        outside = os.path.join(self.tmp, "outside")
        os.makedirs(outside)
        os.symlink(outside, f"{self.root}/escape")
        for cmd in (f"claude-purge-dry-run afc {outside}", f"claude-purge-dry-run afc {self.root}/escape",
                    f"claude-purge-dry-run afc {self.data}", "claude-purge-dry-run afc rel", f"claude-purge-dry-run nope {self.root}",
                    f"claude-purge-dry-run afc {self.root} extra", "claude-purge-dry-run afc"):
            r = self.run_cmd(cmd)
            self.assertEqual(r.returncode, 126, (cmd, r.stdout, r.stderr))
        for flag in ("--all", "-y"):          # nothing but the fixed shape reaches claude: no way to a real purge
            self.assertEqual(self.run_cmd(f"claude purge {flag}").returncode, 126)
            self.assertEqual(self.run_cmd(f"claude purge --dry-run {self.root}").returncode, 126)


class Version(Export):
    def test_the_claude_version(self):
        r = self.run_cmd("claude-export version")
        self.assertEqual((r.returncode, r.stdout), (0, b"9.9.9 (Claude Code)\n"))

    def host_id(self, mid_file):
        env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        env.update(AFCLAUDE_HOST_JSON=self.hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, AFCLAUDE_MACHINE_ID_FILE=mid_file)
        return subprocess.run([sys.executable, os.path.join(HERE, "docker", "host-kit", "host_exec.py"), "--run", "claude-export host-id"],
                              env=env, capture_output=True, timeout=60)

    def test_the_host_id_is_a_hash_of_the_machine_id_and_never_the_id(self):
        """D-401: the bundle records which host it came from; the raw machine id never leaves the host."""
        mid = os.path.join(self.tmp, "machine-id")
        put(mid, "sample-machine-one\n")
        r = self.host_id(mid)
        want = hashlib.sha256(b"afclaude-host-id\nsample-machine-one").hexdigest()
        self.assertEqual((r.returncode, r.stdout), (0, want.encode() + b"\n"))
        self.assertNotIn(b"sample-machine", r.stdout)
        put(mid, "sample-machine-two\n")
        self.assertNotEqual(self.host_id(mid).stdout, r.stdout)

    def test_no_machine_id_or_an_empty_one_is_a_denial_and_extra_arguments_are_refused(self):
        r = self.host_id(os.path.join(self.tmp, "absent"))
        self.assertEqual(r.returncode, 126)
        self.assertIn("can't be read", r.stderr.decode())
        mid = os.path.join(self.tmp, "empty")
        put(mid, "\n")
        r = self.host_id(mid)
        self.assertEqual(r.returncode, 126)
        self.assertIn("is empty", r.stderr.decode())
        self.assertEqual(self.run_cmd("claude-export host-id extra").returncode, 126)

    def test_the_machine_id_file_override_is_ignored_under_sshd(self):
        mid = os.path.join(self.tmp, "machine-id")
        put(mid, "abc\n")
        env = {"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": "claude-export host-id", "HOME": self.home,
               "AFCLAUDE_MACHINE_ID_FILE": mid, "AFCLAUDE_HOST_JSON": self.hj}
        r = subprocess.run([sys.executable, os.path.join(HERE, "docker", "host-kit", "host_exec.py")], env=env, capture_output=True, timeout=60)
        self.assertNotEqual(r.stdout.strip(), hashlib.sha256(b"afclaude-host-id\nabc").hexdigest().encode())


class Container(Export):
    """export.py's BridgeKit (the container side, on the branch that carries this patch) against the real kit: the bridge
    is replaced by a local `host_exec.py --run`."""

    def test_the_container_side_reads_the_real_kit(self):
        import shlex
        import export
        import host
        put(f"{self.cfgdir}/projects/p/a.jsonl", "abc")
        put(f"{self.cfgdir}/b", "bee")
        os.symlink("/etc", f"{self.cfgdir}/ln")
        proj = os.path.join(self.root, "proj")
        os.makedirs(proj)
        env = dict(AFCLAUDE_HOST_JSON=self.hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, HOME=self.home)
        he_path = os.path.join(HERE, "docker", "host-kit", "host_exec.py")
        with mock.patch.dict(os.environ, env), mock.patch.object(host, "in_container", lambda: True), \
                mock.patch.object(host, "ssh_argv", lambda remote, multiplex=True: [sys.executable, he_path, "--run", shlex.join(remote)]):
            kit = export.BridgeKit()
            kit.check()
            lst = kit.listing(export.Scope("config", "afc"))
            self.assertEqual({e.path: e.kind for e in lst.entries},
                             {"projects": "d", "projects/p": "d", "projects/p/a.jsonl": "f", "b": "f", "ln": "l"})
            dest = os.path.join(self.tmp, "dest")
            got = kit.fetch(export.Scope("config", "afc"), ["projects/p/a.jsonl", "b"], dest)
            self.assertEqual({k: (open(v.local, "rb").read(), v.sha256) for k, v in got.items()},
                             {"projects/p/a.jsonl": (b"abc", hashlib.sha256(b"abc").hexdigest()),
                              "b": (b"bee", hashlib.sha256(b"bee").hexdigest())})
            with self.assertRaises(export.ExportError):
                kit.fetch(export.Scope("config", "afc"), ["ln"], os.path.join(self.tmp, "dest2"))
            self.assertIn("purge --dry-run", kit.purge_plan("afc", proj))
            self.assertEqual(kit.claude_version(), "9.9.9 (Claude Code)")
            self.assertEqual(kit.host_config()["config_dirs"], {"afc": self.cfgdir})


    def test_a_file_changing_under_the_kit_reaches_the_owner_as_the_kits_reason(self):
        """The kit stops the stream at a member boundary: export.py must report the kit's own reason, not "damaged"."""
        import shlex
        import export
        import host
        put(f"{self.cfgdir}/a", "fine")
        put(f"{self.cfgdir}/t.jsonl", "one")
        wrapper = os.path.join(self.tmp, "wrap2.py")
        he_path = os.path.join(HERE, "docker", "host-kit", "host_exec.py")
        put(wrapper, f"import importlib.util, os, sys\nspec = importlib.util.spec_from_file_location('he', {he_path!r})\n"
                     "he = importlib.util.module_from_spec(spec); spec.loader.exec_module(he)\n"
                     "def grow(b, rel):\n    if rel == 't.jsonl':\n        open(os.path.join(b, rel), 'ab').write(b'+')\n"
                     "he.EXPORT_AFTER_READ = grow\n"
                     "os.environ['SSH_ORIGINAL_COMMAND'] = sys.argv[1]\n"
                     "sys.exit(he.main())\n")
        env = dict(AFCLAUDE_HOST_JSON=self.hj, AFCLAUDE_HOST_EXEC_LOG=os.devnull, HOME=self.home)
        with mock.patch.dict(os.environ, env), mock.patch.object(host, "in_container", lambda: True), \
                mock.patch.object(host, "ssh_argv", lambda remote, multiplex=True: [sys.executable, wrapper, shlex.join(remote)]):
            with self.assertRaises(export.ChangedUnderRead) as cm:
                export.BridgeKit().fetch(export.Scope("config", "afc"), ["a", "t.jsonl"], os.path.join(self.tmp, "d3"))
        self.assertIn("changed during the read", str(cm.exception))
        self.assertIn("t.jsonl", str(cm.exception))


class Pins(Export):
    def test_the_commands_are_registered(self):
        he = load_he(self.hj)
        self.assertIn("claude-export", he.COMMANDS)
        self.assertIn("claude-purge-dry-run", he.COMMANDS)

    def test_the_file_is_python_3_9_syntax(self):
        import ast
        with open(os.path.join(HERE, "docker", "host-kit", "host_exec.py")) as fh:
            ast.parse(fh.read(), feature_version=(3, 9))


if __name__ == "__main__":
    unittest.main()
