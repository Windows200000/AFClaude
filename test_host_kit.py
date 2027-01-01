#!/usr/bin/env python3
"""Offline tests for the host kit (phase 5b K2): docker/host-kit/host_exec.py's host.json, `kit-version`,
`host-config`, the allowed roots and the output cap, the reads (transcripts, sessions, doc-files) and check
commands, host.py's kit check and gate, the legacy bridge (docker/host_exec.py: pinned, still served and
accepted by the image until the owner's install), and docker/install_host_bridge.sh against a temporary HOME (the real authorized_keys and kit are never
touched). Nothing here signals a process or runs claude/tmux."""
import base64
import datetime
import hashlib
import importlib.util
import io
import json
import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import time
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import testenv  # noqa: E402,F401  (hermetic env; before the AFClaude imports)
import host  # noqa: E402

HOST_EXEC = os.path.join(HERE, "docker", "host-kit", "host_exec.py")
INSTALL = os.path.join(HERE, "docker", "install_host_bridge.sh")
# the current kit version with its whitelist hash and the sha256 of each kit file: a command added, or a change of
# host_exec.py or ka_resume.sh, without a version bump fails test_whitelist_hash_matches_the_version and
# test_kit_files_are_pinned_with_the_version (docker/host-kit/host_exec.py: HOST_KIT_VERSION, COMMANDS; M5)
KIT_VERSIONS = {"6": {"whitelist": "69a25c72326e80b0", "host_exec.py": "7e9475ef2c98640ea64b40cce493a12c3e074e8cddcfe72518072d736ea02a03",  # public-check: allow (sha256 pin)
                        "ka_resume.sh": "5e1d35b7abc508288e439ba97d6009549700a8da71af72c7eeddd2c4e49328af"},  # public-check: allow (sha256 pin)
                "7": {"whitelist": "69a25c72326e80b0", "host_exec.py": "37d8e5d3feb1e95b60f203fb2bbd6e6e615874ae30ec882040c19067f8b8bd60",  # public-check: allow (sha256 pin)
                      "ka_resume.sh": "5e1d35b7abc508288e439ba97d6009549700a8da71af72c7eeddd2c4e49328af",  # public-check: allow (sha256 pin)
                      "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                "8": {"whitelist": "e172cbbde6152b3c", "host_exec.py": "b1e183cd3057be68f0a9e4567cc6259b09003a6adf9a652a724e2943e4a39e9b",  # public-check: allow (sha256 pin)
                      "ka_resume.sh": "5e1d35b7abc508288e439ba97d6009549700a8da71af72c7eeddd2c4e49328af",  # public-check: allow (sha256 pin)
                      "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                "9": {"whitelist": "0833b959cb50fd56", "host_exec.py": "b12046a375d5a17812b76a7e3f6ee87d707d96f30afc984711b6bd292b664340",  # public-check: allow (sha256 pin)
                      "ka_resume.sh": "734ca7fc64f9247cd95918529b6bf5629e0691c6aa7badf4c64de8807cfaa237",  # public-check: allow (sha256 pin)
                      "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                "10": {"whitelist": "f016cd284829d2a4", "host_exec.py": "561e32a7223e92d156c107dfe2583df900d924e877e46ced5792461fa6a6f846",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "734ca7fc64f9247cd95918529b6bf5629e0691c6aa7badf4c64de8807cfaa237",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                "11": {"whitelist": "f016cd284829d2a4", "host_exec.py": "28ccbd580748cb8d1211978cb0a88e62c1eeeab6a02cafa82ddcce0aa0995269",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "734ca7fc64f9247cd95918529b6bf5629e0691c6aa7badf4c64de8807cfaa237",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                "12": {"whitelist": "3c33910217fc7ac7", "host_exec.py": "72d5834a425f89e14c7c70377386b502311ac6933fc8a18df2151240e539d7eb",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "734ca7fc64f9247cd95918529b6bf5629e0691c6aa7badf4c64de8807cfaa237",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                # 13 = 9..12 folded (X2, X4, E1, X5) + 5e E3: data_dirs, --edit-config, ka_resume.sh's required --cwd/KA_TRUST_ROOT
                "13": {"whitelist": "3c33910217fc7ac7", "host_exec.py": "13b78cc8be687b7cd950db16ce9f831f82a9e1bb46f27956d52cc24952237a2a",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "0dac95895ffdc8890911a2d9219fdbcf59282b24d1ddba5ca4eac22b34d219ea",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                # 14 = 13 + claude-verify and --no-tools (X6), the model settings, the model probe, autoContinueAtUsageLimit (D-407, D-408)
                "14": {"whitelist": "fd3f1f09f1607788", "host_exec.py": "c23772230907f5eb6cea7a785c60b033a815f2a014dde01c4c2c7cbb1024a98b",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "80f940efbbab8de342404e4e7f034eff7d0e7425a52e0a8c890561b607d50539",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                # 15 = 14 + the refusing hooks in every start and tmux-refuse (D-424)
                "15": {"whitelist": "0e1b2e96076914bb", "host_exec.py": "eccba8d53de8615d19855d191c78ecb870a23022e89a6857a4930c6e9e041c3e",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "6b034c7c4964a372ad8bee82f5bb9f68c7a016e191afbf01555ffc04ed1874f4",  # public-check: allow (sha256 pin)
                       "afclaude": "af6f65ec3163f180830a523f819c34f1ba4cc4000c216bcacf0036948105c6ee"},  # public-check: allow (sha256 pin)
                # 16 = 15 + the memory protection (D-659, D-667): session_limit.sh, the two local hooks, the guard and its start, `guard-ensure`, --push-only
                "16": {"whitelist": "e390a5a123012fed", "host_exec.py": "c6af88bc0dedf7d04e8e524f8a10b1748721110b34494e904a1e301e9f09af35",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                       "afclaude": "872c22fc49adad1d3bd9428f34b9a2d3154f5b7b53cb681ca6fbe713b7c913cf",  # public-check: allow (sha256 pin)
                       "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                       "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                       "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                       "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                       "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"},  # public-check: allow (sha256 pin)
                # 17 = 16 + the config dir's settings.json may switch off what no session uses (D-703)
                "17": {"whitelist": "e390a5a123012fed", "host_exec.py": "e9140c30323997290b5b816395ba02e8643e0b2b72028aba2f7c47536a81e1bd",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                       "afclaude": "872c22fc49adad1d3bd9428f34b9a2d3154f5b7b53cb681ca6fbe713b7c913cf",  # public-check: allow (sha256 pin)
                       "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                       "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                       "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                       "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                       "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"},  # public-check: allow (sha256 pin)
                # 18 = 17 + the wrapper runs `afclaude setup` in the runner's container (#166)
                "18": {"whitelist": "e390a5a123012fed", "host_exec.py": "235e40bea7846c0df6618373679a422055d4519a97f9329f778f9d9a5619e2e4",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                       "afclaude": "f2cf22ded04500d2734b2f4560409675e6750a9cbc94956319d64bb3bf8354f9",  # public-check: allow (sha256 pin)
                       "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                       "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                       "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                       "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                       "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22"},  # public-check: allow (sha256 pin)
                # 19 = 18 + `kit-renew` and kit_renew.py in the kit (#166 step 3)
                "19": {"whitelist": "1ae1dbdd657e0232", "host_exec.py": "84a1352147d237ae5d4edf107e2191d1af476c5b3b85c5229389ee26aef47946",  # public-check: allow (sha256 pin)
                       "ka_resume.sh": "f2228f349880f33784d15a23643a2b154f7355ca12cc52e2b598522678827f0c",  # public-check: allow (sha256 pin)
                       "afclaude": "f2cf22ded04500d2734b2f4560409675e6750a9cbc94956319d64bb3bf8354f9",  # public-check: allow (sha256 pin)
                       "session_limit.sh": "c2e778822da421564a3c70625f714be7d6e17ee56b0d1ee636f66d9b913bbadc",  # public-check: allow (sha256 pin)
                       "guard_start.py": "e84a2bd57702b4af332e0d11d0a58f9628f1eb8e87b71ed63874e686084613ab",  # public-check: allow (sha256 pin)
                       "memory_guard.py": "103940542ee389efca2bf9113d2805c237e7d9ae4253c66fb07db91b9709d414",  # public-check: allow (sha256 pin)
                       "memcap.py": "8fe214bc8aebf11ca58745801df784b3c2c2199b080930ebb930b43b3a4a64cf",  # public-check: allow (sha256 pin)
                       "docker": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "docker-compose": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "systemd-run": "995ec00ab898b1d9c8926e4a799f207a70e38217f396d759591b3e51eb4c1f22",  # public-check: allow (sha256 pin)
                       "kit_renew.py": "f3984af9343058e4c6ab97d76b6ef31c0d61a2397333363f0205828dcdf1a03e"}}  # public-check: allow (sha256 pin)
SID = "abcdef01-0000-4000-8000-000000000001"


def write_json(path, obj, mode=0o600):
    with open(os.open(path, os.O_WRONLY | os.O_CREAT | os.O_TRUNC, mode), "w") as fh:
        if isinstance(obj, str):
            fh.write(obj)
        else:
            json.dump(obj, fh)
    os.chmod(path, mode)


def shared_until(days=7):
    """host.json's claude_config_shared_until, `days` from now (D-416)."""
    return (datetime.datetime.now(datetime.timezone.utc) + datetime.timedelta(days=days)).strftime("%Y-%m-%dT%H:%M:%SZ")


def good_config(root, data, **kw):
    cfg = {"format": 2, "roots": [root], "repo": HERE, "claude": "/usr/bin/true", "data": data}
    cfg.update(kw)
    return cfg


def load_he(host_json, home=None, log=os.devnull):
    """docker/host_exec.py as a module, reading `host_json` (its env override is read at import)."""
    env = {"AFCLAUDE_HOST_JSON": host_json, "AFCLAUDE_HOST_EXEC_LOG": log}
    if home:
        env["HOME"] = home
    with mock.patch.dict(os.environ, env), mock.patch.dict(os.environ):
        os.environ.pop("SSH_ORIGINAL_COMMAND", None)
        spec = importlib.util.spec_from_file_location("host_exec_kit", HOST_EXEC)
        he = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(he)
    return he


def run_exec(command, host_json, stdin=b"", home=None, log=os.devnull):
    """The kit as sshd runs it, except the command comes as `--run <command>` and the env overrides are honoured:
    under sshd (SSH_ORIGINAL_COMMAND set) they are not (L2; test_the_env_overrides_are_ignored_under_sshd)."""
    env = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
    env.update(AFCLAUDE_HOST_JSON=host_json, AFCLAUDE_HOST_EXEC_LOG=log)
    if home:
        env["HOME"] = home
    return subprocess.run([sys.executable, HOST_EXEC, "--run", command], input=stdin, env=env, capture_output=True, timeout=60)


class TempDir(unittest.TestCase):
    def setUp(self):
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="kit-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.root = os.path.join(self.tmp, "root")
        self.data = os.path.join(self.tmp, "data")          # the container-writable directory
        os.mkdir(self.root)
        os.mkdir(self.data)
        self.hj = os.path.join(self.tmp, "host.json")
        write_json(self.hj, self.config())

    def config(self, **kw):
        return good_config(self.root, self.data, **kw)


class HostJson(TempDir):
    """A missing or malformed host.json refuses EVERY command (126), including the harmless ones."""
    COMMANDS = ("kit-version", "host-config get", "proc-snapshot", "usage-cache", "tmux-has afc-abc",
                f"ka_resume.sh --session {SID} --tmux afc-abc --message hi --model haiku")

    def assert_refused(self, why):
        for cmd in self.COMMANDS:
            r = run_exec(cmd, self.hj)
            self.assertEqual(r.returncode, 126, (why, cmd, r.stderr))
            self.assertIn(b"host config", r.stderr, (why, cmd))
            self.assertIn(b"re-run the host kit install", r.stderr)

    def test_good_config_is_accepted(self):
        r = run_exec("kit-version", self.hj)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_missing(self):
        os.unlink(self.hj)
        self.assert_refused("missing")

    def test_malformed(self):
        good = self.config()
        bad = {
            "not json": "{nope",
            "a list": "[]",
            "empty": "",
            "missing key": {k: v for k, v in good.items() if k != "repo"},
            "no data key": {k: v for k, v in good.items() if k != "data"},
            "data relative": dict(good, data="data"),
            "unknown key": dict(good, extra=1),
            "format 1": dict(good, format=1),
            "format true": dict(good, format=True),
            "roots empty": dict(good, roots=[]),
            "roots not a list": dict(good, roots=self.root),
            "root relative": dict(good, roots=["work/x"]),
            "root with ..": dict(good, roots=[self.root + "/../x"]),
            "root is /": dict(good, roots=["/"]),
            "root not normalized": dict(good, roots=[self.root + "/"]),
            "root twice": dict(good, roots=[self.root, self.root]),
            "nine roots": dict(good, roots=[f"/r{i}" for i in range(9)]),
            "root not a string": dict(good, roots=[1]),
            "repo relative": dict(good, repo="repo"),
            "claude relative": dict(good, claude="claude"),
        }
        for why, content in bad.items():
            write_json(self.hj, content)
            self.assert_refused(why)

    def test_mode_owner_and_type(self):
        os.chmod(self.hj, 0o644)
        self.assert_refused("group/other readable")
        os.chmod(self.hj, 0o600)
        real = os.path.join(self.tmp, "real.json")
        os.rename(self.hj, real)
        os.symlink(real, self.hj)
        self.assert_refused("symlink")

    def share(self):
        """host.json's own directory, as <share>/afclaude: a kit file path below it, so KIT_DIR/../.. is it."""
        share = os.path.join(self.tmp, "share")
        kit = os.path.join(share, "host-kit", "7")
        os.makedirs(kit)
        for name, rel in host.KIT_FILES:
            shutil.copy(os.path.join(HERE, rel), os.path.join(kit, name))
        write_json(os.path.join(share, "host.json"), self.config())
        return share, os.path.join(kit, "host_exec.py")

    def test_log_is_beside_host_json_not_in_the_data_dir(self):
        """H2: <share>/afclaude/host_exec.log, with or without a usable config; nothing is written under the
        repo's data dir or the container-writable data directory."""
        share, kit = self.share()
        env = {"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": "kit-version", "HOME": self.tmp}
        r = subprocess.run([sys.executable, kit], env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        log = os.path.join(share, "host_exec.log")
        with open(log) as fh:
            self.assertIn("OK kit-version", fh.read())
        self.assertEqual(os.stat(log).st_mode & 0o777, 0o600)
        self.assertEqual(os.listdir(self.data), [])
        os.unlink(os.path.join(share, "host.json"))
        r = subprocess.run([sys.executable, kit], env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 126)
        with open(log) as fh:
            self.assertIn("DENY host config", fh.read())

    def test_log_symlink_is_refused_not_followed(self):
        """H2: a symlink at the log path (to authorized_keys, say) is not written through."""
        share, kit = self.share()
        target = os.path.join(self.tmp, "authorized_keys")
        write_json(target, "ssh-ed25519 AAAA owner\n")
        os.symlink(target, os.path.join(share, "host_exec.log"))
        env = {"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": "kit-version", "HOME": self.tmp}
        r = subprocess.run([sys.executable, kit], env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)                    # the command itself still runs
        self.assertIn(b"log not written", r.stderr)                    # and the failure is said, not swallowed
        with open(target) as fh:
            self.assertEqual(fh.read(), "ssh-ed25519 AAAA owner\n")

    def test_caller_text_is_escaped_in_the_log(self):
        """H2: a newline (or any control or non-ASCII character) in an argument can't start a new log line."""
        share, kit = self.share()
        evil = "ka_resume.sh --message 'x\nssh-ed25519 AAAAevil k\n\t\r\x1b[31m \u00e4' --session nope"
        env = {"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": evil, "HOME": self.tmp}
        r = subprocess.run([sys.executable, kit], env=env, capture_output=True, timeout=60)
        self.assertEqual(r.returncode, 126)
        with open(os.path.join(share, "host_exec.log")) as fh:
            lines = fh.read().splitlines()
        self.assertEqual(len(lines), 1, lines)
        self.assertIn("\\n", lines[0])
        self.assertIn("ssh-ed25519 AAAAevil", lines[0])               # present, but inside the escaped line
        self.assertTrue(all(32 <= ord(c) < 127 for c in lines[0]))
        he = load_he(self.hj)
        self.assertEqual(he.printable("a\nb\x00c\u00e4\u20ac"), "a\\x0ab\\x00c\\xe4\\u20ac")

    def test_the_env_overrides_are_ignored_under_sshd(self):
        """L2: with SSH_ORIGINAL_COMMAND set (sshd) AFCLAUDE_HOST_JSON / _HOST_EXEC_LOG / _SESSIONS and a changed
        HOME do not take effect; without it (the tests, the install) they do."""
        share, kit = self.share()
        other = os.path.join(self.tmp, "other.json")
        write_json(other, self.config(roots=[self.tmp]))
        env = {"PATH": os.environ["PATH"], "SSH_ORIGINAL_COMMAND": "host-config get", "HOME": self.tmp,
               "AFCLAUDE_HOST_JSON": other, "AFCLAUDE_HOST_EXEC_LOG": os.path.join(self.tmp, "mine.log")}
        r = subprocess.run([sys.executable, kit], env=env, capture_output=True, timeout=60)
        self.assertEqual(json.loads(r.stdout)["roots"], [self.root])      # the file next to the kit, not `other`
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "mine.log")))
        self.assertTrue(os.path.exists(os.path.join(share, "host_exec.log")))
        r = run_exec("host-config get", other)                            # the test entry honours it
        self.assertEqual(json.loads(r.stdout)["roots"], [self.tmp])
        for argv in (["--run", "clock"], ["--print-version"]):             # install-only modes: not under sshd
            r = subprocess.run([sys.executable, kit, *argv], env=env, capture_output=True, timeout=60)
            self.assertEqual(r.returncode, 126, argv)


class KitVersion(TempDir):
    def test_the_image_and_the_kit_agree(self):
        he = load_he(self.hj)
        self.assertEqual(host.HOST_KIT_VERSION, he.HOST_KIT_VERSION)
        self.assertEqual([n for n, _ in host.KIT_FILES], list(he.KIT_FILES))

    def test_whitelist_hash_matches_the_version(self):
        he = load_he(self.hj)
        self.assertEqual(KIT_VERSIONS.get(he.HOST_KIT_VERSION, {}).get("whitelist"), he.whitelist_hash(),
                         "the command list changed: bump HOST_KIT_VERSION and add the pair to KIT_VERSIONS")

    def test_kit_files_are_pinned_with_the_version(self):
        """M5: a change of host_exec.py or ka_resume.sh (which changes on main without the command list
        changing) fails here until HOST_KIT_VERSION is bumped and the new hashes are pinned."""
        he = load_he(self.hj)
        pinned = KIT_VERSIONS.get(he.HOST_KIT_VERSION, {})
        for name, rel in host.KIT_FILES:
            with open(os.path.join(HERE, rel), "rb") as fh:
                self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), pinned.get(name),
                                 f"{rel} changed under kit version {he.HOST_KIT_VERSION}: bump HOST_KIT_VERSION in "
                                 "docker/host-kit/host_exec.py and host.py, pin the new hashes in KIT_VERSIONS")
        self.assertEqual(host.kit_source_hashes(), {n: pinned[n] for n, _ in host.KIT_FILES})

    def test_commands_are_the_heads_main_dispatches(self):
        """COMMANDS (what kit-version lists and hashes) is exactly the set of heads main()'s chain tests."""
        with open(HOST_EXEC) as fh:
            body = fh.read().split("def main()", 1)[1].split("def install_args", 1)[0]
        heads = set(re.findall(r'head == "([^"]+)"', body))
        self.assertEqual(heads, set(load_he(self.hj).COMMANDS))

    def test_kit_version_answer(self):
        r = run_exec("kit-version", self.hj)
        info = json.loads(r.stdout)
        he = load_he(self.hj)
        self.assertEqual(info, {"kit_version": he.HOST_KIT_VERSION, "whitelist_hash": he.whitelist_hash(),
                                "commands": sorted(he.COMMANDS), "config_format": he.CONFIG_FORMAT,
                                "files": host.kit_source_hashes(),      # run from the checkout: the files are the image's
                                "renew": {"state": "idle"}, "platform": he.platform_info()})

    def test_every_bridge_shape_the_image_builds_for_the_kit_is_accepted(self):
        for argv in (["kit-version"], ["host-config", "get"]):
            r = run_exec(" ".join(host.bridge_argv(argv)), self.hj)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))

    def test_near_misses_are_denied(self):
        for cmd in ("kit-version now", "kit-version --json", "Kit-Version", "host-config", "host-config set",
                    "host-config set roots", "host-config set bogus /x", "host-config del roots", "host-config get x",
                    "host-config get roots", "host-config set format 2"):
            self.assertEqual(run_exec(cmd, self.hj).returncode, 126, cmd)
        for argv in (["kit-version", "x"], ["host-config"], ["host-config", "set", "bogus", "x"], ["host-config", "set", "roots"],
                     ["host-config", "set", "repo", "/x"]):
            with self.assertRaises(ValueError, msg=argv):
                host.bridge_argv(argv)


class ImageSide(unittest.TestCase):
    """host.check_kit: a kit that differs from HOST_KIT_VERSION, or does not answer, is an error."""

    def answer(self, rc=0, out="", err=""):
        return mock.patch.object(host.subprocess, "run", return_value=subprocess.CompletedProcess([], rc, out, err))

    def info(self, version, files=None):
        return json.dumps({"kit_version": version, "whitelist_hash": "x", "commands": [], "config_format": 2,
                           "files": files if files is not None else host.kit_source_hashes()})

    def serve(self, info, conf):
        """kit-version answers `info`, host-config get answers `conf` (a dict), over a fake ssh."""
        def fake(argv, **kw):
            out = info if argv[-1] == "kit-version" else json.dumps(conf)
            return subprocess.CompletedProcess(argv, 0, out, "")
        return mock.patch.object(host.subprocess, "run", fake)

    def test_check_host_compares_files_and_repo(self):
        """M5, M3: the host check (never import or a request) compares the kit's file hashes with the image's own
        copies and host.json's repo with AFCLAUDE_HOST_REPO; any difference is a HostKitError."""
        env = {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": "/srv/repo"}
        with mock.patch.dict(os.environ, env):
            with self.serve(self.info(host.HOST_KIT_VERSION), {"repo": "/srv/repo/"}):
                self.assertEqual(host.check_host()["kit_version"], host.HOST_KIT_VERSION)
            bad = dict(host.kit_source_hashes(), **{"ka_resume.sh": "0" * 64})
            with self.serve(self.info(host.HOST_KIT_VERSION, bad), {"repo": "/srv/repo"}), \
                    self.assertRaises(host.HostKitError) as cm:
                host.check_host()
            self.assertIn("other files", str(cm.exception))
            for files in ({}, None):
                with self.serve(json.dumps({"kit_version": host.HOST_KIT_VERSION, "commands": [], "files": files}),
                                {"repo": "/srv/repo"}), self.assertRaises(host.HostKitError):
                    host.check_host()
            with self.serve(self.info(host.HOST_KIT_VERSION), {"repo": "/srv/other"}), \
                    self.assertRaises(host.HostKitError) as cm:
                host.check_host()
            self.assertIn("/srv/other", str(cm.exception))
            for conf in ({}, {"repo": 1}, []):
                with self.serve(self.info(host.HOST_KIT_VERSION), conf), self.assertRaises(host.HostKitError, msg=conf):
                    host.check_host()
            with self.serve(self.info("0"), {"repo": "/srv/repo"}), self.assertRaises(host.HostKitError):
                host.check_host()
            with self.answer(rc=126, err="host_exec: denied (not whitelisted)"):
                self.assertIsNone(host.check_host())           # the pre-kit bridge: reported by the first host check

    def test_the_renewal_and_platform_are_read_and_an_older_kit_reports_neither(self):
        state = {"state": "failed", "action": "renew", "reason": "faked", "at": "2027-01-01T00:00:00Z"}
        new = dict(json.loads(self.info(host.HOST_KIT_VERSION)), renew=state, platform={"system": "Linux", "wsl": False})
        with self.answer(out=json.dumps(new)):
            info = host.kit_info()
        self.assertEqual((host.renewal_of(info), host.platform_of(info)), (state, {"system": "Linux", "wsl": False}))
        with self.answer(out=self.info("17", host.OLD_KITS["17"])):
            info = host.check_kit(old_ok=True)                  # an older kit still passes
        self.assertEqual((host.renewal_of(info), host.platform_of(info)), (None, None))
        self.assertEqual((host.renewal_of(None), host.platform_of({"renew": "x", "platform": []})), (None, None))

    def test_asking_for_a_renewal_sends_the_version_and_fingerprint_only(self):
        sys.path.insert(0, os.path.join(HERE, "docker"))
        import kit_renew
        mark = host.kit_fingerprint()
        files = {}
        for name, rel in host.KIT_FILES:
            with open(os.path.join(HERE, rel), "rb") as fh:
                files[name] = fh.read()
        self.assertEqual(mark, kit_renew.fingerprint(files))
        he = load_he(os.devnull)
        self.assertEqual((host.KIT_NUMBER.pattern, host.KIT_MARK.pattern),
                         (he.RENEW_VERSION.pattern, he.RENEW_FINGERPRINT.pattern))
        with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1"}):
            with self.answer(out='{"started": true}') as run:
                host.request_kit_renew()
            self.assertEqual(run.call_count, 1)
            self.assertEqual(run.call_args.args[0][-1], f"kit-renew {host.HOST_KIT_VERSION} {mark}")
            with self.answer(rc=126, err="host_exec: denied (kit-renew: another renewal is running)"), \
                    self.assertRaisesRegex(host.HostKitError, "another renewal is running"):
                host.request_kit_renew()
            with self.answer(rc=126, err="host_exec: denied (not whitelisted)"), \
                    self.assertRaisesRegex(host.HostKitError, "does not know"):
                host.request_kit_renew()                        # a kit from before the command
        for argv in (["kit-renew"], ["kit-renew", "1"], ["kit-renew", "0", mark], ["kit-renew", "1", mark, "x"],
                     ["kit-renew", "/x", mark]):
            with self.assertRaises(Exception, msg=argv):
                host.bridge_argv(argv)

    def test_a_newer_installed_kit_says_deploy_the_matching_code_not_reinstall(self):
        newer = str(int(host.HOST_KIT_VERSION) + 1)
        with self.answer(out=self.info(newer)), self.assertRaises(host.HostKitTooNew) as cm:
            host.check_kit()
        self.assertIn("deploy the matching code", str(cm.exception))
        self.assertNotIn("re-run the host kit install", str(cm.exception))
        older = str(int(host.HOST_KIT_VERSION) - 1)
        with self.answer(out=self.info(older)), self.assertRaises(host.HostKitError) as cm:
            host.check_kit()
        self.assertNotIsInstance(cm.exception, host.HostKitTooNew)
        self.assertIn("re-run the host kit install", str(cm.exception))
        self.assertFalse(host.kit_is_newer("abc"))
        self.assertFalse(host.kit_is_newer(None))
        self.assertTrue(host.kit_is_newer("10", "9"))                      # counted, not compared as text

    def test_matching_version(self):
        with self.answer(out=self.info(host.HOST_KIT_VERSION)):
            self.assertEqual(host.check_kit()["kit_version"], host.HOST_KIT_VERSION)

    def test_mismatch_names_both_versions(self):
        with self.answer(out=self.info("0")):
            with self.assertRaises(host.HostKitError) as cm:
                host.check_kit()
        self.assertIn("'0'", str(cm.exception))
        self.assertIn(repr(host.HOST_KIT_VERSION), str(cm.exception))
        self.assertIn("re-run the host kit install", str(cm.exception))

    def test_the_pre_kit_bridge_is_no_kit_yet_not_an_error(self):
        """The old bridge denies `kit-version` as "not whitelisted" (126): kit_info/check_kit -> None, which
        the host check reports; any other failure is still an error."""
        with self.answer(rc=126, err="host_exec: denied (not whitelisted)"):
            self.assertIsNone(host.kit_info())
            self.assertIsNone(host.check_kit())
        for rc, err in ((126, "host_exec: denied (host config: /x unreadable: No such file)"), (255, "ssh: refused"), (1, "")):
            with self.answer(rc=rc, err=err), self.assertRaises(host.HostKitError, msg=(rc, err)) as cm:
                host.kit_info()
            self.assertIn("re-run the host kit install", str(cm.exception))

    def test_garbage_answer(self):
        for out in ("", "not json", "[]", '{"kit_version": 1}', '{"kit_version": "2"}'):
            with self.answer(out=out):
                with self.assertRaises(host.HostKitError, msg=out):
                    host.kit_info()


class Roots(TempDir):
    """Every path the caller names must resolve inside an allowed root: `..`, symlinks and relative
    paths do not get out."""

    def setUp(self):
        super().setUp()
        self.sub = os.path.join(self.root, "proj")
        os.mkdir(self.sub)
        self.outside = os.path.join(self.tmp, "outside")
        os.mkdir(self.outside)
        os.symlink(self.outside, os.path.join(self.root, "escape"))          # a symlink out of the root
        os.symlink(self.sub, os.path.join(self.root, "inside"))              # one that stays inside
        self.other = os.path.join(self.tmp, "second-root")
        os.mkdir(self.other)
        self.he = load_he(self.hj)

    def args(self, cwd=None):
        a = ["--session", SID, "--tmux", "afc-abc", "--message", "go", "--model", "haiku"]
        return a + (["--cwd", cwd] if cwd is not None else [])

    def test_inside_is_accepted_and_resolved(self):
        for cwd, want in ((self.root, self.root), (self.sub, self.sub), (self.sub + "/", self.sub),
                          (self.root + "/proj/../proj", self.sub), (os.path.join(self.root, "inside"), self.sub)):
            out = self.he.check_ka_resume(self.args(cwd))
            self.assertEqual(out[out.index("--cwd") + 1], want, cwd)
            self.assertEqual(out.count("--cwd"), 1)

    def test_no_cwd_is_the_first_root(self):
        out = self.he.check_ka_resume(self.args() + ["--new"])
        self.assertEqual(out[out.index("--cwd") + 1], self.root)
        self.assertIn("--new", out)

    def test_outside_dotdot_symlink_relative_are_denied(self):
        for cwd in (self.outside, self.tmp, "/", "/etc", self.root + "/..", self.root + "/../outside",
                    self.root + "/proj/../../outside", os.path.join(self.root, "escape"),
                    os.path.join(self.root, "escape", "x"), self.root + "-sibling", "proj", "./proj", "", "~"):
            with self.assertRaises(SystemExit, msg=cwd):
                self.he.check_ka_resume(self.args(cwd))

    def test_a_second_root(self):
        write_json(self.hj, self.config(roots=[self.root, self.other]))
        he = load_he(self.hj)
        self.assertEqual(he.under_roots(self.other), self.other)
        self.assertIsNone(he.under_roots(self.outside))

    def test_a_root_that_is_itself_a_symlink(self):
        link = os.path.join(self.tmp, "rootlink")
        os.symlink(self.root, link)
        write_json(self.hj, good_config(link, self.data))
        he = load_he(self.hj)
        self.assertEqual(he.under_roots(self.sub), self.sub)
        self.assertEqual(he.under_roots(os.path.join(link, "proj")), self.sub)
        self.assertIsNone(he.under_roots(self.outside))

    def test_the_data_dir_is_no_cwd_and_no_doc_dir(self):
        """H3: the container writes the data dir (and .claude/settings.json in it would load as project settings
        of a launch there). It is refused even when a root contains it, also through symlinks and `..`."""
        write_json(self.hj, self.config(roots=[self.tmp]))              # a root that contains root/, outside/ and data/
        he = load_he(self.hj)
        sub = os.path.join(self.data, "sub")
        os.mkdir(sub)
        via = os.path.join(self.root, "to-data")
        os.symlink(self.data, via)
        for cwd in (self.data, sub, self.data + "/", self.data + "/sub/..", via, os.path.join(via, "sub"),
                    os.path.join(self.root, "..", "data")):
            self.assertIsNone(he.under_roots(cwd), cwd)
            with self.assertRaises(SystemExit, msg=cwd):
                he.check_ka_resume(self.args(cwd))
            r = run_exec(f"doc-files read {shlex.quote(cwd)} PROGRESS.md", self.hj)
            self.assertEqual(r.returncode, 126, cwd)
        self.assertEqual(he.under_roots(self.root), self.root)          # its neighbours stay fine
        self.assertEqual(he.under_roots(self.root + "/proj"), self.root + "/proj")
        os.symlink(self.sub, os.path.join(self.data, "elsewhere"))      # a symlink in data to a root dir: resolved target
        self.assertEqual(he.under_roots(os.path.join(self.data, "elsewhere")), self.sub)

    def test_over_the_wire(self):
        r = run_exec(f"ka_resume.sh {' '.join(self.args(self.outside))}", self.hj)
        self.assertEqual(r.returncode, 126)
        self.assertIn(b"outside the allowed roots", r.stderr)


class OutputCap(TempDir):
    def test_over_the_cap_is_an_error_not_a_cut_off(self):
        he = load_he(self.hj)
        out = io.StringIO()
        with mock.patch.object(he, "OUT_MAX", 10), mock.patch.object(he.sys, "stdout", out), \
                mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "proc-snapshot"}), \
                mock.patch.object(he.sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit) as cm:
                he.main()
        self.assertEqual(cm.exception.code, 126)
        self.assertEqual(out.getvalue(), "")

    def test_within_the_cap_is_written_whole(self):
        he = load_he(self.hj)
        out = io.StringIO()
        with mock.patch.object(he.sys, "stdout", out):
            he.emit("x" * he.OUT_MAX)
        self.assertEqual(len(out.getvalue()), he.OUT_MAX)
        with mock.patch.object(he.sys, "stdout", out), mock.patch.object(he.sys, "stderr", io.StringIO()):
            with self.assertRaises(SystemExit):
                he.emit("x" * (he.OUT_MAX + 1))
            with self.assertRaises(SystemExit):
                he.emit("ä" * (he.OUT_MAX // 2 + 1))     # the cap counts bytes


class HostConfigIsReadOnly(TempDir):
    """D-338 (review:k2 H1): host.json is written only by the owner's install on the host. The bridge has no
    `host-config set`: a container that could change it could point the kit at files it writes itself."""

    def test_every_set_shape_is_denied_and_the_file_stays(self):
        with open(self.hj) as fh:
            before = fh.read()
        for cmd in ("host-config set roots /tmp", "host-config set repo /tmp", f"host-config set claude {sys.executable}",
                    f"host-config set repo {self.data}", f"host-config set claude {self.data}/x.sh",
                    f"host-config set roots {self.data}", "host-config set data /tmp", "host-config set"):
            r = run_exec(cmd, self.hj)
            self.assertEqual(r.returncode, 126, (cmd, r.stderr))
            self.assertIn(b"not whitelisted", r.stderr)
            with open(self.hj) as fh:
                self.assertEqual(fh.read(), before, cmd)
        self.assertEqual(run_exec("host-config get", self.hj).returncode, 0)

    def test_the_image_has_no_such_shape_and_the_kit_has_no_writer(self):
        with self.assertRaises(ValueError):
            host.bridge_argv(["host-config", "set", "repo", "/x"])
        self.assertFalse(hasattr(host, "HOST_CONFIG_KEYS"))
        he = load_he(self.hj)
        self.assertFalse(hasattr(he, "config_set"))
        self.assertFalse(hasattr(he, "SET_KEYS"))

    def test_the_container_writable_data_dir_is_refused_for_every_path_host_json_names(self):
        """At read (host.json written by someone else, or a path turned into a symlink into the data dir)."""
        he = load_he(self.hj)
        link = os.path.join(self.tmp, "to-data")
        os.symlink(self.data, link)
        script = os.path.join(self.data, "x.sh")
        write_json(script, "#!/bin/sh\n", 0o755)
        for why, cfg in (("claude in data", self.config(claude=script)),
                         ("claude via symlink", self.config(claude=os.path.join(link, "x.sh"))),
                         ("repo is data", self.config(repo=self.data)),
                         ("repo below data", self.config(repo=os.path.join(self.data, "r"))),
                         ("root is data", self.config(roots=[self.data])),
                         ("root via symlink", self.config(roots=[link])),
                         ("root below data", self.config(roots=[os.path.join(self.data, "w")])),
                         ("config dir in data", self.config(config_dirs={"w": os.path.join(self.data, "c")}))):
            write_json(self.hj, cfg)
            with self.assertRaises(he.ConfigError, msg=why):
                he.load_config(self.hj)
            self.assert_denied_everywhere()
        # a root that CONTAINS the data dir is fine; the data dir itself is refused as a cwd (Roots)
        write_json(self.hj, self.config(roots=[self.tmp]))
        he.load_config(self.hj)

    def assert_denied_everywhere(self):
        for cmd in ("kit-version", "host-config get"):
            r = run_exec(cmd, self.hj)
            self.assertEqual(r.returncode, 126)
            self.assertIn(b"inside the data directory", r.stderr)


class InstallScript(unittest.TestCase):
    """docker/install_host_bridge.sh run for real, with a temporary HOME: the kit, host.json, the key,
    the authorized_keys line and the order of things."""
    def setUp(self):
        if not shutil.which("ssh-keygen"):
            self.skipTest("no ssh-keygen")
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="install-test-"))
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.home = os.path.join(self.tmp, "home")
        self.root = os.path.join(self.tmp, "root")
        self.data = os.path.join(self.tmp, "data")
        for d in (self.home, self.root, self.data, os.path.join(self.home, ".ssh")):
            os.mkdir(d)
        self.claude = os.path.join(self.home, "claude-stub")
        write_json(self.claude, "#!/bin/sh\n", 0o755)
        self.ak = os.path.join(self.home, ".ssh", "authorized_keys")
        # an unrelated key of the owner and the pre-kit bridge line (a key of its own, command in a checkout)
        self.OTHER = self.pubkey("owner@laptop")
        self.OLD = ('command="/old/checkout/docker/host_exec.py",from="172.16.0.0/12",no-pty '
                    + self.pubkey("afclaude-host-bridge"))
        with open(self.ak, "w") as fh:
            fh.write(self.OTHER + "\n" + self.OLD + "\n")
        os.chmod(self.ak, 0o600)
        # a copy of the checkout's kit sources: the script finds them next to itself
        self.src = os.path.join(self.tmp, "src")
        os.makedirs(os.path.join(self.src, "docker", "host-kit"))
        os.makedirs(os.path.join(self.src, "tools"))
        for rel in ("docker/install_host_bridge.sh", *(rel for _, rel in host.KIT_FILES)):
            shutil.copy(os.path.join(HERE, rel), os.path.join(self.src, rel))
        self.share = os.path.join(self.home, ".local", "share", "afclaude")

    def run_install(self, *extra, args=None, src=None, env_extra=None, path=None, cwd=None):
        env = {k: v for k, v in os.environ.items() if not k.startswith(("AFCLAUDE_", "XDG_", "SSH_"))}
        env["HOME"] = self.home
        env.update(env_extra or {})
        if path:
            env["PATH"] = path + ":" + env["PATH"]
        a = args if args is not None else ["--root", self.root, "--data", self.data, "--claude", self.claude]
        return subprocess.run(["bash", os.path.join(src or self.src, "docker", "install_host_bridge.sh"), *a, *extra],
                              env=env, cwd=cwd, capture_output=True, text=True, timeout=120)

    def pubkey(self, comment):
        path = os.path.join(self.tmp, "k-" + re.sub(r"\W", "", comment))
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", comment, "-f", path], check=True)
        with open(path + ".pub") as fh:
            return fh.read().strip()

    def patch_kit(self, old, new):
        path = os.path.join(self.src, "docker", "host-kit", "host_exec.py")
        with open(path) as fh:
            text = fh.read()
        self.assertIn(old, text)
        with open(path, "w") as fh:
            fh.write(text.replace(old, new))

    def lines(self):
        with open(self.ak) as fh:
            return fh.read().splitlines()

    def derived(self, key):
        return subprocess.run(["ssh-keygen", "-y", "-f", key], capture_output=True, text=True, check=True).stdout.strip()

    def bridge_key(self):
        return os.path.join(self.data, "bridge", "host_bridge_ed25519")

    def host_key(self):
        """The authoritative private key: host-only, outside the data dir (review k2 N1)."""
        return os.path.join(self.share, "bridge-key", "host_bridge_ed25519")

    def make_key(self, comment, kind="ed25519"):
        """A key in the host-only key dir, as an earlier run (or the owner) left it."""
        os.makedirs(os.path.dirname(self.host_key()), mode=0o700, exist_ok=True)
        if os.path.exists(self.host_key()):
            os.unlink(self.host_key())
        subprocess.run(["ssh-keygen", "-q", "-t", kind, "-N", "", "-C", comment, "-f", self.host_key()], check=True,
                       capture_output=True)

    def backups(self):
        return sorted(f for f in os.listdir(os.path.dirname(self.ak)) if f.startswith("authorized_keys.bak-afclaude-"))

    def test_fresh_install(self):
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        kits = os.path.join(self.share, "host-kit")
        he = load_he(os.path.join(self.share, "host.json"))
        self.assertEqual(os.readlink(os.path.join(kits, "current")), he.HOST_KIT_VERSION)
        for name in ("host_exec.py", "ka_resume.sh", "afclaude"):
            self.assertTrue(os.access(os.path.join(kits, he.HOST_KIT_VERSION, name), os.X_OK), name)
        # the wrapper: the installed `afclaude` is the source file, linked from <home>/.local/bin through current/
        with open(os.path.join(kits, he.HOST_KIT_VERSION, "afclaude"), "rb") as a, \
                open(os.path.join(HERE, "docker", "host-kit", "afclaude_host.py"), "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual(os.readlink(os.path.join(self.home, ".local", "bin", "afclaude")), os.path.join(kits, "current", "afclaude"))
        self.assertIn("host wrapper:", r.stdout)
        # host.json: mode 0600, what was asked for
        self.assertEqual(os.stat(os.path.join(self.share, "host.json")).st_mode & 0o777, 0o600)
        with open(os.path.join(self.share, "host.json")) as fh:
            self.assertEqual(json.load(fh), {"format": 2, "roots": [self.root], "repo": self.src, "claude": self.claude,
                                             "data": self.data})
        # the key is made in the host-only dir; the data dir holds a copy of it
        key = os.path.join(self.data, "bridge", "host_bridge_ed25519")
        self.assertEqual(os.stat(key).st_mode & 0o777, 0o600)
        self.assertEqual(os.stat(os.path.dirname(key)).st_mode & 0o777, 0o700)
        self.assertEqual(os.stat(os.path.dirname(self.host_key())).st_mode & 0o777, 0o700)
        with open(key, "rb") as a, open(self.host_key(), "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertEqual([f for f in os.listdir(os.path.dirname(key))], ["host_bridge_ed25519"])   # no temp file left
        self.assertFalse(os.path.exists(os.path.join(self.src, "docker", "secrets")))
        # authorized_keys: the other keys and the OLD line stay, one new line points at current/
        lines = self.lines()
        self.assertEqual(lines[:2], [self.OTHER, self.OLD])
        self.assertEqual(len(lines), 3)
        blob = self.derived(key).split()[1]
        new = lines[2]
        self.assertEqual(new, f'command="{kits}/current/host_exec.py",from="172.28.0.0/24",restrict ssh-ed25519 {blob} '
                              'afclaude-host-bridge-kit')

        # the closing message names the old line and how to remove it; running that sed removes only it
        self.assertIn("1 old bridge line(s)", r.stdout)
        sed = [l for l in r.stdout.splitlines() if l.strip().startswith("sed -i")][0].strip()
        subprocess.run(sed, shell=True, check=True)
        self.assertEqual(self.lines(), [self.OTHER, new])

    def test_the_kit_runs_through_the_current_link(self):
        self.assertEqual(self.run_install().returncode, 0)
        cur = os.path.join(self.share, "host-kit", "current", "host_exec.py")
        env = {"SSH_ORIGINAL_COMMAND": "kit-version", "PATH": os.environ["PATH"], "HOME": self.home}
        r = subprocess.run([cur], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(json.loads(r.stdout)["kit_version"], load_he(os.path.join(self.share, "host.json")).HOST_KIT_VERSION)
        env["SSH_ORIGINAL_COMMAND"] = "cat /etc/passwd"
        self.assertEqual(subprocess.run([cur], env=env, capture_output=True, timeout=60).returncode, 126)

    def test_from_is_the_runners_network(self):
        r = self.run_install("--from", "10.20.0.0/16")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('from="10.20.0.0/16",restrict ', self.lines()[-1])
        for bad in ('10.0.0.1" ,command="x', "a b", ""):
            r = self.run_install("--from", bad)
            self.assertNotEqual(r.returncode, 0, bad)

    def test_rerun_is_idempotent_and_keeps_host_json(self):
        self.assertEqual(self.run_install().returncode, 0)
        first = self.lines()
        with open(os.path.join(self.share, "host.json")) as fh:
            cfg = fh.read()
        r = self.run_install("--from", "10.0.0.0/8", args=["--data", self.data])      # no --root needed once host.json exists
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        again = self.lines()
        self.assertEqual(len(again), len(first))
        self.assertEqual(again[:2], first[:2])
        self.assertIn('from="10.0.0.0/8"', again[2])                  # the same key's line is replaced
        self.assertEqual(len(self.backups()), 2)                      # one timestamped backup per run
        with open(os.path.join(self.share, "host.json")) as fh:
            self.assertEqual(fh.read(), cfg)
        self.assertIn("already installed", r.stdout)

    def host_json(self):
        with open(os.path.join(self.share, "host.json")) as fh:
            return json.load(fh)

    def test_claude_config_mode_is_written_by_the_install_new_or_into_a_kept_host_json(self):
        """phase 5d X4: the owner writes host.json only through the install (D-338): --claude-config-mode sets the key on a new
        file and on an existing one, whose other keys stay; not given, the kept file is untouched."""
        r = self.run_install("--claude-config-mode", "shared")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.host_json()["claude_config_mode"], "shared")
        self.assert_ends_in(14, r)
        # an existing file with a config_dirs key of its own: a re-run changes the mode only
        path = os.path.join(self.share, "host.json")
        cfg = self.host_json()
        cfg["config_dirs"] = {"afc": os.path.join(self.root, ".claude-afclaude")}
        os.chmod(path, 0o600)
        write_json(path, cfg)
        before = self.host_json()
        r = self.run_install("--claude-config-mode", "separate", args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        after = self.host_json()
        self.assertNotIn("claude_config_mode", after)                 # separate is the default: the key is not written
        self.assertEqual({k: v for k, v in after.items()}, {k: v for k, v in before.items() if not k.startswith("claude_config_")})
        self.assertIn("afc", after["config_dirs"])
        r = self.run_install("--claude-config-mode", "shared", args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_ends_in(14, r)
        self.assertEqual({k: v for k, v in self.host_json().items() if k != "claude_config_shared_until"}, {**after, "claude_config_mode": "shared"})
        self.assertIn("claude_config_mode shared", r.stdout)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        before = self.host_json()
        r = self.run_install(args=["--data", self.data])               # no option: kept as it is, the end date too
        self.assertEqual(self.host_json(), before)
        self.assertIn(before["claude_config_shared_until"], r.stdout)

    def assert_ends_in(self, days, r):
        until = self.host_json()["claude_config_shared_until"]
        self.assertTrue(shared_until(days - 0.01) < until <= shared_until(days), until)
        self.assertIn(f"login included, until {until}", r.stdout)
        self.assertIn("then its export ends (login, settings, memory notes); the conversations and the list of running sessions there stay readable", r.stdout)

    def test_shared_ends_by_itself_and_the_days_can_be_changed(self):
        """D-416: `shared` always gets an end date, 14 days by default, 1 to 60 by option; printed."""
        with open(os.path.join(self.src, "docker", "install_host_bridge.sh")) as fh:
            self.assertIn(f"CCDAYS_MAX={load_he(os.devnull).SHARED_DAYS_MAX};", fh.read())
        for bad in (["--claude-config-days", "3"], ["--claude-config-mode", "separate", "--claude-config-days", "3"],
                    *(["--claude-config-mode", "shared", "--claude-config-days", d] for d in ("0", "61", "", "x", "-1", "1e1", "007"))):
            r = self.run_install(*bad)
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("--claude-config-days", r.stderr)
            self.assertFalse(os.path.exists(self.share), bad)
        r = self.run_install("--claude-config-mode", "shared", "--claude-config-days", "3")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_ends_in(3, r)
        r = self.run_install("--claude-config-mode", "shared", "--claude-config-days", "60", args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_ends_in(60, r)

    def test_a_host_json_that_says_shared_without_a_date_goes_through_the_install_and_stays_closed_until_a_run_sets_one(self):
        """An older kit's host.json (kit 8 knows no such key, some say shared): valid, kept, and said to be closed."""
        self.assertEqual(self.run_install().returncode, 0)
        path = os.path.join(self.share, "host.json")
        old = {**self.host_json(), "claude_config_mode": "shared"}
        write_json(path, old)
        r = self.run_install(args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.host_json(), old)
        self.assertIn("stays closed: claude_config_mode shared has no end date", r.stdout)
        self.assertIn("the conversations and the list of running sessions there stay readable", r.stdout)
        r = self.run_install("--claude-config-mode", "shared", args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assert_ends_in(14, r)

    def test_a_bad_claude_config_mode_stops_the_install_and_set_config_mode_changes_nothing_on_a_bad_file(self):
        r = self.run_install("--claude-config-mode", "both")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("shared or separate", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")))
        self.assertEqual(self.run_install().returncode, 0)
        path = os.path.join(self.share, "host.json")
        with open(path) as fh:
            before = fh.read()
        he = os.path.join(self.src, "docker", "host-kit", "host_exec.py")
        for mode in ("both", ""):
            r = subprocess.run([sys.executable, he, "--set-config-mode", path, mode], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1)
        os.chmod(path, 0o644)                                          # not this user's 0600 file: refused, untouched
        r = subprocess.run([sys.executable, he, "--set-config-mode", path, "shared"], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        with open(path) as fh:
            self.assertEqual(fh.read(), before)

    def test_claude_config_dir_is_written_by_the_install_new_or_into_a_kept_host_json(self):
        """phase 5d X2: the owner writes host.json only through the install (D-338): --claude-config-dir sets config_dirs
        `afclaude` on a new file and on an existing one, whose other keys and other config dirs stay."""
        cfg_dir = os.path.join(self.root, ".claude-afclaude")
        r = self.run_install("--claude-config-dir", cfg_dir)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.host_json()["config_dirs"], {"afclaude": cfg_dir})
        path = os.path.join(self.share, "host.json")
        cfg = self.host_json()
        cfg["config_dirs"] = {"other": os.path.join(self.root, ".other")}
        os.chmod(path, 0o600)
        write_json(path, cfg)
        r = self.run_install("--claude-config-dir", cfg_dir, args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(self.host_json(), {**cfg, "config_dirs": {"afclaude": cfg_dir, "other": os.path.join(self.root, ".other")}})
        self.assertIn("config_dirs afclaude", r.stdout)
        self.assertEqual(oct(os.stat(path).st_mode & 0o777), "0o600")
        before = self.host_json()
        self.assertEqual(self.run_install(args=["--data", self.data]).returncode, 0)     # no option: kept as it is
        self.assertEqual(self.host_json(), before)

    def test_a_data_dir_inside_a_roots_dot_claude_stops_the_install(self):
        """R1 (review): the kit reads the owner's hooks from <root>/.claude/: the container-writable data dir may not be there."""
        for d in (os.path.join(self.root, ".claude"), os.path.join(self.root, ".claude", "data")):
            r = self.run_install(args=["--root", self.root, "--data", d, "--claude", self.claude])
            self.assertNotEqual(r.returncode, 0, d)
            self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")), d)

    def test_a_bad_claude_config_dir_stops_the_install_and_set_config_dir_changes_nothing_on_a_bad_file(self):
        home_claude = os.path.join(self.home, ".claude")
        for bad in ("relative/dir", self.root, os.path.join(self.root, ".claude"), os.path.join(self.root, ".claude", "hooks"),
                    os.path.join(self.root, "sub", ".claude-afclaude"), os.path.join(self.root, "proj", ".claude"),
                    os.path.join(self.tmp, "elsewhere"), home_claude, os.path.join(home_claude, "x"),
                    os.path.join(self.data, "cfg")):
            r = self.run_install("--claude-config-dir", bad)
            self.assertNotEqual(r.returncode, 0, bad)
            self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")), bad)
        self.assertEqual(self.run_install().returncode, 0)
        path = os.path.join(self.share, "host.json")
        with open(path) as fh:
            before = fh.read()
        he = os.path.join(self.src, "docker", "host-kit", "host_exec.py")
        for bad in (self.root, home_claude, "rel", os.path.join(self.root, ".claude")):
            r = subprocess.run([sys.executable, he, "--set-config-dir", path, bad], capture_output=True, text=True)
            self.assertEqual(r.returncode, 1, bad)
        os.chmod(path, 0o644)                                          # not this user's 0600 file: refused, untouched
        r = subprocess.run([sys.executable, he, "--set-config-dir", path, os.path.join(self.root, ".c")], capture_output=True, text=True)
        self.assertEqual(r.returncode, 1)
        with open(path) as fh:
            self.assertEqual(fh.read(), before)

    def test_no_root_and_no_host_json_stops_before_touching_anything(self):
        r = self.run_install(args=[])
        self.assertEqual(r.returncode, 1)
        self.assertIn("--root", r.stderr)
        self.assertEqual(self.lines(), [self.OTHER, self.OLD])
        self.assertFalse(os.path.exists(os.path.join(self.share, "host-kit", "current")))

    def test_an_invalid_host_json_stops_the_install(self):
        os.makedirs(self.share)
        write_json(os.path.join(self.share, "host.json"), "{broken")
        r = self.run_install("--from", "10.20.0.0/16", "--bin", os.path.join(self.home, "bin"))   # a host.json counts as installed: both must be given
        self.assertEqual(r.returncode, 1)
        self.assertIn("not valid", r.stderr)
        self.assertEqual(self.lines(), [self.OTHER, self.OLD])

    def test_same_version_with_other_files_is_refused(self):
        self.assertEqual(self.run_install().returncode, 0)
        with open(os.path.join(self.src, "docker", "host-kit", "host_exec.py"), "a") as fh:
            fh.write("# changed without a version bump\n")
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("bump HOST_KIT_VERSION", r.stderr)

    def test_a_failing_self_test_leaves_the_old_line_and_no_new_one(self):
        # a kit that does not refuse (the denial exits 0): the rejected-command self-test fails
        self.patch_kit("sys.exit(126)", "sys.exit(0)")
        before = self.lines()
        r = self.run_install()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("FAILED", r.stderr)
        self.assertEqual(self.lines(), before)                        # old line kept, no new line
        self.assertFalse(os.path.lexists(os.path.join(self.share, "host-kit", "current")))
        self.assertFalse(os.path.exists(self.share))                  # nothing of it stays

    def test_a_broken_kit_never_gets_the_current_link_or_a_line(self):
        self.patch_kit("emit(kit_version_json())", "sys.exit(3)")      # kit-version itself fails
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertEqual(self.lines(), [self.OTHER, self.OLD])

    def test_a_failing_line_check_puts_everything_back(self):
        # a newer kit is installed first; the next install's final check fails -> link and file as before
        self.assertEqual(self.run_install().returncode, 0)
        before_lines, before_link = self.lines(), os.readlink(os.path.join(self.share, "host-kit", "current"))
        self.patch_kit('HOST_KIT_VERSION = "19"', 'HOST_KIT_VERSION = "99"')
        # the stub ssh-keygen cannot read the key from authorized_keys: the line check fails
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("ssh-keygen")
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {real} "$@"\n', 0o755)
        r = self.run_install(args=["--data", self.data], path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("back as they were", r.stderr)
        self.assertEqual(self.lines(), before_lines)
        self.assertEqual(os.readlink(os.path.join(self.share, "host-kit", "current")), before_link)

    def test_a_failure_after_the_authorized_keys_write_and_the_link_switch_is_undone(self):
        """M2: a plain `set -e` failure (not one of the script's own checks) at the link switch: the file and
        the link are back, nothing is left over."""
        self.assertEqual(self.run_install().returncode, 0)
        before_lines, before_link = self.lines(), os.readlink(os.path.join(self.share, "host-kit", "current"))
        self.patch_kit('HOST_KIT_VERSION = "19"', 'HOST_KIT_VERSION = "99"')
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real, once = shutil.which("mv"), os.path.join(self.tmp, "mv-failed")
        # fail the link switch (mv -T .current.NNN .../current) the first time only: the undo uses mv too
        write_json(os.path.join(stub, "mv"),
                   f'#!/bin/sh\ncase "$3" in */host-kit/current) [ -e {once} ] || {{ : > {once}; exit 1; }};; esac\n'
                   f'exec {real} "$@"\n', 0o755)
        r = self.run_install(args=["--data", self.data], path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertTrue(os.path.exists(once), "the stub never ran: the test does not exercise the failure")
        self.assertIn("back as they were", r.stderr)
        self.assertEqual(self.lines(), before_lines)
        kits = os.path.join(self.share, "host-kit")
        self.assertEqual(os.readlink(os.path.join(kits, "current")), before_link)
        self.assertEqual([f for f in os.listdir(kits) if f.startswith(".")], [])

    def test_no_module_from_the_current_folder_or_pythonpath_runs(self):
        """A json.py (os, re, ...) in the folder the install is started from would run as the owner."""
        planted, ran = os.path.join(self.tmp, "planted"), os.path.join(self.tmp, "ran")
        os.mkdir(planted)
        for name in ("json", "secrets", "stat", "argparse", "shlex", "tempfile", "subprocess", "datetime", "re"):
            with open(os.path.join(planted, name + ".py"), "w") as fh:
                fh.write(f"open({ran!r}, 'a').write('{name} ')\nraise SystemExit(0)\n")
        for extra in ([], ["--add-data", os.path.join(self.tmp, "d2"), "--claude-config-mode", "shared"]):       # a first run, and one that edits
            r = self.run_install(*extra, cwd=planted, env_extra={"PYTHONPATH": planted})
            self.assertFalse(os.path.exists(ran), os.path.exists(ran) and open(ran).read())
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_the_host_side_scripts_run_python_isolated(self):
        """Every python3 with a program from stdin or -c in a script that runs on the host has -I (tools/test_compact_live.sh's own
        checkout imports excepted); every python3 of the installer has it."""
        for rel in ("docker/install_host_bridge.sh", "ka_resume.sh", "trust_dirs.sh", "tools/rollback_rehearsal.sh", "tools/test_compact_live.sh",
                    "test_e2e_tmux.sh"):
            with open(os.path.join(HERE, rel)) as fh:
                lines = [x for x in fh.read().splitlines() if not x.lstrip().startswith("#")]
            bad = [x for x in lines if re.search(r"\bpython3 (- |-c )", x) and 'cd "$REPO" && ' not in x]
            if rel == "docker/install_host_bridge.sh":
                bad += [x for x in lines if re.search(r'\bpython3 "', x)]
            self.assertEqual(bad, [], rel)

    def raw_ak(self, data=None):
        if data is not None:
            with open(self.ak, "wb") as fh:
                fh.write(data)
        with open(self.ak, "rb") as fh:
            return fh.read()

    def test_every_other_line_stays_whatever_bytes_the_file_holds(self):
        """grep calls a file with a NUL or a non-UTF-8 byte binary and then prints none of its lines, with exit 0."""
        other, old = self.OTHER.encode(), self.OLD.encode()
        for why, data in {"latin-1 comment": other + b" caf\xe9\n" + old + b"\n", "NUL": other + b" \0x\n" + old + b"\n",
                          "only a comment": b"# K\xfcche\n", "no final newline": other + b"\n" + old, "CRLF and empty lines": other + b"\r\n\n\n" + old + b"\r\n\n",
                          "empty": b""}.items():
            for locale in ("C", "C.UTF-8"):
                with self.subTest(why, locale=locale):
                    self.raw_ak(data)
                    want = data if not data or data.endswith(b"\n") else data + b"\n"
                    for _ in range(2):                       # the second run replaces the bridge's own line and no other
                        r = self.run_install("--from", "10.20.0.0/16", env_extra={"LC_ALL": locale})
                        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                        got = self.raw_ak()
                        self.assertEqual(got[:len(want)], want)
                        self.assertRegex(got[len(want):], rb'^command="[^\n]*",restrict ssh-ed25519 [^\n]* afclaude-host-bridge-kit\n$')
                    self.assertEqual("old bridge line(s)" in r.stdout, old + b"\n" in want, r.stdout)

    def test_a_rewrite_that_would_lose_a_line_never_replaces_the_file(self):
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        write_json(os.path.join(stub, "grep"),                # drops the owner's first line, with exit 0
                   f'#!/bin/sh\ncase "$1" in -*v*) shift; exec {shutil.which("sed")} 1d "$3";; esac\nexec {shutil.which("grep")} "$@"\n', 0o755)
        before = self.raw_ak()
        r = self.run_install(path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("would not hold every other line", r.stderr)
        self.assertEqual(self.raw_ak(), before)
        self.assertFalse(os.path.lexists(os.path.join(self.share, "host-kit", "current")))

    def test_a_failure_on_a_first_install_removes_the_link_and_restores_the_file(self):
        before = self.lines()
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("ssh-keygen")
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {real} "$@"\n', 0o755)
        r = self.run_install(path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(self.lines(), before)
        kits = os.path.join(self.share, "host-kit")
        self.assertFalse(os.path.lexists(os.path.join(kits, "current")))
        self.assertEqual([f for f in os.listdir(kits) if f.startswith(".")], [])

    def test_the_wrapper_link_is_replaced_only_when_it_is_the_kits_own(self):
        """K5: <bin>/afclaude is replaced when it already leads into the kit directory (an earlier install); a plain
        file, or a link to anywhere else, is refused and named with nothing changed (no kit directory, no
        authorized_keys line, the file or link untouched)."""
        bindir = os.path.join(self.home, ".local", "bin")
        os.makedirs(bindir)
        link = os.path.join(bindir, "afclaude")
        kits = os.path.join(self.share, "host-kit")
        os.makedirs(os.path.join(kits, "6"))
        os.symlink(os.path.join(kits, "6", "afclaude"), link)             # an earlier kit's link
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.readlink(link), os.path.join(kits, "current", "afclaude"))
        for make, wanted in ((lambda: os.symlink("/old/place/afclaude", link), "/old/place/afclaude, not into"),
                             (lambda: write_json(link, "#!/bin/sh\necho mine\n", 0o755), "is not a link")):
            os.unlink(link)
            make()
            shutil.rmtree(self.share, ignore_errors=True)
            with open(self.ak, "w") as fh:
                fh.write(self.OTHER + "\n")
            r = self.run_install()
            self.assertEqual(r.returncode, 1, r.stdout)
            self.assertIn(wanted, r.stderr)
            self.assertFalse(os.path.exists(self.share))
            self.assertEqual(self.lines(), [self.OTHER])
        with open(link) as fh:
            self.assertEqual(fh.read(), "#!/bin/sh\necho mine\n")

    def test_upgrading_an_installed_kit_6_to_15(self):
        """The owner's step at K5 part 2a's merge: a host with kit 6 (two files, no wrapper, no bin link) gets 14 beside it:
        host.json and the key line stay, version 6 stays as it was, `current` moves, the wrapper is installed and linked."""
        kits = os.path.join(self.share, "host-kit")
        self.patch_kit('HOST_KIT_VERSION = "19"', 'HOST_KIT_VERSION = "6"')
        self.assertEqual(self.run_install().returncode, 0)
        six = os.path.join(kits, "6")
        os.unlink(os.path.join(six, "afclaude"))                           # kit 6 had no wrapper
        os.unlink(os.path.join(self.home, ".local", "bin", "afclaude"))
        self.assertEqual(os.readlink(os.path.join(kits, "current")), "6")
        with open(os.path.join(self.share, "host.json"), "rb") as fh:
            conf, lines = fh.read(), self.lines()
        before6 = {n: open(os.path.join(six, n), "rb").read() for n in os.listdir(six)}
        shutil.copy(os.path.join(HERE, "docker", "host-kit", "host_exec.py"), os.path.join(self.src, "docker", "host-kit"))
        r = self.run_install(args=["--data", self.data])                   # the install of the checkout with kit 8
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(os.readlink(os.path.join(kits, "current")), "19")
        self.assertEqual(sorted(os.listdir(os.path.join(kits, "19"))), sorted(n for n, _ in host.KIT_FILES))
        self.assertEqual({n: open(os.path.join(six, n), "rb").read() for n in os.listdir(six)}, before6)
        with open(os.path.join(self.share, "host.json"), "rb") as fh:
            self.assertEqual(fh.read(), conf)
        self.assertEqual(self.lines(), lines)                              # the same key line (current/ is a link)
        self.assertEqual(os.readlink(os.path.join(self.home, ".local", "bin", "afclaude")), os.path.join(kits, "current", "afclaude"))
        cur = os.path.join(kits, "current", "host_exec.py")
        env = {"SSH_ORIGINAL_COMMAND": "kit-version", "PATH": os.environ["PATH"], "HOME": self.home}
        info = json.loads(subprocess.run([cur], env=env, capture_output=True, text=True, timeout=60).stdout)
        self.assertEqual((info["kit_version"], sorted(info["files"])), ("19", sorted(n for n, _ in host.KIT_FILES)))

    def test_a_failure_after_the_wrapper_link_is_made_puts_the_old_link_back(self):
        """K5: the final check fails after the bin link was switched: it points where it did before (or is gone)."""
        bindir = os.path.join(self.home, ".local", "bin")
        os.makedirs(bindir)
        link = os.path.join(bindir, "afclaude")
        os.makedirs(os.path.join(self.share, "host-kit", "6"))
        os.symlink(os.path.join(self.share, "host-kit", "6", "afclaude"), link)
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("ssh-keygen")
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {real} "$@"\n', 0o755)
        r = self.run_install(path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual(os.readlink(link), os.path.join(self.share, "host-kit", "6", "afclaude"))
        self.assertEqual([f for f in os.listdir(bindir) if f.startswith(".")], [])
        self.assertIn("the afclaude link", r.stderr)
        os.unlink(link)
        shutil.rmtree(self.share)
        r = self.run_install(path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertFalse(os.path.lexists(link))

    def test_an_installed_version_with_another_wrapper_stops_the_install(self):
        self.assertEqual(self.run_install().returncode, 0)
        path = os.path.join(self.src, "docker", "host-kit", "afclaude_host.py")
        with open(path, "a") as fh:
            fh.write("# changed without a version bump\n")
        r = self.run_install(args=["--data", self.data])
        self.assertEqual(r.returncode, 1)
        self.assertIn("bump HOST_KIT_VERSION", r.stderr)

    def test_the_install_works_from_an_ssh_login(self):
        """M1: an SSH login (SSH_CONNECTION, SSH_CLIENT, SSH_TTY set) is where the owner runs this; only a forced
        command call (SSH_ORIGINAL_COMMAND) is refused the install modes."""
        r = self.run_install(env_extra={"SSH_CONNECTION": "10.0.0.1 5555 10.0.0.2 22", "SSH_CLIENT": "10.0.0.1 5555 22",
                                        "SSH_TTY": "/dev/pts/9"})
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.lines()), 3)
        plain = {k: v for k, v in os.environ.items() if k != "SSH_ORIGINAL_COMMAND"}
        for argv in (["--print-version"], ["--check-config", os.path.join(self.share, "host.json")]):
            r = subprocess.run([sys.executable, HOST_EXEC, *argv], env=dict(plain, SSH_CONNECTION="a b c d", SSH_ORIGINAL_COMMAND=""),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 126, argv)                        # a forced-command call: refused
            r = subprocess.run([sys.executable, HOST_EXEC, *argv], env=dict(plain, SSH_CONNECTION="a b c d"),
                               capture_output=True, text=True, timeout=60)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))              # an interactive login: allowed

    def test_a_forced_command_environment_refuses_the_install_modes(self):
        r = self.run_install(env_extra={"SSH_ORIGINAL_COMMAND": "kit-version"})
        self.assertNotEqual(r.returncode, 0)
        self.assertEqual(self.lines(), [self.OTHER, self.OLD])
        self.assertFalse(os.path.lexists(os.path.join(self.share, "host-kit", "current")))

    def test_the_public_key_is_derived_never_copied_from_the_data_dir(self):
        """H4: a .pub in the (container-writable) data dir is not read; a second line in it never reaches
        authorized_keys, and an install that finds a hostile .pub still produces exactly one new line."""
        self.assertEqual(self.run_install().returncode, 0)
        base = [self.OTHER, self.OLD]
        evil = "ssh-ed25519 AAAAC3NzaC1lZDI1NTE5AAAAIEVILEVILEVILEVILEVILEVILEVILEVILEVILEVILEV x"
        key = self.bridge_key()
        for pub in (self.derived(key) + "\n" + evil + "\n", evil + "\n", "ssh-ed25519\tAAAA\tx\n", "garbage", ""):
            with open(key + ".pub", "w") as fh:
                fh.write(pub)
            r = self.run_install(args=["--data", self.data])
            self.assertEqual(r.returncode, 0, (pub, r.stdout + r.stderr))
            lines = self.lines()
            self.assertEqual(len(lines), 3, pub)
            self.assertEqual(lines[:2], base)
            self.assertNotIn("EVIL", "\n".join(lines))
            self.assertTrue(lines[2].endswith(self.derived(key).split()[1] + " afclaude-host-bridge-kit"))
            with open(key + ".pub") as fh:
                self.assertEqual(fh.read(), pub, "the install must not touch it")

    def test_a_private_key_whose_comment_is_hostile_is_refused_or_neutralised(self):
        """H4: the comment lives inside the private key file (container-controlled). A plain one is replaced by the
        script's own; one with a tab or newline is refused, authorized_keys untouched."""
        before = self.lines()
        self.make_key("owner@laptop restrict,command=\"x\"")
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertTrue(self.lines()[-1].endswith("afclaude-host-bridge-kit"))
        self.assertNotIn("owner@laptop", self.lines()[-1])
        self.assertNotIn("command=\"x\"", self.lines()[-1])
        os.chmod(self.ak, 0o600)
        with open(self.ak, "w") as fh:
            fh.write("\n".join(before) + "\n")
        for comment in ("a\tb", "a\nssh-ed25519 AAAAevil c"):
            try:
                self.make_key(comment)
            except subprocess.CalledProcessError:
                continue                                   # this ssh-keygen refuses such a comment itself
            r = self.run_install("--from", "172.28.0.0/24")      # (the line of the first run is gone: a re-run asks for it)
            joined = "\n".join(self.lines())
            self.assertNotIn("evil", joined)               # whichever way ssh-keygen -y prints it (this one: no comment at all)
            self.assertNotIn("a\tb", joined)
            if r.returncode == 0:
                self.assertEqual(len(self.lines()), 3)
                with open(self.ak, "w") as fh:
                    fh.write("\n".join(before) + "\n")
            else:
                self.assertIn("not one plain line", r.stderr)
                self.assertEqual(self.lines(), before)

    def test_a_derived_public_key_that_is_not_one_plain_line_is_refused(self):
        """H4: whatever `ssh-keygen -y` prints (older/newer versions print the container-chosen comment), a result
        with a second line, a tab, a CR or a non-base64 body stops the install before anything is changed."""
        self.assertEqual(self.run_install().returncode, 0)
        before = self.lines()
        blob = self.derived(self.bridge_key()).split()[1]
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("ssh-keygen")
        for printed in (f"ssh-ed25519 {blob} c\\nssh-ed25519 AAAAevil", f"ssh-ed25519\\t{blob}", f"ssh-ed25519 {blob}\\tx",
                        f"ssh-ed25519 {blob} c\\r", f"ssh-ed25519 {blob}x!", f"ssh-rsa {blob}", "", f'command=\\"x\\" ssh-ed25519 {blob}'):
            write_json(os.path.join(stub, "ssh-keygen"),
                       f'#!/bin/sh\ncase "$1" in -y) printf \'{printed}\\n\';; *) exec {real} "$@";; esac\n', 0o755)
            r = self.run_install(args=["--data", self.data], path=stub)
            self.assertEqual(r.returncode, 1, (printed, r.stdout))
            self.assertIn("public key", r.stderr)
            self.assertEqual(self.lines(), before, printed)

    def test_a_key_that_is_not_ed25519_or_is_a_symlink_is_refused(self):
        before = self.lines()
        self.make_key("x", kind="ecdsa")
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertIn("ssh-ed25519", r.stderr)
        self.assertEqual(self.lines(), before)
        os.unlink(self.host_key())
        victim = os.path.join(self.tmp, "victim")
        os.symlink(victim, self.host_key())                # dangling: ssh-keygen would write through it
        r = self.run_install()
        self.assertEqual(r.returncode, 1)
        self.assertFalse(os.path.lexists(victim))
        self.assertEqual(self.lines(), before)

    def owner_key(self):
        """The owner's own private key (the one a swap would turn into the bridge line): path and bytes."""
        path = os.path.join(self.home, ".ssh", "id_ed25519")
        subprocess.run(["ssh-keygen", "-q", "-t", "ed25519", "-N", "", "-C", "owner-own", "-f", path], check=True)
        with open(path + ".pub") as fh:
            pub = fh.read().strip()
        with open(self.ak, "a") as fh:
            fh.write(pub + "\n")                          # the owner's normal, unrestricted login line
        with open(path, "rb") as fh:
            return path, fh.read(), pub

    def assert_owner_untouched(self, path, blob, pub):
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), blob)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o600)
        self.assertIn(pub, self.lines())                   # the unrestricted line is still there, untouched
        self.assertFalse([l for l in self.lines() if pub.split()[1] in l and l != pub])

    def test_a_symlinked_data_key_or_dir_never_reaches_the_owners_key_n1(self):
        """N1: the container can plant a symlink at <data>/bridge or the key path. The install never reads,
        chmods or derives from a path under data: the owner's key (the target) and every line of
        authorized_keys stay as they were, and a link is refused, not followed."""
        path, blob, pub = self.owner_key()
        os.chmod(path, 0o640)                              # a chmod through the link would show as 0600
        os.makedirs(os.path.join(self.data, "bridge"))
        os.symlink(path, self.bridge_key())
        before = self.lines()
        r = self.run_install()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertIn("symlink", r.stderr)
        with open(path, "rb") as fh:
            self.assertEqual(fh.read(), blob)
        self.assertEqual(os.stat(path).st_mode & 0o777, 0o640)
        self.assertEqual(self.lines(), before)
        # the directory itself a link to a directory of the owner's: nothing is written there
        os.unlink(self.bridge_key())
        os.rmdir(os.path.join(self.data, "bridge"))
        elsewhere = os.path.join(self.tmp, "elsewhere")
        os.mkdir(elsewhere, 0o755)
        os.symlink(elsewhere, os.path.join(self.data, "bridge"))
        r = self.run_install()
        self.assertEqual(r.returncode, 1, r.stdout)
        self.assertEqual(os.listdir(elsewhere), [])
        self.assertEqual(os.stat(elsewhere).st_mode & 0o777, 0o755)
        self.assertEqual(self.lines(), before)

    def test_a_swap_to_a_link_between_check_and_use_changes_nothing_n1(self):
        """N1, the race itself: a stub ssh-keygen swaps <data>/bridge/host_bridge_ed25519 for a symlink to the
        owner's key (and to the claude binary) at every call, i.e. right between whatever check and use the
        script has. The bridge line carries the host-only key, the owner's key and line and the claude
        binary's mode are untouched; whether the install finishes or stops at the link, nothing else changed."""
        path, blob, pub = self.owner_key()
        os.chmod(self.claude, 0o755)
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        real = shutil.which("ssh-keygen")
        swap = os.path.dirname(self.bridge_key())
        for target in (path, self.claude):
            write_json(os.path.join(stub, "ssh-keygen"),
                       f'#!/bin/sh\nrm -f {swap}/host_bridge_ed25519 && ln -s {target} {swap}/host_bridge_ed25519\n'
                       f'exec {real} "$@"\n', 0o755)
            os.makedirs(swap, exist_ok=True)
            before = self.lines()
            r = self.run_install(path=stub)
            self.assert_owner_untouched(path, blob, pub)
            self.assertEqual(os.stat(self.claude).st_mode & 0o777, 0o755)
            host_blob = self.derived(self.host_key()).split()[1]
            self.assertNotEqual(host_blob, pub.split()[1])
            if r.returncode == 0:
                self.assertTrue(self.lines()[-1].endswith(f"{host_blob} afclaude-host-bridge-kit"), self.lines()[-1])
            else:
                self.assertEqual(self.lines(), before)
            with open(self.ak, "w") as fh:                 # the next round starts from the same file
                fh.write("\n".join(before) + "\n")
            os.unlink(os.path.join(swap, "host_bridge_ed25519"))

    def test_the_data_copy_is_replaced_by_the_host_key_never_trusted(self):
        """N1: a key already in <data>/bridge (planted by the container) is overwritten with the host-only one,
        in place of a rename, and the line is derived from the host key."""
        os.makedirs(os.path.join(self.data, "bridge"))
        with open(self.bridge_key(), "w") as fh:
            fh.write("planted")
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(self.bridge_key(), "rb") as a, open(self.host_key(), "rb") as b:
            self.assertEqual(a.read(), b.read())
        self.assertTrue(self.lines()[-1].endswith(self.derived(self.host_key()).split()[1] + " afclaude-host-bridge-kit"))

    def test_from_refuses_wildcards(self):
        for bad in ("*", "10.0.0.?", "172.28.*.*"):
            r = self.run_install("--from", bad)
            self.assertEqual(r.returncode, 1, bad)
            self.assertIn("wildcards", r.stderr)
            self.assertEqual(self.lines(), [self.OTHER, self.OLD])
        self.assertEqual(self.run_install("--from", "10.0.0.0/8,!10.1.0.0/16").returncode, 0)

    def test_paths_inside_the_data_dir_are_refused_at_install(self):
        """H1/H3: the Claude binary, a root or the repo inside the container-writable data directory, and a
        host.json that names another data directory than the one this install was given."""
        script = os.path.join(self.data, "x.sh")
        write_json(script, "#!/bin/sh\n", 0o755)
        for args in (["--root", self.root, "--data", self.data, "--claude", script],
                     ["--root", self.data, "--data", self.data, "--claude", self.claude],
                     ["--root", self.root, "--data", self.src, "--claude", self.claude]):      # data = the repo
            r = self.run_install(args=args)
            self.assertEqual(r.returncode, 1, (args, r.stdout))
            self.assertIn("data", r.stderr)
            self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")), args)
            self.assertEqual(self.lines(), [self.OTHER, self.OLD])
        self.assertEqual(self.run_install().returncode, 0)
        other = os.path.join(self.tmp, "other-data")
        os.mkdir(other)
        r = self.run_install(args=["--data", other])
        self.assertEqual(r.returncode, 1)
        self.assertIn("names the data directory", r.stderr)

    def test_old_backups_are_pruned_to_ten(self):
        for i in range(14):
            path = f"{self.ak}.bak-afclaude-2020010{i % 10}-0000{i:02d}-1"
            write_json(path, "old\n")
            os.utime(path, (1_600_000_000 + i, 1_600_000_000 + i))
        self.assertEqual(self.run_install().returncode, 0)
        self.assertEqual(len(self.backups()), 10)

    def test_backups_are_pruned_by_the_time_in_their_name(self):
        """cp -p gives a backup the date of the file it copies: the newest one can carry the oldest date."""
        self.assertEqual(self.run_install().returncode, 0)
        hj = os.path.join(self.share, "host.json")
        for top in (self.ak, hj):
            for i in range(12):
                path = f"{top}.bak-afclaude-202001{i + 1:02d}-000000-7"
                write_json(path, "old\n")
                os.utime(path, (1_600_000_000 - i, 1_600_000_000 - i))
            write_json(f"{top}.bak-afclaude-29990101-000000-7", "a clock that was wrong\n")
            write_json(f"{top}.bak-afclaude-20200101-000000-7-old", "the sed line's own copy\n")
            write_json(f"{top}.bak-mine", "the owner's\n")
        first = self.backups()
        r = self.run_install(args=["--data", self.data])
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        for top, there in ((self.ak, 2), (hj, 1)):             # the backups of the runs of today: the first run had no host.json to copy
            names = [f[len(os.path.basename(top)) + 5:] for f in os.listdir(os.path.dirname(top)) if f.startswith(os.path.basename(top) + ".bak-")]
            self.assertIn("mine", names)
            self.assertIn("afclaude-20200101-000000-7-old", names)
            ours = [n for n in names if re.fullmatch(r"afclaude-\d{8}-\d{6}-\d+", n)]
            self.assertEqual(len(ours), 10)
            self.assertEqual(sorted(n for n in ours if n.startswith("afclaude-2020")),
                             [f"afclaude-202001{i + 1:02d}-000000-7" for i in range(12 - (9 - there), 12)])
        self.assertEqual(len(set(self.backups()) - set(first)), 1)       # this run's own stays, whatever the names of the others say

    def tree(self):
        return sorted(os.path.join(d, f) for d, dirs, files in os.walk(self.tmp) for f in dirs + files)

    def test_a_stop_before_the_first_change_leaves_no_new_folder(self):
        data = os.path.join(self.tmp, "new", "deep", "data")
        base = ["--data", data, "--claude", self.claude]
        d2, r2 = os.path.join(self.tmp, "d2"), os.path.join(self.tmp, "r2", "x")
        cases = {"no root": base, "a root inside the data folder": [*base, "--root", data + "/r"],
                 "no claude": ["--data", data, "--root", self.root, "--claude", self.home + "/none"],
                 "a bad --add entry": [*base, "--root", self.root, "--add-root", r2, "--add-data", r2 + "/d", "--add-data", d2, "--add-root", d2]}
        for why, args in cases.items():
            with self.subTest(why):
                before = self.tree()
                r = self.run_install(args=args)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertEqual(self.tree(), before)
        self.patch_kit("sys.exit(126)", "sys.exit(0)")                    # and a kit that fails its own test
        before = self.tree()
        r = self.run_install("--root", self.root, "--add-root", r2, "--add-data", d2, args=base)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("rejected command: FAILED", r.stderr)
        self.assertEqual(self.tree(), before)

    def test_a_stopped_change_of_an_install_leaves_no_new_folder(self):
        self.assertEqual(self.run_install().returncode, 0)
        self.patch_kit('HOST_KIT_VERSION = "19"', 'HOST_KIT_VERSION = "99"')
        before, hj = self.tree(), self.host_json()
        d2 = os.path.join(self.tmp, "d2")
        r = self.run_install("--add-data", d2, "--add-root", d2 + "/r", args=["--data", self.data])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.patch_kit("sys.exit(126)", "sys.exit(0)")
        r = self.run_install("--add-data", d2, args=["--data", self.data])
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertEqual((self.tree(), self.host_json()), (before, hj))

    def test_a_failed_first_install_leaves_no_host_json_and_can_be_run_again(self):
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {shutil.which("ssh-keygen")} "$@"\n', 0o755)
        before = self.lines()
        r = self.run_install(path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("back as they were", r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.share, "host.json")))
        self.assertFalse(os.path.exists(os.path.join(self.home, ".local", "bin")))
        self.assertEqual(self.lines(), before)
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)

    def test_a_failed_first_install_leaves_no_ssh_folder_and_no_empty_authorized_keys(self):
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {shutil.which("ssh-keygen")} "$@"\n', 0o755)
        ssh = os.path.dirname(self.ak)
        for why, there in (("no ~/.ssh", None), ("no authorized_keys", []), ("an empty authorized_keys of the owner", ["authorized_keys"])):
            with self.subTest(why):
                shutil.rmtree(ssh, ignore_errors=True)
                if there is not None:
                    os.mkdir(ssh, 0o700)
                for name in there or []:
                    write_json(os.path.join(ssh, name), "")
                r = self.run_install(path=stub)
                self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
                self.assertIn("back as they were", r.stderr)
                left = None if not os.path.exists(ssh) else [f for f in os.listdir(ssh) if ".bak-afclaude-" not in f or not there]
                self.assertEqual(left, there)
        shutil.rmtree(ssh, ignore_errors=True)
        r = self.run_install()
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(len(self.lines()), 1)

    def test_what_could_not_be_put_back_is_named_and_not_called_undone(self):
        self.assertEqual(self.run_install().returncode, 0)
        self.patch_kit('HOST_KIT_VERSION = "19"', 'HOST_KIT_VERSION = "99"')
        stub = os.path.join(self.tmp, "bin")
        os.mkdir(stub)
        write_json(os.path.join(stub, "ssh-keygen"),
                   f'#!/bin/sh\ncase "$2" in *authorized_keys) exit 1;; esac\nexec {shutil.which("ssh-keygen")} "$@"\n', 0o755)
        write_json(os.path.join(stub, "cp"),                 # the way back of authorized_keys fails (a full disk)
                   f'#!/bin/sh\ncase "$3" in */authorized_keys) exit 1;; esac\nexec {shutil.which("cp")} "$@"\n', 0o755)
        r = self.run_install(args=["--data", self.data], path=stub)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertNotIn("back as they were", r.stderr)
        self.assertIn("could NOT be put back", r.stderr)
        self.assertIn(f"{self.ak} (its copy: {self.ak}.bak-afclaude-", r.stderr)


LEGACY_EXEC = os.path.join(HERE, "docker", "host_exec.py")
# sha256 of docker/host_exec.py: an install from before the kit runs THAT file from the main checkout, so merging a
# change of it replaces that bridge at once. It is
# removed only after the owner removed the old line (docs/phase5b_plan.md K2).
LEGACY_SHA256 = "17bf10ba51fd04dc33c95c20ef00db0dd4622cf663281f893aeec6e236fb5b81"
KIT_ONLY = [["kit-version"], ["guard-ensure"], ["host-config", "get"], ["tmux-check"], ["tmux-refuse", "afc-00000000"], ["df"],
            ["clock"], ["sessions", "default"], ["transcripts", "default", "--changed-since", "0"],
            ["doc-files", "read", "/x", "PROGRESS.md"], ["claude", "auth", "status"], ["claude", "doctor"]]


def run_legacy(command):
    env = dict(os.environ, SSH_ORIGINAL_COMMAND=command, AFCLAUDE_HOST_EXEC_LOG=os.devnull)
    return subprocess.run([sys.executable, LEGACY_EXEC], input=b"", env=env, capture_output=True, timeout=60)


class LegacyBridge(unittest.TestCase):
    """The live bridge is docker/host_exec.py of the main checkout (the owner's authorized_keys line): it stays
    as it is until the kit is installed, and the image works with it."""

    def test_the_legacy_file_is_the_one_main_has(self):
        with open(LEGACY_EXEC, "rb") as fh:
            self.assertEqual(hashlib.sha256(fh.read()).hexdigest(), LEGACY_SHA256,
                             "docker/host_exec.py is the bridge from before the kit, kept for the way back: change it knowingly "
                             "(the kit's source is docker/host-kit/host_exec.py)")

    def test_the_kit_source_is_another_file(self):
        with open(HOST_EXEC, "rb") as a, open(LEGACY_EXEC, "rb") as b:
            self.assertNotEqual(a.read(), b.read())

    def test_legacy_heads_are_what_the_file_dispatches(self):
        with open(LEGACY_EXEC) as fh:
            heads = set(re.findall(r'head == "([^"]+)"', fh.read())) | {"ka_resume.sh"}
        self.assertEqual(heads, set(host.LEGACY_HEADS))

    def test_a_new_kit_command_is_known_to_the_legacy_list(self):
        he = load_he(os.devnull)
        self.assertEqual(set(he.COMMANDS) - host.LEGACY_HEADS,
                         {"kit-version", "guard-ensure", "host-config", "transcripts", "transcript-read", "subagent-meta", "sessions", "doc-files", "tmux-check", "tmux-refuse",
                          "df", "clock", "claude-config", "claude-export", "claude-purge-dry-run", "claude-restore", "claude-verify", "kit-renew"},
                         "a new kit command: the pre-kit bridge denies it (rc 126 not whitelisted -> HostKitError)")

    def test_the_runner_shapes_are_accepted_by_the_legacy_bridge(self):
        shapes = ([["tmux", verb, *rest] for verb, rest in (
            ("has-session", ["-t", "=afc-00000000"]), ("list-panes", ["-s", "-t", "=afc-00000000", "-F", "#{pane_pid}"]),
            ("list-clients", ["-t", "=afc-00000000", "-F", "#{client_activity}"]),
            ("capture-pane", ["-e", "-p", "-t", "=afc-00000000:"]), ("kill-session", ["-t", "=afc-00000000"]),
            ("rename-session", ["-t", "=afc-00000000", "afc-00000001"]))] + [["proc-snapshot"]])
        for argv in shapes:
            remote = host.bridge_argv(argv)
            self.assertNotEqual(run_legacy(shlex.join(remote)).returncode, 126, remote)
        # the shapes that are only checked (a real claude / launch would start): the legacy file's own checks
        spec = importlib.util.spec_from_file_location("host_exec_legacy", LEGACY_EXEC)
        legacy = importlib.util.module_from_spec(spec)
        with mock.patch.dict(os.environ, {"AFCLAUDE_HOST_EXEC_LOG": os.devnull}):
            spec.loader.exec_module(legacy)
        ka = ["--session", SID, "--tmux", "afc-abcdef01", "--message", "go", "--cwd", legacy.ROOT, "--name", "t",
              "--model", "claude-opus-5-5", "--effort", "high", "--new", "--no-remote-control"]
        legacy.check_ka_resume(ka)
        for argv in (["ka_resume.sh", *ka], ["claude", "agents", "--json"], ["claude", "agents", "--json", "--all"],
                     ["claude", "-p", "--no-session-persistence", "--permission-mode", "dontAsk", "/usage"],
                     ["claude", "-p", "--model", "haiku", "--no-session-persistence", "--output-format", "json"],
                     ["claude", "stop", "0123abcd"], ["kill-claude", "1"], ["claude-env", "1"], ["usage-cache"],
                     ["append-note", "ALERTS.md"], ["rc-send", "work-a1"]):
            host.bridge_argv(argv)      # the image builds the shape; the legacy file's heads are LEGACY_HEADS (above)

    def test_kit_only_shapes_are_refused_by_the_legacy_bridge_and_become_a_kit_error(self):
        """M4: no pre-check round trip. The command is sent once (REPO_COMMANDS ask the version first, that is denied
        too); the old bridge's rc 126 "not whitelisted" becomes a HostKitError naming the install."""
        for argv in KIT_ONLY:
            remote = host.bridge_argv(argv)
            r = run_legacy(shlex.join(remote))
            self.assertEqual(r.returncode, 126, remote)
            self.assertIn(b"not whitelisted", r.stderr)
            answer = subprocess.CompletedProcess([], r.returncode, r.stdout.decode(), r.stderr.decode())
            with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1"}), \
                    mock.patch.object(host.subprocess, "run", return_value=answer) as run, \
                    self.assertRaises(host.HostKitError, msg=remote) as cm:
                host.run_on_host(argv)
            self.assertEqual(run.call_count, 2 if remote[0] in host.REPO_COMMANDS else 1)
            self.assertIn("host kit", str(cm.exception))
            self.assertIn("install_host_bridge.sh", str(cm.exception))


class _Captured(Exception):
    """Ends a caller at its host call (none of them catches it)."""


class KitAcceptsTheRunnerShapes(TempDir):
    """The kit switch (the live container's key moves to the kit's authorized_keys line): every shape the runner,
    its jobs and the dispatcher send must pass the kit's own checks, or the first night denies it (rc 126).
    The Haiku argvs are captured from their callers (keepalive and inbox_worker share POKE_ARGV, notify,
    usage_sampler), the rest are the shapes those modules build; `claude` is /usr/bin/true in the test host.json,
    so a shape that passes runs and exits 0."""

    def captured(self, call):
        seen = []

        def fake(argv, **kw):
            seen.append(list(argv))
            raise _Captured()
        with mock.patch.object(host, "run_on_host", side_effect=fake):
            try:
                call()
            except _Captured:
                pass
        self.assertEqual(len(seen), 1, seen)
        return seen[0]

    def test_the_haiku_callers(self):
        import datetime
        import keepalive
        import usage_sampler
        now = datetime.datetime.now(datetime.timezone.utc)
        st = {"sessions": {SID: {"last_activity": now.isoformat(), "prompts": [{"text": "hi"}], "title": "t"}}}
        shapes = [keepalive.POKE_ARGV,
                  self.captured(lambda: usage_sampler.haiku_judgement(st, now))]
        for argv in shapes:
            r = run_exec(shlex.join(host.bridge_argv(argv)), self.hj)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))

    def test_the_other_claude_and_check_shapes(self):
        for argv in (["claude", "agents", "--json"], ["claude", "agents", "--json", "--all"],
                     ["claude", "-p", "--no-session-persistence", "--permission-mode", "dontAsk", "/usage"],
                     ["claude", "stop", SID[:8]], ["claude", "auth", "status"], ["kit-version"], ["host-config", "get"],
                     ["clock"]):
            r = run_exec(shlex.join(host.bridge_argv(argv)), self.hj)
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
        for argv in (["kill-claude", "1"], ["claude-env", "1"]):     # pid 1 is no claude: the kit's pid check denies it
            r = run_exec(shlex.join(host.bridge_argv(argv)), self.hj)
            self.assertNotIn(b"not whitelisted", r.stderr, argv)

    def test_the_resume_shape(self):
        he = load_he(self.hj)
        ka = ["--session", SID, "--tmux", "afc-abcdef01", "--message", "go", "--cwd", self.root, "--name", "t",
              "--model", "claude-opus-5-5", "--effort", "high", "--new", "--no-remote-control"]
        remote = host.bridge_argv(["ka_resume.sh", *ka])
        self.assertEqual(remote[0], "ka_resume.sh")
        self.assertEqual(he.check_ka_resume(remote[1:])[-2:], ["--cwd", self.root])

    def test_the_phone_push_shape(self):
        import phone_push
        import workroot
        he, seen = load_he(self.hj), []
        place = workroot.LaunchPlan(self.root, workroot.DEFAULT_DIR, self.root)
        with mock.patch.object(phone_push, "_place", return_value=place), mock.patch.object(phone_push, "_wait", return_value=phone_push.SENT), \
                mock.patch.object(host, "run_on_host", lambda argv, **kw: seen.append(argv) or subprocess.CompletedProcess(argv, 0, "", "")):
            self.assertEqual(phone_push.send("Hello"), phone_push.SENT)
        start, kill = (host.bridge_argv(a) for a in seen)
        he.check_ka_resume(start[1:])
        self.assertEqual(kill[0], "tmux-kill")


class RunOnHost(unittest.TestCase):
    """host.run_on_host in the container: one ssh call per command, the caller's timeout, no kit pre-check;
    host.repo_dir() never calls the bridge (review:k2 M3, M4)."""
    ENV = {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": "/srv/repo/"}

    def test_one_call_with_the_callers_timeout(self):
        calls = []

        def fake_run(argv, **kw):
            calls.append((argv[-1], kw.get("timeout")))
            return subprocess.CompletedProcess(argv, 0, "ok", "")

        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(host.subprocess, "run", fake_run):
            r = host.run_on_host(["tmux", "has-session", "-t", "=afc-a"], timeout=7)
        self.assertEqual(calls, [("tmux-has afc-a", 7)])
        self.assertEqual((r.returncode, r.stdout), (0, "ok"))

    def test_a_timeout_is_the_callers_own_and_comes_up_unchanged(self):
        with mock.patch.dict(os.environ, self.ENV), \
                mock.patch.object(host.subprocess, "run", side_effect=subprocess.TimeoutExpired("ssh", 7)) as run, \
                self.assertRaises(subprocess.TimeoutExpired):
            host.run_on_host(["proc-snapshot"], timeout=7)
        self.assertEqual(run.call_count, 1)                    # no kit-version round trip before it

    def test_only_the_not_whitelisted_denial_is_a_kit_error(self):
        for rc, err, kit in ((126, "host_exec: denied (not whitelisted)", True), (126, "host_exec: denied (not a claude pid)", False),
                             (1, "not whitelisted", False), (255, "ssh: refused", False)):
            answer = subprocess.CompletedProcess([], rc, "", err)
            with mock.patch.dict(os.environ, self.ENV), mock.patch.object(host.subprocess, "run", return_value=answer):
                if kit:
                    with self.assertRaises(host.HostKitError):
                        host.run_on_host(["kill-claude", "5"])
                else:
                    self.assertEqual(host.run_on_host(["kill-claude", "5"]).returncode, rc)

    def test_repo_dir_is_the_env_and_never_calls_the_bridge(self):
        with mock.patch.dict(os.environ, self.ENV), mock.patch.object(host.subprocess, "run") as run:
            self.assertEqual(host.repo_dir(), "/srv/repo")
            self.assertEqual(host.repo_dir(), "/srv/repo")
        run.assert_not_called()
        for bad in ("", "relative"):
            with mock.patch.dict(os.environ, {"AFCLAUDE_IN_CONTAINER": "1", "AFCLAUDE_HOST_REPO": bad}), \
                    mock.patch.object(host.subprocess, "run") as run, self.assertRaises(host.HostRepoError):
                host.repo_dir()
            run.assert_not_called()

    def test_importing_the_modules_that_read_repo_dir_makes_no_bridge_call(self):
        """M3: keepalive.py and the rest call repo_dir() at import; with a bridge that is down they must still
        import (D-257: the runner records the alert and pauses, an import error would hide it)."""
        code = ("import subprocess, sys\n"
                "def boom(*a, **k): raise SystemExit('bridge called at import')\n"
                "subprocess.run = boom; subprocess.Popen = boom\n"
                "import testenv, host, keepalive, prompts, decisions, questions, actions, project_docs, nightly_tasks\n"
                "print(host.repo_dir())\n")
        env = dict(os.environ, **self.ENV)
        r = subprocess.run([sys.executable, "-c", code], cwd=HERE, env=env, capture_output=True, text=True, timeout=120)
        self.assertEqual(r.returncode, 0, r.stderr[-800:])
        self.assertEqual(r.stdout.strip().splitlines()[-1], os.path.normpath(HERE))     # testenv's AFCLAUDE_HOST_REPO


class KitReads(TempDir):
    """transcripts, sessions, doc-files read, the check commands (kit version 2)."""

    def setUp(self):
        super().setUp()
        self.home = os.path.join(self.tmp, "home")
        self.cdir = os.path.join(self.home, ".claude")
        os.makedirs(os.path.join(self.cdir, "projects", "-w-p", "subagents"))
        os.makedirs(os.path.join(self.cdir, "sessions"))
        self.he = load_he(self.hj, home=self.home)

    def tx(self, name, entries, mtime=None, raw=None):
        path = os.path.join(self.cdir, "projects", "-w-p", name)
        with open(path, "w") as fh:
            fh.write(raw if raw is not None else "".join(json.dumps(e) + "\n" for e in entries))
        if mtime is not None:
            os.utime(path, (mtime, mtime))
        return path

    def call(self, cmd, **kw):
        r = run_exec(cmd, self.hj, home=self.home, **kw)
        return r

    def ok_json(self, cmd, **kw):
        r = self.call(cmd, **kw)
        self.assertEqual(r.returncode, 0, (cmd, r.stderr))
        return json.loads(r.stdout)

    def user(self, text, ts="2026-11-01T10:00:00Z", **kw):
        return dict({"type": "user", "timestamp": ts, "uuid": "u-" + text,
                     "message": {"role": "user", "content": text}}, **kw)

    # ---- transcripts

    def test_transcripts_filter_projection_and_recursion(self):
        big = "x" * 5000
        self.tx("old.jsonl", [self.user("old")], mtime=1000)
        self.tx("new.jsonl", [self.user("first"), {"type": "assistant", "timestamp": "t2", "isApiErrorMessage": True,
                                                   "message": {"model": "<synthetic>", "content": [
                                                       {"type": "text", "text": "limit " + big},
                                                       {"type": "tool_use", "id": "t", "input": {"big": big}}]}},
                                self.user("last", isCompactSummary=True, extra="dropped")], mtime=5000)
        sub = os.path.join(self.cdir, "projects", "-w-p", "subagents", "agent-1.jsonl")
        with open(sub, "w") as fh:
            fh.write(json.dumps(self.user("sub")) + "\n")
        os.utime(sub, (6000, 6000))
        self.tx("notes.txt", [], raw="no")
        os.symlink(os.path.join(self.cdir, "projects", "-w-p", "new.jsonl"), os.path.join(self.cdir, "projects", "-w-p", "link.jsonl"))
        out = self.ok_json("transcripts default --changed-since 2000 --head 1 --tail 2")
        self.assertFalse(out["truncated"])
        self.assertEqual([f["path"] for f in out["files"]], ["-w-p/new.jsonl", "-w-p/subagents/agent-1.jsonl"])
        new = out["files"][0]
        self.assertEqual((new["size"], new["mtime"], new["tail_complete"], new["bad_lines"]),
                         (os.path.getsize(os.path.join(self.cdir, "projects", "-w-p", "new.jsonl")), 5000.0, True, 0))
        self.assertEqual([e["uuid"] for e in new["head"]], ["u-first"])
        self.assertEqual([e.get("uuid") for e in new["tail"]], [None, "u-last"])
        self.assertEqual(new["tail"][0], {"type": "assistant", "timestamp": "t2", "isApiErrorMessage": True,
                                          "model": "<synthetic>", "text": "limit " + big[:294], "tool_result": False})
        self.assertEqual(new["tail"][1], {"type": "user", "timestamp": "2026-11-01T10:00:00Z", "uuid": "u-last",
                                          "isCompactSummary": True, "text": "last"})
        self.assertEqual(len(self.call("transcripts default --changed-since 0").stdout), len(self.call(
            "transcripts default --changed-since 0 --head 1 --tail 5").stdout))        # the defaults: 1 and 5
        self.assertEqual(len(self.ok_json("transcripts default --changed-since 0")["files"]), 3)

    def test_a_half_written_last_line_is_counted_not_dropped_silently(self):
        self.tx("a.jsonl", [], raw=json.dumps(self.user("one")) + '\n{"type": "assis')
        f = self.ok_json("transcripts default --changed-since 0")["files"][0]
        self.assertEqual((len(f["tail"]), f["bad_lines"]), (1, 1))

    def test_unreadable_things_are_reported_not_skipped(self):
        """L4 (D-235): a missing projects dir, a directory or a file that can't be read come back in `errors`."""
        self.tx("a.jsonl", [self.user("one")])
        out = self.ok_json("transcripts default --changed-since 0")
        self.assertEqual((out["errors"], len(out["files"])), ([], 1))
        with mock.patch.object(self.he, "read_head", side_effect=PermissionError(13, "Permission denied")):
            out = json.loads(self.he.transcripts_json(["default", "--changed-since", "0"]))
        self.assertEqual(out["files"], [])
        self.assertEqual(out["errors"][0]["error"], "Permission denied")
        self.assertTrue(out["errors"][0]["path"].endswith("a.jsonl"))
        shutil.rmtree(os.path.join(self.cdir, "projects"))
        out = self.ok_json("transcripts default --changed-since 0")
        self.assertEqual(len(out["errors"]), 1)
        self.assertIn("No such file", out["errors"][0]["error"])

    def test_a_cap_is_a_truncated_flag_never_a_silent_cut(self):
        for i in range(3):
            self.tx(f"f{i}.jsonl", [self.user(str(i))])
        self.he.TX_MAX_FILES = 2
        out = json.loads(self.he.transcripts_json(["default", "--changed-since", "0"]))
        self.assertTrue(out["truncated"])
        self.assertEqual(len(out["files"]), 2)
        self.he.TX_MAX_FILES = 2000
        self.tx("long.jsonl", [self.user("y" * 3000 + str(i)) for i in range(20)])
        self.he.TX_TAIL_READ = 256 * 1024          # one block: the file is smaller, so complete
        self.assertFalse(json.loads(self.he.transcripts_json(["default", "--changed-since", "0"]))["truncated"])
        self.tx("huge.jsonl", [], raw=("z" * 400_000 + "\n") * 3)
        self.he.TX_TAIL_READ = 256 * 1024
        out = json.loads(self.he.transcripts_json(["default", "--changed-since", "0", "--tail", "3"]))
        self.assertTrue(out["truncated"])
        self.assertFalse([f for f in out["files"] if f["path"].endswith("huge.jsonl")][0]["tail_complete"])

    def test_the_tail_of_a_big_file_is_read_from_the_end(self):
        entries = [self.user(f"m{i}" + "p" * 2000) for i in range(2000)]      # ~4.6 MB
        self.tx("big.jsonl", entries)
        f = self.ok_json("transcripts default --changed-since 0 --head 2 --tail 3")["files"][0]
        self.assertEqual([e["uuid"][:7] for e in f["tail"]], ["u-m1997", "u-m1998", "u-m1999"])
        self.assertEqual([e["uuid"][:5] for e in f["head"]], ["u-m0p", "u-m1p"])
        self.assertTrue(f["tail_complete"])

    def test_config_dir_ids(self):
        other = os.path.join(self.tmp, "cfg2")
        os.makedirs(os.path.join(other, "projects"))
        write_json(self.hj, self.config(config_dirs={"work-2": other}))
        self.assertEqual(self.ok_json("transcripts work-2 --changed-since 0")["files"], [])
        self.assertEqual(self.ok_json("sessions work-2")["files"], [])
        he = load_he(self.hj, home=self.home)
        self.assertEqual(he.cfg().config_dirs, (("work-2", other),))
        self.assertEqual(json.loads(he.config_text(he.cfg()))["config_dirs"], {"work-2": other})
        for cmd in ("transcripts nope --changed-since 0", "sessions nope", "sessions ../x", "sessions Default",
                    "transcripts /etc --changed-since 0", "sessions default extra"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)
        for bad in ({"default": other}, {"X": other}, {"a": "rel"}, {"a": other + "/"}, ["a"]):
            write_json(self.hj, self.config(config_dirs=bad))
            self.assertEqual(self.call("kit-version").returncode, 126, bad)

    def test_transcript_read_ranges(self):
        """kit version 5 (6 hardened it): a byte range of one transcript, base64, with the file's size and mtime now."""
        raw = "".join(json.dumps(self.user(f"m{i}")) + "\n" for i in range(50))
        path = self.tx("a.jsonl", [], raw=raw, mtime=4000)
        data = raw.encode()
        r = self.ok_json("transcript-read default -w-p/a.jsonl 0 100")
        self.assertEqual((r["size"], r["mtime"], r["offset"], base64.b64decode(r["data"])), (len(data), 4000.0, 0, data[:100]))
        r = self.ok_json(f"transcript-read default -w-p/a.jsonl 100 {len(data)}")
        self.assertEqual(base64.b64decode(r["data"]), data[100:])
        r = self.ok_json(f"transcript-read default -w-p/a.jsonl {len(data) + 5} 10")      # beyond the end: size says so
        self.assertEqual((r["size"], r["data"]), (len(data), ""))
        sub = os.path.join(self.cdir, "projects", "-w-p", "subagents", "agent-1.jsonl")
        with open(sub, "w") as fh:
            fh.write("x\n")
        self.assertEqual(base64.b64decode(self.ok_json("transcript-read default -w-p/subagents/agent-1.jsonl 0 9")["data"]), b"x\n")
        self.assertEqual(path, os.path.join(self.cdir, "projects", "-w-p", "a.jsonl"))

    def meta(self, name="agent-a1.meta.json", text='{"description": "job", "agentType": "w"}', session="s1"):
        d = os.path.join(self.cdir, "projects", "-w-p", session, "subagents")
        os.makedirs(d, exist_ok=True)
        with open(os.path.join(d, name), "w") as fh:
            fh.write(text)
        return os.path.join(d, name)

    def test_subagent_meta_serves_the_parsed_file(self):
        """kit version 8: one agent-<id>.meta.json below projects/, parsed, with size and mtime."""
        path = self.meta()
        os.utime(path, (5000, 5000))
        r = self.ok_json("subagent-meta default -w-p/s1/subagents/agent-a1.meta.json")
        self.assertEqual(r, {"path": "-w-p/s1/subagents/agent-a1.meta.json", "size": os.path.getsize(path), "mtime": 5000.0,
                             "meta": {"description": "job", "agentType": "w"}})
        self.meta("agent-big.meta.json", json.dumps({"d": "x" * (64 * 1024 - 20)}))          # at the cap: served
        self.assertEqual(len(self.ok_json("subagent-meta default -w-p/s1/subagents/agent-big.meta.json")["meta"]["d"]), 64 * 1024 - 20)

    def test_subagent_meta_refusals(self):
        proj = os.path.join(self.cdir, "projects", "-w-p")
        self.meta("agent-over.meta.json", json.dumps({"d": "x" * (64 * 1024)}))
        self.meta("agent-bad.meta.json", "{not json")
        self.meta("agent-list.meta.json", "[1]")
        self.meta("agent-deep.meta.json", "[" * 60000)
        self.meta("agent-bin.meta.json", "\xff\xfe")
        open(os.path.join(self.root, "secret.json"), "w").write('{"secret": 1}')
        sub = os.path.join(proj, "s1", "subagents")
        os.symlink(os.path.join(self.root, "secret.json"), os.path.join(sub, "agent-link.meta.json"))
        os.link(os.path.join(self.root, "secret.json"), os.path.join(sub, "agent-hard.meta.json"))
        os.mkfifo(os.path.join(sub, "agent-fifo.meta.json"))
        os.makedirs(os.path.join(proj, "s2"))
        os.symlink(self.root, os.path.join(proj, "s2", "subagents"))                        # a linked directory in the way
        os.makedirs(os.path.join(sub, "agent-dir.meta.json"))
        ok = "-w-p/s1/subagents/agent-a1.meta.json"
        self.meta()
        for cmd in ("subagent-meta", "subagent-meta default", f"subagent-meta default {ok} extra", "subagent-meta nope " + ok,
                    "subagent-meta default -w-p/s1/subagents/agent-a1.jsonl", "subagent-meta default -w-p/s1/subagents/a1.meta.json",
                    "subagent-meta default -w-p/s1/agent-a1.meta.json", "subagent-meta default -w-p/s1/subagents/agent-a1.meta.json/",
                    "subagent-meta default ../s1/subagents/agent-a1.meta.json", "subagent-meta default -w-p/../-w-p/subagents/agent-a1.meta.json",
                    "subagent-meta default /etc/passwd", "subagent-meta default -w-p/s1/subagents/agent-.meta.json",
                    "subagent-meta default -w-p//s1/subagents/agent-a1.meta.json", "subagent-meta default -w-p/s1/subagents/agent-a.1.meta.json",
                    "subagent-meta default -w-p/s1/subagents/agent-over.meta.json", "subagent-meta default -w-p/s1/subagents/agent-bad.meta.json",
                    "subagent-meta default -w-p/s1/subagents/agent-list.meta.json", "subagent-meta default -w-p/s1/subagents/agent-deep.meta.json",
                    "subagent-meta default -w-p/s1/subagents/agent-bin.meta.json", "subagent-meta default -w-p/s1/subagents/agent-link.meta.json",
                    "subagent-meta default -w-p/s1/subagents/agent-hard.meta.json", "subagent-meta default -w-p/s1/subagents/agent-fifo.meta.json",
                    "subagent-meta default -w-p/s1/subagents/agent-dir.meta.json", "subagent-meta default -w-p/s2/subagents/agent-a1.meta.json",
                    "subagent-meta default -w-q/s1/subagents/agent-a1.meta.json", "subagent-meta default -w-p/s1/subagents/agent-none.meta.json"):
            r = self.call(cmd)
            self.assertEqual(r.returncode, 126, cmd)
            self.assertNotIn(b"Traceback", r.stderr)
            self.assertNotIn(b"secret", r.stdout)
        self.assertIn(b"subagent-meta: No such file or directory",
                      self.call("subagent-meta default -w-p/s1/subagents/agent-none.meta.json").stderr)
        self.assertIn(b"over 65536", self.call("subagent-meta default -w-p/s1/subagents/agent-over.meta.json").stderr)

    def test_subagent_meta_a_recursion_error_is_a_denial_not_a_traceback(self):
        """A ~995-level nest parses but re-encoding it raises RecursionError on the host's python (3.9; 3.12 has no such
        limit, so the error is injected here): rc 126 like every other refusal, not a traceback (LOW-1)."""
        he = load_he(self.hj, home=self.home)
        st = os.stat(self.meta())
        for where in ("dumps", "loads"):
            with mock.patch.object(he, "read_below_projects", return_value=(st, b'{"a": 1}')), \
                    mock.patch.object(he.json, where, side_effect=RecursionError), \
                    mock.patch("sys.stderr", io.StringIO()) as err, self.assertRaises(SystemExit) as cm:
                he.subagent_meta_json(["default", "-w-p/s1/subagents/agent-a1.meta.json"])
            self.assertEqual(cm.exception.code, 126, where)
            self.assertIn("subagent-meta: not JSON", err.getvalue())

    def test_subagent_meta_is_the_only_way_to_a_meta_file(self):
        """transcript-read still serves *.jsonl only; subagent-meta serves nothing but agent-*.meta.json."""
        self.meta()
        self.assertEqual(self.call("transcript-read default -w-p/s1/subagents/agent-a1.meta.json 0 10").returncode, 126)
        self.tx("a.jsonl", [self.user("one")])
        self.assertEqual(self.call("subagent-meta default -w-p/a.jsonl").returncode, 126)

    def test_transcript_read_refusals(self):
        self.tx("a.jsonl", [self.user("one")])
        os.symlink(os.path.join(self.cdir, "projects", "-w-p", "a.jsonl"), os.path.join(self.cdir, "projects", "-w-p", "link.jsonl"))
        os.symlink(os.path.join(self.cdir, "projects", "-w-p"), os.path.join(self.cdir, "projects", "-w-q"))
        os.symlink(self.root, os.path.join(self.cdir, "projects", "esc"))
        open(os.path.join(self.root, "x.jsonl"), "w").write("secret\n")
        os.mkdir(os.path.join(self.cdir, "projects", "-w-p", "dir.jsonl"))
        self.tx("notes.txt", [], raw="no")
        for cmd in ("transcript-read", "transcript-read default", "transcript-read default -w-p/a.jsonl 0",
                    "transcript-read default -w-p/a.jsonl x 10", "transcript-read default -w-p/a.jsonl 0 0",
                    f"transcript-read default -w-p/a.jsonl 0 {1024 * 1024 + 1}", "transcript-read default -w-p/a.jsonl -1 10",
                    "transcript-read default -w-p/a.jsonl 0 10 extra", "transcript-read default ../a.jsonl 0 10",
                    "transcript-read default -w-p/../-w-p/a.jsonl 0 10", "transcript-read default /etc/passwd 0 10",
                    "transcript-read default -w-p/notes.txt 0 10", "transcript-read default -w-p/a.jsonl/ 0 10",
                    "transcript-read default -w-p/link.jsonl 0 10", "transcript-read default -w-q/a.jsonl 0 10",
                    "transcript-read default esc/x.jsonl 0 10", "transcript-read default -w-p/dir.jsonl 0 10",
                    "transcript-read default -w-p/missing.jsonl 0 10", "transcript-read nope -w-p/a.jsonl 0 10",
                    "transcript-read default -w-p//a.jsonl 0 10", "transcript-read default ./a.jsonl 0 10"):
            r = self.call(cmd)
            self.assertEqual(r.returncode, 126, (cmd, r.stdout[:80]))
            self.assertNotIn(b"secret", r.stdout)
        self.assertIn(b"No such file", self.call("transcript-read default -w-p/missing.jsonl 0 10").stderr)

    def test_transcript_read_hardening(self):
        """L1-L3 of the K4b review: a FIFO named *.jsonl answers a denial at once (the open does not wait), Unicode
        digits are a denial (not a traceback), a hard link is refused; the listing leaves out names transcript-read
        cannot serve."""
        proj = os.path.join(self.cdir, "projects", "-w-p")
        self.tx("a.jsonl", [self.user("one")])
        os.mkfifo(os.path.join(proj, "fifo.jsonl"))
        open(os.path.join(self.root, "secret.jsonl"), "w").write("secret\n")
        os.link(os.path.join(self.root, "secret.jsonl"), os.path.join(proj, "hard.jsonl"))
        self.tx("odd name.jsonl", [self.user("two")])
        for cmd in ("transcript-read default -w-p/fifo.jsonl 0 10", "transcript-read default -w-p/hard.jsonl 0 10",
                    "transcript-read default -w-p/a.jsonl \u00b2 10", "transcript-read default -w-p/a.jsonl 0 \u0661\u0660",
                    "transcript-read default -w-p/a.jsonl 12345678901234567 10"):
            r = self.call(cmd)
            self.assertEqual(r.returncode, 126, cmd)
            self.assertNotIn(b"Traceback", r.stderr)
            self.assertNotIn(b"secret", r.stdout)
        listed = [f["path"] for f in self.ok_json("transcripts default --changed-since 0 --head 0 --tail 0")["files"]]
        self.assertNotIn("-w-p/odd name.jsonl", listed)
        self.assertIn("-w-p/a.jsonl", listed)
        self.assertEqual(self.he.UINT.match("\u00b2"), None)

    def test_transcripts_near_misses(self):
        for cmd in ("transcripts", "transcripts default", "transcripts default --changed-since",
                    "transcripts default --changed-since abc", "transcripts default --changed-since -1",
                    "transcripts default --changed-since 0 --head", "transcripts default --changed-since 0 --head x",
                    "transcripts default --changed-since 0 --head 21", "transcripts default --changed-since 0 --since 1",
                    "transcripts default --changed-since 0 --tail 1 extra", "transcripts default --changed-since 1e99",
                    "transcripts default --changed-since nan"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)

    # ---- sessions

    def test_sessions(self):
        d = os.path.join(self.cdir, "sessions")
        write_json(os.path.join(d, "123.json"), {"pid": 123, "name": "work-a1", "status": "idle"}, 0o644)
        write_json(os.path.join(d, "456.json"), "{half", 0o644)
        write_json(os.path.join(d, "x.txt"), "ignored", 0o644)
        os.symlink("/etc/passwd", os.path.join(d, "link.json"))
        out = self.ok_json("sessions default")
        self.assertFalse(out["truncated"])
        by = {f["file"]: f for f in out["files"]}
        self.assertEqual(set(by), {"123.json", "456.json", "link.json"})
        self.assertEqual(by["123.json"]["data"], {"pid": 123, "name": "work-a1", "status": "idle"})
        self.assertIn("unreadable", by["456.json"]["error"])            # reported, not skipped
        self.assertIn("not a small regular file", by["link.json"]["error"])
        self.he.SESSIONS_MAX = 1
        self.assertTrue(json.loads(self.he.sessions_json(["default"]))["truncated"])

    # ---- doc-files

    def test_doc_files(self):
        proj = os.path.join(self.root, "proj")
        os.mkdir(proj)
        for name, text in (("PROGRESS.md", "p ä\n"), ("GOALS.md", "g\n")):
            with open(os.path.join(proj, name), "w") as fh:
                fh.write(text)
        out = self.ok_json(f"doc-files read {proj} PROGRESS.md GOALS.md EXCEPTIONS.md")
        self.assertEqual(out, {"PROGRESS.md": "p ä\n", "GOALS.md": "g\n", "EXCEPTIONS.md": None})
        self.assertEqual(self.ok_json(f"doc-files read {self.root}/proj/../proj GOALS.md"), {"GOALS.md": "g\n"})

    def test_doc_files_refusals(self):
        proj = os.path.join(self.root, "proj")
        os.mkdir(proj)
        secret = os.path.join(self.tmp, "secret.md")
        with open(secret, "w") as fh:
            fh.write("s")
        os.symlink(secret, os.path.join(proj, "GOALS.md"))                    # a symlinked file
        os.symlink(self.tmp, os.path.join(self.root, "escape"))              # a symlinked directory
        with open(os.path.join(proj, "DECISIONS.md"), "wb") as fh:
            fh.write(b"\xff\xfe")
        for cmd in (f"doc-files read {proj} GOALS.md", f"doc-files read {proj} DECISIONS.md",
                    f"doc-files read {self.root}/escape PROGRESS.md", f"doc-files read {self.tmp} PROGRESS.md",
                    "doc-files read /etc PROGRESS.md", "doc-files read relative PROGRESS.md",
                    f"doc-files read {proj} README.md", f"doc-files read {proj} ../x", f"doc-files read {proj}",
                    f"doc-files read {proj} PROGRESS.md PROGRESS.md", f"doc-files write {proj} PROGRESS.md",
                    "doc-files read", f"doc-files read {proj}/PROGRESS.md PROGRESS.md"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)
        os.unlink(os.path.join(proj, "DECISIONS.md"))
        os.mkdir(os.path.join(proj, "DECISIONS.md"))                          # a directory by that name
        self.assertEqual(self.call(f"doc-files read {proj} DECISIONS.md").returncode, 126)
        self.he.DOC_MAX = 3
        with open(os.path.join(proj, "PROGRESS.md"), "w") as fh:
            fh.write("abcd")
        with self.assertRaises(SystemExit):
            self.he.doc_files_json(["read", proj, "PROGRESS.md"])

    def test_the_repo_may_be_read_even_outside_the_roots(self):
        repo = os.path.join(self.tmp, "repo")
        os.mkdir(repo)
        with open(os.path.join(repo, "PROGRESS.md"), "w") as fh:
            fh.write("x")
        write_json(self.hj, self.config(repo=repo))
        self.assertEqual(self.ok_json(f"doc-files read {repo} PROGRESS.md"), {"PROGRESS.md": "x"})
        self.assertEqual(self.call(f"doc-files read {repo}/data PROGRESS.md").returncode, 126)

    # ---- the check commands

    def test_df_and_clock(self):
        out = self.ok_json("df")
        self.assertEqual(set(out), {"claude_dir", "repo"})
        self.assertEqual(out["repo"]["path"], HERE)
        for v in out.values():
            self.assertGreater(v["total_bytes"], v["free_bytes"] - 1)
        before = int(time.time() * 1000)
        self.assertLess(abs(self.ok_json("clock")["epoch_ms"] - before), 60_000)
        for cmd in ("df -h", "df /", "clock now", "clock --utc"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)

    def test_claude_auth_status_and_doctor_run_the_configured_binary(self):
        stub = os.path.join(self.tmp, "claude-stub")
        write_json(stub, '#!/bin/sh\necho "args: $*"\n', 0o755)
        write_json(self.hj, self.config(claude=stub))
        for cmd, want in (("claude auth status", b"args: auth status\n"), ("claude doctor", b"args: doctor\n")):
            r = self.call(cmd)
            self.assertEqual((r.returncode, r.stdout), (0, want), r.stderr)
        for cmd in ("claude auth", "claude auth login", "claude auth status --json", "claude auth logout",
                    "claude doctor --fix", "claude doctor x", "claude config", "claude mcp list"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)

    def test_headless_claude_runs_in_the_kits_own_directory_with_user_settings_only(self):
        """H3: -p, rc-send and the checks never run in a directory the container writes (the data dir's
        .claude/settings.json would load as project settings there)."""
        stub = os.path.join(self.tmp, "claude-stub")
        write_json(stub, '#!/bin/sh\necho "cwd: $(pwd -P)"; echo "args: $*"; cat >/dev/null\n', 0o755)
        repo = os.path.join(self.tmp, "repo")
        os.makedirs(os.path.join(repo, "data", ".claude"))
        write_json(os.path.join(repo, "data", ".claude", "settings.json"), {"hooks": {"SessionStart": []}})
        write_json(self.hj, self.config(claude=stub, repo=repo))
        safe = os.path.join(self.home, ".local", "state", "afclaude", "cwd")
        usage = "claude -p --no-session-persistence --permission-mode dontAsk /usage"
        shape = "--no-session-persistence --output-format json --tools= --strict-mcp-config --permission-mode dontAsk"
        haiku = f"claude -p --model haiku {shape}"
        for cmd, args in ((usage, "args: -p --setting-sources user --no-session-persistence --permission-mode dontAsk /usage"),
                          (haiku, f"args: -p --setting-sources user --model haiku {shape}"),
                          ("claude doctor", "args: doctor"), ("claude agents --json", "args: agents --json")):
            r = self.call(cmd, stdin=b"hi")
            self.assertEqual(r.returncode, 0, (cmd, r.stderr))
            self.assertEqual(r.stdout.decode().splitlines(), [f"cwd: {safe}", args], cmd)
        self.assertEqual(os.stat(safe).st_mode & 0o777, 0o700)
        for bad in (0o755, 0o770):                          # somebody else could write it: refused
            os.chmod(safe, bad)
            r = self.call("claude doctor")
            self.assertEqual(r.returncode, 126, bad)
            self.assertIn(b"mode 0700", r.stderr)
        os.chmod(safe, 0o700)
        os.rmdir(safe)
        os.symlink(os.path.join(repo, "data"), safe)        # a symlink into the data dir: refused, not followed
        self.assertEqual(self.call("claude doctor").returncode, 126)

    def test_the_haiku_shape_needs_its_tool_and_permission_restrictions_n4(self):
        ok = ["-p", "--model", "haiku", "--no-session-persistence", "--output-format", "json", "--tools=",
              "--strict-mcp-config", "--permission-mode", "dontAsk", "--disable-slash-commands"]
        notify = ["-p", "--model", "haiku", "--no-session-persistence", "--output-format", "stream-json", "--verbose",
                  "--permission-mode", "dontAsk", "--tools=PushNotification", "--allowedTools=PushNotification",
                  "--strict-mcp-config"]
        self.assertTrue(self.he.haiku_shape_ok(ok))
        self.assertTrue(self.he.haiku_shape_ok(notify))
        for bad in ([a for a in ok if a != "--tools="],                       # every built-in tool
                    [a for a in ok if a not in ("--permission-mode", "dontAsk")],
                    ok[:7] + ["--permission-mode", "haiku", "--strict-mcp-config"],   # a flag word as the mode's value
                    [a for a in ok if a != "--strict-mcp-config"],
                    ok + ["--tools=PushNotification"],                     # two restrictions
                    [a for a in notify if a != "--allowedTools=PushNotification"],
                    [a for a in notify if a != "--tools=PushNotification"],
                    ["-p", "--model", "haiku", "--tools=", "--permission-mode", "dontAsk", "--dangerously-skip-permissions"]):
            self.assertFalse(self.he.haiku_shape_ok(bad), bad)

    def test_ka_resume_model_and_name_never_read_as_options_n3(self):
        base = ["--session", SID, "--tmux", "afc-abcdef01", "--message", "go", "--model", "haiku"]
        for good in (["--model", "claude-opus-5-5"], ["--model", "opus"], ["--name", "Project A: nightly (1)"],
                     ["--name", "afc-abcdef01"], ["--name", "caf\u00e9"]):
            self.he.check_ka_resume(base + good)
        for bad in (["--model", "--dangerously-skip-permissions"], ["--model", "-x"], ["--model", "a" * 65],
                    ["--model", "a b"], ["--name", "-p"], ["--name", "--add-dir"], ["--name", ""], ["--name", " x"],
                    ["--name", "x\ny"], ["--name", "x" * 101], ["--name", "a\x1b[2Jb"]):
            with self.assertRaises(SystemExit, msg=bad), mock.patch.object(self.he, "log"), mock.patch("sys.stderr"):
                self.he.check_ka_resume(base + bad)

    def test_ka_resume_trusts_only_the_root_of_its_cwd_n6(self):
        other = os.path.join(self.tmp, "second-root")
        os.mkdir(other)
        write_json(self.hj, self.config(roots=[self.root, other]))
        self.he = load_he(self.hj)
        self.assertEqual(self.he.root_of(os.path.realpath(os.path.join(other, "p"))), os.path.realpath(other))
        self.assertEqual(self.he.root_of(os.path.realpath(self.root)), os.path.realpath(self.root))
        self.assertIsNone(self.he.root_of(os.path.realpath(self.tmp)))
        seen = []
        for cwd, want in ((other, other), (self.root, self.root)):
            with mock.patch.object(self.he.subprocess, "run",
                                   lambda cmd, **kw: seen.append((cmd, kw["env"].get("KA_TRUST_ROOT"))) or
                                   subprocess.CompletedProcess(cmd, 0)), \
                    mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": f"ka_resume.sh --session {SID} --tmux "
                                                 f"afc-abcdef01 --message go --model haiku --cwd {cwd}"}), \
                    mock.patch.object(self.he, "log"):
                self.assertEqual(self.he.main(), 0)
            self.assertEqual(seen[-1][1], os.path.realpath(want))
            self.assertEqual(seen[-1][0][-1], os.path.realpath(want))

    def test_a_command_without_stdin_gets_none_of_the_clients_n5(self):
        """L5: `claude doctor` over a pipe without a TTY would wait for input: it is given /dev/null."""
        stub = os.path.join(self.tmp, "claude-stub")
        write_json(stub, '#!/bin/sh\nif read -r line; then echo "got: $line"; else echo "eof"; fi\n', 0o755)
        write_json(self.hj, self.config(claude=stub))
        r = self.call("claude doctor", stdin=b"keystroke\n")
        self.assertEqual((r.returncode, r.stdout), (0, b"eof\n"), r.stderr)

    def test_rc_send_gets_the_user_settings_only_flag(self):
        sessions = os.path.join(self.tmp, "sessions")
        os.mkdir(sessions)
        with open(os.path.join(sessions, "1.json"), "w") as fh:
            json.dump({"pid": os.getpid(), "name": "rc-a", "entrypoint": "sdk-cli", "status": "idle"}, fh)
        self.he.SESSIONS = sessions
        cmd, _ = self.he.rc_send_cmd(["rc-a"], b"hello")
        self.assertEqual(cmd[1:4], ["-p", "--setting-sources", "user"])
        self.assertEqual(cmd[4:], host.RC_SEND_FLAGS[1:])

    def test_append_note_refuses_a_symlink_and_appends_otherwise(self):
        """H1/H2: PROGRESS.md as a symlink (to authorized_keys, say) is not written through."""
        repo = os.path.join(self.tmp, "repo")
        os.mkdir(repo)
        write_json(self.hj, self.config(repo=repo))
        r = run_exec("append-note PROGRESS.md", self.hj, stdin=b"- a\n")
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(repo, "PROGRESS.md")) as fh:
            self.assertEqual(fh.read(), "- a\n")
        target = os.path.join(self.tmp, "authorized_keys")
        write_json(target, "owner\n")
        os.symlink(target, os.path.join(repo, "ALERTS.md"))
        r = run_exec("append-note ALERTS.md", self.hj, stdin=b"ssh-ed25519 AAAA evil\n")
        self.assertEqual(r.returncode, 126)
        with open(target) as fh:
            self.assertEqual(fh.read(), "owner\n")

    def test_check_commands_have_a_timeout(self):
        stub = os.path.join(self.tmp, "claude-stub")
        write_json(stub, "#!/bin/sh\nsleep 30\n", 0o755)
        write_json(self.hj, self.config(claude=stub))
        he = load_he(self.hj, home=self.home)
        he.CHECK_TIMEOUT = 1
        with mock.patch.dict(os.environ, {"SSH_ORIGINAL_COMMAND": "claude doctor"}), mock.patch("sys.stderr"):
            self.assertEqual(he.main(), 124)

    def test_tmux_check_creates_sees_and_kills_the_session(self):
        he = self.he
        calls = []

        def fake(rc_new=0, rc_has=(1, 0), rc_kill=0):
            has = iter(rc_has)

            def run(argv, **kw):
                calls.append(argv[1:])
                rc = {"has-session": lambda: next(has), "new-session": lambda: rc_new,
                      "kill-session": lambda: rc_kill}[argv[1]]()
                return subprocess.CompletedProcess(argv, rc, "", "boom")
            return run

        out = io.StringIO()
        with mock.patch.object(he.subprocess, "run", fake()), mock.patch("sys.stdout", out):
            self.assertEqual(he.tmux_check(), 0)
        self.assertEqual(out.getvalue(), "ok\n")
        self.assertEqual([c[0] for c in calls], ["has-session", "new-session", "has-session", "kill-session"])
        self.assertEqual(calls[0], ["has-session", "-t", "=afc-check"])
        for kw in ({"rc_new": 1, "rc_has": (1,)}, {"rc_has": (1, 1)}, {"rc_kill": 1}):
            calls.clear()
            with mock.patch.object(he.subprocess, "run", fake(**kw)), mock.patch("sys.stderr") as err:
                self.assertEqual(he.tmux_check(), 1, kw)
            self.assertIn("tmux-check failed", "".join(c.args[0] for c in err.write.call_args_list))
        calls.clear()                                                         # a leftover session is killed first
        with mock.patch.object(he.subprocess, "run", fake(rc_has=(0, 0))), mock.patch("sys.stdout", io.StringIO()):
            self.assertEqual(he.tmux_check(), 0)
        self.assertEqual([c[0] for c in calls], ["has-session", "kill-session", "new-session", "has-session", "kill-session"])
        for cmd in ("tmux-check afc-x", "tmux-check now"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)

    PROMPT = (" Do you want to create x.txt?\n ❯ 1. Yes\n   2. Yes, and switch to accept edits (shift+tab)\n   3. No\n"
              "\n Esc to cancel · Tab to amend\n\n\n")
    SERVER = ("New MCP server found in this project: notes\n\n ❯ 1. Use this MCP server\n   2. Continue without it\n\n"
              "{} to confirm · {}\n")

    def refuse(self, pane, clients="", rc=0, mode="0\n"):
        """tmux_refuse with a stubbed tmux: what it printed and every tmux call it made."""
        calls, out = [], io.StringIO()

        def run(argv, **kw):
            calls.append(argv[1:])
            text = {"list-clients": clients, "display-message": mode, "capture-pane": pane, "send-keys": ""}[argv[1]]
            return subprocess.CompletedProcess(argv, rc if argv[1] == "capture-pane" else 0, text, "boom")
        with mock.patch.object(self.he.subprocess, "run", run), mock.patch("sys.stdout", out), mock.patch("sys.stderr"):
            code = self.he.tmux_refuse("afc-00000000")
        return code, json.loads(out.getvalue() or "null"), calls

    def test_tmux_refuse_types_one_escape_into_a_prompt(self):
        for pane, kind in ((self.PROMPT, "permission"), (self.SERVER.format("Enter", "Esc to cancel"), "server"),
                           (self.SERVER.format("enter", "esc to reject"), "server")):
            code, said, calls = self.refuse(pane, clients=f"{int(time.time()) - 3600}\n")
            self.assertEqual((code, said), (0, {"refused": kind, "why": ""}))
            self.assertEqual([c[0] for c in calls], ["list-clients", "display-message", "capture-pane", "send-keys"])   # the look is the last thing before
            self.assertEqual(calls[-1], ["send-keys", "-t", "=afc-00000000:", "Escape"])

    def test_a_pane_in_scroll_mode_leaves_it_first(self):
        code, said, calls = self.refuse(self.PROMPT, mode="1\n")
        self.assertEqual((code, said), (0, {"refused": "permission", "why": ""}))
        self.assertEqual([c[3:] for c in calls if c[0] == "send-keys"], [["-X", "cancel"], ["Escape"]])
        code, said, calls = self.refuse("$ ", mode="1\n")                         # no prompt: the scrolling stays
        self.assertNotIn("send-keys", [c[0] for c in calls])

    @unittest.skipUnless(shutil.which("tmux"), "needs tmux")
    def test_the_real_tmux_survives_scroll_mode(self):
        """tmux 2.7 crashes, with every session on it, on a key into a pane in scroll mode while nobody is attached. A tmux
        server of its own (-S): the wrapper is the only tmux both callers find."""
        tmp = tempfile.TemporaryDirectory(dir="/tmp")                               # a socket's path must be short
        self.addCleanup(tmp.cleanup)
        d = tmp.name
        with open(os.path.join(d, "tmux"), "w") as fh:
            fh.write(f"#!/bin/sh\nunset TMUX\nexec {shutil.which('tmux')} -S {d}/s -f /dev/null \"$@\"\n")
        os.chmod(os.path.join(d, "tmux"), 0o755)
        with open(os.path.join(d, "pane"), "w") as fh:
            fh.write(self.PROMPT.rstrip() + "\n")
        env = dict(self.he.ENV, PATH=d + ":/usr/bin:/bin", HOME=d, KA_TRUST_ROOT=d)

        def tmux(*a):
            return subprocess.run([os.path.join(d, "tmux"), *a], env=env, capture_output=True, text=True, timeout=30)

        def scrolled():
            self.assertEqual(tmux("copy-mode", "-t", "=afc-t:").returncode, 0)
            self.assertEqual(tmux("display-message", "-p", "-t", "=afc-t:", "#{pane_in_mode}").stdout.strip(), "1")

        def shows(text):
            for _ in range(50):
                if text in tmux("capture-pane", "-p", "-t", "=afc-t:").stdout:
                    return True
                time.sleep(0.1)
            return False
        self.addCleanup(tmux, "kill-server")
        self.assertEqual(tmux("new-session", "-d", "-s", "afc-t", f"cat {d}/pane; stty raw -echo; exec cat -v").returncode, 0)
        self.assertTrue(shows("Esc to cancel"))
        scrolled()
        with mock.patch.object(self.he, "ENV", env), mock.patch("sys.stdout", io.StringIO()) as out:
            self.assertEqual(self.he.tmux_refuse("afc-t"), 0)
        self.assertEqual(json.loads(out.getvalue())["refused"], "permission")
        self.assertTrue(shows("^["))
        scrolled()
        r = subprocess.run(["bash", os.path.join(HERE, "ka_resume.sh"), "--session", SID, "--tmux", "afc-t", "--message", "go on quietly",
                            "--model", "haiku", "--cwd", d], env=env, capture_output=True, text=True, timeout=60)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(shows("go on quietly"))

    def test_tmux_refuse_types_nothing_into_anything_else(self):
        box = "\n──────\n❯ \n──────\n  auto mode on · esc to interrupt\n"
        for pane in ("", "$ ", self.PROMPT + box, self.SERVER.format("Enter", "Esc to cancel") + box,         # a quoted prompt
                     " Do you want to go?\n ❯ 1. Yes\n   2. No\n", " ❯ 1. Yes\n   2. No\n Esc to cancel\n",
                     " Do you want to go?\n ❯ 1. Yes\n   2. Maybe\n Esc to cancel\n",
                     " Which colour?\n ❯ 1. Red\n   2. Blue\n Enter to select · Esc to cancel\n",
                     " Select a model\n ❯ 1. Default\n Enter to confirm · Esc to cancel\n", box):
            code, said, calls = self.refuse(pane)
            self.assertEqual((code, said), (0, {"refused": None, "why": "no prompt"}), pane)
            self.assertNotIn("send-keys", [c[0] for c in calls])
        code, said, calls = self.refuse(self.PROMPT, clients=f"{int(time.time()) - 9999}\n{int(time.time()) - 30}\n")
        self.assertEqual((code, said), (0, {"refused": None, "why": "in use"}))       # the owner is at it
        self.assertNotIn("send-keys", [c[0] for c in calls])
        code, said, calls = self.refuse(self.PROMPT, rc=1)
        self.assertEqual((code, said), (1, None))
        self.assertNotIn("send-keys", [c[0] for c in calls])

    def test_tmux_refuse_takes_one_afclaude_session(self):
        for cmd in ("tmux-refuse", "tmux-refuse main", "tmux-refuse afc-a afc-b", "tmux-refuse =afc-a"):
            self.assertEqual(self.call(cmd).returncode, 126, cmd)
        self.assertEqual(host.bridge_argv(["tmux-refuse", "afc-00000000"]), ["tmux-refuse", "afc-00000000"])

    def test_every_new_bridge_shape_is_built_by_host_py_and_accepted_by_the_kit(self):
        proj = os.path.join(self.root, "proj")
        os.mkdir(proj)
        for argv in (["sessions", "default"], ["transcripts", "default", "--changed-since", "1700000000.5"],
                     ["transcripts", "default", "--changed-since", "0", "--head", "2", "--tail", "9"],
                     ["transcripts", "default", "--changed-since", "0", "--tail", "9", "--head", "0"],
                     ["doc-files", "read", proj, "PROGRESS.md", "GOALS.md"], ["df"], ["clock"]):
            r = self.call(shlex.join(host.bridge_argv(argv)))
            self.assertEqual(r.returncode, 0, (argv, r.stderr))
        for argv in (["claude", "auth", "status"], ["claude", "doctor"]):
            self.assertEqual(host.bridge_argv(argv), argv)
        for argv in (["sessions"], ["sessions", "A"], ["sessions", "a", "b"], ["transcripts", "default"],
                     ["transcripts", "default", "--changed-since", "x"],
                     ["transcripts", "default", "--changed-since", "0", "--head"],
                     ["transcripts", "default", "--changed-since", "0", "--head", "1", "--head", "2"],
                     ["transcripts", "default", "--changed-since", "0", "--bogus", "1"],
                     ["doc-files", "read", proj], ["doc-files", "read", "rel", "GOALS.md"],
                     ["doc-files", "read", proj, "README.md"], ["doc-files", "write", proj, "GOALS.md"],
                     ["doc-files", "read", proj, "GOALS.md", "GOALS.md"], ["df", "-h"], ["clock", "x"],
                     ["tmux-check", "x"], ["tmux-refuse"], ["tmux-refuse", "main"], ["tmux-refuse", "=afc-a"],
                     ["tmux-refuse", "afc-a", "Enter"]):
            with self.assertRaises(ValueError, msg=argv):
                host.bridge_argv(argv)


if __name__ == "__main__":
    unittest.main()
