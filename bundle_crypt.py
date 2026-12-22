#!/usr/bin/env python3
"""
bundle_crypt.py: the password envelope of a move file (design §11.4; phase 5e step E2 of docs/phase5e_plan.md §3.2;
D-381, D-397, D-287, D-235).

The move file (and, on request, an export bundle) is the unchanged `.tar.gz` of backup.py inside an envelope:
`afclaude-move-<id>-<utc>.tar.gz.enc`. Daily bundles stay plain (D-287: they protect against mistakes, and the runner has
no password to ask). Chosen over `age`, `gpg`, `openssl enc` and 7-Zip (docs/phase5e_plan.md §2): `cryptography` is in
the image already (hash-pinned) and gives a modern password KDF and an authenticated mode.

  header (30 bytes, authenticated as the associated data of every chunk)
      magic "AFCENC01" | version 1 | kdf 1 (scrypt) | log2 N | r | p | log2 chunk size | salt (16 random bytes)
  chunk 0     "check": the fixed text, so a wrong password is told apart from a damaged file at the first chunk
  chunk 1..n  the payload in chunks of 2^chunk bytes (1 MiB; the last one holds the rest: 1..2^chunk bytes, none for an
              empty payload), each AES-256-GCM sealed with the nonce <chunk index, 8 bytes big-endian> 000000 <last
              chunk? 01 : 00> (the STREAM construction: a chunk moved, dropped, repeated or cut off at the end does not
              open, and neither does a file whose last chunk is not marked last)

The key is scrypt(password, salt) with the parameters the header records (N=2^16, r=8, p=2: 64 MiB of memory and about
0.3 s here; docker/compose.services.yml's smallest limit is the web service's 256 MiB, and a one-off container of the
image has none: a header asking for more than MAX_MEMORY is refused, so a forged header cannot exhaust the memory). The
reader is seekable (a gzip stream needs that to rewind) and opens by reading the check chunk and the last chunk; `verify_all`
reads every chunk once, so a flipped byte anywhere is found before anything is extracted.

The password is bytes in this process only: never in argv or the environment, never in a message, a log, an audit row or
a manifest (D-381). Callers get it from a 0600 file (`read_password_file`, the same-host move and a caller without a
terminal) or from the terminal (`ask_password`, typed twice when it is made).
"""
from __future__ import annotations

import getpass
import io
import os
import secrets
import stat
import struct
import sys
from typing import IO, Any, Callable, Optional

MAGIC = b"AFCENC01"
VERSION = 1
KDF_SCRYPT = 1
SCRYPT_LOG2_N = 16          # 64 MiB of memory with r=8 (measured peak RSS +65 MiB, about 0.3 s with p=2; see the module doc)
SCRYPT_R = 8
SCRYPT_P = 2
CHUNK_LOG2 = 20             # 1 MiB of payload per chunk
MAX_MEMORY = 128 * 1024 * 1024      # what a header may ask the scrypt to use (twice ours)
MAX_P = 8
SALT_LEN = 16
KEY_LEN = 32
TAG_LEN = 16
HEADER = struct.Struct(">8sBBBBBB16s")
HEADER_LEN = HEADER.size
CHECK_TEXT = b"AFCLAUDE-ENC-CHECK"
MIN_PASSWORD = 12           # characters (bytes of the UTF-8 text): a typed password protects the whole login and the DB
PASSWORD_MAX = 1024         # bytes: a password file is a password, not a document


class CryptError(RuntimeError):
    """The envelope can't be made or opened (D-235): nothing is returned that looks like the payload."""


class WrongPassword(CryptError):
    """The check chunk did not open: the password is wrong (or the header is damaged)."""


class NoPassword(CryptError):
    """A password is needed and none could be asked (no terminal, no file)."""


def _aesgcm() -> Any:
    try:
        from cryptography.hazmat.primitives.ciphers.aead import AESGCM
    except ModuleNotFoundError as e:
        raise CryptError("the password envelope needs the `cryptography` package, which this python does not have: run the "
                         "command in the AFClaude container (a one-off container of the image) or with the repo's venv "
                         "(`.venv/bin/python`)") from e
    return AESGCM


def _derive(password: bytes, salt: bytes, log2_n: int, r: int, p: int) -> bytes:
    try:
        from cryptography.hazmat.primitives.kdf.scrypt import Scrypt
    except ModuleNotFoundError as e:
        raise CryptError("the password envelope needs the `cryptography` package, which this python does not have: run the "
                         "command in the AFClaude container or with the repo's venv") from e
    key: bytes = Scrypt(salt=salt, length=KEY_LEN, n=1 << log2_n, r=r, p=p).derive(password)
    return key


def _nonce(index: int, last: bool) -> bytes:
    return struct.pack(">Q3sB", index, b"\0\0\0", 1 if last else 0)


def is_encrypted(path: str) -> bool:
    """True when the file starts with the envelope's magic (the name says nothing: the bytes do)."""
    try:
        with open(path, "rb") as fh:
            return fh.read(len(MAGIC)) == MAGIC
    except OSError:
        return False


class EncryptWriter(io.RawIOBase):
    """A file-like sink that seals what is written to it into `dst` (tarfile writes the gzip stream into it). `finish()`
    ends the envelope with the chunk marked last; closing without it leaves a file that does not open (cut)."""

    def __init__(self, dst: IO[bytes], password: bytes) -> None:
        super().__init__()
        salt = secrets.token_bytes(SALT_LEN)
        self._header = HEADER.pack(MAGIC, VERSION, KDF_SCRYPT, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P, CHUNK_LOG2, salt)
        self._gcm = _aesgcm()(_derive(password, salt, SCRYPT_LOG2_N, SCRYPT_R, SCRYPT_P))
        self._dst = dst
        self._buf = bytearray()
        self._index = 0
        self._done = False
        dst.write(self._header)
        self._seal(CHECK_TEXT, False)

    def _seal(self, data: bytes, last: bool) -> None:
        self._dst.write(self._gcm.encrypt(_nonce(self._index, last), data, self._header))
        self._index += 1

    def writable(self) -> bool:
        return True

    def write(self, b: Any) -> int:
        if self._done:
            raise CryptError("the envelope is finished: nothing more can be written")
        data = bytes(b)
        self._buf += data
        size = 1 << CHUNK_LOG2
        while len(self._buf) > size:          # a full chunk goes out only while more data is held: the last one is never empty
            self._seal(bytes(self._buf[:size]), False)
            del self._buf[:size]
        return len(data)

    def flush(self) -> None:
        pass

    def finish(self) -> None:
        if self._done:
            return
        self._done = True
        self._seal(bytes(self._buf), True)
        self._buf.clear()
        self._dst.flush()


def _parse_header(raw: bytes) -> tuple[int, int, int, int]:
    """-> (log2 N, r, p, log2 chunk) after every sanity check of what an attacker's header could ask for."""
    if len(raw) < HEADER_LEN:
        raise CryptError("the file is shorter than the envelope's header: cut off or not a password-protected file")
    magic, version, kdf, log2_n, r, p, chunk_log2, _salt = HEADER.unpack(raw[:HEADER_LEN])
    if magic != MAGIC:
        raise CryptError("not a password-protected AFClaude file (the envelope's magic is missing)")
    if version != VERSION or kdf != KDF_SCRYPT:
        raise CryptError(f"the envelope is version {version} (kdf {kdf}); this code reads version {VERSION} (scrypt)")
    if not (1 <= r <= 32 and 1 <= p <= MAX_P and 1 <= log2_n <= 24 and 10 <= chunk_log2 <= 24) or 128 * (1 << log2_n) * r > MAX_MEMORY:
        raise CryptError(f"the envelope asks for scrypt N=2^{log2_n} r={r} p={p}, chunk 2^{chunk_log2}: more than this code "
                         f"allows (at most {MAX_MEMORY // (1024 * 1024)} MiB of memory): damaged or forged")
    return log2_n, r, p, chunk_log2


class DecryptReader(io.RawIOBase):
    """A seekable reader over the payload of an envelope. Opening checks the password (the check chunk) and the end of the
    file (the last chunk must open as the last one). A chunk that does not open raises CryptError when it is read;
    `verify_all` reads them all."""

    def __init__(self, src: IO[bytes], password: bytes, name: str = "the file") -> None:
        super().__init__()
        self._src, self._name = src, name
        src.seek(0, os.SEEK_END)
        self._size = src.tell()
        src.seek(0)
        raw = src.read(HEADER_LEN)
        log2_n, r, p, chunk_log2 = _parse_header(raw)
        self._header = raw[:HEADER_LEN]
        self._chunk = 1 << chunk_log2
        self._sealed = self._chunk + TAG_LEN
        salt = self._header[-SALT_LEN:]
        self._gcm = _aesgcm()(_derive(password, salt, log2_n, r, p))
        check_len = len(CHECK_TEXT) + TAG_LEN
        if self._size < HEADER_LEN + check_len:
            raise CryptError(f"{name} is cut off inside the envelope's first chunk")
        try:
            got = self._gcm.decrypt(_nonce(0, False), src.read(check_len), self._header)
        except Exception:    # noqa: BLE001 - cryptography's InvalidTag: the password is wrong or the header damaged
            raise WrongPassword(f"wrong password for {name} (or its header is damaged)") from None
        if got != CHECK_TEXT:
            raise WrongPassword(f"wrong password for {name} (or its header is damaged)")
        self._start = HEADER_LEN + check_len
        body = self._size - self._start
        if body < TAG_LEN:
            raise CryptError(f"{name} is cut short: its last chunk (the one that ends the envelope) is missing")
        self._n = -(-body // self._sealed)                    # chunks of the payload: 1..n
        last_len = body - (self._n - 1) * self._sealed
        if last_len < TAG_LEN:
            raise CryptError(f"{name} is cut short or damaged at its end")
        self._length = (self._n - 1) * self._chunk + last_len - TAG_LEN
        self._pos = 0
        self._cached: tuple[int, bytes] | None = None
        self._plain(self._n)                                  # the end: opens as the last chunk, or the file is cut or extended

    def _plain(self, k: int) -> bytes:
        """The payload of chunk k (1..n)."""
        if self._cached is not None and self._cached[0] == k:
            return self._cached[1]
        self._src.seek(self._start + (k - 1) * self._sealed)
        data = self._src.read(self._sealed)
        last = k == self._n
        try:
            plain: bytes = self._gcm.decrypt(_nonce(k, last), data, self._header)
        except Exception:    # noqa: BLE001 - InvalidTag
            if last:
                try:
                    self._gcm.decrypt(_nonce(k, False), data, self._header)
                except Exception:    # noqa: BLE001
                    pass
                else:
                    raise CryptError(f"{self._name} is cut short: the chunk that should end the envelope was not marked "
                                     "as the last one (a part of the file is missing)") from None
            raise CryptError(f"{self._name} is damaged at chunk {k} of {self._n}: it does not match its authentication "
                             "tag (a changed, cut or added byte)") from None
        self._cached = (k, plain)
        return plain

    def verify_all(self) -> None:
        """Open every chunk once: a byte flipped anywhere is an error before anything is used."""
        for k in range(1, self._n + 1):
            self._plain(k)
        self._cached = None

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = os.SEEK_SET) -> int:
        base = {os.SEEK_SET: 0, os.SEEK_CUR: self._pos, os.SEEK_END: self._length}.get(whence)
        if base is None or base + offset < 0:
            raise ValueError("bad seek")
        self._pos = base + offset
        return self._pos

    def readinto(self, b: Any) -> int:
        view = memoryview(b).cast("B")
        want = min(len(view), max(0, self._length - self._pos))
        done = 0
        while done < want:
            k, off = divmod(self._pos, self._chunk)
            part = self._plain(k + 1)[off:off + want - done]
            view[done:done + len(part)] = part
            done += len(part)
            self._pos += len(part)
        return done


def check_password_text(password: bytes) -> bytes:
    """A password a move file may be made with (typed or from a file): not empty, at least MIN_PASSWORD characters."""
    if len(password) < MIN_PASSWORD:
        raise CryptError(f"the password is too short: use at least {MIN_PASSWORD} characters (it protects the Claude login "
                         "and the whole database)")
    return password


def read_password_file(path: str) -> bytes:
    """The password in a 0600 file the caller owns, read once: a regular file (never a link), no access for group or
    others, one line (a single trailing newline is not part of it). -> bytes. CryptError otherwise."""
    try:
        fd = os.open(path, os.O_RDONLY | os.O_NOFOLLOW | os.O_CLOEXEC)
    except OSError as e:
        raise CryptError(f"the password file {path} can't be opened ({e.strerror or e}): it must be a regular file, not a link") from e
    try:
        st = os.fstat(fd)
        if not stat.S_ISREG(st.st_mode):
            raise CryptError(f"the password file {path} is not a regular file")
        if st.st_uid != os.getuid():
            raise CryptError(f"the password file {path} belongs to another user")
        if st.st_mode & 0o077:
            raise CryptError(f"the password file {path} is readable by others (mode {st.st_mode & 0o777:o}): chmod 600 it")
        data = os.read(fd, PASSWORD_MAX + 1)
    finally:
        os.close(fd)
    if len(data) > PASSWORD_MAX:
        raise CryptError(f"the password file {path} is larger than {PASSWORD_MAX} bytes: not a password")
    for end in (b"\r\n", b"\n", b"\r"):          # one line ending, as an editor on any system writes it
        if data.endswith(end):
            data = data[:-len(end)]
            break
    if not data or b"\n" in data or b"\r" in data or b"\0" in data:
        raise CryptError(f"the password file {path} must hold one non-empty line")
    return data


def new_password() -> str:
    """A fresh random password (the same-host move picks its own, D-397): 43 URL-safe characters (256 bits)."""
    return secrets.token_urlsafe(32)


def write_password_file(path: str, password: str) -> None:
    """Make the private password file of a same-host move (D-397): a new file, mode 0600, never over an existing one. The
    caller deletes it when the move is done."""
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600)
    with os.fdopen(fd, "w", encoding="utf-8") as fh:
        fh.write(password + "\n")


def ask_password(confirm: bool, ask: Optional[Callable[[str], str]] = None, what: str = "the move file") -> bytes:
    """The password from the terminal (D-381): typed twice when `confirm` (a file is made), once for an existing one.
    No terminal is a NoPassword error naming `--password-file`. `ask` replaces getpass (tests)."""
    if ask is None:
        if not (sys.stdin.isatty() and sys.stderr.isatty()):
            raise NoPassword(f"{what} is protected by a password and there is no terminal to ask it on: pass "
                             "--password-file FILE (a file only you can read, mode 600)")
        ask = getpass.getpass
    first = ask(f"Password for {what}: ").encode()
    if confirm:
        check_password_text(first)
        if ask("Type it again: ").encode() != first:
            raise CryptError("the two passwords differ: nothing was made")
    elif not first:
        raise CryptError("no password typed")
    return first


def password_for(password_file: Optional[str], confirm: bool, what: str = "the move file",
                 ask: Optional[Callable[[str], str]] = None) -> bytes:
    """The one place a caller gets the password: the file when given, else the terminal. A made file's password must pass
    check_password_text, whichever way it came."""
    pw = read_password_file(password_file) if password_file is not None else ask_password(confirm, ask, what)
    return check_password_text(pw) if confirm else pw
