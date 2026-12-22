#!/usr/bin/env python3
"""Tests for the password envelope of the move file (bundle_crypt.py, phase 5e step E2 of docs/phase5e_plan.md; D-381,
D-397, D-235): the round trip over every chunk boundary, a wrong password, a flipped byte in every chunk, the header
and the check chunk, a cut file (mid-chunk and at a chunk boundary: the missing last-chunk flag), a dropped, repeated or
swapped chunk, a forged header, the password file's checks, the terminal question. Temp files only; no process is
signalled."""
import testenv  # noqa: F401  (first: a temp DB, no live settings)

import io
import os
import stat
import tarfile
import tempfile
import unittest
from typing import Any

import bundle_crypt as bc

PW = b"correct horse battery"
CHUNK = 1 << bc.CHUNK_LOG2
SEALED = CHUNK + bc.TAG_LEN
START = bc.HEADER_LEN + len(bc.CHECK_TEXT) + bc.TAG_LEN       # where chunk 1 starts


def seal(data: bytes, password: bytes = PW) -> bytes:
    out = io.BytesIO()
    w = bc.EncryptWriter(out, password)
    w.write(data)
    w.finish()
    return out.getvalue()


def opened(blob: bytes, password: bytes = PW) -> bc.DecryptReader:
    return bc.DecryptReader(io.BytesIO(blob), password, "the test file")


def flip(blob: bytes, at: int) -> bytes:
    return blob[:at] + bytes([blob[at] ^ 1]) + blob[at + 1:]


class RoundTrip(unittest.TestCase):
    def test_every_size_around_a_chunk_boundary_comes_back_and_seeks(self) -> None:
        for n in (0, 1, CHUNK - 1, CHUNK, CHUNK + 1, 2 * CHUNK, 2 * CHUNK + 7):
            data = os.urandom(n)
            r = opened(seal(data))
            r.verify_all()
            self.assertEqual(r.read(), data, n)
            r.seek(n // 3)
            self.assertEqual(r.read(50), data[n // 3:n // 3 + 50], n)
            r.seek(-min(n, 10), os.SEEK_END)
            self.assertEqual(r.read(), data[max(0, n - 10):], n)

    def test_a_tar_gz_streams_through_it_and_back(self) -> None:
        out = io.BytesIO()
        w = bc.EncryptWriter(out, PW)
        with tarfile.open(fileobj=w, mode="w:gz") as tar:
            body = os.urandom(3 * CHUNK)
            ti = tarfile.TarInfo("a")
            ti.size = len(body)
            tar.addfile(ti, io.BytesIO(body))
        w.finish()
        with tarfile.open(fileobj=opened(out.getvalue()), mode="r:gz") as tar:
            self.assertEqual(tar.getnames(), ["a"])
            fh = tar.extractfile("a")
            assert fh is not None
            self.assertEqual(fh.read(), body)

    def test_two_files_of_the_same_data_differ_and_the_header_records_the_parameters(self) -> None:
        a, b = seal(b"x" * 100), seal(b"x" * 100)
        self.assertNotEqual(a, b)                      # a fresh salt each time
        magic, version, kdf, log2n, r, p, chunk, salt = bc.HEADER.unpack(a[:bc.HEADER_LEN])
        self.assertEqual((magic, version, kdf, log2n, r, p, chunk), (bc.MAGIC, 1, 1, bc.SCRYPT_LOG2_N, bc.SCRYPT_R, bc.SCRYPT_P, bc.CHUNK_LOG2))
        self.assertTrue(bc.is_encrypted.__doc__)

    def test_is_encrypted_goes_by_the_bytes_not_the_name(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            p, q = os.path.join(d, "x.tar.gz"), os.path.join(d, "y.tar.gz.enc")
            with open(p, "wb") as fh:
                fh.write(seal(b"x"))
            with open(q, "wb") as fh:
                fh.write(b"\x1f\x8b plain")
            self.assertTrue(bc.is_encrypted(p))
            self.assertFalse(bc.is_encrypted(q))
            self.assertFalse(bc.is_encrypted(os.path.join(d, "missing")))


class Refusals(unittest.TestCase):
    def setUp(self) -> None:
        self.data = os.urandom(3 * CHUNK + 5)
        self.blob = seal(self.data)

    def refused(self, blob: bytes, regex: str, password: bytes = PW, exc: Any = bc.CryptError) -> None:
        with self.assertRaisesRegex(exc, regex):
            opened(blob, password).verify_all()

    def test_a_wrong_password_fails_at_the_first_chunk_with_its_own_message(self) -> None:
        self.refused(self.blob, "wrong password", b"another password!", bc.WrongPassword)

    def test_a_flipped_byte_in_any_chunk_the_check_chunk_or_the_header_is_refused(self) -> None:
        for chunk in (1, 2, 3, 4):           # 3 full chunks and a short last one
            self.refused(flip(self.blob, START + (chunk - 1) * SEALED + 10), f"damaged at chunk {chunk} of 4")
        self.refused(flip(self.blob, bc.HEADER_LEN + 3), "wrong password", exc=bc.WrongPassword)      # the check chunk
        self.refused(flip(self.blob, bc.HEADER_LEN - 1), "wrong password", exc=bc.WrongPassword)      # the salt: another key
        self.refused(flip(self.blob, 10), "allows|damaged or forged|version|wrong password")           # a header byte
        self.refused(flip(self.blob, bc.HEADER_LEN - 20), "wrong password", exc=bc.WrongPassword)

    def test_a_flip_in_the_tag_of_the_last_chunk_is_refused_at_open(self) -> None:
        with self.assertRaisesRegex(bc.CryptError, "damaged at chunk 4"):
            opened(flip(self.blob, len(self.blob) - 1))

    def test_a_file_cut_at_a_chunk_boundary_misses_its_last_chunk_flag(self) -> None:
        cut = self.blob[:START + 2 * SEALED]                      # chunks 1 and 2 remain, intact: the chunk 2 was not the last
        self.refused(cut, "cut short: the chunk that should end the envelope was not marked")
        self.refused(self.blob[:START], "last chunk .* is missing")  # only the check chunk
        self.refused(self.blob[:START - 5], "cut off inside the envelope's first chunk")

    def test_a_file_cut_inside_a_chunk_or_inside_the_header_is_refused(self) -> None:
        self.refused(self.blob[:START + SEALED + 500], "damaged at chunk 2|cut short")
        self.refused(self.blob[:10], "shorter than the envelope's header")
        self.refused(b"", "shorter than the envelope's header")
        self.refused(self.blob[:START + 3 * SEALED + 4], "cut short or damaged at its end")

    def test_added_bytes_a_dropped_chunk_and_swapped_chunks_are_refused(self) -> None:
        self.refused(self.blob + b"junk", "damaged at chunk")
        chunks = [self.blob[START + i * SEALED:START + (i + 1) * SEALED] for i in range(3)]
        tail = self.blob[START + 3 * SEALED:]
        head = self.blob[:START]
        self.refused(head + chunks[0] + chunks[2] + tail, "damaged at chunk")          # one dropped: the rest shifts
        self.refused(head + chunks[1] + chunks[0] + chunks[2] + tail, "damaged at chunk")   # two swapped
        self.refused(head + chunks[0] + chunks[0] + chunks[1] + chunks[2] + tail, "damaged at chunk")   # one repeated

    def test_a_forged_header_cannot_ask_for_more_memory_than_the_limit(self) -> None:
        for log2n, r, p in ((24, 8, 1), (17, 32, 1), (16, 8, 99), (0, 8, 1)):
            hdr = bc.HEADER.pack(bc.MAGIC, 1, 1, log2n, r, p, 20, b"s" * 16)
            self.refused(hdr + self.blob[bc.HEADER_LEN:], "allows|asks for")
        self.refused(bc.HEADER.pack(b"NOTMAGIC", 1, 1, 16, 8, 2, 20, b"s" * 16) + b"x" * 100, "magic")
        self.refused(bc.HEADER.pack(bc.MAGIC, 2, 1, 16, 8, 2, 20, b"s" * 16) + b"x" * 100, "version 2")

    def test_the_writer_does_not_accept_data_after_finish(self) -> None:
        w = bc.EncryptWriter(io.BytesIO(), PW)
        w.finish()
        with self.assertRaises(bc.CryptError):
            w.write(b"more")


class PasswordSources(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)

    def file(self, content: bytes, mode: int = 0o600, name: str = "pw") -> str:
        p = os.path.join(self.tmp.name, name)
        fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL, mode)
        with os.fdopen(fd, "wb") as fh:
            fh.write(content)
        os.chmod(p, mode)
        return p

    def test_a_private_file_is_read_without_its_newline(self) -> None:
        self.assertEqual(bc.read_password_file(self.file(b"a long enough pass\n")), b"a long enough pass")
        self.assertEqual(bc.read_password_file(self.file(b"no newline here", name="p2")), b"no newline here")
        self.assertEqual(bc.read_password_file(self.file(b"a windows line\r\n", name="p3")), b"a windows line")
        self.assertEqual(bc.read_password_file(self.file(b"an old mac line\r", name="p4")), b"an old mac line")
        with self.assertRaisesRegex(bc.CryptError, "one non-empty line"):
            bc.read_password_file(self.file(b"two\rlines\n", name="p5"))

    def test_a_file_others_can_read_a_link_a_directory_and_a_bad_one_are_refused(self) -> None:
        for mode in (0o640, 0o604, 0o644):
            with self.assertRaisesRegex(bc.CryptError, "readable by others"):
                bc.read_password_file(self.file(b"a long enough pass", mode, name=f"m{mode}"))
        real = self.file(b"a long enough pass", name="real")
        link = os.path.join(self.tmp.name, "link")
        os.symlink(real, link)
        with self.assertRaisesRegex(bc.CryptError, "can't be opened"):
            bc.read_password_file(link)
        with self.assertRaisesRegex(bc.CryptError, "can't be opened|not a regular file"):
            bc.read_password_file(self.tmp.name)
        for name, body in (("e", b""), ("nl", b"\n"), ("two", b"one\ntwo\n"), ("nul", b"a\0b")):
            with self.assertRaisesRegex(bc.CryptError, "one non-empty line"):
                bc.read_password_file(self.file(body, name=name))
        with self.assertRaisesRegex(bc.CryptError, "larger than"):
            bc.read_password_file(self.file(b"x" * 2000, name="big"))
        with self.assertRaisesRegex(bc.CryptError, "can't be opened"):
            bc.read_password_file(os.path.join(self.tmp.name, "missing"))

    def test_a_made_files_password_must_be_long_enough_wherever_it_came_from(self) -> None:
        short = self.file(b"short", name="s")
        with self.assertRaisesRegex(bc.CryptError, "too short"):
            bc.password_for(short, True)
        self.assertEqual(bc.password_for(short, False), b"short")      # opening a file does not judge the password

    def test_the_terminal_question_is_asked_twice_when_a_file_is_made(self) -> None:
        said: list[str] = []
        answers = iter(["twelve chars ok", "twelve chars ok"])

        def ask(prompt: str) -> str:
            said.append(prompt)
            return next(answers)
        self.assertEqual(bc.ask_password(True, ask), b"twelve chars ok")
        self.assertEqual(len(said), 2)
        with self.assertRaisesRegex(bc.CryptError, "two passwords differ"):
            bc.ask_password(True, lambda _p, it=iter(["twelve chars ok", "twelve chars OK"]): next(it))
        with self.assertRaisesRegex(bc.CryptError, "too short"):
            bc.ask_password(True, lambda _p, it=iter(["short", "short"]): next(it))
        self.assertEqual(bc.ask_password(False, lambda _p: "whatever"), b"whatever")

    def test_without_a_terminal_the_error_names_the_password_file(self) -> None:
        with self.assertRaisesRegex(bc.NoPassword, "--password-file"):
            bc.ask_password(True)                       # the test runner has no terminal on stdin

    def test_the_same_host_password_file_is_new_private_and_never_overwritten(self) -> None:
        p = os.path.join(self.tmp.name, "move.pw")
        pw = bc.new_password()
        self.assertGreaterEqual(len(pw), 40)
        bc.write_password_file(p, pw)
        self.assertEqual(stat.S_IMODE(os.stat(p).st_mode), 0o600)
        self.assertEqual(bc.read_password_file(p), pw.encode())
        with self.assertRaises(FileExistsError):
            bc.write_password_file(p, "other")
        self.assertNotEqual(pw, bc.new_password())


if __name__ == "__main__":
    unittest.main()
