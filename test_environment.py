#!/usr/bin/env python3
"""One environment (phase 6a S3): the venv the suites run in is what tools/sync_venv.py builds from the
requirement files, and tools/node.py takes only the pinned Node, on both architectures.

    .venv/bin/python -m unittest test_environment
"""
from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
import tools.node as node_tool  # noqa: E402
import tools.sync_venv as sync_venv  # noqa: E402


class VenvEqualsThePins(unittest.TestCase):
    # outside a venv (the image, a system python3) there is nothing to compare
    @unittest.skipIf(sys.prefix == sys.base_prefix, "not running in a venv")
    def test_this_venv(self) -> None:
        found = sync_venv.differences(sync_venv.repo_pins(), sync_venv.installed(sys.executable))
        self.assertEqual(found, [], f"{sys.prefix} differs from the requirement files; make it equal with\n"
                                    "  .venv/bin/python tools/sync_venv.py\n" + "\n".join(found))

    def test_every_difference_is_named(self) -> None:
        pins = {"same": "1", "older": "2", "gone": "3"}
        have = {"same": "1", "older": "1", "stray": "4", "pip": "99"}
        self.assertEqual(sync_venv.differences(pins, have), [
            "gone: missing, pinned 3", "older: 1 installed, pinned 2", "stray: 4 installed, pinned nowhere"])

    def _pins(self, *texts: str) -> dict[str, str]:
        with tempfile.TemporaryDirectory() as tmp:
            paths = []
            for i, text in enumerate(texts):
                paths.append(os.path.join(tmp, f"r{i}.txt"))
                with open(paths[-1], "w", encoding="utf-8") as fh:
                    fh.write(text)
            return sync_venv.read_pins(paths)

    def test_pins_are_read_with_hashes_comments_and_any_spelling(self) -> None:
        got = self._pins("# c\nTyping_Extensions==4.0 \\\n    --hash=sha256:aa\n    # via x\n", "PyJWT==2.1\n")
        self.assertEqual(got, {"typing-extensions": "4.0", "pyjwt": "2.1"})

    def test_an_unpinned_line_and_two_versions_are_refused(self) -> None:
        for texts in (("mcp>=2\n",), ("-r other.txt\n",), ("mcp==1\n", "MCP==2\n")):
            with self.subTest(texts=texts), self.assertRaises(sync_venv.VenvError):
                self._pins(*texts)

    def test_a_failed_install_fails_the_sync(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            os.makedirs(os.path.join(tmp, "bin"))
            os.symlink("/bin/false", os.path.join(tmp, "bin", "python"))
            with self.assertRaises(sync_venv.VenvError):
                sync_venv.sync(tmp)


class NodePins(unittest.TestCase):
    def test_both_platforms_are_resolvable(self) -> None:
        for machine, plat in (("aarch64", "linux-arm64"), ("arm64", "linux-arm64"),
                              ("x86_64", "linux-x64"), ("AMD64", "linux-x64")):
            with self.subTest(machine=machine), mock.patch("platform.system", return_value="Linux"), \
                    mock.patch("platform.machine", return_value=machine):
                self.assertEqual(node_tool.host_platform(), plat)
                self.assertRegex(node_tool.PINNED_SHA256[plat], r"^[0-9a-f]{64}$")
        self.assertEqual(set(node_tool.PINNED_SHA256), set(node_tool.MACHINES.values()))

    def test_another_platform_is_refused(self) -> None:
        for system, machine in (("Linux", "riscv64"), ("Darwin", "arm64")):
            with self.subTest(system=system, machine=machine), mock.patch("platform.system", return_value=system), \
                    mock.patch("platform.machine", return_value=machine), self.assertRaises(node_tool.NodeSetupError):
                node_tool.host_platform()

    def test_a_wrong_checksum_is_refused_and_the_file_removed(self) -> None:
        for plat in node_tool.PINNED_SHA256:
            with self.subTest(plat=plat), tempfile.TemporaryDirectory() as tmp, \
                    mock.patch.object(node_tool, "NODE_DIR", tmp), \
                    mock.patch.object(node_tool, "host_platform", return_value=plat), \
                    mock.patch("urllib.request.urlopen", return_value=io.BytesIO(b"not node")) as fetch:
                with self.assertRaisesRegex(node_tool.NodeSetupError, "SHA-256 mismatch"):
                    node_tool.ensure()
                self.assertIn(f"-{plat}.tar.xz", fetch.call_args.args[0])
                self.assertEqual(os.listdir(tmp), [])


if __name__ == "__main__":
    unittest.main()
