#!/usr/bin/env python3
"""The TS frontend scaffold's Python wrapper (D-208/D-209, docs/phase6a_plan.md §3.8, W3; the
preview build of §3.9/W4, D-211).

Runs the pinned Node (tools/node.py, D-292) over dashboard/web: `npm ci --ignore-scripts`,
`tsc --noEmit` (strict), the `node:test` suite (the client, the router, the shell and the
tooltip via preact-render-to-string, the source checks), `npm audit` (high/critical), the
esbuild production build, and the owner preview build (`npm run build:preview`): its index.html
carries a `connect-src 'none'` CSP and its bundle has no reachable call to the real global
`fetch` (only `this.transport.fetch(...)` to the mock, dispatched through the `Transport`
interface -- D-211's "disconnected from the backend", checked on the built file itself, not just
on the source, so a future change that re-introduces `browserFetch` into the preview's import
graph is caught here even if it looks fine in review).

Without a usable pinned Node this is a skip, like test_mds/test_oidc's optional dependencies --
except when AFCLAUDE_REQUIRE_NODE=1 (the image's build stage; once Node is on this host, the
pre-commit hook too), where the same gap is a failure instead (D-235: no silent fallback once
the owner has said Node must be there).

    python3 -m unittest test_dashboard_web
"""
from __future__ import annotations

import os
import re
import io
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tools.node as node_tool  # noqa: E402

WEB = os.path.join(HERE, "dashboard", "web")
REQUIRE_NODE = os.environ.get("AFCLAUDE_REQUIRE_NODE") == "1"


def _ensure_node() -> "node_tool.NodeBin | None":
    try:
        return node_tool.ensure()
    except node_tool.NodeSetupError as exc:
        global _SETUP_ERROR
        _SETUP_ERROR = str(exc)
        return None


_SETUP_ERROR = ""
_NODE = _ensure_node()
_SKIP = "" if _NODE is not None else f"no pinned Node available (tools/node.py): {_SETUP_ERROR}"
if _SKIP and REQUIRE_NODE:
    raise RuntimeError(f"AFCLAUDE_REQUIRE_NODE=1: {_SKIP}")


def _run(args: list[str]) -> subprocess.CompletedProcess[str]:
    assert _NODE is not None
    env = dict(os.environ)
    env["PATH"] = _NODE.bin_dir + os.pathsep + env.get("PATH", "")
    return subprocess.run(args, cwd=WEB, env=env, capture_output=True, text=True, timeout=600)


def _asset_urls(index_path: str, prefix: str) -> list[str]:
    """The script and stylesheet URLs of a built index.html that don't start with `prefix`; fails when
    the page names none."""
    with open(index_path, encoding="utf-8") as fh:
        urls = re.findall(r'(?:src="|rel="stylesheet" href=")([^"]+)"', fh.read())
    assert urls, f"{index_path} names no script or stylesheet"
    return [u for u in urls if not u.startswith(prefix)]


class NoSourceIsIgnored(unittest.TestCase):
    """A rule of .gitignore for runtime state (`data/`) once left a whole folder of sources out of the commits."""

    def test_git_ignores_no_source_under_dashboard(self) -> None:
        root = os.path.dirname(os.path.abspath(__file__))
        if not os.path.exists(os.path.join(root, ".git")):
            self.skipTest("no git repository here")
        found = subprocess.run(["git", "-C", root, "ls-files", "--others", "--ignored", "--exclude-standard",
                                "--", "dashboard"], capture_output=True, text=True, check=True).stdout.splitlines()
        built = {"node_modules", ".node", "dist", "dist-preview", "__pycache__"}
        self.assertEqual([p for p in found if not built & set(p.split("/"))], [])


class NodeExtractKeepsModes(unittest.TestCase):
    """tools/node.py unpacks the pinned tarball with its exec bits, also as an unmapped-uid root (`unshare -Ur`),
    where an extraction that keeps the archive's owner fails its chown and skips the chmod."""

    def test_exec_bit_survives_a_foreign_owner(self) -> None:
        buf = io.BytesIO()
        with tarfile.open(fileobj=buf, mode="w") as out:
            info = tarfile.TarInfo("node-x/bin/node")
            info.mode, info.uid, info.gid, info.uname, info.gname, info.size = 0o755, 4242, 4242, "iojs", "iojs", 3
            out.addfile(info, io.BytesIO(b"abc"))
        buf.seek(0)
        with tempfile.TemporaryDirectory() as dest, tarfile.open(fileobj=buf) as tar:
            node_tool._safe_extract(tar, dest)
            self.assertEqual(os.stat(os.path.join(dest, "node-x", "bin", "node")).st_mode & 0o111, 0o111)


@unittest.skipIf(bool(_SKIP), _SKIP)
class FrontendScaffold(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        assert _NODE is not None
        installed = _run([_NODE.npm, "ci", "--ignore-scripts"])
        if installed.returncode != 0:
            raise RuntimeError(f"npm ci failed:\n{installed.stdout}\n{installed.stderr}")

    def test_typecheck(self) -> None:
        assert _NODE is not None
        result = _run([_NODE.npm, "run", "-s", "typecheck"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_unit_tests(self) -> None:
        assert _NODE is not None
        result = _run([_NODE.npm, "run", "-s", "test"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)

    def test_audit_clean(self) -> None:
        # a registry we can't reach is not a finding: told apart by npm's own error text
        assert _NODE is not None
        result = _run([_NODE.npm, "audit", "--omit=dev", "--audit-level=high"])
        unreachable = ("ENOTFOUND" in result.stderr or "ETIMEDOUT" in result.stderr
                       or "ECONNREFUSED" in result.stderr)
        if result.returncode != 0 and not unreachable:
            self.fail(result.stdout + result.stderr)

    def test_build(self) -> None:
        assert _NODE is not None
        result = _run([_NODE.npm, "run", "-s", "build"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        self.assertTrue(os.path.isfile(os.path.join(WEB, "dist", "index.html")))
        assets = os.path.join(WEB, "dist", "assets")
        self.assertTrue(any(f.endswith(".js") for f in os.listdir(assets)))
        self.assertTrue(any(f.endswith(".css") for f in os.listdir(assets)))
        # served from the site's root, and without any of the preview's made-up data
        self.assertEqual(_asset_urls(os.path.join(WEB, "dist", "index.html"), "/assets/"), [])
        # sub-folders too (pdf.js ships as its own folder of assets)
        for folder, _, names in os.walk(assets):
            for name in names:
                with open(os.path.join(folder, name), encoding="utf-8", errors="replace") as fh:
                    text = fh.read()
                for dummy in ("made-up data", "Garden planner"):
                    self.assertNotIn(dummy, text, f"{name} holds something from src/preview/")

    def test_preview_build(self) -> None:
        """docs/phase6a_plan.md W4 (§3.9, D-211): dummy-data-only, disconnected from any
        backend. A bare `fetch(` call (not `obj.fetch(`) would be a real network call; the mock
        transport is only ever reached through `this.transport.fetch(...)` (the Transport
        interface), which this regex deliberately does not flag."""
        assert _NODE is not None
        result = _run([_NODE.npm, "run", "-s", "build:preview"])
        self.assertEqual(result.returncode, 0, result.stdout + result.stderr)
        index_path = os.path.join(WEB, "dist-preview", "index.html")
        self.assertTrue(os.path.isfile(index_path))
        with open(index_path, encoding="utf-8") as fh:
            index_html = fh.read()
        self.assertIn("connect-src 'none'", index_html)
        # it is served from a sub-folder behind a proxy: an absolute URL would miss it
        self.assertEqual(_asset_urls(index_path, "./assets/"), [])
        assets = os.path.join(WEB, "dist-preview", "assets")
        js_files = [f for f in os.listdir(assets) if f.endswith(".js")]
        self.assertTrue(js_files)
        self.assertTrue(any(f.endswith(".css") for f in os.listdir(assets)))
        bare_fetch = re.compile(r"(^|[^.\w])fetch\s*\(")
        for name in js_files:
            with open(os.path.join(assets, name), encoding="utf-8") as fh:
                text = fh.read()
            self.assertIsNone(bare_fetch.search(text),
                               f"{name} calls the real global fetch -- the preview must only "
                               "reach the mock through the Transport interface")


if __name__ == "__main__":
    unittest.main()
